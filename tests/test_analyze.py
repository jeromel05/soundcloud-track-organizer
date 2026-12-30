import json
from types import SimpleNamespace

import numpy as np
import pytest

from sctag import analyze
from sctag.analyze import energy_summary, kind_of, window_starts
from sctag.config import ENERGY_COOL, ENERGY_HOT, SET_MAX_WINDOWS, WIN_S


def test_kind_by_duration_with_overrides():
    assert kind_of({"id": 1, "duration_s": 200}, {}) == "tracks"
    assert kind_of({"id": 1, "duration_s": 3600}, {}) == "sets"
    assert kind_of({"id": 1, "duration_s": 200}, {"1": "sets"}) == "sets"


def test_track_windows():
    assert window_starts(200, "tracks") == [50.0, 100.0, 150.0]
    assert window_starts(30, "tracks") == [0.0]


@pytest.mark.parametrize("duration", [16 * 60, 3600, 6 * 3600])
def test_set_windows_cover_the_whole_set(duration):
    starts = window_starts(duration, "sets")
    assert 4 <= len(starts) <= SET_MAX_WINDOWS
    assert starts == sorted(starts) and starts[0] > 0 and starts[-1] <= duration - WIN_S


def test_energy_labels():
    hot, cool, mid = ENERGY_HOT + 0.1, ENERGY_COOL - 0.1, (ENERGY_HOT + ENERGY_COOL) / 2
    assert energy_summary([hot] * 9)["energy"] == "energetic"
    assert energy_summary([cool] * 9)["energy"] == "calm"
    assert energy_summary([hot, mid, cool] * 3)["energy"] == "mixed"


def test_energy_arc_of_mixed_sets():
    hot, cool = ENERGY_HOT + 0.1, ENERGY_COOL - 0.1
    assert energy_summary([cool] * 3 + [hot] * 3)["energy_arc"] == "builds up"
    assert energy_summary([hot] * 3 + [cool] * 3)["energy_arc"] == "winds down"


def test_waiting_lists_unanalyzed_likes_of_one_kind(tmp_path, monkeypatch):
    likes = [
        {"id": 1, "duration_s": 200},  # analyzed track
        {"id": 2, "duration_s": 200},  # new track
        {"id": 3, "duration_s": 200},  # failed before (DRM)
        {"id": 4, "duration_s": 3600},  # new set
    ]
    (tmp_path / "likes.json").write_text(json.dumps(likes))
    (tmp_path / "tracks").mkdir()
    (tmp_path / "tracks" / "1.json").write_text("{}")
    (tmp_path / "tracks" / "3.error").write_text("DRM")
    monkeypatch.setattr(analyze, "LIKES", tmp_path / "likes.json")
    monkeypatch.setattr(analyze, "ANALYSIS", tmp_path)
    monkeypatch.setattr(analyze, "KIND_OVERRIDES", tmp_path / "none.json")
    assert [(t["id"], t["pending"]) for t in analyze.waiting("tracks")] == [(2, "queued"), (3, "drm")]
    assert [t["id"] for t in analyze.waiting("sets")] == [4]


@pytest.fixture
def analyzed(library, monkeypatch):
    """The likes of `library`, not analyzed yet; returns the ids that analyze() goes for."""
    ids = []
    for f in library.analysis.iterdir():
        f.unlink()
    (library.data / "likes.json").write_text(json.dumps(library.likes))
    monkeypatch.setattr(analyze, "_analyze_all", lambda kind, todo, *a: ids.extend(t["id"] for t in todo) or [])
    return ids


def test_sample_never_repeats_likes(analyzed):
    analyze.analyze("tracks", sample=10)
    assert analyzed == [4, 3, 2, 1]
    analyzed.clear()
    analyze.analyze("tracks", sample=2)
    assert analyzed == [4, 1]
    assert analyze.analyze("sets", sample=5) == []  # none of this kind


def test_drm_protected_tracks_are_not_tried_again(library, analyzed):
    (library.analysis / "3.error").write_text("DownloadError('This video is DRM protected')")
    (library.analysis / "2.error").write_text("HTTPError('timed out')")
    analyze.analyze("tracks")
    assert analyzed == [4, 2, 1]


def test_prefetch_limits_what_is_in_memory():
    started = []
    pool = SimpleNamespace(submit=lambda fn, item: started.append(item) or fn(item))
    sizes, done = [30, 30, 30, 90, 5, 5, 5], []
    jobs = analyze.prefetch(pool, lambda i: i, range(7), ahead=3, size=lambda i: sizes[i], max_size=70)
    for item, result in jobs:
        assert item == result
        in_memory = [sizes[i] for i in started if i not in done]
        assert len(in_memory) <= 3 and (sum(in_memory) <= 70 or len(in_memory) <= 2)  # one too big goes alone
        done.append(item)
    assert done == list(range(7))


def test_the_most_probable_key_wins_and_silence_has_none(monkeypatch):
    heard = []

    class Model:
        def from_excerpts(self, windows, sr, tuning):
            heard.append(len(windows))
            return {"song": np.array([0.1, 0.734, 0.166])}

    monkeypatch.setattr(analyze, "_key_model", lambda: (Model(), ["8B", "8A", "9A"]))
    loud, silent = np.full(10, 0.5), np.zeros(10)
    assert analyze.find_key([loud, silent, loud]) == ("8A", 0.73) and heard == [2]
    assert analyze.find_key([silent]) == (None, None)
