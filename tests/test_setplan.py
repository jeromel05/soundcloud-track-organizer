import json
import urllib.error

import pytest

from sctag import analyze, serve, setplan


def raw(i, **more):
    """A track as SoundCloud sends it."""
    return {"id": i, "title": f"track {i}", "user": {"username": "dj"}, "duration": 200_000} | {
        "permalink_url": f"https://soundcloud.com/dj/{i}",
        **more,
    }


@pytest.fixture
def soundcloud(tmp_path, monkeypatch):
    """A playlist on a fake SoundCloud (change its "ids"), and an empty planner."""
    fake = {"ids": list(range(1, 61)), "gone": set(), "calls": [], "secret": None}

    class Client:
        client_id = "CID"

        def get_json(self, endpoint, **params):
            fake["calls"].append((endpoint.rsplit("/", 1)[1], params))
            if endpoint.endswith("/resolve"):
                if params["url"].endswith("/missing"):
                    raise urllib.error.HTTPError(params["url"], 404, "Not Found", {}, None)
                tracks = [raw(i) if n < 5 else {"id": i} for n, i in enumerate(fake["ids"])]
                return {"id": 55, "kind": "playlist", "title": "warm-up", "tracks": tracks} | (
                    {"secret_token": fake["secret"]} if fake["secret"] else {}
                )
            ids = [int(i) for i in params["ids"].split(",")]
            return [raw(i) for i in reversed(ids) if i not in fake["gone"]]  # in another order

    monkeypatch.setattr(setplan, "Client", Client)
    monkeypatch.setattr(setplan, "SETPLAN", tmp_path / "data" / "setplan.json")
    for module in (setplan, analyze):
        monkeypatch.setattr(module, "ANALYSIS", tmp_path / "analysis")
    monkeypatch.setattr(analyze, "KIND_OVERRIDES", tmp_path / "kind_overrides.json")
    for kind in ("tracks", "sets"):
        (tmp_path / "analysis" / kind).mkdir(parents=True)
    fake["analysis"] = tmp_path / "analysis" / "tracks"
    return fake


LINK = "https://soundcloud.com/me/sets/warm-up"


@pytest.fixture
def state(soundcloud):
    state = serve.State()
    state.edit_plan({"action": "add", "link": LINK})
    return state


def test_a_playlist_comes_complete_and_in_order(state, soundcloud):
    (pl,) = state.plan()["playlists"]
    assert pl["order"] == pl["source"] == list(range(1, 61)) and pl["title"] == "warm-up"
    assert [len(p["ids"].split(",")) for name, p in soundcloud["calls"] if name == "tracks"] == [50, 5]
    assert state.plan()["tracks"]["60"]["title"] == "track 60"


def test_a_private_playlist_sends_its_secret_along(soundcloud):
    soundcloud["secret"] = "s-abc"
    setplan.fetch_playlist(LINK + "/s-abc?si=1")
    assert soundcloud["calls"][0][1]["url"] == LINK + "/s-abc"
    assert soundcloud["calls"][1][1]["playlistSecretToken"] == "s-abc"


def test_unavailable_tracks_keep_their_place(soundcloud):
    soundcloud["gone"] = {7}
    state = serve.State()
    view = state.edit_plan({"action": "add", "link": LINK})
    assert view["playlists"][0]["order"][6] == 7 and view["tracks"]["7"]["gone"]


@pytest.mark.parametrize(
    ("text", "link"),
    [
        (LINK + "?si=123&utm=x", LINK),
        ("soundcloud.com/me/sets/warm-up/", LINK),
        ("Listen to warm-up on #SoundCloud\nhttps://m.soundcloud.com/me/sets/warm-up", LINK),
        ("https://soundcloud.com/me/a-track", None),
        ("https://example.com/me/sets/warm-up", None),
        ("https://soundcloud.com.example.com/me/sets/x", None),
        ("", None),
    ],
)
def test_links(text, link):
    if link:
        assert setplan.clean_link(text) == link
    else:
        with pytest.raises(ValueError, match="link to a SoundCloud playlist"):
            setplan.clean_link(text)


def test_problems_with_a_link_are_explained(soundcloud):
    with pytest.raises(ValueError, match="Share button"):
        setplan.fetch_playlist("https://soundcloud.com/me/sets/missing")


def test_all_your_playlists_are_listed(monkeypatch):
    pages = {"first": ([1, 2], "next"), "next": ([3], None)}

    class Client:
        def get_json(self, endpoint, **params):
            if endpoint.endswith("/resolve"):
                return {"id": 7}
            ids, more = pages["next" if endpoint == "next" else "first"]
            return {"collection": [{"title": f"p{i}", "permalink_url": f"u{i}"} for i in ids], "next_href": more}

    monkeypatch.setattr(setplan, "Client", Client)
    monkeypatch.setattr(setplan, "settings", lambda: {"username": "me"})
    assert [p["title"] for p in setplan.own_playlists()] == ["p1", "p2", "p3"]


