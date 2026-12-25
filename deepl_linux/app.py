"""Single-instance application: a background service plus windows opened on demand."""

import re
import sys
import threading
import urllib.parse
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, capture, languages, main_window, paste, selection_icon  # noqa: E402
from .api import DeepLClient  # noqa: E402
from .config import APP_ID, Config  # noqa: E402
from .glossary import Glossary  # noqa: E402
from .history import History  # noqa: E402
from .quick import QuickWindow  # noqa: E402

ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "icons"
# Matched against the whole netloc: user names, backslashes and escapes are rejected,
# because the browser may read them as a different host than urllib does.
DEEPL_NETLOC = re.compile(r"([a-z0-9-]+\.)*deepl\.com(:[0-9]*)?", re.ASCII | re.IGNORECASE)
LANGUAGE_CHECK_INTERVAL = 24 * 3600  # seconds


def _window_to_paste_into() -> dict | None:
    """The focused window, unless it is one of ours."""
    try:
        window = paste.active_window()
    except Exception:  # pasting is optional: the translation must still happen
        return None
    return None if window and window["class"] == APP_ID else window


class DeepLApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.config = Config.load()
        self.history = History()
        self.glossary = Glossary()
        self._glossary_key = self.config.effective_api_key  # to notice a change of account
        self.paste_window: dict | None = None  # where the text being translated came from
        self._quick = self._history_win = self._glossary_win = self._document_win = None
        self._tray = None
        self._ocr_running = False
        self._selection_generation = 0
        self._selection_icon = None

        options = [
            ("quick", "q", "Seçili metni hızlı çeviri penceresinde çevir"),
            ("ocr", "o", "Ekranda bir alan seçip içindeki metni çevir"),
            ("show", "s", "Ana pencereyi göster"),
            ("write", "w", "DeepL Write'ı aç"),
            ("history", 0, "Çeviri geçmişini göster"),
            ("settings", 0, "Ayarları aç"),
            ("background", "b", "Pencere açmadan arka planda başlat"),
            ("quit", 0, "Çalışan örneği kapat"),
            ("version", 0, "Sürümü yazıp çık"),
        ]
        for long, short, desc in options:
            self.add_main_option(long, ord(short) if short else 0, GLib.OptionFlags.NONE,
                                 GLib.OptionArg.NONE, desc, None)
        self.add_main_option("text", ord("t"), GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             "Verilen metni hızlı çeviri penceresinde çevir", "METİN")

    # ----- lifecycle

    def do_handle_local_options(self, options):
        if options.contains("version"):  # answered here, without contacting a running copy
            print(f"deepl-linux {__version__}", flush=True)
            return 0
        return -1  # go on as usual

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.hold()  # keep running in the background, like the Windows tray app

        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ICON_DIR))
        Gtk.Window.set_default_icon_name("deepl-linux")

        for name, callback, accel in [
            ("quick", lambda *_: self.translate_selection(), None),
            ("ocr", lambda *_: self.translate_screen_region(), None),
            ("show-main", lambda *_: self.show_main(), None),
            ("history", lambda *_: self.show_history(), None),
            ("settings", lambda *_: self.show_settings(), "<Control>comma"),
            ("glossary", lambda *_: self.show_glossary(), None),
            ("documents", lambda *_: self.show_documents(), None),
            ("quit",lambda *_: self.quit(), "<Control>q"),
        ]:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accel:
                self.set_accels_for_action(f"app.{name}", [accel])

        try:
            from .tray import TrayIcon
            self._tray = TrayIcon(self.get_dbus_connection(), "deepl-linux", str(ICON_DIR / "hicolor"),
                                  on_activate=self.show_quick, items=[
                                      ("Hızlı çeviri", self.show_quick),
                                      ("Seçili metni çevir", self.translate_selection),
                                      ("Ekrandan çevir (OCR)", self.translate_screen_region),
                                      (None, None),
                                      ("Ana pencere", self.show_main),
                                      ("Belge çevir", self.show_documents),
                                      ("Terim sözlüğü", self.show_glossary),
                                      ("Geçmiş", self.show_history),
                                      ("Ayarlar", self.show_settings),
                                      (None, None),
                                      ("Çıkış", self.quit),
                                  ])
        except Exception as e:  # tray is optional
            print(f"Tepsi simgesi oluşturulamadı: {e}", file=sys.stderr)

        self.refresh_languages()
        GLib.timeout_add_seconds(LANGUAGE_CHECK_INTERVAL, self._daily_check)
        self.glossary.use_key(self.config.effective_api_key)
        # With nothing pending this stays off the network, but notices a key changed meanwhile.
        if self.glossary.pending or self.glossary.terms:
            self.sync_glossary()
        self._update_selection_icon()

    def _update_selection_icon(self):
        """Start or stop the icon next to selected text, as configured. It is optional: never fail."""
        try:
            if not self.config.selection_icon:
                if self._selection_icon:
                    self._selection_icon.stop()
                return
            if self._selection_icon is None:
                if not selection_icon.available():
                    return
                self._selection_icon = selection_icon.SelectionIcon(self)
            self._selection_icon.start()
        except Exception as e:
            print(f"Seçim simgesi başlatılamadı: {e}", file=sys.stderr)

    def _dismiss_selection_icon(self):
        try:
            if self._selection_icon:
                self._selection_icon.dismiss()
        except Exception as e:  # must not stop a translation
            print(f"Seçim simgesi gizlenemedi: {e}", file=sys.stderr)

    def refresh_languages(self):
        """Update the cached language list without delaying startup."""
        threading.Thread(target=languages.refresh, args=(self.config.effective_api_key,), daemon=True).start()

    def _daily_check(self) -> bool:
        self.refresh_languages()  # the app may run for weeks
        return True  # keep the timer

    def sync_glossary(self):
        """Send the glossary to DeepL in the background. After a failure it stays pending."""
        key = self.config.effective_api_key
        if not key:
            return

        def work():
            try:
                self.glossary.sync(DeepLClient(key))
            except Exception as e:
                print(f"Sözlük eşitlenemedi: {e}", file=sys.stderr)

        threading.Thread(target=work, daemon=True).start()

    def do_shutdown(self):
        if self._tray:
            self._tray.close()
        try:
            if self._selection_icon:
                self._selection_icon.stop()
        except Exception as e:
            print(f"Seçim simgesi kapatılamadı: {e}", file=sys.stderr)
        Adw.Application.do_shutdown(self)

    def do_activate(self):
        self.show_quick()

    def do_command_line(self, cmdline):
        opts = cmdline.get_options_dict().end().unpack()
        args = cmdline.get_arguments()[1:]

        if opts.get("quit"):
            self.quit()
        elif opts.get("background"):
            pass
        elif "text" in opts:
            self.show_quick(opts["text"])
        elif opts.get("quick"):
            self.translate_selection()
        elif opts.get("ocr"):
            self.translate_screen_region()
        elif opts.get("show"):
            self.show_main()
        elif opts.get("write"):
            main_window.show_page("write")
        elif opts.get("history"):
            self.show_history()
        elif opts.get("settings"):
            self.show_settings()
        elif args:
            for a in args:
                self.handle_uri(a)
        else:
            self.activate()
        return 0

    # ----- features

    def translate_selection(self):
        self._dismiss_selection_icon()
        self._selection_generation += 1
        gen = self._selection_generation

        # wl-paste may wait for the selection owner, which can be our own window: keep it off the main loop.
        def work():
            text = error = None
            window = _window_to_paste_into()  # asked before our window takes the focus
            try:
                text = capture.selected_text()
            except capture.CaptureError as e:
                error = str(e)
            except Exception as e:
                error = f"Beklenmeyen hata: {e}"
            GLib.idle_add(self._selection_done, gen, text, error, window)

        threading.Thread(target=work, daemon=True).start()

    def _selection_done(self, gen, text, error, window=None):
        if gen != self._selection_generation:
            return False  # a newer request superseded this one
        if error:
            self.notify("Seçili metin okunamadı", error)
        else:
            # Without a selection there is nothing that a translation could replace.
            self.show_quick(text, paste_window=window if text else None)
        return False

    def paste_translation(self, text: str):
        """Put the translation where the selected text came from."""
        window = self.paste_window
        try:
            capture.copy_to_clipboard(text)
        except capture.CaptureError as e:
            self.notify("Yapıştırılamadı", str(e))
            return
        if window is None:
            self.notify("Yapıştırılamadı", "Hedef pencere bilinmiyor. Çeviri panoda.")
            return
        if self._quick:
            self._quick.set_visible(False)

        def work():
            try:
                paste.paste_into(window)
            except Exception as e:
                message = str(e) if isinstance(e, paste.PasteError) else f"Beklenmeyen hata: {e}"
                GLib.idle_add(self.notify, "Yapıştırılamadı", f"{message} Çeviri panoda.")

        threading.Thread(target=work, daemon=True).start()

    def translate_screen_region(self):
        self._dismiss_selection_icon()
        if self._ocr_running:
            return
        self._ocr_running = True

        def work():
            text = error = None
            try:
                text = capture.ocr_region(self.config.ocr_languages)  # None: selection cancelled
            except capture.CaptureError as e:
                error = str(e)
            except Exception as e:
                error = f"Beklenmeyen hata: {e}"
            GLib.idle_add(self._ocr_done, text, error, hidden)

        # Hide our own windows so they don't cover the area being captured.
        hidden = [w for w in self.get_windows() if w.get_visible()]
        for w in hidden:
            w.set_visible(False)
        GLib.timeout_add(150, lambda: threading.Thread(target=work, daemon=True).start() and False)

    def _ocr_done(self, text, error, hidden):
        self._ocr_running = False
        if text:
            self.show_quick(text)
            return False
        for w in hidden:
            w.set_visible(True)
        if error:
            self.notify("Ekrandan çeviri başarısız", error)
        elif text is not None:
            self.notify("Metin bulunamadı", "Seçilen alanda okunabilir metin yok.")
        return False

    def handle_uri(self, uri: str):
        """deepl:// links (the Windows app's URL protocol) and plain text/URLs."""
        try:
            parsed = urllib.parse.urlparse(uri)
        except ValueError:  # e.g. unbalanced "[": not a link, just text
            self.show_quick(uri)
            return
        if parsed.scheme == "deepl":
            query = urllib.parse.parse_qs(parsed.query)
            text = query.get("text", [""])[0]
            route = (parsed.netloc + parsed.path).strip("/")
            if route.startswith("app/write") or route == "write":
                main_window.show_page("write")
            elif text:
                self.show_quick(text)
            else:
                self.show_main()
        elif parsed.scheme in ("http", "https") and DEEPL_NETLOC.fullmatch(parsed.netloc):
            main_window.show_page("translator", uri)
        else:
            self.show_quick(uri)

    # ----- windows

    def show_quick(self, text: str = "", source: str | None = None, target: str | None = None,
                   paste_window: dict | None = None):
        self._dismiss_selection_icon()
        self._selection_generation += 1  # a selection still being read must not replace this text
        self.paste_window = paste_window  # set before the window asks for the translation
        if self._quick is None:
            self._quick = QuickWindow(self)
        self._quick.present_with_text(text, source, target)

    def show_main(self, text: str = "", source: str = "", target: str = ""):
        main_window.open_url(main_window.translator_url(text, source, target or self.config.target_lang))

    def show_history(self):
        if self._history_win is None:
            from .history_window import HistoryWindow
            self._history_win = HistoryWindow(self)
        self._history_win.present()

    def show_glossary(self):
        if self._glossary_win is None:
            from .glossary_window import GlossaryWindow
            self._glossary_win = GlossaryWindow(self)
        self._glossary_win.present()

    def show_documents(self):
        if self._document_win is None:
            from .document_window import DocumentWindow
            self._document_win = DocumentWindow(self)
        self._document_win.present()

    def show_settings(self):
        from .settings import SettingsDialog
        parent = self.get_active_window() or self._quick
        if parent is None:
            self._quick = QuickWindow(self)
            parent = self._quick
            parent.present()
        SettingsDialog(self).present(parent)

    # ----- helpers

    def on_config_changed(self):
        self._update_selection_icon()
        key = self.config.effective_api_key
        if key != self._glossary_key:  # another account: it needs the glossary too
            self._glossary_key = key
            self.glossary.use_key(key)  # at once: the old account's glossary must not be used
            self.sync_glossary()
        quick = self._quick
        if not quick:
            return
        quick.refresh_key_banner()
        if quick._temporary_langs:
            return  # showing a history entry; the new defaults apply from the next text on
        before = quick.source_dd.code, quick.target_dd.code
        source, target = self.config.source_lang, self.config.target_lang
        # Each select() would otherwise save the half-updated pair back into the config.
        quick._keep_defaults = True
        try:
            quick.source_dd.select(source)
            quick.target_dd.select(target)
        finally:
            quick._keep_defaults = False
        if (quick.source_dd.code, quick.target_dd.code) != before:
            quick._translate_now()

    def record_history(self, source_text, target_text, source_lang, target_lang, replace_id=None) -> int | None:
        if not self.config.history_enabled:
            return None
        return self.history.add(source_text, target_text, source_lang, target_lang, replace_id=replace_id)

    def notify(self, title: str, body: str):
        n = Gio.Notification.new(title)
        n.set_body(body)
        self.send_notification(None, n)


def main() -> int:
    return DeepLApp().run(sys.argv)
