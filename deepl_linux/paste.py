"""Paste into the window that was active before ours, using Hyprland and wtype."""

import json
import re
import shutil
import subprocess
import time

ADDRESS = re.compile(r"0x[0-9a-fA-F]+")
FOCUS_TIMEOUT = 1.0  # seconds
FOCUS_POLL = 0.05
# Window classes where Ctrl+V is not "paste". Compared in lower case, either whole
# or by the last part of a reverse domain name (com.mitchellh.ghostty).
TERMINALS = {
    "alacritty", "foot", "footclient", "kitty", "ghostty", "wezterm", "wezterm-gui", "konsole",
    "gnome-terminal", "gnome-terminal-server", "org.gnome.terminal", "org.gnome.console", "kgx",
    "ptyxis", "tilix", "terminator", "xfce4-terminal", "rio", "org.omarchy.terminal", "herdr-app",
}


class PasteError(Exception):
    pass


def _run(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, timeout=1)
    except (OSError, subprocess.SubprocessError) as e:
        raise PasteError(f"Yapıştırılamadı: {e}") from e


def _query(hyprctl: str, what: str):
    """The decoded answer of `hyprctl <what> -j`, or None."""
    try:
        out = _run([hyprctl, what, "-j"])
        if out.returncode != 0:
            return None
        return json.loads(out.stdout.decode())
    except (PasteError, ValueError, RecursionError):
        return None


def _describe(window) -> dict | None:
    """What tells a window apart: Hyprland may give the address of a closed one to a new one."""
    if not isinstance(window, dict):
        return None
    address, cls, pid = window.get("address"), window.get("class"), window.get("pid")
    if not isinstance(address, str) or not ADDRESS.fullmatch(address):
        return None
    # An unknown value would match another unknown one; type(), as True is an int too.
    if not isinstance(cls, str) or not cls or type(pid) is not int or pid <= 0:
        return None
    return {"address": address, "class": cls, "pid": pid}


def active_window() -> dict | None:
    """{"address", "class", "pid"} of the focused window, or None (also outside Hyprland)."""
    hyprctl = shutil.which("hyprctl")
    if not hyprctl:
        return None
    return _describe(_query(hyprctl, "activewindow"))


def _same_window(found: dict | None, wanted: dict) -> bool:
    return found is not None and all(found[name] == wanted.get(name) for name in ("address", "class", "pid"))


def paste_into(window: dict) -> None:
    """Focus the window and press the paste shortcut. Blocks, so call it from a thread."""
    # The address becomes part of a Lua expression: _describe() lets nothing but a hex number pass.
    if _describe(window) is None:
        raise PasteError("Hedef pencere bilinmiyor.")
    wtype = shutil.which("wtype")
    if not wtype:
        raise PasteError("'wtype' bulunamadı (paket: wtype).")
    hyprctl = shutil.which("hyprctl")
    if not hyprctl:
        raise PasteError("'hyprctl' bulunamadı: yapıştırma yalnızca Hyprland'de çalışır.")

    # Asked first, so that a window which took over the address does not even get the focus.
    clients = _query(hyprctl, "clients")
    if not isinstance(clients, list) or not any(_same_window(_describe(c), window) for c in clients):
        raise PasteError("Hedef pencere kapanmış veya değişmiş.")
    _focus(hyprctl, window)
    cls = str(window.get("class") or "").lower()
    modifiers = ["ctrl", "shift"] if cls in TERMINALS or cls.rsplit(".", 1)[-1] in TERMINALS else ["ctrl"]
    keys = [arg for m in modifiers for arg in ("-M", m)] + ["v"]
    keys += [arg for m in reversed(modifiers) for arg in ("-m", m)]
    result = _run([wtype, *keys])
    if result.returncode != 0:
        error = result.stderr.decode(errors="replace").strip()
        raise PasteError(f"wtype başarısız oldu: {error or result.returncode}")


def _focus(hyprctl: str, target: dict) -> None:
    """Return only once the window really is the active one: keys must not go elsewhere."""
    address = target["address"]
    result = _run([hyprctl, "dispatch", f'hl.dsp.focus({{ window = "address:{address}" }})'])
    if result.stdout.strip() != b"ok":  # Hyprland with the older dispatcher syntax
        _run([hyprctl, "dispatch", "focuswindow", f"address:{address}"])
    deadline = time.monotonic() + FOCUS_TIMEOUT
    while True:
        window = active_window()
        if window and window["address"] == address:
            if not _same_window(window, target):
                raise PasteError("Hedef pencere değişmiş.")
            return
        if time.monotonic() >= deadline:
            raise PasteError("Hedef pencereye odaklanılamadı.")
        time.sleep(FOCUS_POLL)
