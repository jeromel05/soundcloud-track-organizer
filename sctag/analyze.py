"""Analyze likes: stream a few windows of audio, compute tags + embeddings, save them per like.

Likes are split into two kinds that are analyzed separately:
  tracks  regular tracks (< 15 min): 3 windows at 25/50/75 %
  sets    DJ sets, podcasts, radio shows (>= 15 min): one window every 4 min, kept as a timeline,
          plus a BPM range and a rough energy label (energetic / calm / mixed).
Results go to data/analysis/<kind>/<id>.json (tags) and .npz (embeddings). Resumable: analyzed likes are skipped.
"""

import functools
import json
import logging
import sys
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .audio import decode, fetch_cover, stream_url
from .config import (
    ANALYSIS,
    ENERGY_COOL,
    ENERGY_HOT,
    ENERGY_MAJORITY,
    KIND_OVERRIDES,
    LIKES,
    SET_MAX_WINDOWS,
    SET_MIN_S,
    SET_MIN_WINDOWS,
    SET_STEP_S,
    SR,
    TRACK_WINDOWS,
    WIN_S,
    replacing,
    write_text,
)
from .models import BINARY_HEADS, HEADS, REGRESSION_HEADS

log = logging.getLogger(__name__)
KEY_WINDOWS = 4  # at most this many windows of a track are used to find its key
SILENCE = 1e-3  # -60 dB: nothing to hear below it
MAX_WINDOWS_AHEAD = 100  # decoded windows kept in memory while they wait for the models: ~5 MB each


def load_likes():
    if not LIKES.exists():
        sys.exit("no likes yet: run  sctag fetch <username>")
    return json.loads(LIKES.read_text())


def load_overrides():
    return json.loads(KIND_OVERRIDES.read_text()) if KIND_OVERRIDES.exists() else {}


def kind_of(track, overrides):
    return overrides.get(str(track["id"])) or ("sets" if track["duration_s"] >= SET_MIN_S else "tracks")


def is_drm(error):
    """DRM-protected tracks can never be streamed: no point in trying again."""
    return "DRM" in error


def earlier_failure(track, out):
    """None, "drm" or "failed"."""
    f = out / f"{track['id']}.error"
    return ("drm" if is_drm(f.read_text()) else "failed") if f.exists() else None


def waiting(kind):
    """Likes of this kind that have no analysis yet, with `pending`: "drm" (can't be analyzed), "failed" (the last
    attempt failed) or "queued". The page shows them as playable cards without tags."""
    overrides, out = load_overrides(), ANALYSIS / kind
    return [
        {**t, "pending": earlier_failure(t, out) or "queued"}
        for t in load_likes()
        if kind_of(t, overrides) == kind and not (out / f"{t['id']}.json").exists()
    ]


