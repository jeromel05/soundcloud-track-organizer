"""Use the page as an app on your phone, over Tailscale: a private network between your own devices.

`sctag serve` keeps listening on this machine only. `tailscale serve` passes on what your devices ask for, over HTTPS
(which phones need for installing and offline use), and this module tells `sctag serve` to accept that address.

Tailscale also says who is asking: it adds their login to every request and takes out one that was sent along
(https://tailscale.com/docs/features/tailscale-serve). So people you share this computer with only get into an app
that you let them into.
"""

import json
import re
import shutil
import subprocess

from .config import HOME, OWNER, owner_settings, save_settings

LOGIN = "Tailscale-User-Login"
MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"  # the Mac app doesn't put it on the PATH


def tailscale():
    """The tailscale program, as you would type it in the terminal; None if it isn't installed."""
    return "tailscale" if shutil.which("tailscale") else shutil.which(MAC_APP)


def ask_tailscale(*args):
    """The JSON that a Tailscale command prints; {} if it doesn't work."""
    if not (exe := tailscale()):
        return {}
    try:
        args = [exe, *args, "--json"]
        return json.loads(subprocess.run(args, capture_output=True, text=True, timeout=15, check=True).stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def tailscale_name():
    """This computer's name on your Tailscale network, like laptop.tail1234.ts.net; None if Tailscale isn't running."""
    status = ask_tailscale("status")
    if status.get("BackendState") != "Running":
        return None
    return (status.get("Self") or {}).get("DNSName", "").rstrip(".").lower() or None


_owners = []  # what Tailscale said, once it did


def owners():
    """Your Tailscale logins, like you@example.com: the one this computer is logged in with."""
    if mine := owner_settings().get("owner"):
        return [login.lower() for login in ([mine] if isinstance(mine, str) else mine)]
    if not _owners:
        status = ask_tailscale("status")
        user = (status.get("User") or {}).get(str((status.get("Self") or {}).get("UserID"))) or {}
        if "@" in user.get("LoginName", ""):  # a tagged computer has none
            _owners.append(user["LoginName"].lower())
    return list(_owners)


def may_open(login):
    """Whether this Tailscale login gets into the app of this folder: yours are for you, someone else's for you and the
    logins you allowed."""
    if not login:
        return False
    guests = [] if OWNER == HOME else (owner_settings().get("logins") or {}).get(HOME.name) or []
    return login in guests or login in owners()


def visitor(headers):
    """The Tailscale login that a request comes from, "" if Tailscale didn't say. None: from this computer itself.
    The Host header doesn't tell: whoever asks can write "localhost" in it. What Tailscale adds, they can't take out."""
    if not any(h in headers for h in ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", LOGIN)):
        return None
    return headers.get(LOGIN, "").strip().lower()


def passed_on():
    """{port on your Tailscale network: port here} of what `tailscale serve` passes on over HTTPS; other apps' too, with
    None for what isn't a whole port of this machine."""
    status = ask_tailscale("serve", "status")
    ports = {int(p): None for p in status.get("TCP") or {}}
    for address, web in (status.get("Web") or {}).items():
        proxy = ((web.get("Handlers") or {}).get("/") or {}).get("Proxy") or ""
        if m := re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):(\d+)/?", proxy):
            ports[int(address.rsplit(":", 1)[1])] = int(m.group(1))
    return ports


def command(port, on=True):
    """What makes `port` of this machine reachable for your devices, as https://<this computer's name>:<port>."""
    exe = tailscale() or "tailscale"
    return [exe, "serve", "--bg", f"--https={port}", str(port)] if on else [exe, "serve", f"--https={port}", "off"]


def pass_on(port, on=True):
    """Run it. False if that didn't work, for instance because Tailscale first wants an answer from you."""
    try:
        subprocess.run(command(port, on), capture_output=True, stdin=subprocess.DEVNULL, timeout=20, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def allow(name=None):
    """Save the address `sctag serve` accepts besides this machine's own, and return it."""
    name = (name or tailscale_name() or "").strip().lower().rstrip(".")
    if not name:
        raise SystemExit(
            "Tailscale isn't running here. Install it on this computer and your phone (https://tailscale.com/download),\n"
            "log in to the same account on both, then run  sctag phone  again."
        )
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name):
        raise SystemExit(f"{name!r} isn't a host name like laptop.tail1234.ts.net")
    save_settings(phone_host=name)
    return name


def forget():
    save_settings(phone_host=None)
