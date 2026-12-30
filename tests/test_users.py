"""Other people on this computer: who they are, their own servers, and how their phones get in."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sctag import cli, config, phone, serve, users

HOST = "laptop.tail1234.ts.net"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Your folder, a SoundCloud that knows a few people, and a Tailscale that notes what it's told."""
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(config, "SETTINGS", data / "settings.json")
    monkeypatch.setattr(users, "DATA", data)
    config.save_settings(username="me")

    class Client:
        def get_json(self, endpoint, url):
            name = url.rsplit("/", 1)[1]
            if name == "nobody":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return {"kind": "user"}

    monkeypatch.setattr(users, "Client", Client)
    monkeypatch.setattr(phone, "tailscale", lambda: "ts")
    passed = {443: 8917}

    def run(args, **kwargs):
        if args[1:3] == ["serve", "status"]:
            web = {f"{HOST}:{a}": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{b}"}}} for a, b in passed.items()}
            out = json.dumps({"TCP": {str(a): {"HTTPS": True} for a in passed}, "Web": web})
            return subprocess.CompletedProcess(args, 0, stdout=out)
        port = int(next(a for a in args if a.startswith("--https=")).split("=")[1])
        if args[-1] == "off":
            del passed[port]
        else:
            passed[port] = int(args[-1])
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(phone.subprocess, "run", run)
    home = type("Home", (), {"path": tmp_path, "data": data, "passed": passed})
    return home


@pytest.mark.parametrize(
    "text", ["Anna_B", " @anna_b ", "https://soundcloud.com/anna_b/likes?x=1", "m.soundcloud.com/anna_b"]
)
def test_a_username_or_a_profile_link(text):
    assert users.clean(text) == "anna_b"


@pytest.mark.parametrize("text", ["", "..", "../../x", "a b", "https://example.com/anna", "a" * 61])
def test_what_is_no_username_is_refused(home, text):
    with pytest.raises(ValueError, match="username"):
        users.add(text)
    assert not (home.data / "users").exists()


def test_adding_and_removing_someone(home):
    assert users.add("Anna") == "anna"
    port = users.known()["anna"]
    theirs = home.data / "users" / "anna" / "data" / "settings.json"
    assert port > config.PORT and json.loads(theirs.read_text()) == {"username": "anna"}
    assert home.passed == {443: 8917}  # `sctag phone` was never run
    for name in ("anna", "me", "nobody"):
        with pytest.raises(ValueError):
            users.add(name)
    theirs.write_text('{"username": "anna", "liked_since": "2020-01-01"}')
    (theirs.parent / "labels.json").write_text("{}")
    users.remove("anna")
    assert users.known() == {} and (theirs.parent / "labels.json").exists()
    with pytest.raises(ValueError):
        users.remove("anna")
    users.add("anna")
    assert json.loads(theirs.read_text())["liked_since"] == "2020-01-01"  # what was theirs is there again


def test_two_added_at_once_are_both_kept(home, monkeypatch):
    monkeypatch.setattr(users, "check_profile", lambda name: time.sleep(0.05))
    threads = [threading.Thread(target=users.add, args=[name]) for name in ("anna", "ben", "cleo")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(users.known().values())) == len(users.known()) == 3


def test_phones_get_in_on_a_port_of_their_own(home):
    config.save_settings(phone_host=HOST)
    home.passed[config.PORT + 1] = 3000  # another app of yours
    users.add("anna")
    port = users.known()["anna"]
    assert port != config.PORT + 1 and home.passed == {443: 8917, config.PORT + 1: 3000, port: port}
    servers = users.Servers()
    theirs = {"name": "anna", "port": port, "running": False, "command": None, "logins": [], "asked": []}
    assert servers.view()["users"] == [theirs]
    del home.passed[port]
    assert servers.view()["users"][0]["command"] == f"ts serve --bg --https={port} {port}"
    home.passed[port] = 3000  # taken over since: not ours to turn off
    users.remove("anna")
    assert home.passed[port] == 3000


def test_letting_someone_in(home):
    users.add("anna")
    with pytest.raises(ValueError):
        users.allow("ben", "ben@example.com")
    for wrong in ("", "anna", "a b@c.d"):
        with pytest.raises(ValueError):
            users.allow("anna", wrong)
    users.note_asked(home.data / "users" / "anna" / "data", "anna@example.com")
    view = users.Servers().view()["users"][0]
    assert (view["asked"], view["logins"]) == (["anna@example.com"], [])
    users.allow("anna", " Anna@Example.com ")
    view = users.Servers().view()["users"][0]
    assert (view["asked"], view["logins"]) == ([], ["anna@example.com"])
    users.block("anna", "anna@example.com")
    assert users.logins() == {"anna": []}
    users.allow("anna", "anna@example.com")
    users.remove("anna")
    users.add("anna")
    view = users.Servers().view()["users"][0]
    assert (view["asked"], view["logins"]) == ([], [])  # added again: they have to be let in again


def test_only_a_folder_that_was_added_belongs_to_someone(tmp_path):
    guest = tmp_path / "data" / "users" / "anna"
    guest.mkdir(parents=True)
    assert config.owner_of(guest) == guest.resolve()  # a folder that only looks like one
    (tmp_path / "data" / "settings.json").write_text('{"users": {"anna": 8918}}')
    assert config.owner_of(guest) == tmp_path.resolve()
    assert config.owner_of(tmp_path) == tmp_path.resolve()
    assert config.owner_of(Path("/")) == Path("/")


def test_their_app_has_their_name(home, monkeypatch):
    assert json.loads(serve.manifest())["name"] == "SoundCloud likes"
    monkeypatch.setattr(serve, "OWNER", home.path / "elsewhere")
    assert json.loads(serve.manifest())["short_name"] == "me"


def test_the_command(home, monkeypatch, capsys):
    config.save_settings(phone_host=HOST)
    monkeypatch.setattr("sys.argv", ["sctag", "users", "add", "anna"])
    cli.main()
    assert f"https://{HOST}:{users.known()['anna']}" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="here already"):
        cli.main()


