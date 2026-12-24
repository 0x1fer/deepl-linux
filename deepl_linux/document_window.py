"""Translate a whole document: upload, wait, and save the result next to the original."""

import codecs
import os
import stat
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import languages
from .api import DeepLClient, DeepLError
from .config import base_lang
from .quick import MAX_QUOTA, LanguageDropDown

_KB, _MB = 1024, 1024 * 1024
# Largest file the free plan accepts, per extension.
SIZE_LIMITS = {
    **dict.fromkeys(("docx", "doc", "pptx", "xlsx", "pdf", "odt", "rtf"), 10 * _MB),
    **dict.fromkeys(("txt", "md", "json", "yaml", "yml", "properties", "strings", "resx"), _MB),
    **dict.fromkeys(("html", "htm"), 5 * _MB),
    **dict.fromkeys(("xml", "xlf", "xliff"), 10 * _MB),
    **dict.fromkeys(("srt", "vtt"), 150 * _KB),
    **dict.fromkeys(("jpg", "jpeg", "png"), 3 * _MB),
}
# These count as at least MINIMUM_BILLED characters each; the others count what they contain.
FLAT_RATE = {"docx", "doc", "pptx", "xlsx", "pdf", "odt", "rtf", "jpg", "jpeg", "png"}
MINIMUM_BILLED = 50_000
POLL_ATTEMPTS = 5       # status requests in a row that may fail
MAX_POLL_DELAY = 10     # seconds
MAX_NAME_BYTES = 240    # file systems allow 255
_sleep = time.sleep


@dataclass
class Job:
    """One document on its way. It keeps what is needed to ask again without uploading again."""

    path: Path
    source: str
    target: str
    key: str
    formality: str
    glossary_id: str
    # The file as it was when its cost was shown; dropped once the upload has been tried.
    content: bytes | None = field(default=None, repr=False)
    document: object = None  # set once the upload has succeeded


def file_problem(path: Path, key: str) -> str:
    """Why this file cannot be translated, or "" if it can."""
    extension = path.suffix[1:].lower()
    if extension not in SIZE_LIMITS:
        return "Bu dosya türü desteklenmiyor."
    try:
        info = path.stat()
    except OSError as e:
        return f"Dosya okunamıyor: {e.strerror}"
    if not stat.S_ISREG(info.st_mode):
        return "Bu bir dosya değil."
    if problem := size_problem(extension, info.st_size, key):
        return problem
    # Found out now: after the translation has been paid for would be too late.
    if not os.access(path.parent, os.W_OK):
        return "Dosyanın klasörüne yazılamıyor. Dosyayı başka bir klasöre kopyalayın."
    return ""


def size_problem(extension: str, size: int, key: str) -> str:
    if not size:
        return "Dosya boş."
    # Paid plans have higher limits; there the server decides.
    free = not key or key.strip().endswith(":fx")
    if free and size > SIZE_LIMITS[extension]:
        return f"Dosya çok büyük: .{extension} için sınır {_size(SIZE_LIMITS[extension])}."
    return ""


def estimate(path: Path, data: bytes | None = None) -> tuple[int, bool]:
    """Characters that will be billed, and whether that is only the minimum of the file type.

    `data` is the content of the file, if it has been read already.
    """
    if path.suffix[1:].lower() in FLAT_RATE:
        return MINIMUM_BILLED, True
    if data is None:
        data = path.read_bytes()
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    return len(data.decode("utf-16" if utf16 else "utf-8-sig", errors="replace")), False


def output_path(source: Path, target: str) -> Path:
    """"name.TR.ext" next to the original, numbered if that is taken."""
    number = 1
    # DeepL returns an old Word document in the new format.
    suffix = ".docx" if source.suffix.lower() == ".doc" else source.suffix
    while True:
        stem = source.stem
        ending = f".{target}{f' ({number})' if number > 1 else ''}{suffix}"
        while stem and len(os.fsencode(stem + ending)) > MAX_NAME_BYTES:
            stem = stem[:-1]
        path = source.with_name(stem + ending)
        if not os.path.lexists(path):
            return path
        number += 1


