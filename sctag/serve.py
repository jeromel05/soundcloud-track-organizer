"""Local server for the reports: live vibe / cover search, your own labels to train the genre model, and a
refresh button that picks up new likes.

Listens on 127.0.0.1 only; your phone gets in through `tailscale serve` (see phone.py). Labels are saved to
data/labels.json and genre edits to data/genres.json; "Retrain" in the page rebuilds the reports with them.
SoundCloud is only contacted when you press "Refresh likes" (read-only, like `sctag fetch`).
"""

import contextlib
import errno
import gzip
import json
import logging
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import phone
from .config import (
    HOME,
    KINDS,
    LABELS,
    LIKES,
    OWNER,
    PORT,
    make_data,
    phone_host,
    report_path,
    settings,
    write_text,
)
from .search import Index, best

log = logging.getLogger(__name__)
PAGES = {f"/{report_path(k).name}": k for k in KINDS}
APP = Path(__file__).parent / "app"  # what makes the page installable on a phone, and usable offline
MAX_BODY = 5_000_000  # bytes of a request; the largest real one is the order of a long playlist
SAFETY = {
    # what the pages may load: themselves, covers and the player. So a title that got around the escaping could not send
    # your data anywhere, and no other website can show the pages inside its own to trick you into clicking
    "Content-Security-Policy": "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src 'self' data: https://*.sndcdn.com; connect-src 'self' https://*.sndcdn.com; "
    "frame-src https://w.soundcloud.com; manifest-src 'self'; worker-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",  # covers and the player come from SoundCloud: it needn't know your address
    "X-Content-Type-Options": "nosniff",
}
NOT_YOURS = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="light dark"><title>Not yet</title>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:32em;margin:15vh auto;padding:0 20px">
<h1>{title}</h1><p>{text}</p>
"""
APP_FILES = {
    "/planner.html": "text/html; charset=utf-8",
    "/users.html": "text/html; charset=utf-8",
    "/sw.js": "text/javascript",
    "/manifest.webmanifest": "application/manifest+json",
    "/icon-192.png": "image/png",
    "/icon-512.png": "image/png",
    "/icon-maskable.png": "image/png",
}
REBUILD_EVERY_S = 180  # during a refresh, finished likes show up with their tags at most this late


class State:
    """Models and search indexes, loaded on first use. Separate locks, so a rebuild (~1 min) or loading the models
    doesn't hold up saving labels."""

    def __init__(self):
        self.lock = threading.Lock()  # models, indexes and the refresh job
        self.edits = threading.Lock()  # labels.json, genres.json, playlists.json and setplan.json
        self.building = threading.Lock()  # one rebuild at a time
        self._enc, self._index = None, {}
        self.job = {"state": "idle"}  # the refresh job, polled by the page

    def encoders(self, audio=False):
        """CLAP + CLIP; with audio=True the full AudioModels (a superset), replacing the plain encoders."""
        from .models import AudioModels, Encoders

        with self.lock:
            if audio and not isinstance(self._enc, AudioModels):
                self._enc = AudioModels()
            elif self._enc is None:
                self._enc = Encoders()
            return self._enc

    def index(self, kind):
        with self.lock:
            if kind not in self._index:
                self._index[kind] = Index.from_disk(kind)
            return self._index[kind]

    def search(self, kind, mode, q, n=36):
        """[(track id, score)] best matching a text query."""
        enc, ix = self.encoders(), self.index(kind)
        if ix is None:  # nothing analyzed yet
            return []
        if mode == "cover":
            scores = ix.cover_scores(enc.clip_text([q])[0])
            n = min(n, int(ix.has_cover.sum()))
        else:
            scores = ix.audio_scores(enc.clap_text([q])[0])
        return [(ix.ids[j], s) for j, s in best(scores, n)]

    def save_label(self, body):
        """Merge {id, genres?, energy?} into labels.json; a null value removes that label."""
        with self.edits:
            labels = read_labels()
            key = str(body["id"])
            entry = {**labels.get(key, {}), **{k: body[k] for k in ("genres", "energy") if k in body}}
            if entry.get("genres") is not None:
                entry["genres"] = list(
                    dict.fromkeys(g.strip() for g in entry["genres"] if isinstance(g, str) and g.strip())
                )
            entry = {k: v for k, v in entry.items() if v is not None}
            if entry:
                labels[key] = entry
            else:
                labels.pop(key, None)
            write_text(LABELS, json.dumps(labels, indent=1, ensure_ascii=False))
            return labels

    def genres(self):
        from . import genres

        likes = json.loads(LIKES.read_text()) if LIKES.exists() else []
        return {"genres": genres.overview(likes), "edited": genres.edited()}

    def edit_genre(self, body):
        """{action: save | delete | reset, name, words?, new_name?}; labels.json writes go through the lock too."""
        from . import genres

        with self.edits:
            action, name = body.get("action"), body.get("name")
            if action == "save":
                result = genres.save(name, body.get("words"), body.get("new_name"))
            elif action == "delete":
                result = genres.delete(name)
            elif action == "reset":
                result = genres.reset() or {}
            else:
                raise ValueError(f"unknown action {action!r}")
        return {"result": result, **self.genres()}

    def plan(self):
        from . import setplan

        return {**setplan.view(setplan.load()), "job": self.job}

    def edit_plan(self, body):
        """{action: add, link | update, id | order, id, order, reserve? | track, id, tags?, my_bpm?, my_key? |
        remove, id | measure, id}. Returns the new plan, except after "order" and "track": the page shows those
        already."""
        from . import setplan

        action, key, read = body.get("action"), str(body.get("id")), None
        if action in ("update", "measure") and key not in setplan.load()["playlists"]:
            raise ValueError("that playlist isn't in the planner any more")
        if action == "measure":
            if not self.start_job("setplan", self._measure_plan, key):
                raise ValueError("your computer is already analyzing. Try again when it's done")
        else:
            if action in ("add", "update"):  # slow: not while holding the lock
                read = setplan.fetch_playlist(
                    body.get("link") if action == "add" else setplan.load()["playlists"][key]["url"]
                )
            with self.edits:
                plan = setplan.load()
                setplan.add(plan, *read) if read else setplan.edit(plan, body)
                setplan.save(plan)
        if action in ("order", "track"):
            return {"saved": True}
        return {**self.plan(), **({"added": read[0]["id"]} if read else {})}

    def _measure_plan(self, key):
        from . import setplan

        job = self.job
        try:
            todo = setplan.to_measure(setplan.load(), key)
            job["total"] = len(todo)
            for track_id, found, error in setplan.measure_all(todo) if todo else ():
                with self.edits:
                    plan = setplan.load()
                    setplan.set_measured(plan, track_id, found, error)
                    setplan.save(plan)
                if error:
                    log.warning("track %s couldn't be measured: %s", track_id, error[:200])
                job["failed"] += error is not None
                job["done"] += 1
            job["state"] = "done"
        except (Exception, SystemExit) as e:
            log.exception("measuring BPMs and keys failed")
            job.update(state="failed", error=repr(e))

    def rebuild(self, kinds=KINDS):
        from .report import build

        enc = self.encoders()
        with self.building:
            build(kinds, enc=enc)
        with self.lock:
            self._index.clear()  # pick up newly analyzed likes

    @property
    def refreshing(self):
        return self.job["state"] == "running"

    def start_refresh(self, username):
        """Fetch likes + uploads, analyze the new ones, rebuild, in a background thread. False if one is running."""
        return self.start_job("fetch", self._refresh, username)

    def start_job(self, step, work, *args):
        """In the background, one at a time."""
        with self.lock:
            if self.refreshing:
                return False
            self.job = {
                "state": "running", "step": step, "done": 0, "total": 0, "new": 0, "failed": 0,
                "fetched": False, "rebuilds": {},
            }  # fmt: skip
        threading.Thread(target=work, args=args, daemon=True).start()
        return True

    def _refresh(self, username):
        from .analyze import analyze
        from .models import download
        from .soundcloud import save_likes

        def models():
            download()  # the first time, if `sctag run` never did
            return self.encoders(audio=True)

        job = self.job
        try:
            new = save_likes(username)
            job.update(new=len(new), fetched=True)  # the page now shows the new likes, untagged

            def rebuild(kind):
                job["step"] = "rebuild"
                self.rebuild([kind])
                job["rebuilds"][kind] = job["rebuilds"].get(kind, 0) + 1  # the page offers to show the new tags
                job["step"] = kind
                last["at"] = time.time()

            def progress(kind, n, total):
                job.update(step=kind, done=n, total=total)
                if n and time.time() - last["at"] >= REBUILD_EVERY_S:
                    rebuild(kind)  # what's analyzed so far, while the rest keeps going

            for kind in KINDS:
                last = {"at": time.time()}
                job.update(step=kind, done=0, total=0)
                failed = analyze(kind, load_models=models, progress=progress)
                job["failed"] += sum(t["id"] in new for t, _ in failed)  # not the old ones retried every time
                rebuild(kind)  # this kind's page gets its tags without waiting for the next kind
            job["state"] = "done"
        except (Exception, SystemExit) as e:
            log.exception("refresh failed")
            job.update(state="failed", error=repr(e))


