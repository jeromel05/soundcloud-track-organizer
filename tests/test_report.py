"""The built report page. Its script runs with Node on a stub DOM (tests/js/fake_page.js)."""

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pytest
from conftest import FAKE_LABELS, fake_window

from sctag import analyze, report
from sctag.search import Index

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


def test_a_like_moved_to_the_other_kind_leaves_this_one(library):
    (library.data / "kind_overrides.json").write_text('{"3": "sets"}')
    library.build()
    assert [r["id"] for r in report.load("tracks")[0]] == [4, 2, 1]
    assert Index.from_disk("tracks").ids == [4, 2, 1]
    assert [t["id"] for t in analyze.waiting("sets")] == [3]


def test_search_leaves_out_unliked_tracks(library):
    del library.likes[1:3]
    library.build()
    assert Index.from_disk("tracks").ids == [4, 1]
    assert Index.from_disk("sets") is None


def test_a_library_with_only_sets(library):
    rng = np.random.default_rng(1)
    out = library.data / "analysis" / "sets"
    out.mkdir()
    windows = [{**fake_window(rng), "energy": 0.2} for _ in range(4)]
    for t in library.likes:
        t["duration_s"] = 3600
        rec, arrays = analyze.summarize(FAKE_LABELS, t, "sets", [0.0, 240.0, 480.0, 720.0], windows, None)
        (out / f"{t['id']}.json").write_text(json.dumps(rec))
        np.savez(out / f"{t['id']}.npz", **arrays)
    library.build(["tracks"])  # nothing there, and no error
    library.build(["tracks", "sets"])
    assert len(json.loads((library.data / "library_sets.json").read_text())) == 4


@needs_node
def test_bpm_range_is_open_at_its_ends(library, tmp_path):
    library.likes[0]["title"] = "fast"
    f = library.analysis / "4.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), "bpm": 206.0}))
    count = "render(true); found.length"
    steps = [["eval", '$("#bmin").value = "40"; $("#bmax").value = "200"; ' + count]]
    steps += [["eval", '$("#bmax").value = "199"; ' + count]]
    assert click(library, tmp_path, steps)["values"] == [4, 3]


@needs_node
def test_library_is_drawn_in_batches(library, tmp_path):
    grow = "for (let i = 0; i < 296; i++) T.push({ ...T[0], idx: T.length }); "
    cards = '($("#grid").innerHTML.match(/class="card[" ]/g) || []).length'
    setup = '$("#bmin").value = "40"; $("#bmax").value = "200"; '
    steps = [
        setup + grow + "render(true); ",
        "drawMore(); ",
        "render(); ",
        "drawMore(); drawMore(); ",
        "render(true); ",
    ]
    r = click(library, tmp_path, [["eval", s + cards] for s in steps])
    assert r["values"] == [120, 240, 240, 300, 120]  # a label saved while scrolled down keeps your place


@needs_node
def test_genre_words_survive_the_edit_form(library, tmp_path):
    words = ["amapiano", "/log ?drum{1,2}s/", "ac/dc", "/a|b/"]
    r = click(library, tmp_path, [["eval", f"parseWords({json.dumps(', '.join(words))})"]])
    assert r["values"] == [words]


@needs_node
def test_covers_and_list_show_the_same_tracks(library, tmp_path):
    shown = 'render(true); [...$("#grid").innerHTML.matchAll(/data-i="(\\d+)"/g)].map(m => +m[1])'
    steps = [
        ["eval", '$("#bmin").value = "40"; $("#bmax").value = "200"'],
        ["eval", shown],
        ["eval", f'view = "list"; {shown}'],
    ]
    _, covers, rows = click(library, tmp_path, steps)["values"]
    assert covers == rows and len(covers) == 4