def _number(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def _size(size: int) -> str:
    if size >= _MB:
        return f"{size / _MB:.1f} MB".replace(".0 ", " ").replace(".", ",")
    return f"{max(1, round(size / _KB))} KB"


def _cost(characters: int, minimum: bool) -> str:
    if minimum:
        return f"en az {_number(characters)} karakter sayılır"
    return f"yaklaşık {_number(characters)} karakter"


def _transient(error: Exception) -> bool:
    code = getattr(error, "code", None)  # None: the server was not reached
    return code is None or code == 429 or code >= 500


class DocumentWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Belge Çevir", default_width=560, default_height=420)
        self.set_hide_on_close(True)
        self.app = app
        self._path: Path | None = None
        self._working = False           # from "Çevir" until the job has ended, one way or the other
        self._job: Job | None = None    # uploaded but not yet downloaded
        self._result: Path | None = None

        cfg = app.config
        self.source_dd = LanguageDropDown(languages.SOURCE, cfg.source_lang)
        self.target_dd = LanguageDropDown(languages.TARGET, cfg.target_lang)
        langs = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        langs.append(self.source_dd)
        langs.append(Gtk.Label(label="→"))
        langs.append(self.target_dd)

        self.choose_btn = Gtk.Button(label="Dosya seç", halign=Gtk.Align.CENTER)
        self.choose_btn.connect("clicked", self._on_choose)
        self.info = Gtk.Label(label="Bir belge seçin veya pencereye sürükleyin.", wrap=True,
                              justify=Gtk.Justification.CENTER)
        self.translate_btn = Gtk.Button(label="Çevir", css_classes=["suggested-action", "pill"],
                                        halign=Gtk.Align.CENTER, sensitive=False)
        self.translate_btn.connect("clicked", self._on_translate)

        self.spinner = Adw.Spinner(visible=False, height_request=24)
        self.status = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, selectable=True)
        self.retry_btn = Gtk.Button(label="Yeniden dene", visible=False)
        self.retry_btn.connect("clicked", self._on_retry)
        self.folder_btn = Gtk.Button(label="Klasörü aç", visible=False)
        self.folder_btn.connect("clicked", self._on_open_folder)
        after = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        after.append(self.retry_btn)
        after.append(self.folder_btn)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER,
                       margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        for widget in (self.choose_btn, self.info, langs, self.translate_btn, self.spinner,
                       self.status, after):
            body.append(widget)

        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=Adw.Clamp(child=body, maximum_size=640),
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        for dropdown in (self.source_dd, self.target_dd):
            dropdown.connect("notify::selected", lambda *_: self._on_lang_changed())

    # ----- choosing

    def select_file(self, path: Path) -> None:
        if self._working:
            return
        self._path = None
        self._result = None
        self.folder_btn.set_visible(False)
        problem = file_problem(path, self.app.config.effective_api_key)
        if not problem:
            try:
                characters, minimum = estimate(path)
            except OSError as e:
                problem = f"Dosya okunamıyor: {e.strerror}"
        if problem:
            self.info.set_label(path.name)
            self.status.set_label(problem)
        else:
            self._path = path
            self.info.set_label(f"{path.name} · {_size(path.stat().st_size)} · {_cost(characters, minimum)}")
            self.status.set_label("")
            self._on_lang_changed()
        self._update_buttons()

    def _on_choose(self, *_):
        supported = Gtk.FileFilter(name="Desteklenen belgeler")
        for extension in SIZE_LIMITS:
            supported.add_suffix(extension)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(supported)
        dialog = Gtk.FileDialog(title="Belge seç", filters=filters)
        dialog.open(self, None, self._on_file_chosen)

    def _on_file_chosen(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:  # cancelled
            return
        self._take([file])

    def _on_drop(self, _target, value, _x, _y) -> bool:
        return self._take(value.get_files())

    def _take(self, files) -> bool:
        if self._working:
            return False
        if len(files) != 1:
            self.status.set_label("Tek seferde tek belge çevrilebilir.")
            return False
        path = files[0].get_path()
        if path is None:
            self.status.set_label("Yalnız bu bilgisayardaki dosyalar çevrilebilir.")
            return False
        self.select_file(Path(path))
        return True

    def _same_language(self) -> bool:
        return bool(self.source_dd.code) and base_lang(self.source_dd.code) == base_lang(self.target_dd.code)

    def _on_lang_changed(self) -> None:
        warning = "Kaynak ve hedef aynı dil olamaz."
        if self._same_language():
            self.status.set_label(warning)
        elif self.status.get_label() == warning:
            self.status.set_label("")
        self._update_buttons()

    def _update_buttons(self) -> None:
        idle = not self._working
        for widget in (self.choose_btn, self.source_dd, self.target_dd, self.retry_btn):
            widget.set_sensitive(idle)
        self.translate_btn.set_sensitive(idle and self._path is not None and not self._same_language())

    def _set_working(self, working: bool) -> None:
        self._working = working
        self.spinner.set_visible(working)
        self._update_buttons()

    # ----- confirmation

    def _on_translate(self, *_):
        if self._working or self._path is None or self._same_language():
            return
        cfg = self.app.config
        key = cfg.effective_api_key
        if not key:
            self.status.set_label("Çeviri için API anahtarı gerekli.")
            return
        path = self._path
        problem = file_problem(path, key)  # it may have changed since it was chosen
        if not problem:
            # Read once: what the confirmation is about is exactly what gets uploaded.
            try:
                content = path.read_bytes()
            except OSError as e:
                problem = f"Dosya okunamıyor: {e.strerror}"
            else:
                problem = size_problem(path.suffix[1:].lower(), len(content), key)
        if problem:
            self.status.set_label(problem)
            return
        characters, minimum = estimate(path, content)
        source = self.source_dd.code
        # DeepL takes a glossary for a document only if the source language is given.
        glossary_id = self.app.glossary.request_id if source else ""
        job = Job(path, source, self.target_dd.code, key, cfg.formality, glossary_id, content)
        self._set_working(True)
        self.status.set_label("Kota kontrol ediliyor…")

        def work():
            try:
                usage = DeepLClient(key).usage()
            except Exception:  # the confirmation is shown without it
                usage = None
            GLib.idle_add(self._confirm, job, characters, minimum, usage)

        threading.Thread(target=work, daemon=True).start()

    def _confirm(self, job: Job, characters: int, minimum: bool, usage):
        lines = [f"{job.path.name}",
                 f"{languages.SOURCE.get(job.source, job.source)} → "
                 f"{languages.TARGET.get(job.target, job.target)}",
                 f"Maliyet: {_cost(characters, minimum)}."]
        if usage and 0 < usage[1] <= MAX_QUOTA:
            left = max(0, usage[1] - usage[0])
            lines.append(f"Kalan kota: {_number(left)} karakter.")
            if characters > left:
                lines.append("Kalan kota yetmeyebilir.")
        if self._job is not None:
            lines.append(f"“{self._job.path.name}” henüz indirilmedi. Yeni gönderim başarılı olursa ondan "
                         "vazgeçilir; aynı belge yeniden ücretlenir. İndirmek için “Yeniden dene”yi kullanın.")
        self.status.set_label("")
        dialog = Adw.AlertDialog(heading="Belge çevrilsin mi?", body="\n".join(lines))
        dialog.add_response("cancel", "Vazgeç")
        dialog.add_response("translate", "Çevir")
        dialog.set_response_appearance("translate", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_confirm_response, job)
        dialog.present(self)
        return False

    def _on_confirm_response(self, _dialog, response, job: Job):
        if response != "translate":
            job.content = None
            self._set_working(False)
            return
        self._start(job)  # an earlier document stays retryable until this one has succeeded

    # ----- the job

    def _on_retry(self, *_):
        if not self._working and self._job is not None:
            self._start(self._job)

    def _start(self, job: Job) -> None:
        self._result = None
        self.retry_btn.set_visible(False)
        self.folder_btn.set_visible(False)
        self._set_working(True)
        self.status.set_label("Yükleniyor…" if job.document is None else "Durum soruluyor…")
        # The thread goes on when the window is closed: closing only hides it.
        threading.Thread(target=self._work, args=(job,), daemon=True).start()

    def _work(self, job: Job) -> None:
        """Runs in a thread. The upload is never repeated: every upload is billed."""
        try:
            client = DeepLClient(job.key)
            if job.document is None:
                try:
                    job.document = client.upload_document(job.path, job.target, job.source or None,
                                                          job.formality, job.glossary_id, content=job.content)
                finally:
                    job.content = None
            status = self._wait(client, job)
            if status.status == "error":
                message = f"DeepL belgeyi çeviremedi: {status.message or 'neden bildirilmedi'}"
                GLib.idle_add(self._failed, job, message, False)
                return
            self._progress("İndiriliyor…")
            destination = output_path(job.path, job.target)
            client.download_document(job.document, destination)
        except (DeepLError, OSError) as e:
            GLib.idle_add(self._failed, job, str(e))
        except Exception as e:
            GLib.idle_add(self._failed, job, f"Beklenmeyen hata: {type(e).__name__}")
        else:
            GLib.idle_add(self._done, destination, status.billed_characters)

    def _wait(self, client, job: Job):
        """Ask until the translation has ended, riding out short network problems."""
        delay, failures = 1, 0
        while True:
            try:
                status = client.document_status(job.document)
            except DeepLError as e:
                failures += 1
                if failures >= POLL_ATTEMPTS or not _transient(e):
                    raise
                self._progress(f"{e} Yeniden soruluyor…")
            else:
                failures = 0
                if status.status in ("done", "error"):
                    return status
                if status.status == "queued":
                    self._progress("Sırada bekliyor…")
                elif status.seconds_remaining:
                    self._progress(f"Çevriliyor… (yaklaşık {status.seconds_remaining} sn)")
                else:
                    self._progress("Çevriliyor…")
            _sleep(delay)
            delay = min(delay * 2, MAX_POLL_DELAY)

    def _progress(self, message: str) -> None:
        GLib.idle_add(self.status.set_label, message)

    def _failed(self, job: Job, message: str, fetchable: bool = True):
        """`fetchable` is False if DeepL has given up on the document."""
        if job.document is None:
            message = f"Yükleme başarısız: {message}"
        elif fetchable:
            self._job = job
            message = f"{job.path.name}: {message}\nBelge DeepL'de duruyor; yeniden yüklemeden denenebilir."
        elif self._job is job:
            self._job = None
        self.status.set_label(message)
        self._offer_retry()
        self._set_working(False)
        return False

    def _offer_retry(self) -> None:
        self.retry_btn.set_visible(self._job is not None)
        self.retry_btn.set_tooltip_text(self._job.path.name if self._job else None)

    def _done(self, destination: Path, billed: int | None):
        self._job = None
        self._offer_retry()
        self._result = destination
        charged = "" if billed is None else f" · {_number(billed)} karakter ücretlendi"
        self.status.set_label(f"Çeviri hazır: {destination.name}{charged}")
        self.folder_btn.set_visible(True)
        self._set_working(False)
        return False

    def _on_open_folder(self, *_):
        if self._result is not None:
            launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(str(self._result)))
            launcher.open_containing_folder(self, None, None)
