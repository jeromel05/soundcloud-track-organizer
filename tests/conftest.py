import pytest

from sctag import genres, playlists


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    """Tests never read or write your data/: built-in genres, and empty labels and playlist picks in a temp folder."""
    monkeypatch.setattr(genres, "GENRES", tmp_path / "genres.json")
    monkeypatch.setattr(genres, "LABELS", tmp_path / "labels.json")
    monkeypatch.setattr(genres, "PLAYLISTS", tmp_path / "playlists.json")
    monkeypatch.setattr(playlists, "PLAYLISTS", tmp_path / "playlists.json")
