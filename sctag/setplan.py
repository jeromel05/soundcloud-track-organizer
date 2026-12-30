"""Set planner: put the tracks of a SoundCloud playlist in order for a DJ set, with your own tags and the BPMs.

The page (app/planner.html, served by `sctag serve`) works on a copy in data/setplan.json. Reading a playlist needs no
login. SoundCloud's bot protection blocks scripts from changing playlists, so the new order gets there like the
playlists of playlists.py: with a script you paste into the console of soundcloud.com. It can only change the order of
that one playlist of yours: it refuses if the tracks aren't exactly the ones it has now.
"""

import contextlib
import functools
import json
import multiprocessing
import re
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from urllib.parse import urlparse

from .analyze import earlier_failure, is_drm, kind_of, load_overrides, measure
from .config import ANALYSIS, KINDS, SETPLAN, settings, write_text
from .soundcloud import API, UA, Client, _paginate, slim_track

TAGS = (
    "opener",
    "calm",
    "groovy",
    "crescendo",
    "energetic",
    "peak",
    "closer",
)  # offered in the page
KEPT = ("id", "title", "artist", "url", "artwork_url", "duration_s", "full_duration_s", "policy")
HOSTS = ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com")
SHORT_LINKS = "on.soundcloud.com"  # what the SoundCloud app shares
MAX_BATCH = 50  # tracks per request
# what a track keeps when its playlist is read again
MINE = ("tags", "my_bpm", "measured", "unmeasured", "my_key", "key", "key_prob", "unkeyed")
CAMELOT = re.compile(r"([1-9]|1[0-2])[AB]")  # a key as DJs write it, like 8A
WORKERS = 3  # tracks measured at once


def load():
    """{"playlists": {id: {id, title, url, order, reserve?, source}}, "tracks": {id: {..., tags?, my_bpm?, measured?}}};
    `reserve` are the tracks you aren't sure about, always the last ones of `order`; `source` is the order SoundCloud
    had when it was last read, `measured` the BPM of a track that has no analysis. `key` is the measured key (like
    "8A"), `key_prob` how probable it is, `my_key` yours. `unmeasured` and `unkeyed` say why there's none: "drm",
    "failed" or "none" (silence)."""
    return json.loads(SETPLAN.read_text()) if SETPLAN.exists() else {"playlists": {}, "tracks": {}}


def save(plan):
    SETPLAN.parent.mkdir(exist_ok=True)
    write_text(SETPLAN, json.dumps(plan, indent=1, ensure_ascii=False))


# --- reading from SoundCloud (ValueError: a message for the page) ----------------------------------------------------