def window_starts(duration, kind):
    """Start times (s) of the analyzed windows."""
    if duration <= WIN_S + 10:
        return [0.0]
    if kind == "sets":
        n = int(np.clip(duration // SET_STEP_S, SET_MIN_WINDOWS, SET_MAX_WINDOWS))
        fracs = (np.arange(n) + 0.5) / n  # evenly spread over the whole set
    else:
        fracs = TRACK_WINDOWS
    return [round(min(f * duration, duration - WIN_S), 1) for f in fracs]


def fetch(track, kind):
    """Network part, run in worker threads: ([(start, mono audio)], cover image or None)."""
    try:
        cover = fetch_cover(track.get("artwork_url"))
    except Exception:
        cover = None  # a missing cover never fails the track
    url, duration = stream_url(track["url"])
    windows = [
        (s, a) for s in window_starts(duration or track["duration_s"], kind) if len(a := decode(url, s)) > SR * 5
    ]
    return windows, cover


def prefetch(pool, fn, items, ahead, size=lambda item: 1, max_size=float("inf")):
    """Like pool.map, but with only `ahead` jobs in flight, and `max_size` in total of their `size`."""
    todo, pending, total = deque(items), deque(), 0
    while todo or pending:
        while todo and len(pending) < ahead and (not pending or total + size(todo[0]) <= max_size):
            item = todo.popleft()
            total += size(item)
            pending.append((item, pool.submit(fn, item)))
        item, fut = pending.popleft()
        yield item, fut  # its result is in use until the next one is asked for
        total -= size(item)


def energy_summary(scores):
    """Rough set-level energy: energetic / calm / mixed, plus the arc for mixed sets."""
    s = np.asarray(scores)
    energetic, calm = np.mean(s > ENERGY_HOT), np.mean(s < ENERGY_COOL)
    label = "energetic" if energetic >= ENERGY_MAJORITY else "calm" if calm >= ENERGY_MAJORITY else "mixed"
    arc = None
    if label == "mixed" and len(s) >= 6:
        third = len(s) // 3
        delta = s[-third:].mean() - s[:third].mean()
        arc = "builds up" if delta > 0.1 else "winds down" if delta < -0.1 else None
    return {
        "energy": label,
        "energy_arc": arc,
        "energetic_share": round(float(energetic), 2),
        "calm_share": round(float(calm), 2),
        "energy_score": round(float(s.mean()), 3),
    }


def summarize(labels, track, kind, starts, windows, cover_emb):
    """Aggregate per-window results into one record + embedding arrays. `labels`: class names per head."""
    preds = {k: np.mean([w["preds"][k] for w in windows], axis=0) for k in HEADS}
    genre = sorted(zip(labels["genre"], preds["genre"], strict=True), key=lambda x: -x[1])[:5]
    moods = sorted(zip(labels["moodtheme"], preds["moodtheme"], strict=True), key=lambda x: -x[1])[:6]
    bpms = [w["bpm"] for w in windows]
    rec = {
        **track,
        "kind": kind,
        "n_windows": len(windows),
        "discogs_genres": [(g, round(float(p), 3)) for g, p in genre],
        "moodtheme": [(g, round(float(p), 3)) for g, p in moods],
        # binary heads: probability of the positive class, looked up by name (class order varies per head)
        **{k: round(float(preds[k][labels[k].index(k)]), 3) for k in BINARY_HEADS},
        **{k: round(float(preds[k][0]), 3) for k in REGRESSION_HEADS},
        "bpm": round(float(np.median(bpms)), 1),
        "bpm_conf": round(float(np.median([w["bpm_conf"] for w in windows])), 2),
    }
    if kind == "sets":
        tops = [labels["genre"][int(np.argmax(w["preds"]["genre"]))] for w in windows]
        rec.update(energy_summary([w["energy"] for w in windows]))
        rec["bpm_range"] = [round(float(b)) for b in np.percentile(bpms, [10, 90])]
        rec["genre_mix"] = [(g, round(c / len(tops), 2)) for g, c in Counter(tops).most_common(4)]
        rec["timeline"] = [
            {"t": s, "energy": round(w["energy"], 3), "bpm": round(w["bpm"], 1), "genre": g}
            for s, w, g in zip(starts, windows, tops, strict=True)
        ]
    else:
        rec["bpm_windows"] = [round(b, 1) for b in bpms]
    arrays = {
        "effnet": np.mean([w["effnet"] for w in windows], axis=0),
        "clap": np.mean([w["clap"] for w in windows], axis=0),
        "clap_windows": np.stack([w["clap"] for w in windows]),
        "genre_probs": preds["genre"],
        "moodtheme_probs": preds["moodtheme"],
    }
    if cover_emb is not None:
        arrays["cover_clip"] = cover_emb
    return rec, arrays


@functools.cache
def _rhythm():
    import essentia

    essentia.log.infoActive = essentia.log.warningActive = False
    import essentia.standard as es

    return es.RhythmExtractor2013(method="multifeature")  # the one of AudioModels


@functools.cache
def _key_model():
    """(the network, the names of its answers on the Camelot wheel, as DJs write them: "8A" is A minor)"""
    import keysh

    return keysh.Keysh(), keysh.CAMELOT


def find_key(windows):
    """(key, how probable it is), or (None, None) if there's nothing to hear."""
    loud = [w for w in windows if np.abs(w).max() > SILENCE]
    if not loud:
        return None, None
    model, names = _key_model()
    probs = model.from_excerpts(loud, SR, tuning=False)["song"]
    best = int(np.argmax(probs))
    return names[best], round(float(probs[best]), 2)


def measure(track, kind, with_bpm=True):
    """({"bpm", "key", "key_prob"}, error message or None) of a track; what couldn't be found is left out. Much faster
    than a whole analysis: needs no big models. The set planner runs it in other processes, because Essentia holds up
    every thread of its own."""
    rhythm = _rhythm() if with_bpm else None  # not a problem of this track if it fails
    found, bpms, windows = {}, [], []
    try:
        url, duration = stream_url(track["url"])
        starts = window_starts(duration or track["duration_s"], kind)
        # a set has many windows: a few are enough for the key, and all of them would take a lot of memory
        for_key = {starts[int(i)] for i in np.linspace(0, len(starts) - 1, min(len(starts), KEY_WINDOWS))}
        for s in starts if rhythm else sorted(for_key):
            if len(audio := decode(url, s)) <= SR * 5:
                continue
            if rhythm:
                bpms.append(float(rhythm(audio)[0]))
            if s in for_key:
                windows.append(audio)
        if bpms:
            found["bpm"] = round(float(np.median(bpms)), 1)
        if not windows:
            return found, "no audio"
        found["key"], found["key_prob"] = find_key(windows)
        return found, None
    except Exception as e:
        return found, repr(e)


@functools.cache
def audio_models():
    """Loaded once per process, shared by tracks and sets."""
    from .models import AudioModels

    return AudioModels()


def _analyze_all(kind, todo, workers, load_models=None, progress=None):
    """Analyze `todo` likes; returns [(track, error message)] for the failures."""
    if progress:
        progress(kind, 0, len(todo))
    out, m, failed, t0 = ANALYSIS / kind, (load_models or audio_models)(), [], time.time()
    with ThreadPoolExecutor(workers) as pool:
        jobs = prefetch(
            pool,
            lambda t: fetch(t, kind),
            todo,
            ahead=workers * 2,
            size=lambda t: len(window_starts(t["duration_s"], kind)),
            max_size=MAX_WINDOWS_AHEAD,
        )
        for n, (t, fut) in enumerate(jobs, 1):
            try:
                audio, cover = fut.result()
                if not audio:
                    raise RuntimeError("no audio")
                windows = [m.analyze_window(a, with_energy=kind == "sets") for _, a in audio]
                cover_emb = m.clip_image(cover) if cover else None
                rec, arrays = summarize(m.labels, t, kind, [s for s, _ in audio], windows, cover_emb)
                with replacing(out / f"{t['id']}.npz") as tmp, open(tmp, "wb") as f:
                    np.savez(f, **arrays)
                # last: a like counts as analyzed once its .json exists
                write_text(out / f"{t['id']}.json", json.dumps(rec, ensure_ascii=False))
                (out / f"{t['id']}.error").unlink(missing_ok=True)  # earlier failed attempt
                status = f"{rec['bpm']:>5} bpm  {rec.get('energy', ''):9}  {rec['discogs_genres'][0][0]}"
            except Exception as e:
                (out / f"{t['id']}.error").write_text(repr(e))
                failed.append((t, repr(e)))
                status = f"FAILED {e!r}"[:80]
            log.info("[%d/%d %.1fs each] %-40.40s %s", n, len(todo), (time.time() - t0) / n, t["title"], status)
            if progress:
                progress(kind, n, len(todo))
    return failed


def analyze(kind, sample=None, workers=4, load_models=None, progress=None):
    """Analyze all likes of one kind that aren't analyzed yet; failures are retried once (except DRM).

    Tracks already known to be DRM-protected are skipped (delete their .error file to try one again).
    Returns the failures as [(track, error message)]. `load_models()` returns AudioModels to reuse (only
    called when there is something to analyze);
    `progress(kind, n, total)` is called after each like.
    """
    overrides = load_overrides()
    likes = [t for t in load_likes() if kind_of(t, overrides) == kind]
    if sample and sample < len(likes):
        likes = [likes[int(i)] for i in np.linspace(0, len(likes) - 1, sample)]
    out = ANALYSIS / kind
    out.mkdir(parents=True, exist_ok=True)
    waiting = [t for t in likes if not (out / f"{t['id']}.json").exists()]
    todo = [t for t in waiting if earlier_failure(t, out) != "drm"]
    n_drm = len(waiting) - len(todo)
    log.info("%s: %d already analyzed, %d to go", kind, len(likes) - len(waiting), len(todo))
    if n_drm:
        log.info("%s: skipping %d DRM-protected ones", kind, n_drm)
    if not todo:
        return []
    failed = _analyze_all(kind, todo, workers, load_models, progress)
    if retry := [t for t, err in failed if not is_drm(err)]:
        log.info("retrying %d failures", len(retry))
        failed = [f for f in failed if is_drm(f[1])] + _analyze_all(kind, retry, workers, load_models, progress)
    n_drm = sum(is_drm(err) for _, err in failed)
    log.info("%s: %d analyzed, %d failed (%d DRM-protected)", kind, len(todo) - len(failed), len(failed), n_drm)
    return failed
