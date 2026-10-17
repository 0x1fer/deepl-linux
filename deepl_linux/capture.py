"""Read selected text and screen regions using Wayland command-line tools."""

import shutil
import subprocess


class CaptureError(Exception):
    pass


def _require(tool: str, package: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise CaptureError(f"'{tool}' bulunamadı (paket: {package}).")
    return path


def selected_text() -> str:
    """Return the highlighted text (primary selection), falling back to the clipboard."""
    wl_paste = _require("wl-paste", "wl-clipboard")
    for args in (["--primary"], []):
        try:
            out = subprocess.run([wl_paste, *args, "--no-newline", "--type", "text"],
                                 capture_output=True, timeout=3)
        except subprocess.TimeoutExpired:
            continue
        text = out.stdout.decode(errors="replace").strip()
        if out.returncode == 0 and text:
            return text
    return ""


def copy_to_clipboard(text: str) -> None:
    wl_copy = _require("wl-copy", "wl-clipboard")
    subprocess.run([wl_copy], input=text.encode(), timeout=3, check=False)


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

    langs = "+".join(l for l in languages if l in installed_ocr_languages()) or "eng"
    ocr = subprocess.run([tesseract, "stdin", "stdout", "-l", langs], input=shot.stdout, capture_output=True)
    if ocr.returncode != 0:
        raise CaptureError("OCR başarısız: " + ocr.stderr.decode(errors="replace").strip())
    return _clean_ocr(ocr.stdout.decode(errors="replace"))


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
