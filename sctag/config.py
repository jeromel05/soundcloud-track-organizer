"""Paths and analysis settings.

Everything lives under one folder: $SCTAG_HOME if set, else the current directory (run `sctag` from the repo).
"""

import contextlib
import json
import os
import threading
from pathlib import Path

_home = Path(os.path.abspath(os.environ.get("SCTAG_HOME") or Path.cwd()))
HOME = _home.resolve()
DATA = HOME / "data"  # everything about your likes: personal, not in git


def owner_of(home):
    """Whose computer this is: the folder that added `home` as another user (<owner>/data/users/<name>, see users.py),
    else `home` itself."""
    if len(home.parents) > 2 and home.parent == home.parents[2] / "data" / "users":
        settings = home.parents[2] / "data" / "settings.json"
        if settings.exists() and home.name in (json.loads(settings.read_text()).get("users") or {}):
            return home.parents[2].resolve()
    return home.resolve()


OWNER = owner_of(_home)
MODELS = OWNER / "models"  # Essentia models, downloaded by `sctag models`
ANALYSIS = DATA / "analysis"  # <kind>/<id>.json (tags), .npz (embeddings), .error (failed attempt)
LIKES = DATA / "likes.json"
PORT = 8917  # of `sctag serve`; not 8765, which another app uses
LABELS = DATA / "labels.json"  # your own labels, set in the served report
KIND_OVERRIDES = DATA / "kind_overrides.json"  # {"<track id>": "sets"} moves a like to the other kind
CLIENT_ID = DATA / "client_id.txt"  # cached public SoundCloud web client id
GENRES = DATA / "genres.json"  # your genre vocabulary, once you edit it (`sctag genres`, or the page's Genres tab)
PLAYLISTS = DATA / "playlists.json"  # which SoundCloud playlists `sctag playlists` makes: you pick them
SETPLAN = DATA / "setplan.json"  # the set planner: your order, tags and BPMs of the playlists you added to it
PLAYLISTS_SCRIPT = DATA / "playlists_browser.js"  # makes them: paste it in the console of soundcloud.com
# Your settings, editable by hand: {"username": "...", "liked_since": "YYYY-MM-DD"}. `sctag run` / `fetch` save the
# username (the Refresh button uses it) and --since; likes and reposts older than liked_since are skipped.
# `sctag phone` adds "phone_host": the address, besides this machine's own, that `sctag serve` answers to.
# "users" are the other people here (see users.py), "logins" the Tailscale logins that may open the app of each.
# "owner": your own Tailscale logins, only needed if this computer isn't logged in to Tailscale as you (a tagged one).
SETTINGS = DATA / "settings.json"
_saving = threading.Lock()


@contextlib.contextmanager
def replacing(path):
    """A temporary path to write to, moved onto `path` once it's complete: an interrupted write (ctrl-c, full disk,
    lost connection) leaves the old file as it was, and readers never see half a file."""
    path = Path(os.path.realpath(path))  # a symlinked file stays a symlink
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        yield tmp
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_text(path, text):
    with replacing(path) as tmp:
        tmp.write_text(text)


def settings():
    return json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}


def make_data():
    """The data folder, closed to this computer's other accounts."""
    DATA.mkdir(exist_ok=True)
    with contextlib.suppress(OSError):
        DATA.chmod(0o700)


def save_settings(**changes):
    make_data()
    with _saving:
        write_text(SETTINGS, json.dumps({**settings(), **changes}, indent=1, ensure_ascii=False))


def owner_settings():
    path = SETTINGS if OWNER == HOME else OWNER / "data" / "settings.json"
    return json.loads(path.read_text()) if path.exists() else {}


def phone_host():
    """The address, besides this machine's own, that `sctag serve` answers to: the same for everyone here."""
    return owner_settings().get("phone_host")


def report_path(kind):
    return DATA / f"report_{kind}.html"


def library_path(kind):
    """The final tags of each like, written with the report (read by `sctag playlists`)."""
    return DATA / f"library_{kind}.json"


# Likes are split by duration into two kinds, analyzed and searched separately
KINDS = ("tracks", "sets")
SET_MIN_S = 15 * 60  # sets / podcasts / radio shows are at least this long
SR = 44100  # decoding sample rate
WIN_S = 30  # length of each analyzed window
TRACK_WINDOWS = (0.25, 0.5, 0.75)  # tracks: windows at these fractions of the track
SET_STEP_S = 4 * 60  # sets: one window every 4 minutes...
SET_MIN_WINDOWS, SET_MAX_WINDOWS = 4, 30  # ...within these bounds

# Set energy: per window, CLAP similarity to the closest "energetic" prompt minus the closest "calm" one.
ENERGETIC_PROMPTS = [
    "energetic, intense club music with loud driving drums",
    "chaotic, frantic, aggressive noisy music",
    "fast hard dance music for a rave",
]
CALM_PROMPTS = [
    "calm, ambient, contemplative music with soft pads and no drums",
    "quiet, relaxing, meditative music",
    "slow gentle downtempo music",
]
# The prompts lean energetic (median window +0.23), so the cutoffs are asymmetric. Calibrated on a 465-set library
# against Essentia's "relaxed" head (r = -0.94). Only `sctag report` needs rerunning after changing them.
ENERGY_HOT = 0.15  # a window counts as energetic above this...
ENERGY_COOL = 0.03  # ...and as calm below this
ENERGY_MAJORITY = 2 / 3  # share of windows needed to call a whole set energetic or calm, else it's mixed
