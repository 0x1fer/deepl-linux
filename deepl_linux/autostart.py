"""XDG autostart entry (the Windows app's "auto-start" access point)."""

import os
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "bin" / "deepl-linux"
AUTOSTART_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart/deepl-linux.desktop"

# Characters that force an Exec argument into double quotes (Desktop Entry Specification).
_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


def exec_quote(argument) -> str:
    """One argument of an Exec line, as it has to be written in a .desktop file."""
    text = str(argument).replace("%", "%%")  # a single % would start a field code
    if _RESERVED.intersection(text):
        for char in '\\"`$':  # the backslash first, or it would escape the others twice
            text = text.replace(char, "\\" + char)
        text = f'"{text}"'
    # Values of type string have escapes of their own, undone before the quoting is read.
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")


EXEC = f"{exec_quote(LAUNCHER)} --background"
ENTRY = f"""[Desktop Entry]
Type=Application
Name=DeepL (arka plan)
Exec={EXEC}
Icon=deepl-linux
X-GNOME-Autostart-enabled=true
NoDisplay=true
"""


def autostart_enabled() -> bool:
    """Whether the entry exists and none of its keys switches it off."""
    try:
        lines = AUTOSTART_FILE.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeDecodeError):
        return False
    group = ""
    for line in map(str.strip, lines):
        if line.startswith("["):
            group = line
        elif group == "[Desktop Entry]":
            key, _, value = line.partition("=")
            if (key.strip(), value.strip()) in (("Hidden", "true"), ("X-GNOME-Autostart-enabled", "false")):
                return False
    return True


def set_autostart(enabled: bool) -> None:
    if enabled:
        AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART_FILE.write_text(ENTRY, encoding="utf-8")
    else:
        AUTOSTART_FILE.unlink(missing_ok=True)


def refresh_autostart() -> None:
    """Point an existing entry at this copy of the app, leaving every other line as it is.

    Never creates the entry, and keeps keys such as Hidden=true that switch it off.
    """
    try:
        lines = AUTOSTART_FILE.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeDecodeError):
        return
    updated = [f"Exec={EXEC}" if line.startswith("Exec=") else line for line in lines]
    if updated != lines:
        AUTOSTART_FILE.write_text("\n".join(updated), encoding="utf-8")
