# SoundCloud likes organizer

Tag, browse and search your SoundCloud likes by genre, mood, BPM, energy and cover art, using audio models
that run on your own computer. Made for curating DJ sets out of a big pile of likes.

![The library: tracks as covers, each with its BPM, genre and moods](docs/library.jpg)

*The library, shown with made-up tracks. Dashed genres are guesses by the model.*

- **Library**: filter by genre, mood and BPM, search by title or artist, play any track in the page. Browse it as covers or as a list.
- **Vibe search**: describe a sound ("glitchy angelic vocals over a heavy kick") and get the closest likes.
- **Cover search**: describe artwork ("a pink blurry photo") and get the matching covers.
- **Sets & podcasts** are handled separately: each one is labelled energetic / mixed / calm with a timeline, so
  you can pick one for the right moment of the day ([see below](#sets)).
- **Your own genres**: label a few tracks in the page and a small model learns your vocabulary and tags the rest.
- **Your posts and reposts** are fetched too; the Source filter picks likes, posts and/or reposts.
- **Refresh likes** in the served page fetches new likes, analyzes them and rebuilds, without the terminal.
- **Plan a DJ set**: drag the tracks of a SoundCloud playlist into order, with your own tags (calm, crescendo,
  energetic, ...) and each track's BPM and key (see [Set planner](#set-planner)).
- **On your phone**: install the page as an app to browse and label anywhere, also while your computer is off (see
  [Phone app](#phone-app)). Or turn the genres you pick into private SoundCloud playlists, to listen in the SoundCloud app.

Audio is streamed in short 30 s windows and never written to disk; only tags and embeddings are kept.
It only reads public data: no login, and it never likes, unlikes, follows or posts anything. The one exception is
the script you paste into your browser yourself: it creates private playlists (see [Playlists](#playlists)), or
puts one of yours in a new order (see [Set planner](#set-planner)).

### Sets

![Sets, each with a bar chart of its energy over time](docs/sets.jpg)

*The bars show a set's energy from start to end: orange is energetic, blue is calm. These sets are made up too.*

## Setup

Tested on macOS with Apple Silicon; Linux should work too (models then run on the CPU, or CUDA if available).
You need Python 3.12 and ffmpeg.

```sh
git clone https://github.com/jeromel05/soundcloud-track-organizer.git
cd soundcloud-track-organizer

# either conda (brings its own ffmpeg)...
conda create -p ./.env -c conda-forge python=3.12 ffmpeg && conda activate ./.env
# ...or a plain virtualenv, with ffmpeg from your package manager (brew install ffmpeg)
python3.12 -m venv .venv && source .venv/bin/activate

pip install -e .
```

`sctag run` downloads the models it needs: Essentia's (~28 MB, into `models/`; or `sctag models`) and CLAP + CLIP
from Hugging Face (~1.5 GB, cached in `~/.cache/huggingface`).

## Run

Run `sctag` from the repo folder: your data goes to `data/` there (or set `SCTAG_HOME` to use another folder).
Your likes must be public; your username is the part after `soundcloud.com/` in your profile URL.

```sh
sctag run <username>      # fetch likes, analyze everything, build the reports
sctag serve               # then open http://127.0.0.1:8917
```

Or start with `sctag serve` and press "Refresh likes" in the page: it asks for your username and does the same.

The first run takes a while: about 3.5 hours for 1,700 likes on an M-series Mac, mostly streaming audio.
It's resumable, and rerunning it later only analyzes new likes. To run it overnight on a Mac (plugged in,
lid open), or to start it later with `--at 23:00`:

```sh
nohup caffeinate -i -s sctag run <username> > data/run.log 2>&1 &
tail -f data/run.log
```

The reports (`data/report_tracks.html`, `data/report_sets.html`) also open directly as files, but live search
and labelling need `sctag serve`. It only listens on your own machine; use `--port` if 8917 is taken.
Its "Refresh likes" button does what `sctag run` does, in the background, for the username in your settings.

Your settings live in `data/settings.json`, which you can edit by hand:

```json
{"username": "your-name", "liked_since": "2016-10-27"}
```

`sctag run` / `fetch` save the username (the page asks for it on the first Refresh if there's none).
`liked_since` is optional: likes and reposts older than it are left out of every fetch and refresh, while your
own posts are always kept. Set it by hand or with `--since YYYY-MM-DD`.

All commands (`sctag <command> --help` for details):

| command | what it does |
| --- | --- |
| `sctag run <username>` | everything below, in order |
| `sctag fetch <username>` | download your likes, posts and reposts to `data/likes.json` |
| `sctag analyze tracks\|sets` | analyze the audio; `--sample 20` to try it on a few likes first |
| `sctag report` | train the genre model and build the HTML reports |
| `sctag serve` | open the reports with live search and labelling |
| `sctag phone` | use the page as an app on your phone |
| `sctag genres` | list your genres; `add`, `rename` (or merge), `delete` them |
| `sctag playlists` | report of the SoundCloud playlists you could make; `--browser` writes the script that makes them |
| `sctag models` | download the Essentia models |

## Phone app

The page can be installed on an Android phone. Your computer still does the heavy work (audio models, search, fetching
likes); the phone reaches it over [Tailscale](https://tailscale.com), a private network between your own devices.

1. Install Tailscale on your computer and your phone, and log in to the same account on both.
2. On your computer, run `sctag phone`: it looks up the computer's Tailscale address, allows it in `sctag serve`, and
   prints the remaining steps: one `tailscale serve` command, and the address to open on your phone.
3. If your reports are from an older version, rebuild them with `sctag report`. Then keep `sctag serve` running.
4. Open the address in Chrome on your phone, then menu → *Add to Home screen* → *Install*.

| | computer on | computer off |
|---|---|---|
| set planner: order, reserve, tags, BPMs, keys | yes | yes: changes wait too (adding a playlist and measuring BPMs and keys need the computer) |
| browse, filter, search titles, play | yes | yes (playing needs internet) |
| label | yes | yes: labels wait on the phone and are sent when the computer is back |
| vibe / cover search, genres, refresh, retrain | yes | no |

Open the app once while the computer is on to save its pages; it updates its copy each time they meet. If you label
the same track on both in the meantime, the label that waited on the phone wins. Clearing the browser's site data
deletes labels that are still waiting.

`sctag serve` keeps listening on your computer only, and over Tailscale it only answers to you: the login your computer
uses there. Tailscale says [who is asking](https://tailscale.com/docs/features/tailscale-serve). Use `tailscale serve`,
never `tailscale funnel`, which is for the whole internet.
Tailscale's HTTPS certificates put your computer's Tailscale name (not your library) in a public log. To undo:
`sctag phone --off` and `tailscale serve reset`. To let someone in with their own likes instead of yours, see
[More people](#more-people).

"tailscale: command not found" on a Mac: the app doesn't add the command to the terminal. Use the full path, as
`sctag phone` prints it: `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve status`. If the phone can't reach
the address, that status should list it with the port of `sctag serve` (8917; 8765 in older versions: run `sctag phone`
again and the command it prints), `sctag serve` should be running, and other VPNs should be off on both.

## More people

Someone else can use your computer for their own SoundCloud likes. Open **Users** in the page and add their SoundCloud
username, or run `sctag users add <username>` (`sctag users` lists everyone, `sctag users remove <username>` stops
serving them and keeps their data). Their likes need to be public.

They get an app of their own, at your address with another port (8918, then 8919...), with their own likes, labels,
genres and set plans, in `data/users/<username>/`. Only the audio models are shared. `sctag serve` starts and stops
their servers with yours. If you ran `sctag phone`, adding someone also makes their address reachable over Tailscale;
if that needs something from you, the page shows the command to run.

On their phone, they install Tailscale with an account of their own, and you share your computer with them from
[Tailscale's list of machines](https://login.tailscale.com/admin/machines). Then they open their address: on an iPhone
in Safari. The first time it asks them to wait: open **Users** and press *Let in* next to their login (or run
`sctag users allow <username> <login>`). After that, Share → *Add to Home Screen* installs it, and *Refresh likes*
starts the analysis, on your computer.

Only the logins you let in get into someone's app, and only you into yours. You can open theirs too: it's on your
computer. What a phone saved for offline use stays on it after you stop them.

Sharing your computer also opens its other ports to them, for whatever else runs there. To leave only their app, limit
`autogroup:shared` to its port in Tailscale's *Access controls*, and remove the rule that allows everything to everyone:

```json
"grants": [
  {"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]},
  {"src": ["autogroup:shared"], "dst": ["*"], "ip": ["tcp:8918"]}
]
```

## Set planner

Put a SoundCloud playlist in order for a DJ set, on your computer or your phone. With `sctag serve` running, open
**Set planner** from the page:

1. **Add playlist**: pick one of your public playlists, or paste a link (for a private playlist, the one from its
   Share button). The planner works on a copy: nothing changes on SoundCloud yet.
2. **Move tracks** by their handle (with a mouse, by any part of the row), with the arrow keys, or to a position you
   type. Undo takes back moves.
3. **Not sure about a track?** Move it to the reserve. Open the reserve with its button, or by swiping left: it slides
   in from the side, next to the set, so you can read both. Then slide a track sideways, from the set to the reserve or
   back, and let go where you want it. To **swap** two, tap one in each list. On a computer, drag them with the mouse,
   or click one in the reserve and then the one it replaces. The reserve doesn't count in the set's length and graph.
   Close it with the cross, the phone's back button, or by swiping its top to the right.
4. **Tag them**: tap a track and pick opener, calm, groovy, crescendo, energetic, peak or closer, or type your own. The
   graph on top shows the BPM over the set, coloured by tag.
5. **BPM**: tracks you liked have theirs already; *Find the BPM and key* does the others. Detection is often off by half
   or double: fix it with one tap, or type it. Below each BPM is the step from the track before, in orange when it's
   more than 6 % (half and double time count as the same tempo).
6. **Key**: *Find the BPM and key* also detects each track's key, written as on the Camelot wheel: 8A is A minor, 8B is
   C major. It's filled in when it mixes with the track before: the same number, or the next one with the same letter.
   Detection ([keysh](https://github.com/dmckean44/keysh), a small neural network) isn't always right: on 150 labelled
   electronic tracks, 73 % were exactly right. A `?` means it's less than 50 % sure. Tap the track to say that it's
   right, or to pick another key.
7. **Put order on SoundCloud**, on a computer: it copies a script to paste into the console of soundcloud.com, logged
   in, for the reason [below](#playlists). It asks first, and can only change the order of that one playlist: it
   refuses if the tracks aren't exactly the ones the playlist has now. Tracks in reserve stay in the playlist, at its
   end. *Update* reads the playlist again; your order, reserve, tags, BPMs and keys stay, and new tracks go to
   the end of the set.

Your order, reserve, tags, BPMs and keys are saved in `data/setplan.json`.

## Playlists

To listen by genre on your phone, `sctag playlists` can turn your tags into private SoundCloud playlists. Nothing
is made until you pick it:

1. `sctag playlists` prints every candidate (each genre, mood and set energy with at least 5 likes) with its size,
   and lists them in `data/playlists.json`, all with `"make": false`. It doesn't contact your account.
2. In `data/playlists.json`, set `"make": true` on the ones you want. You can rename them, add
   `"guesses": false` to leave out genres guessed from audio, or add your own playlist combining filters:
   `{"make": true, "title": "dark fast funk", "kind": "tracks", "genre": "baile funk", "mood": "dark", "bpm": [130, 200]}`.
3. Rerun `sctag playlists` to check the picks, then `sctag playlists --browser`. It writes
   `data/playlists_browser.js` and prints how to run it: open soundcloud.com, logged in, open the developer
   console (Cmd+Option+I, or Ctrl+Shift+I on Linux), paste the script and press Enter. To copy it:
   `pbcopy < data/playlists_browser.js`, or `xclip -selection clipboard data/playlists_browser.js` on Linux.
   Firefox first asks you to type `allow pasting`. The script lists the changes and asks before making them.
   To update the playlists after labelling or a new `sctag report`, make and paste a new script.

Why the browser: SoundCloud's bot protection (DataDome) blocks scripts from creating playlists, so this step runs
in your own logged-in browser, with pauses of 10 to 25 s between changes. If SoundCloud shows you a check, solving
it yourself is fine; sctag never tries to get around it, and stops at the first refusal.

The script only creates private playlists titled "sctag · ..." and changes the track list of those playlists. It never
deletes anything, never changes a playlist's title or sharing, and never touches likes, follows or your other
playlists (the set planner's version changes the order of the one you made it for, and nothing else): its one write
function refuses anything else. It remembers the playlists it made in your browser, so a new script updates them
instead of making duplicates. Playlists longer than 500 likes are split into "(1)", "(2)", and so on. A playlist you
stop picking is left as it is: delete it in the app if you don't want it. This uses SoundCloud's website API, which
isn't officially documented for this.

## How it works

Likes are split by duration into **tracks** (< 15 min, analyzed at 25/50/75 %) and **sets** (DJ sets, podcasts,
radio shows, >= 15 min, one window every 4 min, kept as a timeline). Each kind is scored and searched on its own.
To move a like to the other kind, add it to `data/kind_overrides.json`: `{"<track id>": "sets"}`.

For each window: [Essentia](https://essentia.upf.edu/models.html) (Discogs-EffNet styles, mood classifiers, BPM),
[CLAP](https://huggingface.co/laion/larger_clap_music_and_speech) (audio ↔ text, used for vibe search, moods and
set energy) and [CLIP](https://huggingface.co/openai/clip-vit-base-patch32) for the cover.

**Genres** come from three sources, from most to least trusted:

1. **Your labels** (`data/labels.json`): set them in the served page (open a track → "Your labels", or the
   "To label" tab, which lists the tracks the model is least sure about). You can type your own tags too.
2. **Title & tags** (`sctag/text_tags.py`): genre words and rapper names in the title, genre field and tags
   (a rapper's name on someone else's upload = "rap edit").
3. **Genre model** (`sctag/classify.py`): learns 1 and 2 from the audio and guesses for the rest (shown with
   a "?"). A genre is learned once 8 tracks have it and its guesses are precise enough on artists the model wasn't
   trained on (so it needs tracks of more than one artist).
   Press "Retrain" in the page (or run `sctag report`) after labelling.

**Set energy** compares each window to "energetic" and "calm" text prompts; a set is energetic or calm when
2/3 of its windows are, otherwise mixed.

## Make it yours

The vocabulary is tuned to one person's library (lots of Brazilian funk and club music). Adapt it freely:

- **Genres**: in the served page's **Genres** tab, or with `sctag genres`. Add a genre with the words that tag it
  from titles and tags, change a genre's words, rename it (renaming onto an existing genre merges them), or delete
  it. Renames and deletes also update your labels and playlist picks (a renamed playlist keeps its title, so it stays
  the same SoundCloud playlist). Your vocabulary is saved to `data/genres.json`; rebuild the pages afterwards.
  ```sh
  sctag genres                                  # list them, with how many likes each tags
  sctag genres add amapiano "log drum"          # words match whole words; "/regex/" for a regular expression
  sctag genres rename "experimental / noise" noise
  sctag genres delete kuduro
  ```
- `sctag/text_tags.py`: the built-in genres (`GENRE_PATTERNS`) and `RAPPERS`.
- `sctag/report.py`: `MOODS` (mood → CLAP prompt), and the example `VIBE_QUERIES` / `COVER_QUERIES`.
- `sctag/config.py`: set energy cutoffs and prompts, window lengths, the 15 min tracks / sets split.

Changes to the vocabulary or the energy cutoffs only need `sctag report`; window settings need a new analysis.

## Project layout

```
sctag/
  cli.py                the `sctag` command
  config.py             paths and analysis settings
  soundcloud.py         your likes, posts and reposts, from SoundCloud's public web API
  audio.py              streaming audio windows (yt-dlp + ffmpeg) and covers
  models.py             Essentia, CLAP and CLIP wrappers, model download
  analyze.py            per-like analysis: windows -> tags + embeddings
  text_tags.py          genres from titles and tags
  genres.py             your genre vocabulary: add, rename / merge, delete
  classify.py           the genre model (your labels + text tags -> audio)
  search.py             text -> audio / cover search
  report.py             builds the HTML reports
  report_template.html  the report page
  phone.py              allows your phone in, over Tailscale
  users.py              more people, each with their own data and server
  app/                  the set planner and users pages, and what makes it all an installable app: icons, manifest, service worker
  serve.py              local server: live search, labelling, retrain, refresh
  setplan.py            the set planner: a playlist's order, your tags and BPMs
  playlists.py          your picked tags -> private SoundCloud playlists
  playlists_browser.js  the script that makes them in your browser (the only part that writes)
tests/                  pytest, no models or network needed (the playlist script and report page tests need Node.js)
data/                   everything about your likes (not in git)
models/                 Essentia models (not in git)
```

## Development

```sh
pip install -e ".[dev]"
pytest
ruff check . && ruff format .
```

## Privacy

- Your likes, labels and plans stay in `data/` on your computer (closed to its other accounts, never in git), and on
  the phones that use the app. The audio models run locally.
- SoundCloud sees what any visitor of its site shows it: your computer reading your public profile and streaming the
  tracks to analyze, and covers and the player loading in the page. The page doesn't tell it your address.
- The pages can't load anything else, nor be shown inside another website.
- Tailscale sees which of your devices connect, not what they say. Model downloads come from Hugging Face and Essentia.

## Limits

- DRM-protected major-label tracks can't be streamed and are skipped (about 3 % of likes). They aren't tried again:
  to retry one, delete its `data/analysis/<kind>/<track id>.error`.
- BPM is often off by half or double; treat it as approximate.
- For personal use. The Essentia models ([details](https://essentia.upf.edu/models.html)) and the key model of keysh are
  under non-commercial Creative Commons licenses.

## License

MIT for the code in this repo (see `LICENSE`). The models it downloads have their own licenses (see Limits).
