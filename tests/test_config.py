import pytest

from sctag import analyze, config, models


def test_interrupted_write_keeps_the_old_file(tmp_path):
    f = tmp_path / "labels.json"
    config.write_text(f, "old")
    with pytest.raises(KeyboardInterrupt), config.replacing(f) as tmp:
        tmp.write_text("ne")
        raise KeyboardInterrupt
    assert f.read_text() == "old"
    config.write_text(f, "new")
    assert f.read_text() == "new" and list(tmp_path.iterdir()) == [f]  # no leftovers


def test_symlinked_files_stay_symlinks(tmp_path):
    real, link = tmp_path / "real.json", tmp_path / "labels.json"
    real.write_text("old")
    link.symlink_to(real)
    config.write_text(link, "new")
    assert link.is_symlink() and real.read_text() == "new"


def test_interrupted_model_download_is_done_again(tmp_path, monkeypatch):
    def cut_off(url, dest):
        with open(dest, "w") as f:
            f.write("half")
        raise OSError("connection lost")

    def complete(url, dest):
        with open(dest, "w") as f:
            f.write("whole")

    monkeypatch.setattr(models, "MODELS", tmp_path / "models")
    monkeypatch.setattr(models.urllib.request, "urlretrieve", cut_off)
    with pytest.raises(OSError):
        models.download()
    assert list((tmp_path / "models").iterdir()) == []
    monkeypatch.setattr(models.urllib.request, "urlretrieve", complete)
    models.download()
    files = list((tmp_path / "models").iterdir())
    assert len(files) == 2 * len(list(models.model_urls())) and {f.read_text() for f in files} == {"whole"}


def test_interrupted_analysis_is_not_counted_as_done(library, monkeypatch):
    """Cut off while the embeddings are written: no .json, so the like stays in the queue."""

    def interrupted(f, **arrays):
        f.write(b"half")
        raise KeyboardInterrupt

    (library.analysis / "3.json").unlink()
    (library.analysis / "3.npz").unlink()
    library.build()
    monkeypatch.setattr(analyze, "fetch", lambda t, kind: ([(0.0, None)], None))
    monkeypatch.setattr(analyze, "summarize", lambda *a: ({"bpm": 1, "discogs_genres": [("x", 1)]}, {}))
    monkeypatch.setattr(analyze.np, "savez", interrupted)

    class Models:
        labels = {}

        def analyze_window(self, audio, with_energy):
            return {}

    with pytest.raises(KeyboardInterrupt):
        analyze.analyze("tracks", load_models=Models)
    assert [t["id"] for t in analyze.waiting("tracks")] == [3]
    assert not [f.name for f in library.analysis.iterdir() if f.name.strip(".").startswith("3.")]
