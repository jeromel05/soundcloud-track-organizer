"""Your genre vocabulary: add, rename, merge or delete genres, and the words that tag them from titles / tags.

The built-in genres are text_tags.GENRE_PATTERNS. Once you edit anything (in the served page's "Genres" tab, with
`sctag genres`, or by hand), the whole vocabulary lives in data/genres.json:
  {"amapiano": {"words": ["amapiano", "log drum"], "builtin": []}, ...}
"words" are matched as whole words in the title, genre field and tags (case- and accent-insensitive); "/regex/"
for a regular expression. "builtin" lists the built-in genres an entry stands for, so the special rules keep
working after a rename or merge (rapper names -> "rap" / "rap edit", Brazilian funk subgenres -> "baile funk").

Renaming or deleting a genre also updates your labels (data/labels.json) and playlist picks (data/playlists.json).
A playlist keeps its title on a rename, so its SoundCloud playlist stays the same; a picked playlist of a deleted
genre is unpicked. Rebuild the pages afterwards (`sctag report`, or the button in the page) to retag everything.
"""

import copy
import functools
import json
import re
from collections import Counter
from types import SimpleNamespace

from .config import GENRES, LABELS, PLAYLISTS, write_text
from .text_tags import GENRE_PATTERNS, UNSPACED, norm

SPECIAL = ("rap edit",)  # built-in genres with no words: set by rules only
RULES = {  # built-in genre -> the rule that also sets it (it follows the genre through renames and merges)
    "rap": "a rapper's name in the title, uploaded by that rapper",
    "rap edit": "a rapper's name in the title, uploaded by someone else",
    "baile funk": "any Brazilian funk subgenre",
}


def defaults():
    vocab = {name: {"words": [f"/{p}/" for p in pats], "builtin": [name]} for name, pats in GENRE_PATTERNS.items()}
    return vocab | {name: {"words": [], "builtin": [name]} for name in SPECIAL}


def vocabulary():
    """{genre: {"words": [...], "builtin": [...]}}, read-only: data/genres.json, else the built-in genres."""
    return _load(GENRES.stat().st_mtime_ns if GENRES.exists() else None)


@functools.lru_cache(maxsize=4)
def _load(mtime):
    return json.loads(GENRES.read_text()) if mtime is not None else defaults()


def word_regex(word):
    """A whole word / phrase (normalized like the text it's matched on), or a /regex/ as is."""
    word = word.strip()
    if len(word) > 2 and word.startswith("/") and word.endswith("/"):
        return word[1:-1]
    word = norm(word)
    if not word:  # nothing left to match on (e.g. only emoji): match nothing, not everything
        return r"(?!)"
    return _edge(word[0], "(?<!{})") + re.escape(word) + _edge(word[-1], "(?!{})")


def _edge(char, look):
    """What can't be next to a word's first / last character, for it to be a whole word."""
    if UNSPACED.match(char):  # no spaces between words in this script
        return ""
    return look.format("[a-z0-9]" if char.isascii() else r"[^\W_]")


def compiled():
    """The vocabulary ready for text_tags: regexes, and where each built-in genre went."""
    return _compiled(GENRES.stat().st_mtime_ns if GENRES.exists() else None)


@functools.lru_cache(maxsize=4)
def _compiled(mtime):
    vocab = _load(mtime)
    return SimpleNamespace(
        patterns={g: re.compile("|".join(map(word_regex, e["words"]))) for g, e in vocab.items() if e["words"]},
        origins={g: set(e.get("builtin", ())) for g, e in vocab.items()},
        current={b: g for g, e in vocab.items() for b in e.get("builtin", ())},
    )


def clean(name):
    name = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not name or len(name) > 60:
        raise ValueError("a genre name needs 1 to 60 characters")
    return name


def check_words(words):
    words = [w.strip() for w in words if w and w.strip()]
    for w in words:
        try:
            rx = re.compile(word_regex(w))
        except re.error as e:
            raise ValueError(f"{w}: not a valid regular expression ({e})") from None
        if rx.pattern == r"(?!)":
            raise ValueError(f"{w}: a word needs letters or digits")
        if rx.search(""):
            raise ValueError(f"{w}: this would tag every like")
    return list(dict.fromkeys(words))  # no duplicates, order kept


# --- edits -----------------------------------------------------------------------------------------------------------


def _write(vocab):
    GENRES.parent.mkdir(exist_ok=True)
    write_text(GENRES, json.dumps(vocab, indent=1, ensure_ascii=False))