def test_updating_keeps_your_order_tags_and_bpms(state, soundcloud):
    state.edit_plan({"action": "order", "id": "55", "order": [3, 1, 2]})
    state.edit_plan({"action": "track", "id": 3, "tags": [" calm ", "calm", ""], "my_bpm": 128})
    soundcloud["ids"] = [1, 2, 3, 70]
    view = state.edit_plan({"action": "update", "id": "55"})
    assert view["playlists"][0]["order"] == [3, 1, 2, 70] and view["playlists"][0]["source"] == [1, 2, 3, 70]
    assert view["tracks"]["3"]["tags"] == ["calm"] and view["tracks"]["3"]["my_bpm"] == 128
    assert set(view["tracks"]) == {"1", "2", "3", "70"}


def test_an_old_order_from_a_phone_cannot_lose_tracks(state):
    assert state.edit_plan({"action": "order", "id": "55", "order": [60, 60, 999, 2]}) == {"saved": True}
    order = state.plan()["playlists"][0]["order"]
    assert order[:3] == [60, 2, 1] and sorted(order) == list(range(1, 61))


def test_the_reserve_stays_last_and_new_tracks_join_the_set(state, soundcloud):
    state.edit_plan({"action": "order", "id": "55", "order": list(range(1, 61)), "reserve": [2, 1, 999]})
    pl = state.plan()["playlists"][0]
    assert pl["order"] == [*range(3, 61), 1, 2] and pl["reserve"] == [1, 2]
    state.edit_plan({"action": "order", "id": "55", "order": [1, 5, 4]})  # a page from before the reserve
    pl = state.plan()["playlists"][0]
    assert pl["order"][:2] == [5, 4] and pl["order"][-2:] == [1, 2] == pl["reserve"]
    soundcloud["ids"] = [1, 3, 4, 70]
    pl = state.edit_plan({"action": "update", "id": "55"})["playlists"][0]
    assert pl["order"] == [4, 3, 70, 1] and pl["reserve"] == [1]
    script = setplan.order_script(setplan.load(), "55")  # SoundCloud needs all of the playlist's tracks
    assert json.dumps({"55": {"title": "warm-up", "order": [4, 3, 70, 1]}}) in script
    state.edit_plan({"action": "order", "id": "55", "order": [1, 4, 3, 70], "reserve": []})
    assert state.plan()["playlists"][0]["order"] == [1, 4, 3, 70]


def test_changes_to_a_removed_playlist_are_ignored(state):
    state.edit_plan({"action": "track", "id": 1, "tags": ["peak"]})
    assert state.edit_plan({"action": "remove", "id": "55"})["playlists"] == []
    state.edit_plan({"action": "order", "id": "55", "order": [2, 1]})
    state.edit_plan({"action": "track", "id": 12345, "tags": ["peak"]})
    view = state.edit_plan({"action": "add", "link": LINK})
    assert view["tracks"]["1"]["tags"] == ["peak"]  # your tags are still there when it's added again


@pytest.mark.parametrize(
    "body",
    [
        {"action": "order", "id": "55", "order": "321"},
        {"action": "order", "id": "55", "order": [3, 2, 1], "reserve": 3},
        {"action": "track", "id": 1, "my_bpm": 9000},
        {"action": "track", "id": 1, "my_bpm": "fast"},
        {"action": "track", "id": 1, "my_key": "13A"},
        {"action": "track", "id": 1, "my_key": "Am"},
        {"action": "track", "id": 1, "tags": "calm"},
        {"action": "measure", "id": "56"},
        {"action": "nonsense"},
    ],
)
def test_bad_changes_are_refused(state, body):
    before = setplan.load()
    with pytest.raises(ValueError):
        state.edit_plan(body)
    assert setplan.load() == before


def test_measured_bpms_show_up_and_only_the_missing_ones_are_measured(state, soundcloud, monkeypatch):
    out, asked = soundcloud["analysis"], []
    (out / "1.json").write_text(json.dumps({"bpm": 124.2}))
    (out / "2.json").write_text('{"bpm": 12')  # damaged
    (out / "3.error").write_text("DRM protected")
    tracks = state.plan()["tracks"]
    assert tracks["1"]["bpm"] == 124.2 and tracks["2"]["pending"] == "queued" and tracks["3"]["pending"] == "drm"

    def fake(tracks):
        asked.append([t["id"] for t in tracks])
        for t in tracks:
            found = {"key": "8A", "key_prob": 0.9, **({"bpm": 130.0} if "pending" in t else {})}
            yield t["id"], *{4: ({}, "DRM protected"), 5: ({}, "no audio")}.get(t["id"], (found, None))

    monkeypatch.setattr(setplan, "measure_all", fake)
    state.job = {"state": "running"}
    with pytest.raises(ValueError, match="already analyzing"):
        state.edit_plan({"action": "measure", "id": "55"})

    def measure():
        state.job = {"state": "running", "done": 0, "failed": 0}
        state._measure_plan("55")
        return state.job

    job = measure()
    # the first has a BPM, but no key yet
    assert asked == [[1, 2, *range(4, 61)]] and (job["state"], job["done"], job["failed"]) == ("done", 59, 2)
    state.edit_plan({"action": "update", "id": "55"})  # what was measured stays
    tracks = state.plan()["tracks"]
    assert tracks["1"]["bpm"] == 124.2 and tracks["1"]["key"] == tracks["2"]["key"] == "8A"
    assert tracks["2"]["bpm"] == 130.0 and tracks["4"]["pending"] == "drm" and tracks["5"]["pending"] == "failed"
    measure()
    assert asked[1] == [5]  # failed ones can be tried again
    (out / "2.json").write_text(json.dumps({"bpm": 99.0}))  # liked and analyzed since: same methods, more windows
    assert state.plan()["tracks"]["2"]["bpm"] == 99.0


