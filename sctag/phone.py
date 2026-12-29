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