def _read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _relabel(old, new):
    """Rename (new) or remove (new=None) a genre in your labels and playlist picks. Returns what changed."""
    labels, n_labels = _read_json(LABELS, {}), 0
    for key in list(labels):
        genres = labels[key].get("genres")
        if genres is None or old not in genres:
            continue
        n_labels += 1
        genres = list(dict.fromkeys(new if g == old else g for g in genres if new or g != old))
        if genres or new:
            labels[key]["genres"] = genres
        else:  # its only genre: back to unlabelled (title / tags and the model decide), not "no genre at all"
            del labels[key]["genres"]
            if not labels[key]:
                del labels[key]
    if n_labels:
        write_text(LABELS, json.dumps(labels, indent=1, ensure_ascii=False))

    entries, unpicked, n_playlists = _read_json(PLAYLISTS, []), [], 0
    kept = []
    for e in entries:
        if e.get("genre") == old:
            n_playlists += 1
            if new:
                e["genre"] = new  # the title stays: same SoundCloud playlist
            elif e.get("make"):
                unpicked.append(e["title"])
                e["make"] = False
                continue  # dropped: nothing left to match
            else:
                continue
        kept.append(e)
    if n_playlists:
        from .playlists import save_picks

        save_picks(kept)
    return {"labels": n_labels, "playlists": n_playlists, "unpicked": unpicked}


def _check_exists(name, vocab):
    used = {g for e in _read_json(LABELS, {}).values() for g in e.get("genres") or ()}  # your own tags
    if name not in vocab and name not in used | {e.get("genre") for e in _read_json(PLAYLISTS, [])}:
        raise ValueError(f"there is no genre called {name}")


def save(name, words=None, new_name=None):
    """Add a genre or change its words; with new_name, rename it (or merge it into an existing genre)."""
    name, new = clean(name), clean(new_name or name)
    vocab = copy.deepcopy(vocabulary())
    if new != name:
        _check_exists(name, vocab)
    entry = vocab.get(name, {"words": [], "builtin": []})
    if words is not None:
        entry["words"] = check_words(words)
    merged = new != name and new in vocab
    if merged:
        target = vocab[new]
        target["words"] = list(dict.fromkeys(target["words"] + entry["words"]))
        target["builtin"] = list(dict.fromkeys(target.get("builtin", []) + entry.get("builtin", [])))
        vocab.pop(name, None)
    elif new != name and name in vocab:
        vocab = {(new if g == name else g): (entry if g == name else e) for g, e in vocab.items()}  # same place
    else:
        vocab[new] = entry
    _write(vocab)
    return {"name": new, "merged": merged, **(_relabel(name, new) if new != name else {"labels": 0, "playlists": 0})}


def delete(name):
    """Remove a genre: no more tagging from titles / tags, and gone from your labels and playlist picks."""
    name = clean(name)
    vocab = copy.deepcopy(vocabulary())
    _check_exists(name, vocab)
    if vocab.pop(name, None) is not None:
        _write(vocab)
    return {"name": name, **_relabel(name, None)}


def reset():
    """Back to the built-in genres (your labels and playlists are left as they are)."""
    GENRES.unlink(missing_ok=True)


# --- overview --------------------------------------------------------------------------------------------------------


def overview(likes=()):
    """Every genre (yours from labels too) with its words and how many likes it tags from text / your labels."""
    from .text_tags import text_tags

    vocab = vocabulary()
    labelled = Counter(g for e in _read_json(LABELS, {}).values() for g in e.get("genres") or ())
    matched = Counter(g for t in likes for g, _ in text_tags(t))
    playlists = {}
    for e in _read_json(PLAYLISTS, []):
        if e.get("genre") and e.get("make"):
            playlists.setdefault(e["genre"], []).append(e["title"])
    names = list(vocab) + sorted(set(labelled) - set(vocab))
    origins = {g: vocab.get(g, {}).get("builtin", []) for g in names}
    return [
        {
            "name": g,
            "words": vocab.get(g, {}).get("words", []),
            "builtin": bool(origins[g]),
            "rules": [RULES[r] for r in RULES if r in origins[g]],  # set by rules too, besides the words
            "custom": g not in vocab,  # only in your labels so far
            "matches": matched[g],
            "labelled": labelled[g],
            "playlists": playlists.get(g, []),
        }
        for g in names
    ]


def edited():
    return GENRES.exists()