@needs_node
def test_retrain_counts_the_labels_it_has_not_learned(library, tmp_path):
    text = "T.filter(t => trained.has(t.id) && trained.get(t.id) !== labelKey(t)).length"
    steps = [["eval", text], ["open", 0], ["genre", "trap"], ["open", 1], ["genre", "drill"], ["wait"], ["eval", text]]
    assert click(library, tmp_path, steps)["values"] == [0, 2]


@needs_node
def test_next_from_a_similar_track_continues_the_list(library, tmp_path):
    step = "order = [T[0], T[1], T[2]]; at = 1; "  # T[3] was opened from "More like this", so it isn't in the list
    steps = [["eval", f"{step} neighbour(T[3], {by}).idx"] for by in (1, -1)]
    assert click(library, tmp_path, steps)["values"] == [2, 0]


@needs_node
def test_labels_made_offline_wait_and_are_sent_later(library, tmp_path):
    steps = [["off"], ["open", 0], ["genre", "trap"], ["genre", "drill"], ["wait"]]
    r = click(library, tmp_path, steps)
    assert r["labels"] == {} and r["mine"][0] == ["trap", "drill"]  # not saved yet, and not undone
    # the browser is closed, and opened again with the server back
    r = click(library, tmp_path, [["wait"]], store=r["store"])
    assert r["labels"] == {"4": {"genres": ["trap", "drill"]}} and r["mine"][0] == ["trap", "drill"]
    assert json.loads(r["store"]["sctag-outbox"]) == {}


@needs_node
def test_a_connection_lost_while_saving_keeps_the_label(library, tmp_path):
    steps = [["open", 0], ["genre", "trap"], ["off"], ["wait"], ["open", 1], ["genre", "rap"], ["on"], ["wait"]]
    r = click(library, tmp_path, steps, delays=[30])
    assert r["labels"] == {"4": {"genres": ["trap"]}, "3": {"genres": ["rap"]}}


@needs_node
def test_labels_wait_in_the_page_when_the_browser_cannot_keep_them(library, tmp_path):
    r = click(library, tmp_path, [["off"], ["open", 0], ["genre", "trap"], ["wait"], ["on"], ["wait"]], full=True)
    assert r["labels"] == {"4": {"genres": ["trap"]}} and r["mine"][0] == ["trap"]


@needs_node
def test_labels_wait_when_something_else_answers(library, tmp_path):
    steps = [["denied"], ["open", 0], ["genre", "trap"], ["wait"], ["on"], ["wait"]]
    r = click(library, tmp_path, steps)
    assert r["labels"] == {"4": {"genres": ["trap"]}} and r["mine"][0] == ["trap"]


@needs_node
def test_a_label_another_tab_has_sent_is_not_sent_again(library, tmp_path):
    waiting = {"3": {"genres": ["rap"], "click": "1"}, "4": {"genres": ["trap"], "click": "2"}}
    # while this tab sends the first one, another tab sends the second, maybe followed by a newer label
    r = click(
        library,
        tmp_path,
        [["eval", "keep(OUTBOX, {})"], ["wait"]],
        delays=[60],
        store={"sctag-outbox": json.dumps(waiting)},
    )
    assert r["sent"] == [{"genres": ["rap"]}]


@needs_node
def test_a_connection_lost_while_retraining_is_not_a_failed_rebuild(library, tmp_path):
    r = click(
        library,
        tmp_path,
        [["eval", "void $('#retrain').onclick()"], ["off"], ["wait"], ["eval", "$('#retrain').disabled"]],
    )
    assert "Lost contact" in r["alerts"][0] and r["values"][-1] is True and not r["reloads"]


@needs_node
def test_labels_from_elsewhere_show_up_when_the_page_is_back(library, tmp_path):
    known = json.dumps({"4": {"genres": ["trap"]}, "3": {"genres": ["rap"]}})
    r = click(library, tmp_path, [["off"], ["wait"]], store={"sctag-labels": known})
    assert r["mine"][:2] == [None, None]  # the server has no labels, and it was there when the page opened
