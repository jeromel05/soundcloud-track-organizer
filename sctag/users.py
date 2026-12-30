"""More people on this computer, each with their own SoundCloud likes, labels and set plans.

Everyone has a folder of their own, data/users/<name>, that works like yours, and a `sctag serve` of their own that
yours starts, on the next free port. So the pages are separate apps on a phone, and Tailscale can let someone into
theirs only. The analysis models are shared. Settings has who there is: {"users": {"<name>": port}}, and which
Tailscale logins may open their app: {"logins": {"<name>": ["them@example.com"]}}.
"""

import functools
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error

from . import phone
from .config import DATA, PORT, make_data, phone_host, save_settings, settings, write_text
from .soundcloud import API, Client

log = logging.getLogger(__name__)
ASKED, MAX_ASKED = "asked.json", 5  # Tailscale logins that wanted to open someone's app and may not
READY_S = 30  # how long someone's server can take to start
_editing = threading.Lock()  # one change to who is here at a time


def known():
    return settings().get("users") or {}


def folder(name):
    """What SCTAG_HOME is for this person."""
    return DATA / "users" / name


def clean(text):
    """The username in what you typed: it, or the address of a profile. It's also the name of a folder."""
    name = re.sub(r"^(https?://)?((www|m)\.)?soundcloud\.com/", "", (text or "").strip().lower())
    name = re.split(r"[/?#]", name)[0].removeprefix("@")
    if not re.fullmatch(r"[a-z0-9_-]{1,60}", name):
        raise ValueError("that isn't a SoundCloud username: it's the part after soundcloud.com/ in the profile address")
    return name


def check_profile(name):
    try:
        found = Client().get_json(f"{API}/resolve", url=f"https://soundcloud.com/{name}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError(f"SoundCloud doesn't know anyone called {name}") from e
        raise ValueError(f"SoundCloud answered with an error (HTTP {e.code}). Try again later") from e
    except (OSError, RuntimeError) as e:
        raise ValueError(f"SoundCloud can't be reached: {e}") from e
    if found.get("kind") != "user":
        raise ValueError(f"{name} isn't a SoundCloud profile")


def answers(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def free_port(taken):
    return next(p for p in range(PORT + 1, 65536) if p not in taken and not answers(p))


def one_at_a_time(change):
    @functools.wraps(change)
    def wrapped(*args):
        with _editing:
            return change(*args)

    return wrapped


@one_at_a_time
def add(text):
    """Someone new, by their SoundCloud username. ValueError: a message for the page."""
    name = clean(text)
    if name == (settings().get("username") or "").lower():
        raise ValueError(f"{name} is you: your likes are here already")
    if name in known():
        raise ValueError(f"{name} is here already")
    make_data()
    check_profile(name)
    theirs = folder(name) / "data" / "settings.json"  # there already if they were here before
    theirs.parent.mkdir(parents=True, exist_ok=True)
    before = json.loads(theirs.read_text()) if theirs.exists() else {}
    write_text(theirs, json.dumps({**before, "username": name}, indent=1))
    port = free_port({*known().values(), *phone.passed_on()})
    save_settings(users={**known(), name: port})
    if phone_host():
        phone.pass_on(port)
    return name


@one_at_a_time
def remove(text):
    """They're no longer served, nor let in. Their folder stays, for when you add them again."""
    name = clean(text)
    port = known().get(name)
    if port is None:
        raise ValueError(f"{name} isn't here")
    save_settings(
        users={n: p for n, p in known().items() if n != name},
        logins={n: who for n, who in logins().items() if n != name},
    )
    (folder(name) / "data" / ASKED).unlink(missing_ok=True)
    if phone.passed_on().get(port) == port:
        phone.pass_on(port, on=False)
    return name


def logins():
    """{name: [the Tailscale logins that may open their app]}"""
    return settings().get("logins") or {}


@one_at_a_time
def allow(text, login):
    """Let a Tailscale login into someone's app."""
    name, login = clean(text), (login or "").strip().lower()
    if name not in known():
        raise ValueError(f"{name} isn't here")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", login):
        raise ValueError("a Tailscale login looks like name@example.com, or name@github")
    save_settings(logins={**logins(), name: sorted({*logins().get(name, []), login})})


@one_at_a_time
def block(text, login):
    name = clean(text)
    save_settings(logins={**logins(), name: [w for w in logins().get(name, []) if w != login]})


def note_asked(data, login):
    """Someone who isn't let in opened the app of the folder `data`: kept, so you can allow them with a click."""
    asked = asking(data)
    if "@" in login and len(login) <= 200 and login not in asked:
        write_text(data / ASKED, json.dumps([*asked, login][-MAX_ASKED:]))


def asking(data):
    return json.loads((data / ASKED).read_text()) if (data / ASKED).exists() else []


class Servers:
    """The other people's servers. They end with this one, however it ends (see `end_with_parent`)."""

    def __init__(self):
        self.lock, self.running = threading.Lock(), {}  # {name: (port, process)}

    def sync(self):
        """Start and stop them to match the settings; one that ended is started again."""
        with self.lock:
            wanted = known()
            for name, (port, process) in list(self.running.items()):
                if wanted.get(name) != port or process.poll() is not None:
                    process.terminate()
                    process.wait()
                    del self.running[name]
            new = [name for name in wanted if name not in self.running]
            for name in new:
                self.running[name] = (wanted[name], self.start(name, wanted[name]))
            until = time.time() + READY_S
            for name in new:
                port, process = self.running[name]
                while process.poll() is None and not answers(port) and time.time() < until:
                    time.sleep(0.1)

    @staticmethod
    def start(name, port):
        log.info("%s: http://127.0.0.1:%d", name, port)
        return subprocess.Popen(
            [sys.executable, "-m", "sctag", "serve", "--port", str(port), "--with-parent"],
            env={**os.environ, "SCTAG_HOME": str(folder(name))},
            stdin=subprocess.PIPE,
        )

    def stop(self):
        with self.lock:
            for _, process in self.running.values():
                process.terminate()
            self.running.clear()

    def view(self):
        """What the page shows."""
        passed_on, host = phone.passed_on(), phone_host()
        users = []
        for name, port in known().items():
            _, process = self.running.get(name, (port, None))
            users.append({"name": name, "port": port, "running": bool(process) and process.poll() is None})
            users[-1]["logins"] = allowed = logins().get(name, [])
            users[-1]["asked"] = [who for who in asking(folder(name) / "data") if who not in allowed]
            if host:  # what's left to do before their phone can open it
                users[-1]["command"] = None if passed_on.get(port) == port else " ".join(phone.command(port))
        return {"me": settings().get("username"), "users": users, "host": host}


def end_with_parent():
    """Ends this process when the server that started it is gone, also if that was killed: its side of our stdin closes
    then. Otherwise this one would go on, unseen, and keep its port."""

    def wait():
        sys.stdin.buffer.read()
        os._exit(0)

    threading.Thread(target=wait, daemon=True).start()
