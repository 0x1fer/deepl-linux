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

from . import capture, languages, main_window  # noqa: E402
from .config import APP_ID, Config  # noqa: E402
from .history import History  # noqa: E402
from .quick import QuickWindow  # noqa: E402

ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "icons"
# Matched against the whole netloc: user names, backslashes and escapes are rejected,
# because the browser may read them as a different host than urllib does.
DEEPL_NETLOC = re.compile(r"([a-z0-9-]+\.)*deepl\.com(:[0-9]*)?", re.ASCII | re.IGNORECASE)


class DeepLApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN)
        self.config = Config.load()
        self.history = History()
        self._quick = self._history_win = None
        self._tray = None
        self._ocr_running = False
        self._selection_generation = 0

        options = [
            ("quick", "q", "Seçili metni hızlı çeviri penceresinde çevir"),
            ("ocr", "o", "Ekranda bir alan seçip içindeki metni çevir"),
            ("show", "s", "Ana pencereyi göster"),
            ("write", "w", "DeepL Write'ı aç"),
            ("history", 0, "Çeviri geçmişini göster"),
            ("settings", 0, "Ayarları aç"),
            ("background", "b", "Pencere açmadan arka planda başlat"),
            ("quit", 0, "Çalışan örneği kapat"),
        ]
        for long, short, desc in options:
            self.add_main_option(long, ord(short) if short else 0, GLib.OptionFlags.NONE,
                                 GLib.OptionArg.NONE, desc, None)
        self.add_main_option("text", ord("t"), GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             "Verilen metni hızlı çeviri penceresinde çevir", "METİN")

    # ----- lifecycle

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
            ("quit", lambda *_: self.quit(), "<Control>q"),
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
                                      ("Geçmiş", self.show_history),
                                      ("Ayarlar", self.show_settings),
                                      (None, None),
                                      ("Çıkış", self.quit),
                                  ])
        except Exception as e:  # tray is optional
            print(f"Tepsi simgesi oluşturulamadı: {e}", file=sys.stderr)

        self.refresh_languages()

    def refresh_languages(self):
        """Update the cached language list without delaying startup."""
        threading.Thread(target=languages.refresh, args=(self.config.effective_api_key,), daemon=True).start()

    def do_shutdown(self):
        if self._tray:
            self._tray.close()
        Adw.Application.do_shutdown(self)

    def do_activate(self):
        self.show_quick()

    def do_open(self, files, _n, _hint):
        for f in files:
            self.handle_uri(f.get_uri())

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
        self._selection_generation += 1
        gen = self._selection_generation

        # wl-paste may wait for the selection owner, which can be our own window: keep it off the main loop.
        def work():
            text = error = None
            try:
                text = capture.selected_text()
            except capture.CaptureError as e:
                error = str(e)
            except Exception as e:
                error = f"Beklenmeyen hata: {e}"
            GLib.idle_add(self._selection_done, gen, text, error)

        threading.Thread(target=work, daemon=True).start()

    def _selection_done(self, gen, text, error):
        if gen != self._selection_generation:
            return False  # a newer request superseded this one
        if error:
            self.notify("Seçili metin okunamadı", error)
        else:
            self.show_quick(text)
        return False

    def translate_screen_region(self):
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

    def show_quick(self, text: str = "", source: str | None = None, target: str | None = None):
        self._selection_generation += 1  # a selection still being read must not replace this text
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