def test_a_broken_track_does_not_stop_the_others(monkeypatch):
    def stream_url(url):
        if "bad" in url:
            raise OSError("gone")
        return url, 200

    monkeypatch.setattr(analyze, "stream_url", stream_url)
    monkeypatch.setattr(analyze, "decode", lambda url, start: [start] * (analyze.SR * 6))
    monkeypatch.setattr(analyze, "_rhythm", lambda: lambda audio: (audio[0] + 80, None))
    monkeypatch.setattr(analyze, "find_key", lambda windows: ("8A", 0.9))
    ok, bad = {"url": "ok", "duration_s": 200}, {"url": "bad", "duration_s": 200}
    key = {"key": "8A", "key_prob": 0.9}
    assert analyze.measure(ok, "tracks") == ({**key, "bpm": 180.0}, None)  # the middle window
    assert analyze.measure(ok, "tracks", with_bpm=False) == (key, None)
    assert analyze.measure(bad, "tracks") == ({}, "OSError('gone')")

    def broken(windows):
        raise RuntimeError("no key")

    monkeypatch.setattr(analyze, "find_key", broken)
    assert analyze.measure(ok, "tracks") == ({"bpm": 180.0}, "RuntimeError('no key')")  # the BPM is still there


def test_a_long_set_uses_a_few_windows_for_its_key(monkeypatch):
    decoded, used = [], []
    monkeypatch.setattr(analyze, "stream_url", lambda url: (url, 7200))
    monkeypatch.setattr(analyze, "decode", lambda url, start: decoded.append(start) or [start] * (analyze.SR * 6))
    monkeypatch.setattr(analyze, "_rhythm", lambda: lambda audio: (120.0, None))
    monkeypatch.setattr(analyze, "find_key", lambda windows: used.append(len(windows)) or ("8A", 0.9))
    track = {"url": "ok", "duration_s": 7200}
    assert analyze.measure(track, "sets")[0]["bpm"] == 120.0 and (len(decoded), used) == (30, [4])
    decoded.clear()
    analyze.measure(track, "sets", with_bpm=False)  # the BPM is known: the others aren't even streamed
    assert len(decoded) == 4


def test_your_key_wins_and_stays(state, soundcloud):
    plan = setplan.load()
    setplan.set_measured(plan, 3, {"key": "8A", "key_prob": 0.4}, None)
    setplan.set_measured(plan, 4, {"bpm": 120.0, "key": None, "key_prob": None}, None)
    setplan.save(plan)
    state.edit_plan({"action": "track", "id": 3, "my_key": "12B"})
    state.edit_plan({"action": "update", "id": "55"})
    tracks = state.plan()["tracks"]
    assert (tracks["3"]["my_key"], tracks["3"]["key"], tracks["3"]["key_prob"]) == ("12B", "8A", 0.4)
    assert tracks["4"]["unkeyed"] == "none"  # silence: no use trying again
    assert 4 not in [t["id"] for t in setplan.to_measure(setplan.load(), "55")]
    state.edit_plan({"action": "track", "id": 3, "my_key": None})
    assert state.plan()["tracks"]["3"]["my_key"] is None


def test_a_failure_keeps_what_was_known(state):
    plan = setplan.load()
    setplan.set_measured(plan, 3, {"bpm": 120.0, "key": "8A", "key_prob": 0.9}, None)
    setplan.set_measured(plan, 3, {}, "timeout")
    assert plan["tracks"]["3"]["measured"] == 120.0 and plan["tracks"]["3"]["unmeasured"] is None
    setplan.set_measured(plan, 4, {"bpm": 120.0}, "no key")
    assert plan["tracks"]["4"]["measured"] == 120.0 and plan["tracks"]["4"]["unkeyed"] == "failed"


def test_the_script_has_your_order(state):
    state.edit_plan({"action": "order", "id": "55", "order": list(range(60, 0, -1))})
    script = setplan.order_script(setplan.load(), "55")
    assert json.dumps({"55": {"title": "warm-up", "order": list(range(60, 0, -1))}}) in script
