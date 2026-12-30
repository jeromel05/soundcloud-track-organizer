"""Use the page as an app on your phone, over Tailscale: a private network between your own devices.

`sctag serve` keeps listening on this machine only. `tailscale serve` passes on what your devices ask for, over HTTPS
(which phones need for installing and offline use), and this module tells `sctag serve` to accept that address.
"""

import json
import re
import shutil
import subprocess

from .config import save_settings

MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"  # the Mac app doesn't put it on the PATH


def tailscale():
    """The tailscale program, as you would type it in the terminal; None if it isn't installed."""
    return "tailscale" if shutil.which("tailscale") else shutil.which(MAC_APP)


def tailscale_name():
    """This computer's name on your Tailscale network, like laptop.tail1234.ts.net; None if Tailscale isn't running."""
    exe = tailscale()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=15, check=True).stdout
        status = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if status.get("BackendState") != "Running":
        return None
    return (status.get("Self") or {}).get("DNSName", "").rstrip(".").lower() or None


def passed_on():
    """{port on your Tailscale network: port here} of what `tailscale serve` passes on over HTTPS; other apps' too, with
    None for what isn't a whole port of this machine."""
    exe = tailscale()
    if not exe:
        return {}
    try:
        args = [exe, "serve", "status", "--json"]
        out = subprocess.run(args, capture_output=True, text=True, timeout=15, check=True).stdout
        status = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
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