def saved_username():
    return settings().get("username")


def read_labels():
    return json.loads(LABELS.read_text()) if LABELS.exists() else {}


def refusal(login):
    """What someone sees who may not open this app: (title, text)."""
    name = saved_username() or "someone else"
    if not login:
        return "Who are you?", (
            "Tailscale didn't say who is asking. On this computer itself, open http://127.0.0.1 with the port instead. "
            'If it is logged in to Tailscale with a tag, put your own login in data/settings.json as "owner".'
        )
    if OWNER == HOME:
        return f"This is the app of {name}", f"You are {login}. If you have an app here too, it has another address."
    return "Almost there", (
        f"This is the app of {name}, and you are {login}. The owner of this computer has to let you in first: "
        "under Users, in their own app. Then open this page again."
    )


def manifest():
    """Someone else's app has their name on it, to tell it from yours on the same phone."""
    text = (APP / "manifest.webmanifest").read_text()
    if OWNER == HOME or not (name := saved_username()):
        return text
    return json.dumps({**json.loads(text), "name": f"{name}'s likes", "short_name": name}, ensure_ascii=False)


def make_handler(state, users=None):
    """`users`: the other people's servers (see users.py), if this is the one that starts them."""

    class Handler(BaseHTTPRequestHandler):
        def send(self, code, body, ctype, headers=()):
            self.send_response(code)
            for name, value in headers:
                self.send_header(name, value)
            for name, value in SAFETY.items():
                self.send_header(name, value)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):  # the page went away (reload) mid-response
                self.wfile.write(body)

        def json(self, obj):
            body, headers = json.dumps(obj, ensure_ascii=False).encode(), ()
            if len(body) > 2000 and "gzip" in self.headers.get("Accept-Encoding", ""):
                body, headers = gzip.compress(body, 1), [("Content-Encoding", "gzip")]
            self.send(200, body, "application/json", headers)

        def file(self, path, ctype):
            """A file, sent only if the browser's copy is out of date, and compressed: phones may be on mobile data."""
            etag = f'"{path.stat().st_mtime_ns:x}"'
            headers = [("ETag", etag), ("Cache-Control", "no-cache"), ("Vary", "Accept-Encoding")]
            if self.headers.get("If-None-Match", "").removeprefix("W/") == etag:
                return self.send(304, b"", ctype, headers)
            body = path.read_bytes()
            if ctype != "image/png" and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(body, 5)
                headers.append(("Content-Encoding", "gzip"))
            self.send(200, body, ctype, headers)

        def local(self):
            """Only answer to this machine's own names, and the one you allowed with `sctag phone`: another site's
            name pointed at 127.0.0.1 (DNS rebinding) would get around the browser's same-origin rules. And over
            Tailscale, only to the people this app is for."""
            host = urlparse(f"//{self.headers.get('Host', '')}").hostname
            here = host in ("127.0.0.1", "localhost", "::1")
            if not here and not (host and host == phone_host()):
                text = b"open this page as http://127.0.0.1 or http://localhost, or run: sctag phone"
                self.send(403, text, "text/plain")
                return False
            login = phone.visitor(self.headers)
            if (here and login is None) or phone.may_open(login):
                return True
            if login and OWNER != HOME:
                from .users import note_asked

                note_asked(LABELS.parent, login)
            title, text = refusal(login)
            self.send(
                403, NOT_YOURS.format(title=escape(title), text=escape(text)).encode(), "text/html; charset=utf-8"
            )
            return False

        def do_GET(self):
            if not self.local():
                return
            u = urlparse(self.path)
            if u.path == "/":
                self.send_response(302)
                self.send_header("Location", f"/{report_path('tracks').name}")
                self.end_headers()
            elif u.path in PAGES:
                kind = PAGES[u.path]
                if report_path(kind).exists():
                    self.file(report_path(kind), "text/html; charset=utf-8")
                else:  # nothing analyzed yet: a page to start from, with the refresh button
                    from .report import empty_page

                    self.send(200, empty_page(kind).encode(), "text/html; charset=utf-8")
            elif u.path == "/manifest.webmanifest":
                self.send(200, manifest().encode(), APP_FILES[u.path])
            elif u.path == "/api/users" and users:
                users.sync()
                self.json(users.view())
            elif u.path in APP_FILES:
                self.file(APP / u.path[1:], APP_FILES[u.path])
            elif u.path == "/api/labels":
                self.json(read_labels())
            elif u.path == "/api/genres":
                self.json(state.genres())
            elif u.path == "/api/refresh":
                fetched = LIKES.stat().st_mtime if LIKES.exists() else None
                self.json(
                    {
                        **state.job,
                        "fetched_at": fetched,
                        **{k: v for k, v in settings().items() if k in ("username", "liked_since")},
                        "users": bool(users),
                        "guest": OWNER != HOME,
                    }
                )
            elif u.path in ("/api/plan", "/api/plan/own", "/api/plan/script"):
                from . import setplan

                try:
                    if u.path == "/api/plan":
                        return self.json(state.plan())
                    if u.path.endswith("own"):
                        return self.json(setplan.own_playlists())
                    script = setplan.order_script(setplan.load(), parse_qs(u.query).get("id", [""])[0])
                    self.send(200, script.encode(), "text/plain; charset=utf-8")
                except ValueError as e:
                    self.send(400, str(e).encode(), "text/plain; charset=utf-8")
                except (BrokenPipeError, ConnectionResetError):
                    raise  # the page is gone
                except Exception as e:  # an answer, so the page doesn't say that your computer can't be reached
                    log.exception("the set planner failed")
                    self.send(500, repr(e).encode(), "text/plain; charset=utf-8")
            elif u.path == "/api/pending":
                kind = parse_qs(u.query).get("kind", [""])[0]
                if kind not in KINDS:
                    return self.send(400, b"kind required", "text/plain")
                from .analyze import waiting

                self.json(waiting(kind) if LIKES.exists() else [])
            elif u.path == "/api/search":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if q.get("kind") not in KINDS or not q.get("q"):
                    return self.send(400, b"kind and q required", "text/plain")
                try:
                    self.json(state.search(q["kind"], q.get("mode", "vibe"), q["q"]))
                except (Exception, SystemExit) as e:
                    log.exception("search failed")
                    self.send(500, repr(e).encode(), "text/plain; charset=utf-8")
            else:
                self.send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self.local():
                return
            # only this page can write: other sites can't send a JSON POST to localhost without a CORS preflight
            if self.headers.get("Content-Type") != "application/json":
                return self.send(415, b"json only", "text/plain")
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 <= size <= MAX_BODY:
                    return self.send(413, b"too large", "text/plain")
                body = json.loads(self.rfile.read(size) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self.send(400, b"a JSON object is needed", "text/plain")
            if self.path == "/api/labels" and "id" in body:
                try:
                    self.json(state.save_label(body))
                except Exception as e:  # an answer, so the page doesn't take it for a lost connection and keep trying
                    log.exception("saving a label failed")
                    self.send(500, repr(e).encode(), "text/plain; charset=utf-8")
            elif self.path == "/api/refresh":
                username = (body.get("username") or "").strip() or saved_username()
                if not username:
                    return self.send(400, b"username needed", "text/plain")
                if not state.start_refresh(username):
                    return self.send(409, b"a refresh is already running", "text/plain")
                self.json(state.job)
            elif self.path == "/api/genres":
                try:
                    self.json(state.edit_genre(body))
                except ValueError as e:
                    return self.send(400, str(e).encode(), "text/plain; charset=utf-8")
            elif self.path == "/api/plan":
                try:
                    self.json(state.edit_plan(body))
                except ValueError as e:
                    self.send(400, str(e).encode(), "text/plain; charset=utf-8")
                except Exception as e:
                    log.exception("the set planner failed")
                    self.send(500, repr(e).encode(), "text/plain; charset=utf-8")
            elif self.path == "/api/users" and users:
                from .users import add, allow, block, remove

                try:
                    name, login = str(body.get("name") or ""), str(body.get("login") or "")
                    match body.get("action"):
                        case "add":
                            add(name)
                        case "remove":
                            remove(name)
                        case "allow":
                            allow(name, login)
                        case "block":
                            block(name, login)
                        case action:
                            raise ValueError(f"unknown action {action!r}")
                    users.sync()
                    self.json(users.view())
                except ValueError as e:
                    self.send(400, str(e).encode(), "text/plain; charset=utf-8")
                except Exception as e:
                    log.exception("changing the users failed")
                    self.send(500, repr(e).encode(), "text/plain; charset=utf-8")
            elif self.path == "/api/rebuild":
                if state.refreshing:
                    return self.send(409, b"a refresh is running", "text/plain")
                try:
                    state.rebuild()
                    self.json({"ok": True})
                except (Exception, SystemExit) as e:
                    log.exception("rebuild failed")
                    self.json({"ok": False, "log": repr(e)})
            else:
                self.send(404, b"not found", "text/plain")

        def log_message(self, fmt, *args):
            polled = ("/api/refresh", "/api/pending", "/api/plan", "/api/users")
            if "/api/" in self.path and not self.path.startswith(polled):
                log.info("%s %s", self.command, self.path.split("?")[0][:80])  # not what you searched for

    return Handler


def serve(port=PORT, with_parent=False):
    from .users import Servers, end_with_parent

    if with_parent:
        end_with_parent()
    make_data()
    users = Servers() if OWNER == HOME else None
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(State(), users))
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        raise SystemExit(
            f"Port {port} is in use: sctag serve may already be running, or another app has it.\n"
            f"For another port:  sctag serve --port {port + 1}"
        ) from e
    log.info("http://127.0.0.1:%d  (ctrl-c to stop)", port)
    if (host := phone_host()) and users:
        log.info("on your phone: https://%s", host)
    if users:
        threading.Thread(target=users.sync, daemon=True).start()
    try:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        if users:
            users.stop()
