"""Personal genre model: learns your genre vocabulary from tagged tracks, then guesses it for the rest.

Labels come from the title / genre field / tags (text_tags: noisy but plentiful) and from your own labels
(data/labels.json, set in the served report), which replace the text tags of that track. One logistic regression
per genre on the audio embeddings, trained on labelled tracks only. Tracks use CLAP + EffNet; sets only keep
per-window CLAP embeddings, so a CLAP-only twin tags each window of a set.
"""

import hashlib
import json
import threading

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .config import LABELS
from .genres import compiled
from .models import unit
from .text_tags import text_tags

MIN_POSITIVES = 8  # a genre is learned once this many labelled tracks have it (and this many don't)
TARGET_PRECISION = 0.7  # per-genre cutoff: as many guesses as possible while cross-validated precision stays above
# (measured against incomplete text tags, so real precision is higher: an untagged baile funk track counts as an error)


def load_labels():
    return json.loads(LABELS.read_text()) if LABELS.exists() else {}


def audio_aliases():
    """An edit is a title thing: the audio model learns "rap edit" as plain "rap" (wherever you renamed them)."""
    current = compiled().current
    edit, rap = current.get("rap edit"), current.get("rap")
    return {edit: rap} if edit and rap and edit != rap else {}


def track_genres(r, labels, aliases=None):
    """Your labels if you set any for this track, else its text tags; None = unlabelled."""
    mine = labels.get(str(r["id"]), {}).get("genres")
    tags = set(mine) if mine is not None else {g for g, _ in text_tags(r)}
    if mine is None and not tags:
        return None
    aliases = audio_aliases() if aliases is None else aliases
    return {aliases.get(g, g) for g in tags}


def cutoff(y, p):
    """Lowest score whose top-ranked guesses keep precision >= TARGET_PRECISION; None if never reached."""
    order = np.argsort(-p)
    precision = np.cumsum(y[order]) / np.arange(1, len(y) + 1)
    ok = np.where(precision[2:] >= TARGET_PRECISION)[0]  # ignore the first two: too noisy
    return float(p[order[ok[-1] + 2]]) if len(ok) else None


def artist_of(r):
    """The SoundCloud account a track is from. Not the name shown: accounts change theirs, and two can share one."""
    account = (r.get("url") or "").partition("soundcloud.com/")[2].partition("/")[0]
    return account or r.get("artist") or str(r["id"])


def artist_folds(y, artists):
    """[(training rows, test rows)] for cross-validation, with each artist on one side only: a model that recognizes an
    artist looks better than it is on new ones. None if this can't test the genre, because one artist has all of it."""
    if (n := min(5, len(set(artists)))) < 2:
        return None
    folds = StratifiedGroupKFold(n, shuffle=True, random_state=0).split(y, y, artists)
    folds = [(train, test) for train, test in folds if len(test)]
    return folds if all(0 < y[train].sum() < len(train) for train, _ in folds) else None


def training_genres(recs, labels):
    aliases = audio_aliases()
    return [track_genres(r, labels, aliases) for r in recs]


_last = {}  # the last trained model, by what it was trained on
_last_lock = threading.Lock()


def genre_model(recs, clap, effnet, labels):
    """A GenreModel, trained again only if the labelled tracks or their genres changed since the last time."""
    y_sets = training_genres(recs, labels)
    lab = np.array([s is not None for s in y_sets], dtype=bool)
    h = hashlib.sha256(
        repr([(sorted(s), artist_of(r)) for s, r in zip(y_sets, recs, strict=True) if s is not None]).encode()
    )
    for x in (clap[lab], effnet[lab]):
        h.update(x.tobytes())
    with _last_lock:
        if (key := h.hexdigest()) not in _last:
            model = GenreModel(recs, clap, effnet, labels)
            _last.clear()
            _last[key] = model
        return _last[key]


class GenreModel:
    """Trained on construction; scores are probability / cutoff, so >= 1 means "tag it"."""

    def __init__(self, recs, clap, effnet, labels):
        self._train(training_genres(recs, labels), [artist_of(r) for r in recs], clap, effnet)

    def _train(self, y_sets, artists, clap, effnet):
        lab = np.array([s is not None for s in y_sets], dtype=bool)
        if not lab.any():  # nothing to learn from
            self.genres, self.full, self.clap_only = [], ([], np.zeros(0)), ([], np.zeros(0))
            return
        counts = {}
        for s in y_sets:
            for g in s or ():
                counts[g] = counts.get(g, 0) + 1
        self.genres = sorted(
            (g for g, c in counts.items() if c >= MIN_POSITIVES and lab.sum() - c >= MIN_POSITIVES),
            key=lambda g: -counts[g],
        )
        Y = np.array([[g in (s or ()) for g in self.genres] for s in y_sets], dtype=bool).reshape(len(y_sets), -1)[lab]
        artists = np.array(artists)[lab]
        self.full = self._fit(self.features(clap, effnet)[lab], Y, artists)
        self.clap_only = self._fit(unit(clap)[lab], Y, artists)

    @staticmethod
    def features(clap, effnet):
        return np.hstack([unit(clap), unit(effnet)])

    @staticmethod
    def _fit(X, Y, artists):
        models, cuts = [], []
        for y in Y.T:
            clf = make_pipeline(StandardScaler(), LogisticRegression(C=0.05, max_iter=2000, class_weight="balanced"))
            if folds := artist_folds(y, artists):
                cv = cross_val_predict(clf, X, y, cv=folds, method="predict_proba", n_jobs=-1)[:, 1]
            cuts.append(cutoff(y, cv) if folds else None)
            models.append(clf.fit(X, y))
        return models, np.array([np.inf if c is None else c for c in cuts])

    @staticmethod
    def _predict(fitted, X):
        models, cuts = fitted
        if not models:  # no genre has enough labelled tracks yet
            return np.zeros((len(X), 0))
        p = np.stack([m.predict_proba(X)[:, 1] for m in models], axis=1)
        return p / cuts

    def tracks(self, clap, effnet):
        """(n tracks, n genres) scores from whole-track embeddings."""
        return self._predict(self.full, self.features(clap, effnet))

    def windows(self, clap_windows):
        """(n windows, n genres) scores from per-window CLAP embeddings (sets)."""
        return self._predict(self.clap_only, unit(clap_windows))

    def learned(self):
        """Genres with a usable cutoff (the rest are too hard to guess from audio so far)."""
        return [g for g, c in zip(self.genres, self.full[1], strict=True) if np.isfinite(c)]