def test_everyone_gets_a_server_that_ends_with_yours(tmp_path):
    """With real servers: each has its own data, and none stays behind, even if yours is killed."""
    mine, anna = users.free_port(()), None
    anna = users.free_port({mine})
    (tmp_path / "data" / "users" / "anna" / "data").mkdir(parents=True)
    (tmp_path / "data" / "settings.json").write_text(
        json.dumps({"username": "me", "phone_host": HOST, "users": {"anna": anna}, "logins": {"anna": ["a@x.y"]}})
    )
    (tmp_path / "data" / "users" / "anna" / "data" / "settings.json").write_text('{"username": "anna"}')
    repo = str(Path(serve.__file__).parents[1])
    env = {**os.environ, "SCTAG_HOME": str(tmp_path), "PYTHONPATH": repo, "PATH": "/nowhere"}
    server = subprocess.Popen([sys.executable, "-m", "sctag", "serve", "--port", str(mine)], env=env)

    def get(port, path, host="127.0.0.1", **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host, **headers})
        with urllib.request.urlopen(request, timeout=20) as r:
            return json.loads(r.read())

    as_anna = {"X-Forwarded-For": "100.64.0.9", "Tailscale-User-Login": "a@x.y"}

    def wait(port, up):
        until = time.time() + 20
        while users.answers(port) != up:
            assert time.time() < until, f"port {port} is still {'closed' if up else 'open'}"
            time.sleep(0.05)

    try:
        wait(mine, True)
        assert [(u["name"], u["running"]) for u in get(mine, "/api/users")["users"]] == [("anna", True)]
        me, them = get(mine, "/api/refresh"), get(anna, "/api/refresh", f"{HOST}:{anna}", **as_anna)
        assert (me["username"], me["users"], me["guest"]) == ("me", True, False)
        assert (them["username"], them["users"], them["guest"]) == ("anna", False, True)
        with pytest.raises(urllib.error.HTTPError, match="403"):
            get(mine, "/api/refresh", HOST, **as_anna)
        with pytest.raises(urllib.error.HTTPError):  # only you decide who is here
            get(anna, "/api/users")
        server.send_signal(signal.SIGKILL)
        wait(anna, False)
    finally:
        server.kill()
        server.wait()
