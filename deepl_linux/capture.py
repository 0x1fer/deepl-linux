"""Read selected text and screen regions using Wayland command-line tools."""

import shutil
import subprocess

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib  # noqa: E402

MAX_OCR_PIXELS = 40_000_000  # larger images are not scaled up


class CaptureError(Exception):
    pass


def _require(tool: str, package: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise CaptureError(f"'{tool}' bulunamadı (paket: {package}).")
    return path


def selected_text() -> str:
    """Return the highlighted text (primary selection), or "" if nothing is selected.

    The clipboard is deliberately not read: it may hold passwords, and the result is sent to DeepL.
    """
    wl_paste = _require("wl-paste", "wl-clipboard")
    try:
        out = subprocess.run([wl_paste, "--primary", "--no-newline", "--type", "text"],
                             capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CaptureError(f"Seçim okunamadı: {e}") from e
    if out.returncode != 0:
        error = out.stderr.decode(errors="replace").strip()
        # wl-paste's two ways of saying that there is no text selection.
        if "Nothing is copied" in error or "suitable type" in error:
            return ""
        raise CaptureError(f"Seçim okunamadı: {error or f'wl-paste çıkış kodu {out.returncode}'}")
    return out.stdout.decode(errors="replace").strip()


def copy_to_clipboard(text: str) -> None:
    wl_copy = _require("wl-copy", "wl-clipboard")
    try:
        # No pipes for output: wl-copy forks a server that would keep them open.
        result = subprocess.run([wl_copy], input=text.encode(), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CaptureError(f"Panoya kopyalanamadı: {e}") from e
    if result.returncode != 0:
        raise CaptureError(f"Panoya kopyalanamadı (wl-copy çıkış kodu {result.returncode}).")


def ocr_region(languages: list[str]) -> str | None:
    """Let the user drag a region, then OCR it. Returns None if the selection was cancelled."""
    slurp = _require("slurp", "slurp")
    grim = _require("grim", "grim")
    tesseract = _require("tesseract", "tesseract")

    region = subprocess.run([slurp], capture_output=True, text=True)
    if region.returncode != 0 or not region.stdout.strip():
        return None

    shot = subprocess.run([grim, "-g", region.stdout.strip(), "-t", "png", "-"], capture_output=True)
    if shot.returncode != 0:
        raise CaptureError("Ekran görüntüsü alınamadı: " + shot.stderr.decode(errors="replace").strip())

    installed = installed_ocr_languages()
    # Tesseract favours the first language. English first loses letters like ş, ğ and ı,
    # while the other models still read English well, so English goes last.
    langs = "+".join(sorted((l for l in languages if l in installed), key=lambda l: l == "eng")) or "eng"
    ocr = subprocess.run([tesseract, "stdin", "stdout", "-l", langs], input=_upscale(shot.stdout),
                         capture_output=True)
    if ocr.returncode != 0:
        raise CaptureError("OCR başarısız: " + ocr.stderr.decode(errors="replace").strip())
    return _clean_ocr(ocr.stdout.decode(errors="replace"))


def _upscale(png: bytes) -> bytes:
    """Double the image: Tesseract misreads small screen text much less then.

    Returns the original if the result would be too large or scaling fails.
    """
    try:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(png))
        image = GdkPixbuf.Pixbuf.new_from_stream(stream, None)
        width, height = image.get_width() * 2, image.get_height() * 2
        if width * height > MAX_OCR_PIXELS:
            return png
        scaled = image.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
        # The PNG only goes through a pipe, so prefer speed to size.
        ok, data = scaled.save_to_bufferv("png", ["compression"], ["1"])
        return bytes(data) if ok else png
    except Exception:  # OCR of the original is better than none
        return png


def installed_ocr_languages() -> list[str]:
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return []
    out = subprocess.run([tesseract, "--list-langs"], capture_output=True, text=True)
    return [l.strip() for l in out.stdout.splitlines()[1:] if l.strip() and l.strip() != "osd"]


def _clean_ocr(text: str) -> str:
    # Tesseract breaks lines at the image edge; join lines inside a paragraph.
    paragraphs = [p.replace("\n", " ").strip() for p in text.split("\n\n")]
    return "\n\n".join(" ".join(p.split()) for p in paragraphs if p.strip())
