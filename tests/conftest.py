import json
from types import SimpleNamespace

import numpy as np
import pytest

from sctag import analyze, classify, config, genres, playlists, report, search
from sctag.models import BINARY_HEADS, HEADS, REGRESSION_HEADS, unit


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    """Tests never read or write your data/: built-in genres, and empty labels and playlist picks in a temp folder."""
    monkeypatch.setattr(genres, "GENRES", tmp_path / "genres.json")
    monkeypatch.setattr(genres, "LABELS", tmp_path / "labels.json")
    monkeypatch.setattr(genres, "PLAYLISTS", tmp_path / "playlists.json")
    monkeypatch.setattr(playlists, "PLAYLISTS", tmp_path / "playlists.json")


class FakeEncoders:
    """Stands in for CLAP and CLIP: a fixed embedding per text."""

    def clap_text(self, texts):
        return unit(np.stack([np.random.default_rng(len(t)).normal(size=512) for t in texts]))

    clip_text = clap_text


FAKE_LABELS = {
    "genre": [f"Electronic---{i}" for i in range(12)],
    "moodtheme": [f"theme {i}" for i in range(8)],
    **{k: [k, f"not {k}"] for k in BINARY_HEADS},
}


def fake_window(rng):
    sizes = {"genre": 12, "moodtheme": 8, **dict.fromkeys(REGRESSION_HEADS, 1)}
    return {
        "effnet": rng.normal(size=1280),
        "clap": rng.normal(size=512),
        "preds": {k: rng.random(sizes.get(k, 2)) for k in HEADS},
        "bpm": 128.0,
        "bpm_conf": 2.0,
    }


@pytest.fixture
def library(tmp_path, monkeypatch):
    """Four likes with a made-up analysis in a temp data folder. `library.build()` writes their report."""
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(analyze, "LIKES", data / "likes.json")
    monkeypatch.setattr(analyze, "KIND_OVERRIDES", data / "kind_overrides.json")
    monkeypatch.setattr(classify, "LABELS", data / "labels.json")
    for module in (analyze, report, search):
        monkeypatch.setattr(module, "ANALYSIS", data / "analysis")
    out = data / "analysis" / "tracks"
    out.mkdir(parents=True)
    likes = [
        {"id": i, "title": f"track {i}", "artist": "someone", "url": f"https://soundcloud.com/a/{i}", "duration_s": 200}
        | {"sc_genre": "", "sc_tags": "", "liked_at": f"2024-01-0{i}T00:00:00Z", "uploaded_at": "2023-01-01T00:00:00Z"}
        for i in (4, 3, 2, 1)
    ]
    rng = np.random.default_rng(0)
    for t in likes:
        rec, arrays = analyze.summarize(
            FAKE_LABELS, t, "tracks", [50.0, 100.0], [fake_window(rng), fake_window(rng)], None
        )
        (out / f"{t['id']}.json").write_text(json.dumps(rec))
        np.savez(out / f"{t['id']}.npz", **arrays)

    def build(kinds=("tracks",)):
        (data / "likes.json").write_text(json.dumps(likes))
        report.build(kinds, enc=FakeEncoders())
        page = config.report_path("tracks")
        return page.read_text() if page.exists() else None

    return SimpleNamespace(data=data, analysis=out, likes=likes, build=build)
