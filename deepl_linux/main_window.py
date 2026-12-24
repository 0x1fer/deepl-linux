"""Main window: deepl.com Translator / Write / Documents in a Chromium app window.

The Windows app embeds Chromium (CefSharp); we use Chromium's --app mode with a
dedicated profile instead. WebKitGTK 2.52 crashes on deepl.com, so it is not used.
"""

import shutil
import subprocess
import urllib.parse

from gi.repository import Gio

from .config import DATA_DIR

BASE = "https://www.deepl.com"
PAGES = {
    "translator": BASE + "/translator",
    "write": BASE + "/write",
    "files": BASE + "/translator/files",
}
BROWSERS = ("chromium", "google-chrome-stable", "google-chrome", "brave", "microsoft-edge-stable", "vivaldi")


def translator_url(text: str = "", source: str = "", target: str = "") -> str:
    """deepl.com pre-fills the editor from #src/tgt/text, but only with an explicit source language."""
    url = PAGES["translator"]
    if text and source:
        tgt = (target or "en-us").lower()
        url += f"#{source.lower()}/{tgt}/" + urllib.parse.quote(text, safe="")
    return url


def find_browser() -> str | None:
    for name in BROWSERS:
        path = shutil.which(name)
        if path:
            return path
    return None


def open_url(url: str) -> None:
    browser = find_browser()
    if browser is None:
        Gio.AppInfo.launch_default_for_uri(url, None)
        return
    profile = DATA_DIR / "browser"
    DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)  # also holds the translation history
    profile.mkdir(exist_ok=True)
    subprocess.Popen(
        [browser, f"--user-data-dir={profile}", "--class=deepl-linux", "--no-first-run",
         "--no-default-browser-check", f"--app={url}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)


def show_page(name: str = "translator", url: str | None = None) -> None:
    open_url(url or PAGES[name])
