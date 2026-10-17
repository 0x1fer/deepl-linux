"""Single-instance application: a background service plus windows opened on demand."""

import sys
import threading
import urllib.parse
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import capture, main_window  # noqa: E402
from .config import APP_ID, Config  # noqa: E402
from .history import History  # noqa: E402
from .quick import QuickWindow  # noqa: E402

ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "icons"


class DeepLApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN)
        self.config = Config.load()
        self.history = History()
        self._quick = self._history_win = None
        self._tray = None
        self._ocr_running = False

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
        self.show_quick(capture.selected_text())

    def translate_screen_region(self):
        if self._ocr_running:
            return
        self._ocr_running = True

        def work():
            try:
                text = capture.ocr_region(self.config.ocr_languages)
                if text is None:
                    return  # selection cancelled
                GLib.idle_add(self._ocr_done, text, None)
            except capture.CaptureError as e:
                GLib.idle_add(self._ocr_done, None, str(e))
            finally:
                self._ocr_running = False

        # Hide our own windows so they don't cover the area being captured.
        for w in self.get_windows():
            w.set_visible(False)
        GLib.timeout_add(150, lambda: threading.Thread(target=work, daemon=True).start() and False)

    def _ocr_done(self, text, error):
        if error:
            self.notify("Ekrandan çeviri başarısız", error)
        elif not text:
            self.notify("Metin bulunamadı", "Seçilen alanda okunabilir metin yok.")
        else:
            self.show_quick(text)
        return False

    def handle_uri(self, uri: str):
        """deepl:// links (the Windows app's URL protocol) and plain text/URLs."""
        parsed = urllib.parse.urlparse(uri)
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
        elif parsed.scheme in ("http", "https") and parsed.hostname and parsed.hostname.endswith("deepl.com"):
            main_window.show_page("translator", uri)
        else:
            self.show_quick(uri)

    # ----- windows

    def show_quick(self, text: str = "", source: str | None = None, target: str | None = None):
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
        if self._quick:
            self._quick.refresh_key_banner()
            self._quick.source_dd.select(self.config.source_lang)
            self._quick.target_dd.select(self.config.target_lang)

    def record_history(self, source_text, target_text, source_lang, target_lang):
        if self.config.history_enabled:
            self.history.add(source_text, target_text, source_lang, target_lang)

    def notify(self, title: str, body: str):
        n = Gio.Notification.new(title)
        n.set_body(body)
        self.send_notification(None, n)


def main() -> int:
    return DeepLApp().run(sys.argv)
