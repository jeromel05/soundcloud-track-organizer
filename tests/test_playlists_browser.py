"""The browser script (sctag/playlists_browser.js), run with Node against a fake SoundCloud API."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from sctag.playlists import browser_script

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
FAKE = Path(__file__).parent / "js" / "fake_soundcloud.js"
PLAN = {"sctag · a": [1, 2, 3], "sctag · b": [4]}


def run(tmp_path, plan=PLAN, reorder=None, **scenario):
    script, scen = tmp_path / "script.js", tmp_path / "scenario.json"
    script.write_text(browser_script(plan, "CID", {"read": [0, 0], "write": [0, 0]}, reorder))
    scen.write_text(json.dumps(scenario))
    out = subprocess.run(["node", FAKE, script, scen], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def writes(result):
    return [(c["method"], c["path"]) for c in result["calls"] if c["method"] != "GET"]


def test_creates_private_playlists_and_remembers_them(tmp_path):
    other = {"5": {"id": 5, "user_id": 8, "title": "sctag · a", "tracks": []}}  # someone else's, same title
    r = run(tmp_path, playlists=other)
    assert writes(r) == [("POST", "/playlists"), ("POST", "/playlists")]
    created = [c["body"]["playlist"] for c in r["calls"] if c["method"] == "POST"]
    assert [(p["title"], p["sharing"], p["tracks"]) for p in created] == [
        ("sctag · a", "private", [1, 2, 3]),
        ("sctag · b", "private", [4]),
    ]
    assert r["store"] == {"sctag · a": 100, "sctag · b": 101}
    assert all(c["auth"] == "OAuth 2-123-456-abc" and c["client_id"] == "CID" for c in r["calls"])
    assert r["playlists"]["5"]["tracks"] == []


def test_rerun_updates_only_what_changed(tmp_path):
    mine = {
        "9": {"id": 9, "user_id": 7, "title": "sctag · a", "tracks": [{"id": 1}]},
        "10": {"id": 10, "user_id": 7, "title": "sctag · b", "tracks": [{"id": 4}]},
        "11": {"id": 11, "user_id": 7, "title": "sctag · old", "tracks": [{"id": 9}]},
        "12": {"id": 12, "user_id": 7, "title": "summer", "tracks": [{"id": 9}]},
    }
    r = run(tmp_path, playlists=mine)
    assert writes(r) == [("PUT", "/playlists/9")]
    assert [t["id"] for t in r["playlists"]["9"]["tracks"]] == [1, 2, 3]
    assert any("left untouched" in line and "sctag · old" in line for line in r["logs"])


def test_remembered_ids_are_checked_before_editing(tmp_path):
    foreign = {
        "5": {"id": 5, "user_id": 8, "title": "sctag · a", "tracks": []},
        "6": {"id": 6, "user_id": 7, "title": "renamed", "tracks": []},
    }
    r = run(tmp_path, playlists=foreign, store={"sctag · a": 5, "sctag · b": 6}, list_fails=True)
    assert writes(r) == []
    assert sum("not touching it" in line for line in r["logs"]) == 2


def test_stops_at_the_bot_check(tmp_path):
    r = run(tmp_path, block=True)
    assert writes(r) == [("POST", "/playlists")]  # one attempt, then stop
    assert any("bot protection" in line for line in r["logs"]) and r["store"] == {}


def test_stops_when_tracks_are_dropped(tmp_path):
    r = run(tmp_path, keep=1)  # SoundCloud keeps 1 of 3: wrong request format
    assert writes(r) == [("POST", "/playlists")]
    assert any("kept only 1 of 3" in line for line in r["logs"])


def test_nothing_happens_without_confirmation(tmp_path):
    assert writes(run(tmp_path, confirm=False)) == []


def test_never_writes_outside_sctag_titles(tmp_path):
    r = run(tmp_path, plan={"summer": [1]})
    assert writes(r) == [] and any("refusing to create summer" in line for line in r["logs"])


def summer(user_id=7, tracks=(1, 2, 3)):
    return {"12": {"id": 12, "user_id": user_id, "title": "summer", "tracks": [{"id": i} for i in tracks]}}


def new_order(*order):
    return {"plan": {}, "reorder": {"12": {"title": "summer", "order": list(order)}}}


def test_the_set_planner_changes_only_the_order_of_its_playlist(tmp_path):
    others = {"9": {"id": 9, "user_id": 7, "title": "sctag · a", "tracks": [{"id": 1}]}}
    r = run(tmp_path, **new_order(3, 1, 2), playlists={**summer(), **others})
    assert [c["body"] for c in r["calls"] if c["method"] != "GET"] == [{"playlist": {"tracks": [3, 1, 2]}}]
    assert writes(r) == [("PUT", "/playlists/12")] and any("in your new order" in line for line in r["logs"])


@pytest.mark.parametrize(
    ("playlists", "says"),
    [
        (summer(tracks=(1, 2, 3, 4)), "has other tracks now"),  # added since: they would be lost
        (summer(tracks=(1, 2)), "has other tracks now"),
        (summer(tracks=(1, 2, 4)), "has other tracks now"),
        (summer(user_id=8), "isn't a playlist of me"),
        ({}, "isn't a playlist of me"),
        (summer(tracks=(3, 1, 2)), "already in this order"),
    ],
)
def test_the_set_planner_never_adds_or_drops_tracks(tmp_path, playlists, says):
    r = run(tmp_path, **new_order(3, 1, 2), playlists=playlists)
    assert writes(r) == [] and any(says in line for line in r["logs"])


def test_reordering_asks_first_and_reports_lost_tracks(tmp_path):
    assert writes(run(tmp_path, **new_order(3, 1, 2), playlists=summer(), confirm=False)) == []
    r = run(tmp_path, **new_order(3, 1, 2), playlists=summer(), keep=2)
    assert any("kept 2 of 3" in line and "1,2,3" in line for line in r["logs"])
