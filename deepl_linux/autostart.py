"""XDG autostart entry (the Windows app's "auto-start" access point)."""

import os
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "bin" / "deepl-linux"
AUTOSTART_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart/deepl-linux.desktop"

ENTRY = f"""[Desktop Entry]
Type=Application
Name=DeepL (arka plan)
Exec={LAUNCHER} --background
Icon=deepl-linux
X-GNOME-Autostart-enabled=true
NoDisplay=true
"""


def autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def set_autostart(enabled: bool) -> None:
    if enabled:
        AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART_FILE.write_text(ENTRY)
    else:
        AUTOSTART_FILE.unlink(missing_ok=True)
