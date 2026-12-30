import numpy as np

from sctag import classify
from sctag.classify import GenreModel, artist_folds, artist_of, cutoff


def test_cutoff_keeps_precision_above_target():
    y = np.array([1, 1, 1, 0, 0, 0, 1, 0])
    p = np.linspace(1, 0.1, len(y))
    assert cutoff(y, p) == p[3]  # top 4: 3/4 = 0.75 >= 0.7, top 5: 0.6
    assert cutoff(np.zeros(8), p) is None


def synthetic(n=120, dim=16, seed=0):
    """Two genres that live in different directions of the embedding space."""
    rng = np.random.default_rng(seed)
    is_funk = np.arange(n) % 2 == 0
    clap = rng.normal(size=(n, dim)) + np.where(is_funk[:, None], 3.0, -3.0) * np.eye(dim)[0]
    effnet = rng.normal(size=(n, dim))
    recs = [{"id": i} for i in range(n)]
    labels = {str(i): {"genres": ["funk" if f else "ambient"]} for i, f in enumerate(is_funk)}
    return recs, clap, effnet, labels, is_funk


def test_learns_genres_from_labels():
    recs, clap, effnet, labels, is_funk = synthetic()
    gm = GenreModel(recs, clap, effnet, labels)
    assert set(gm.learned()) == {"funk", "ambient"}
    scores = gm.tracks(clap, effnet)
    assert (scores[:, gm.genres.index("funk")] >= 1)[is_funk].mean() > 0.9
    assert gm.windows(clap[:5]).shape == (5, 2)


def test_an_artist_is_never_in_training_and_test():
    y, artists = np.arange(60) % 3 == 0, np.array([f"artist {i // 4}" for i in range(60)])
    folds = artist_folds(y, artists)
    assert len(folds) == 5 and sorted(i for _, test in folds for i in test) == list(range(60))
    for train, test in folds:
        assert not set(artists[train]) & set(artists[test])
    two = artist_folds(y, np.array(["a", "b"] * 30))  # fewer artists than folds
    assert sorted(i for _, test in two for i in test) == list(range(60))
    assert artist_folds(y, np.where(y, "a", artists)) is None  # one artist has the whole genre
    assert artist_folds(y, np.array(["a"] * 60)) is None


def test_an_artist_is_an_account_not_a_name():
    a = {"id": 1, "artist": "new name", "url": "https://soundcloud.com/dj-a/one"}
    b = {"id": 2, "artist": "old name", "url": "https://soundcloud.com/dj-a/two"}
    assert artist_of(a) == artist_of(b) == "dj-a"
    assert artist_of({"id": 3, "artist": "x", "url": None}) == "x" and artist_of({"id": 3}) == "3"


def test_recognizing_an_artist_is_not_knowing_a_genre():
    """Each artist sounds like nobody else, and the genre can't be heard: tested on their own artists, guesses look
    good, so the cutoffs would be too low."""
    rng = np.random.default_rng(0)
    artist = np.arange(160) // 8
    clap, effnet = 6 * rng.normal(size=(20, 64))[artist] + rng.normal(size=(160, 64)), np.ones((160, 4))
    recs = [{"id": i, "url": f"https://soundcloud.com/a{a}/{i}"} for i, a in enumerate(artist)]
    labels = {str(i): {"genres": ["funk" if a % 2 else "ambient"]} for i, a in enumerate(artist)}
    grouped = GenreModel(recs, clap, effnet, labels)
    alone = GenreModel([{"id": r["id"]} for r in recs], clap, effnet, labels)  # as if each track had its own artist
    assert set(alone.learned()) == {"funk", "ambient"}
    for a, b in ((grouped.full, alone.full), (grouped.clap_only, alone.clap_only)):
        assert (a[1] > b[1] + 0.2).all()


def test_nothing_to_learn():
    recs, clap, effnet, _, _ = synthetic()
    gm = GenreModel(recs, clap, effnet, {str(r["id"]): {"genres": ["funk"]} for r in recs})  # no negatives
    assert gm.genres == [] and gm.learned() == []
    assert gm.tracks(clap, effnet).shape == (len(recs), 0)


def test_model_is_only_trained_again_when_the_labels_change(monkeypatch):
    recs, clap, effnet, labels, _ = synthetic(40)
    trained = []
    monkeypatch.setattr(classify, "_last", {})
    monkeypatch.setattr(classify, "GenreModel", lambda *a: trained.append(1) or object())
    model = classify.genre_model(recs, clap, effnet, labels)
    assert classify.genre_model(recs, clap, effnet, dict(labels)) is model and len(trained) == 1
    assert classify.genre_model(recs, clap, effnet, {**labels, "0": {"genres": ["ambient"]}}) is not model
    assert len(trained) == 2


def test_no_tracks_at_all():
    gm = GenreModel([], np.zeros((1, 0)), np.zeros((1, 0)), {})
    assert gm.learned() == [] and gm.windows(np.ones((3, 16))).shape == (3, 0)