def clean_link(text):
    """The address of a playlist, from a link or the text the SoundCloud app shares."""
    m = re.search(r"https://\S+", text or "") or re.search(r"\S*soundcloud\.com/\S+", text or "")
    url = m.group(0) if m else ""
    u = urlparse(url if "://" in url else f"https://{url}")
    if u.hostname == SHORT_LINKS:
        req = urllib.request.Request(f"https://{SHORT_LINKS}{u.path}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            u = urlparse(r.geturl())
    if u.hostname not in HOSTS or not re.match(r"/[^/]+/sets/[^/]+", u.path):
        raise ValueError("that isn't a link to a SoundCloud playlist (soundcloud.com/you/sets/...)")
    return f"https://soundcloud.com{u.path.rstrip('/')}"


def fetch_playlist(link):
    """(playlist, tracks) from SoundCloud, tracks in playlist order."""
    try:
        url, c = clean_link(link), Client()
        pl = c.get_json(f"{API}/resolve", url=url)
        if pl.get("kind") != "playlist":
            raise ValueError("that link isn't a playlist")
        found = {t["id"]: t for t in pl.get("tracks") or ()}
        # only the first few tracks come complete, the others as an id
        missing = [i for i, t in found.items() if not t.get("permalink_url")]
        secret = pl.get("secret_token")
        extra = {"playlistId": pl["id"], "playlistSecretToken": secret} if secret else {}
        for n in range(0, len(missing), MAX_BATCH):
            batch = ",".join(map(str, missing[n : n + MAX_BATCH]))
            found.update({t["id"]: t for t in c.get_json(f"{API}/tracks", ids=batch, **extra)})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError(
                "SoundCloud doesn't know that playlist. For a private one, use the link from its Share button"
            ) from e
        raise ValueError(f"SoundCloud answered with an error (HTTP {e.code}). Try again later") from e
    except (OSError, RuntimeError) as e:  # URLError and timeouts are OSErrors
        raise ValueError(f"SoundCloud can't be reached: {e}") from e
    tracks = []
    for t in found.values():
        slim = {k: v for k, v in slim_track(t).items() if k in KEPT}
        # taken down or blocked: still in the playlist, so it keeps its place
        tracks.append(slim if slim["url"] else {**slim, "title": "Unavailable track", "gone": True})
    return {"id": str(pl["id"]), "title": pl.get("title") or "Untitled", "url": url}, tracks


def own_playlists():
    """[{title, url, n}] of your public playlists, to pick one without looking up its link."""
    username = settings().get("username")
    if not username:
        return []
    try:
        c = Client()
        user = c.get_json(f"{API}/resolve", url=f"https://soundcloud.com/{username}")
        return _paginate(
            c,
            f"{API}/users/{user['id']}/playlists_without_albums",
            {"limit": 100, "linked_partitioning": 1},
            lambda p: (
                p.get("permalink_url")
                and {"title": p.get("title"), "url": p["permalink_url"], "n": p.get("track_count")}
            ),
        )
    except (OSError, RuntimeError) as e:
        raise ValueError(f"your playlists couldn't be listed: {e}") from e


# --- the plan --------------------------------------------------------------------------------------------------------


def in_order(order, ids):
    """`ids` in your `order`; the ones it doesn't have go last."""
    known = dict.fromkeys(ids)
    return list(dict.fromkeys([i for i in order if i in known] + list(ids)))


def arrange(order, reserve, ids):
    """The `order` and `reserve` of a playlist with the tracks `ids`: the set first (new tracks at its end), then the
    reserve. SoundCloud can only reorder a playlist's own tracks, so the reserve stays in it."""
    order, reserve = in_order(order, ids), set(reserve)
    last = [i for i in order if i in reserve]
    return {"order": [i for i in order if i not in reserve] + last, "reserve": last}


def add(plan, playlist, tracks):
    """Add a playlist read from SoundCloud, or update it: your order, reserve, tags and BPMs stay."""
    ids = [t["id"] for t in tracks]
    old = plan["playlists"].get(playlist["id"], {})
    mine = arrange(old.get("order", ids), old.get("reserve", ()), ids)
    plan["playlists"][playlist["id"]] = {**playlist, **mine, "source": ids}
    for t in tracks:
        mine = {k: v for k, v in plan["tracks"].get(str(t["id"]), {}).items() if k in MINE}
        plan["tracks"][str(t["id"])] = {**t, **mine}


def edit(plan, body):
    """Apply {action: order | track | remove, id, ...}. An id that's gone is ignored: it may come from a phone that was
    away while you removed the playlist on your computer."""
    action, key = body.get("action"), str(body.get("id"))
    if action == "order":
        pl = plan["playlists"].get(key, {"order": []})
        # a phone can still have a page from before the reserve
        order, reserve = body.get("order"), body.get("reserve", pl.get("reserve", []))
        for ids in (order, reserve):
            if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                raise ValueError("order and reserve need to be lists of track ids")
        pl.update(arrange(order, reserve, pl["order"]))
    elif action == "track":
        t = plan["tracks"].get(key, {})
        if "tags" in body:
            if not isinstance(body["tags"], list):
                raise ValueError("tags need to be a list")
            tags = [str(g).strip()[:40] for g in body["tags"]]
            t["tags"] = list(dict.fromkeys(g for g in tags if g))
        if "my_bpm" in body:
            bpm = body["my_bpm"]
            if bpm is not None and not (isinstance(bpm, int | float) and 20 <= bpm <= 400):
                raise ValueError("a BPM is a number from 20 to 400")
            t["my_bpm"] = bpm
        if "my_key" in body:
            key = body["my_key"]
            if key is not None and not (isinstance(key, str) and CAMELOT.fullmatch(key)):
                raise ValueError("a key is a number from 1 to 12 with A or B, like 8A")
            t["my_key"] = key
    elif action == "remove":
        plan["playlists"].pop(key, None)  # its tracks keep your tags, for when they're in another playlist
    else:
        raise ValueError(f"unknown action {action!r}")


def tracks_of(plan, key):
    return [plan["tracks"][str(i)] for i in plan["playlists"][key]["order"]]


@functools.lru_cache(20_000)
def analyzed_bpm(path, mtime):
    return json.loads(path.read_text()).get("bpm")


def with_bpm(track, overrides):
    """The track with its `bpm`, or why there's none yet: `pending` is "queued", "failed" or "drm"."""
    for kind in KINDS:
        path = ANALYSIS / kind / f"{track['id']}.json"
        with contextlib.suppress(FileNotFoundError, ValueError):  # not analyzed, or cut off while it was written
            return {**track, "bpm": analyzed_bpm(path, path.stat().st_mtime_ns)}
    if track.get("measured"):
        return {**track, "bpm": track["measured"]}
    failure = track.get("unmeasured") or earlier_failure(track, ANALYSIS / kind_of(track, overrides))
    return {**track, "pending": failure or "queued"}


def to_measure(plan, key):
    """The tracks of a playlist whose BPM or key can still be measured."""
    overrides = load_overrides()
    tracks = [with_bpm(t, overrides) for t in tracks_of(plan, key)]
    can = [t for t in tracks if not t.get("gone") and t.get("pending") != "drm"]
    return [t for t in can if "pending" in t or not t.get("key") and t.get("unkeyed") not in ("drm", "none")]


def measure_all(tracks):
    """Yields (track id, what was found, error message or None) as they come: see measure()."""
    overrides = load_overrides()
    with ProcessPoolExecutor(min(WORKERS, len(tracks)), multiprocessing.get_context("spawn")) as pool:
        jobs = {pool.submit(measure, t, kind_of(t, overrides), "pending" in t): t["id"] for t in tracks}
        try:
            for job in as_completed(jobs):
                yield jobs[job], *job.result()
        finally:
            pool.shutdown(cancel_futures=True)


def set_measured(plan, track_id, found, error):
    if not (t := plan["tracks"].get(str(track_id))):
        return
    failure = error and ("drm" if is_drm(error) else "failed")
    if "bpm" in found:
        t["measured"], t["unmeasured"] = found["bpm"], None
    elif failure and not t.get("measured"):  # it can have a BPM already, from before the keys
        t["unmeasured"] = failure
    if "key" in found:
        t["key"], t["key_prob"], t["unkeyed"] = found["key"], found["key_prob"], None if found["key"] else "none"
    elif failure:
        t["unkeyed"] = failure


def view(plan):
    """What the page shows: the plan, with the measured BPMs."""
    overrides, used = load_overrides(), {i for pl in plan["playlists"].values() for i in pl["order"]}
    tracks = {i: with_bpm(t, overrides) for i, t in plan["tracks"].items() if t["id"] in used}
    return {"tags": TAGS, "playlists": list(plan["playlists"].values()), "tracks": tracks}


def order_script(plan, key):
    """The JavaScript that puts this playlist in your order on SoundCloud."""
    if key not in plan["playlists"]:
        raise ValueError("that playlist isn't in the planner any more")
    from .playlists import browser_script  # slow to import

    pl, c = plan["playlists"][key], Client()
    if not c.client_id:
        raise ValueError("update the playlist from SoundCloud first")
    return browser_script({}, c.client_id, reorder={key: {"title": pl["title"], "order": pl["order"]}})
