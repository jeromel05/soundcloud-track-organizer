"""The phone app: who `sctag serve` answers to, and what it sends to install the page and use it offline."""

import gzip
import http.client
import json
import struct
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

from sctag import cli, config, phone, serve, setplan, users

HOST = "laptop.tail1234.ts.net"
ME = "me@example.com"
VIA_TAILSCALE = {"X-Forwarded-For": "100.64.0.7", "X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(serve, "LABELS", tmp_path / "labels.json")
    monkeypatch.setattr(phone, "_owners", [ME])
    return tmp_path


@pytest.fixture
def ask(home):
    server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(serve.State()))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(path, host=HOST, body=None, login=ME, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        headers = {"Host": host, **{k.replace("_", "-"): v for k, v in headers.items()}}
        if login is not None:  # None: from this computer itself
            headers |= VIA_TAILSCALE | ({"Tailscale-User-Login": login} if login else {})
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request("GET" if body is None else "POST", path, body and json.dumps(body), headers)
        r = conn.getresponse()
        return r, r.read()

    yield request
    server.shutdown()
    server.server_close()


def test_only_the_allowed_address_gets_in(ask):
    assert ask("/api/labels")[0].status == 403  # not before `sctag phone`
    phone.allow(HOST.upper() + ".")
    assert ask("/api/labels")[0].status == 200
    assert ask("/api/labels", body={"id": 1, "genres": ["trap"]})[0].status == 200
    assert ask("/api/labels", host="127.0.0.1:8917", login=None)[0].status == 200
    for other in ("evil.example", f"{HOST}.evil.example", f"evil.{HOST}", ""):
        assert ask("/api/labels", host=other)[0].status == 403
    phone.forget()
    assert ask("/api/labels")[0].status == 403


def test_only_you_get_into_your_app(ask, home):
    phone.allow(HOST)
    config.save_settings(username="me", logins={"anna": ["anna@example.com"]})
    for login in ("anna@example.com", "", "evil@example.com"):  # "": a tagged device, or an old Tailscale
        for host in (HOST, "localhost", "127.0.0.1:8917"):  # anyone can write that in a request
            r, page = ask("/report_tracks.html", host=host, login=login)
            assert r.status == 403 and b"track" not in page
            assert ask("/api/labels", host=host, login=login, body={"id": 1, "genres": ["x"]})[0].status == 403
    assert ask("/api/labels", login=None)[0].status == 403  # as if Tailscale sent it, but it didn't say who
    assert serve.read_labels() == {} and not (home / "asked.json").exists()
    assert ask("/api/labels", login="ME@Example.com")[0].status == 200


def test_someone_elses_app_is_for_them_and_you(ask, home, monkeypatch):
    for module in (serve, phone):
        monkeypatch.setattr(module, "OWNER", home / "owner")
        monkeypatch.setattr(module, "HOME", home / "anna")
    monkeypatch.setattr(phone, "owner_settings", lambda: {"logins": {"anna": ["anna@example.com"], "ben": ["ben@x.y"]}})
    monkeypatch.setattr(serve, "phone_host", lambda: HOST)
    assert ask("/api/labels", login="anna@example.com")[0].status == 200
    assert ask("/api/labels")[0].status == 200
    r, page = ask("/", login="<b>ben@x.y")
    assert r.status == 403 and b"let you in" in page and b"<b>ben" not in page
    ask("/", login="ben@x.y")
    ask("/", login="ben@x.y")
    ask("/", login="")
    assert users.asking(home) == ["<b>ben@x.y", "ben@x.y"]
    for i in range(9):
        ask("/", login=f"{i}@x.y")
    assert len(users.asking(home)) == users.MAX_ASKED


def test_your_login_comes_from_tailscale(home, monkeypatch):
    monkeypatch.setattr(phone, "_owners", [])
    monkeypatch.setattr(phone.shutil, "which", lambda name: None)
    assert phone.owners() == [] and not phone.may_open("")
    tailscale(
        monkeypatch,
        {"Self": {"UserID": 7}, "User": {"7": {"LoginName": "Me@Example.com"}, "8": {"LoginName": "b@c.d"}}},
    )
    assert phone.owners() == [ME] and phone.may_open(ME) and not phone.may_open("b@c.d")
    monkeypatch.setattr(phone, "_owners", [])
    tailscale(monkeypatch, {"Self": {"UserID": 7}, "User": {"7": {"LoginName": "tagged-devices"}}})
    assert phone.owners() == []
    config.save_settings(owner="Other@example.com")
    assert phone.owners() == ["other@example.com"]


def test_what_answers_tell(ask, home):
    phone.allow(HOST)
    config.save_settings(username="me", users={}, logins={"anna": ["anna@example.com"]})
    r, body = ask("/api/refresh")
    assert json.loads(body)["username"] == "me" and b"anna" not in body and HOST.encode() not in body
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert home.stat().st_mode & 0o77 == 0  # closed to other accounts of this computer


def test_an_endless_request_is_refused(ask):
    for size in ("-1", "99999999999"):
        assert ask("/api/labels", host="localhost", login=None, body={}, Content_Length=size)[0].status == 413


def test_app_files(ask):
    phone.allow(HOST)
    manifest = json.loads(ask("/manifest.webmanifest")[1])
    for i in manifest["icons"]:
        png = ask(i["src"])[1]
        assert "{}x{}".format(*struct.unpack(">II", png[16:24])) == i["sizes"]
    assert manifest["start_url"] in serve.PAGES
    assert all(shortcut["url"] in {**serve.PAGES, **serve.APP_FILES} for shortcut in manifest["shortcuts"])
    r, _ = ask("/sw.js")
    assert r.status == 200 and "javascript" in r.headers["Content-Type"]  # browsers refuse it otherwise
    assert ask("/app/sw.js")[0].status == 404


def test_pages_are_compressed_and_sent_once(ask, home, monkeypatch):
    monkeypatch.setattr(serve, "report_path", lambda kind: home / f"report_{kind}.html")
    page = home / "report_tracks.html"
    page.write_text("é" * 5000)
    phone.allow(HOST)
    r, body = ask("/report_tracks.html", Accept_Encoding="gzip, br")
    assert gzip.decompress(body).decode() == "é" * 5000 and len(body) < 200
    assert ask("/report_tracks.html")[1].decode() == "é" * 5000  # not asked for
    for etag in (r.headers["ETag"], "W/" + r.headers["ETag"]):
        r2, body = ask("/report_tracks.html", If_None_Match=etag)
        assert (r2.status, body) == (304, b"")
    page.write_text("new")
    assert ask("/report_tracks.html", If_None_Match=r.headers["ETag"])[0].status == 200


def test_a_label_that_cannot_be_written_gets_an_answer(ask, monkeypatch):
    def full(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(serve, "write_text", full)
    r, body = ask("/api/labels", host="localhost", body={"id": 1, "genres": ["trap"]})
    assert r.status == 500 and b"disk full" in body


def test_the_set_planner_answers(ask, home, monkeypatch):
    monkeypatch.setattr(setplan, "SETPLAN", home / "setplan.json")
    phone.allow(HOST)
    assert b"Set planner" in ask("/planner.html")[1]
    assert json.loads(ask("/api/plan")[1])["playlists"] == []
    assert ask("/api/plan/own")[1] == b"[]"  # no username yet
    r, body = ask("/api/plan", body={"action": "add", "link": "https://example.com"})
    assert r.status == 400 and b"isn't a link" in body
    assert ask("/api/plan/script?id=1")[0].status == 400
    monkeypatch.setattr(setplan, "order_script", lambda plan, key: {}["x"])
    r, body = ask("/api/plan/script?id=1")
    assert r.status == 500 and b"KeyError" in body  # not a lost connection either
    (home / "setplan.json").write_text("[]")
    assert ask("/api/plan")[0].status == 500
    assert ask("/api/plan", body={"action": "remove", "id": "1"})[0].status == 500  # an answer, not a lost connection


def tailscale(monkeypatch, status):
    monkeypatch.setattr(phone.shutil, "which", lambda name: name)
    done = subprocess.CompletedProcess([], 0, stdout=json.dumps(status))
    monkeypatch.setattr(phone.subprocess, "run", lambda *a, **k: done)


def test_name_from_tailscale(home, monkeypatch):
    tailscale(monkeypatch, {"BackendState": "Running", "Self": {"DNSName": f"{HOST}."}})
    config.save_settings(username="someone")
    assert phone.allow() == HOST
    assert config.settings() == {"username": "someone", "phone_host": HOST}


def test_the_printed_commands_work_on_a_mac(home, monkeypatch, capsys):
    tailscale(monkeypatch, {"BackendState": "Running", "Self": {"DNSName": f"{HOST}."}})
    for args, there, exe in (([], True, "tailscale"), ([], False, phone.MAC_APP), (["--off"], False, phone.MAC_APP)):
        monkeypatch.setattr(phone.shutil, "which", lambda name, there=there: name if there or "/" in name else None)
        monkeypatch.setattr("sys.argv", ["sctag", "phone", *args])
        cli.main()
        assert f" {exe} serve " in capsys.readouterr().out


def test_without_tailscale(home, monkeypatch):
    tailscale(monkeypatch, {"BackendState": "Stopped", "Self": {"DNSName": f"{HOST}."}})
    with pytest.raises(SystemExit, match="isn't running"):
        phone.allow()
    monkeypatch.setattr(phone.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="isn't running"):
        phone.allow()
    with pytest.raises(SystemExit, match="host name"):
        phone.allow("https://laptop")
    assert config.settings() == {}
