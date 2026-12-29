import http.client
import json
import socket
import threading
import time

import pytest

from sctag import report, serve


def test_save_label_merges_and_removes(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "LABELS", tmp_path / "labels.json")
    state = serve.State()
    state.save_label({"id": 1, "genres": ["funk"]})
    state.save_label({"id": 1, "energy": "calm"})
    assert json.loads((tmp_path / "labels.json").read_text()) == {"1": {"genres": ["funk"], "energy": "calm"}}
    state.save_label({"id": 1, "genres": None, "energy": None})
    assert serve.read_labels() == {}


def test_a_port_in_use_is_explained():
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        with pytest.raises(SystemExit, match=f"Port {port} is in use"):
            serve.serve(port)


def wait(state):
    for _ in range(200):
        if not state.refreshing:
            return state.job
        time.sleep(0.01)
    raise AssertionError("refresh never finished")


def test_refresh_job(monkeypatch):
    from sctag import analyze, soundcloud

    gate = threading.Event()

    def fake_analyze(kind, load_models=None, progress=None):
        gate.wait(1)
        progress(kind, 1, 2)
        return [({"id": 7}, "err"), ({"id": 99}, "old DRM failure")] if kind == "tracks" else []

    monkeypatch.setattr(soundcloud, "save_likes", lambda username: {7, 8})
    monkeypatch.setattr(analyze, "analyze", fake_analyze)
    state = serve.State()
    rebuilt = []
    monkeypatch.setattr(state, "rebuild", rebuilt.append)
    assert state.start_refresh("someone")
    assert not state.start_refresh("someone")  # one at a time
    gate.set()
    job = wait(state)
    assert job["state"] == "done"
    assert (job["new"], job["failed"]) == (2, 1)  # only failures among the new likes count
    assert job["fetched"] and job["rebuilds"] == {"tracks": 1, "sets": 1}
    assert rebuilt == [["tracks"], ["sets"]]  # each page gets its tags as soon as its kind is analyzed


def test_refresh_rebuilds_during_long_analysis(monkeypatch):
    from sctag import analyze, soundcloud

    def fake_analyze(kind, load_models=None, progress=None):
        progress(kind, 1, 2)
        progress(kind, 2, 2)
        return []

    monkeypatch.setattr(soundcloud, "save_likes", lambda username: set())
    monkeypatch.setattr(analyze, "analyze", fake_analyze)
    monkeypatch.setattr(serve, "REBUILD_EVERY_S", 0)
    state = serve.State()
    monkeypatch.setattr(state, "rebuild", lambda kinds: None)
    assert state.start_refresh("someone")
    assert wait(state)["rebuilds"] == {"tracks": 3, "sets": 3}  # after each like here, plus once at the end


def test_refresh_failure_is_recorded(monkeypatch):
    from sctag import soundcloud

    def boom(username):
        raise RuntimeError("no such user")

    monkeypatch.setattr(soundcloud, "save_likes", boom)
    state = serve.State()
    assert state.start_refresh("nobody")
    job = wait(state)
    assert job["state"] == "failed" and "no such user" in job["error"]
    assert state.start_refresh("nobody")  # can retry after a failure
    wait(state)


def test_settings_round_trip(tmp_path, monkeypatch):
    from sctag import config

    monkeypatch.setattr(config, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(config, "DATA", tmp_path)
    config.save_settings(username="someone")
    config.save_settings(liked_since="2016-10-27")
    assert config.settings() == {"username": "someone", "liked_since": "2016-10-27"}


@pytest.fixture
def server(library, monkeypatch):
    """A running server on the temp data folder of `library`; call it to send a request: (status, body)."""
    monkeypatch.setattr(serve, "LABELS", library.data / "labels.json")
    monkeypatch.setattr(serve, "LIKES", library.data / "likes.json")
    monkeypatch.setattr(report, "LIKES", library.data / "likes.json")
    state = serve.State()
    httpd = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(state))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def request(method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        conn.request(method, path, body, {"Content-Type": "application/json", **headers})
        r = conn.getresponse()
        return r.status, r.read().decode()

    request.state = state
    yield request
    httpd.shutdown()
    httpd.server_close()


def test_only_answers_to_local_names(server):
    assert server("GET", "/api/labels")[0] == 200
    assert server("GET", "/api/labels", Host="localhost:8917")[0] == 200
    assert server("GET", "/api/labels", Host="evil.example")[0] == 403
    assert server("POST", "/api/labels", '{"id": 1, "genres": ["x"]}', Host="evil.example")[0] == 403
    assert serve.read_labels() == {}


@pytest.mark.parametrize("body", ["{bad", "[1]", '"text"'])
def test_bad_requests_get_an_answer(server, body):
    assert server("POST", "/api/labels", body)[0] == 400


def test_a_page_to_start_from_before_any_report(server, library):
    status, html = server("GET", "/report_tracks.html")
    assert status == 200 and '"tracks": []' in html
    assert server("GET", "/api/pending?kind=tracks") == (200, "[]")
    library.build()
    assert "track 4" in server("GET", "/report_tracks.html")[1]


def test_labels_are_saved_during_a_rebuild(server, monkeypatch):
    building, finish = threading.Event(), threading.Event()
    monkeypatch.setattr(report, "build", lambda kinds, enc: building.set() or finish.wait(5))
    monkeypatch.setattr(server.state, "encoders", lambda: None)
    rebuild = threading.Thread(target=server.state.rebuild)
    rebuild.start()
    assert building.wait(2)
    try:
        assert server("POST", "/api/labels", '{"id": 1, "genres": ["funk"]}')[0] == 200
        assert rebuild.is_alive()
    finally:
        finish.set()
        rebuild.join()


def test_search_errors_and_empty_libraries(server, library, monkeypatch):
    (library.data / "likes.json").write_text("[]")
    monkeypatch.setattr(server.state, "encoders", lambda: None)
    assert server("GET", "/api/search?kind=tracks&q=x") == (200, "[]")

    def boom():
        raise RuntimeError("no model")

    monkeypatch.setattr(server.state, "encoders", boom)
    status, text = server("GET", "/api/search?kind=tracks&q=x")
    assert status == 500 and "no model" in text
