"""The `sctag` command. Run it from the folder that holds (or should hold) data/ and models/, or set SCTAG_HOME.

Heavy modules are imported inside each command, so `sctag --help` stays instant.
"""

import argparse
import datetime
import logging
import time

from .config import KINDS, LIKES, PORT

log = logging.getLogger("sctag")

PLAYLISTS_HELP = """\
Private SoundCloud playlists from your tags, to listen by genre in the SoundCloud app.

data/playlists.json lists every candidate playlist with "make": false: set the ones you want to true and check
with  sctag playlists. Then  sctag playlists --browser  writes data/playlists_browser.js: paste it into the
console of soundcloud.com (logged in) and it makes them. SoundCloud's bot protection blocks scripts, so this last
step has to run in your browser. Paste a new script after labelling / `sctag report` to update the playlists.

The script only creates private playlists titled "sctag · ..." and edits their track list: it never deletes
anything and never touches likes, follows or other playlists.
"""


PHONE_STEPS = """\
Saved: sctag serve now also answers to {host}.

1. Pass that address on to it. Once is enough, Tailscale remembers it:
     {tailscale} serve --bg {port}
   If it shows a link to turn on HTTPS, open it and accept. To check it:
     {tailscale} serve status
   Use "serve", not "funnel": funnel would open it to the whole internet.
2. Keep  sctag serve  running on this computer.
3. On your phone, with Tailscale on, open in Chrome:
     https://{host}
   then menu (three dots) > Add to Home screen > Install.

The app opens without this computer too: search, refresh and retrain wait until it's back.
"""


def wait_until(hhmm):
    start = datetime.datetime.combine(datetime.date.today(), datetime.time.fromisoformat(hhmm))
    if (delay := (start - datetime.datetime.now()).total_seconds()) > 0:
        log.info("waiting until %s", hhmm)
        time.sleep(delay)


def cmd_run(args):
    from .analyze import analyze
    from .models import download
    from .report import build
    from .soundcloud import save_likes

    if args.at:
        wait_until(args.at)
    download()
    try:
        save_likes(args.username, args.since)
    except Exception as e:
        if not LIKES.exists():
            raise
        log.warning("could not refresh likes (%r), using the previous list", e)
    for kind in KINDS:
        analyze(kind, workers=args.workers)
    build()


def cmd_fetch(args):
    from .soundcloud import save_likes

    save_likes(args.username, args.since)


def cmd_analyze(args):
    from .analyze import analyze

    analyze(args.kind, args.sample, args.workers)


def cmd_report(args):
    from .report import build

    build([args.kind] if args.kind else KINDS)


def cmd_serve(args):
    from .serve import serve

    serve(args.port, args.with_parent)


def cmd_phone(args):
    from . import phone

    exe = phone.tailscale() or "tailscale"
    if args.off:
        phone.forget()
        print(f"The phone address is no longer accepted. To stop Tailscale from passing it on:\n  {exe} serve reset")
        return
    host = phone.allow(args.name)
    print(PHONE_STEPS.format(host=host, port=args.port, tailscale=exe))


def cmd_users(args):
    from . import phone, users
    from .config import phone_host, settings

    try:
        if args.action == "add":
            name = users.add(args.name)
            print(
                f"Added {name}. If sctag serve is running, open Users in the page, or restart it, to start their app."
            )
        elif args.action == "allow":
            users.allow(args.name, args.login)
        elif args.action == "remove":
            name = users.remove(args.name)
            print(f"{name} is no longer served. Their likes and labels are still in {users.folder(name)}.")
    except ValueError as e:
        raise SystemExit(f"sctag users: {e}") from None
    host, passed_on = phone_host(), phone.passed_on()
    print(f"{settings().get('username') or 'you'} (you)")
    for name, port in users.known().items():
        print(f"{name}\n  http://127.0.0.1:{port}")
        if host and passed_on.get(port) == port:
            print(f"  https://{host}:{port}")
        elif host:
            print(f"  not on phones yet. Run:  {' '.join(phone.command(port))}")
        for login in users.logins().get(name, []):
            print(f"  {login} can open it")
        for login in users.asking(users.folder(name) / "data"):
            if login not in users.logins().get(name, []):
                print(f"  {login} wants to open it. To let them in:  sctag users allow {name} {login}")


def cmd_playlists(args):
    from .playlists import playlists

    playlists(args.browser)


def cmd_genres(args):
    import json

    from . import genres

    done = None
    try:
        if args.action == "add":
            current = genres.vocabulary().get(genres.clean(args.name), {}).get("words", [])
            done = genres.save(args.name, current + args.words)
        elif args.action == "words":
            done = genres.save(args.name, args.words)
        elif args.action == "rename":
            done = genres.save(args.name, new_name=args.new_name)
        elif args.action == "delete":
            done = genres.delete(args.name)
        elif args.action == "reset":
            genres.reset()
            done = {"name": "built-in genres restored"}
    except ValueError as e:
        raise SystemExit(f"sctag genres: {e}") from None
    if done:
        changed = [f"{done[k]} {k}" for k in ("labels", "playlists") if done.get(k)]
        print(f"{args.action}: {done['name']}" + (f" (updated {', '.join(changed)})" if changed else ""))
        if done.get("unpicked"):
            print("unpicked playlists:", ", ".join(done["unpicked"]))
        print("run  sctag report  (or Rebuild in the page) to retag your likes")
        return
    likes = json.loads(LIKES.read_text()) if LIKES.exists() else []
    print(f"{'genre':28} {'from text':>9} {'labels':>7}  words")
    for g in genres.overview(likes):
        words = ", ".join(g["words"]) + ("  + rules" if g["rules"] else "") if not g["custom"] else "(your tag)"
        print(f"{g['name'][:28]:28} {g['matches']:9} {g['labelled']:7}  {words[:80]}")
    print("\nedited: data/genres.json" if genres.edited() else "\nbuilt-in genres (not edited yet)")


