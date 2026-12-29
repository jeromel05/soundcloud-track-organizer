"""The phone app: who `sctag serve` answers to, and what it sends to install the page and use it offline."""

import gzip
import http.client
import json
import struct
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

from sctag import cli, config, phone, serve, setplan

HOST = "laptop.tail1234.ts.net"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(serve, "LABELS", tmp_path / "labels.json")
    return tmp_path


@pytest.fixture
def ask(home):
    server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(serve.State()))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(path, host=HOST, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        headers = {"Host": host, **{k.replace("_", "-"): v for k, v in headers.items()}}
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
    assert ask("/api/labels", host="127.0.0.1:8917")[0].status == 200
    for other in ("evil.example", f"{HOST}.evil.example", f"evil.{HOST}", ""):
        assert ask("/api/labels", host=other)[0].status == 403
    phone.forget()
    assert ask("/api/labels")[0].status == 403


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
