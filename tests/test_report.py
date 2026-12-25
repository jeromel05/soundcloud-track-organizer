"""The built report page. Its script runs with Node on a stub DOM (tests/js/fake_page.js)."""

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from sctag import analyze

FAKE = Path(__file__).parent / "js" / "fake_page.js"
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")


def scripts(html):
    """The scripts of a page, cut where a browser cuts them."""
    out = []

    class Parser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "script":
                out.append("")

        def handle_data(self, data):
            if self.cdata_elem == "script":
                out[-1] += data

    Parser().feed(html)
    return out


def test_titles_cannot_break_out_of_the_script(library):
    hostile = "</script><script>window.PWNED = 1</script><!--<script>"
    library.likes[0].update(title=hostile, artist=hostile, description=hostile)
    (script,) = scripts(library.build())  # still a single script
    payload = json.JSONDecoder().raw_decode(script.split("const D = ", 1)[1])[0]
    assert payload["tracks"][0]["title"] == hostile  # shown as it is


@pytest.mark.parametrize("suffix", [".json", ".npz"])
@pytest.mark.parametrize("keep", [0, 100])
def test_damaged_analysis_is_skipped_and_queued_again(library, suffix, keep):
    f = library.analysis / f"3{suffix}"
    f.write_bytes(f.read_bytes()[:keep])
    library.build()
    assert len(json.loads((library.data / "library_tracks.json").read_text())) == 3
    assert [t["id"] for t in analyze.waiting("tracks")] == [3]


def click(library, tmp_path, steps, **scenario):
    script, scen = tmp_path / "page.js", tmp_path / "scenario.json"
    script.write_text(scripts(library.build())[0])
    scen.write_text(json.dumps({"steps": steps, **scenario}))
    out = subprocess.run(["node", FAKE, script, scen], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


@needs_node
def test_quick_clicks_keep_every_label(library, tmp_path):
    steps = [["open", 0], ["genre", "trap"], ["genre", "drill"], ["genre", "rap"], ["genre", "trap"], ["wait"]]
    r = click(library, tmp_path, steps, delays=[60, 5, 30, 1])
    assert r["labels"] == {"4": {"genres": ["drill", "rap"]}}
    assert len(r["sent"]) == 4 and r["most"] == 1  # one at a time, so they can't overtake each other
    assert r["mine"][0] == ["drill", "rap"]


@needs_node
def test_a_late_answer_does_not_reopen_the_previous_track(library, tmp_path):
    steps = [["open", 0], ["genre", "trap"], ["open", 1], ["wait"]]
    r = click(library, tmp_path, steps, delays=[30])
    assert r["drawer"] == 1 and r["labels"] == {"4": {"genres": ["trap"]}}


@needs_node
def test_reload_waits_for_the_saves(library, tmp_path):
    steps = [["open", 0], ["genre", "trap"], ["open", 1], ["genre", "drill"], ["reload"], ["wait"]]
    assert click(library, tmp_path, steps, delays=[30, 30])["reloads"] == [2]


@needs_node
def test_a_failed_save_is_reported_and_undone(library, tmp_path):
    steps = [["open", 0], ["genre", "trap"], ["wait"]]
    r = click(library, tmp_path, steps, fail=[0])
    assert len(r["alerts"]) == 1 and r["mine"][0] is None and r["labels"] == {}