def cmd_models(args):
    from .models import download

    download()


def since(value):
    return datetime.date.fromisoformat(value).isoformat()  # dates are compared as text: always YYYY-MM-DD


GENRES_HELP = """\
Your genre vocabulary. Without an action, lists every genre with how many likes its words tag from titles / tags
and how many of your labels use it. Edits go to data/genres.json; renames and deletes also update your labels and
playlist picks. Run  sctag report  afterwards to retag your likes. The served page has the same in its Genres tab.

  sctag genres add amapiano "log drum"       a new genre, tagged by these words
  sctag genres rename "experimental / noise" noise
  sctag genres rename "rap edit" rap         merge two genres
  sctag genres delete kuduro
"""

SINCE_HELP = "skip likes and reposts older than this date (YYYY-MM-DD); saved to data/settings.json"


def parser():
    p = argparse.ArgumentParser(prog="sctag", description="Tag, browse and search your SoundCloud likes.")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    c = sub.add_parser("run", help="everything: fetch likes, analyze tracks and sets, build the reports")
    c.add_argument("username", help="your SoundCloud username (the part after soundcloud.com/)")
    c.add_argument("--at", metavar="HH:MM", help="start at this time today, e.g. 23:00 for an overnight run")
    c.add_argument("--workers", type=int, default=6, help="parallel audio downloads (default: 6)")
    c.add_argument("--since", type=since, metavar="YYYY-MM-DD", help=SINCE_HELP)
    c.set_defaults(func=cmd_run)

    c = sub.add_parser("fetch", help="download your list of likes to data/likes.json")
    c.add_argument("username", help="your SoundCloud username (the part after soundcloud.com/)")
    c.add_argument("--since", type=since, metavar="YYYY-MM-DD", help=SINCE_HELP)
    c.set_defaults(func=cmd_fetch)

    c = sub.add_parser("analyze", help="analyze the audio of one kind of likes (resumable)")
    c.add_argument("kind", choices=KINDS)
    c.add_argument("--sample", type=int, metavar="N", help="only an evenly spread sample of N likes, to try it out")
    c.add_argument("--workers", type=int, default=4, help="parallel audio downloads (default: 4)")
    c.set_defaults(func=cmd_analyze)

    c = sub.add_parser("report", help="train the genre model and build the HTML reports")
    c.add_argument("kind", nargs="?", choices=KINDS, help="only this kind (default: both)")
    c.set_defaults(func=cmd_report)

    c = sub.add_parser("serve", help="open the reports with live search and labelling")
    c.add_argument("--port", type=int, default=PORT, help=f"default: {PORT}")
    c.add_argument("--with-parent", action="store_true", help=argparse.SUPPRESS)  # how it starts the other users'
    c.set_defaults(func=cmd_serve)

    c = sub.add_parser("users", help="other people here, each with their own likes; list, add or remove them")
    g = c.add_subparsers(dest="action", metavar="action")
    a = g.add_parser("add", help="add someone; Users in the served page does the same")
    a.add_argument("name", help="their SoundCloud username (the part after soundcloud.com/)")
    a = g.add_parser("remove", help="stop serving someone; their likes and labels stay on disk")
    a.add_argument("name")
    a = g.add_parser("allow", help="let a Tailscale login open someone's app")
    a.add_argument("name")
    a.add_argument("login", help="the account they use for Tailscale, like them@example.com")
    c.set_defaults(func=cmd_users)

    c = sub.add_parser("phone", help="use the page as an app on your phone, over Tailscale")
    c.add_argument("name", nargs="?", help="this computer's Tailscale name (default: ask Tailscale)")
    c.add_argument("--port", type=int, default=PORT, help=f"the port of sctag serve (default: {PORT})")
    c.add_argument("--off", action="store_true", help="stop accepting the phone address")
    c.set_defaults(func=cmd_phone)

    c = sub.add_parser(
        "playlists",
        help="the SoundCloud playlists you picked: report, then --browser to make them",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=PLAYLISTS_HELP,
    )
    c.add_argument("--browser", action="store_true", help="write the script that makes them in your browser")
    c.set_defaults(func=cmd_playlists)

    c = sub.add_parser(
        "genres",
        help="list, add, rename or delete genres",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=GENRES_HELP,
    )
    g = c.add_subparsers(dest="action", metavar="action")
    a = g.add_parser("add", help="add a genre, or more words to one")
    a.add_argument("name")
    a.add_argument("words", nargs="*", help="words that tag it from titles / tags; /regex/ for a regular expression")
    a = g.add_parser("words", help="replace the words of a genre")
    a.add_argument("name")
    a.add_argument("words", nargs="*")
    a = g.add_parser("rename", help="rename a genre (merges it if the new name exists)")
    a.add_argument("name")
    a.add_argument("new_name")
    a = g.add_parser("delete", help="delete a genre (also from your labels and playlist picks)")
    a.add_argument("name")
    g.add_parser("reset", help="back to the built-in genres")
    c.set_defaults(func=cmd_genres)

    c = sub.add_parser("models", help="download the Essentia models")
    c.set_defaults(func=cmd_models)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("sctag").setLevel(logging.INFO)  # progress from this package only, not from HTTP / ML libs
    args.func(args)
