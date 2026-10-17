"""Compact pop-up translator, the counterpart of the Windows app's "Quick Translate"."""

import threading

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import capture, languages
from .api import DeepLClient, DeepLError

QUICK_TITLE = "DeepL Hızlı Çeviri"
DEBOUNCE_MS = 600


class LanguageDropDown(Gtk.DropDown):
    def __init__(self, choices: dict[str, str], selected: str):
        self.codes = list(choices)
        super().__init__(model=Gtk.StringList.new(list(choices.values())))
        self.set_enable_search(True)
        self.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        self.select(selected)

    def select(self, code: str) -> None:
        if code in self.codes:
            self.set_selected(self.codes.index(code))

    @property
    def code(self) -> str:
        return self.codes[self.get_selected()]


class QuickWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=QUICK_TITLE, default_width=600, default_height=480)
        self.app = app
        self.set_hide_on_close(True)
        self._debounce_id = 0
        self._generation = 0
        self._last_result: tuple[str, str] | None = None
        self._keep_defaults = False

        cfg = app.config
        self.source_dd = LanguageDropDown(languages.SOURCE, cfg.source_lang)
        self.target_dd = LanguageDropDown(languages.TARGET, cfg.target_lang)
        swap = Gtk.Button(icon_name="object-flip-horizontal-symbolic", tooltip_text="Dilleri değiştir")
        swap.connect("clicked", self._on_swap)

        header = Adw.HeaderBar()
        langs = Gtk.Box(spacing=6)
        langs.append(self.source_dd)
        langs.append(swap)
        langs.append(self.target_dd)
        header.set_title_widget(langs)

        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Menü")
        menu_model = _menu([("Ana pencere", "app.show-main"), ("Geçmiş", "app.history"),
                               ("Ayarlar", "app.settings"), ("Çıkış", "app.quit")])
        menu.set_menu_model(menu_model)
        header.pack_end(menu)

        ocr_btn = Gtk.Button(icon_name="camera-photo-symbolic", tooltip_text="Ekrandan metin çevir")
        ocr_btn.connect("clicked", lambda *_: app.activate_action("ocr", None))
        header.pack_start(ocr_btn)

        self.banner = Adw.Banner(title="DeepL API anahtarı ayarlanmamış.", button_label="Anahtar gir")
        self.banner.connect("button-clicked", lambda *_: app.activate_action("settings", None))

        self.source_view = self._text_view(editable=True)
        self.source_view.get_buffer().connect("changed", self._on_source_changed)
        self.target_view = self._text_view(editable=False)

        self.status = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], ellipsize=3)
        self.spinner = Adw.Spinner(visible=False)

        open_main = Gtk.Button(label="deepl.com'da aç")
        open_main.connect("clicked", self._on_open_main)
        copy_btn = Gtk.Button(label="Kopyala", css_classes=["suggested-action"], tooltip_text="Ctrl+Enter")
        copy_btn.connect("clicked", lambda *_: self.copy_translation())

        status_row = Gtk.Box(spacing=6)
        status_row.append(self.spinner)
        status_row.append(self.status)

        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        actions.append(open_main)
        actions.append(copy_btn)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                       margin_top=8, margin_bottom=12, margin_start=12, margin_end=12)
        body.append(self._frame(self.source_view))
        body.append(status_row)
        body.append(self._frame(self.target_view))
        body.append(actions)

        self.toasts = Adw.ToastOverlay(child=body)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self.banner)
        content.append(self.toasts)

        view = Adw.ToolbarView(content=content)
        view.add_top_bar(header)
        self.set_content(view)

        self.source_dd.connect("notify::selected", self._on_lang_changed)
        self.target_dd.connect("notify::selected", self._on_lang_changed)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self.refresh_key_banner()

    # ----- layout helpers

    @staticmethod
    def _text_view(editable: bool) -> Gtk.TextView:
        return Gtk.TextView(editable=editable, cursor_visible=editable, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            top_margin=8, bottom_margin=8, left_margin=10, right_margin=10,
                            vexpand=True)

    @staticmethod
    def _frame(child: Gtk.Widget) -> Gtk.Frame:
        scroller = Gtk.ScrolledWindow(child=child, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        return Gtk.Frame(child=scroller)

    # ----- public API

    def present_with_text(self, text: str, source: str | None = None, target: str | None = None) -> None:
        self.refresh_key_banner()
        # Languages picked for a single text (e.g. from history) should not become the defaults.
        self._keep_defaults = True
        if source is not None:
            self.source_dd.select(source)
        if target is not None:
            self.target_dd.select(target)
        self._keep_defaults = False
        self.source_view.get_buffer().set_text(text)
        if not text:
            self.target_view.get_buffer().set_text("")
            self.status.set_label("Çevrilecek metni yazın veya yapıştırın.")
        self.present()
        self.source_view.grab_focus()
        if text:
            self._translate_now()

    def refresh_key_banner(self) -> None:
        self.banner.set_revealed(not self.app.config.effective_api_key)

    def copy_translation(self) -> None:
        text = _buffer_text(self.target_view)
        if not text:
            return
        capture.copy_to_clipboard(text)
        if self.app.config.close_on_copy:
            self.close()
        else:
            self.toasts.add_toast(Adw.Toast(title="Çeviri kopyalandı", timeout=2))

    # ----- events

    def _on_key(self, _ctrl, keyval, _code, state):
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if ctrl and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.copy_translation()
            return True
        return False

    def _on_swap(self, *_):
        src, tgt = self.source_dd.code, self.target_dd.code
        new_src = tgt.split("-")[0]
        new_tgt = _target_for(src or (self._last_result[1] if self._last_result else ""))
        if not new_tgt:
            return
        translated = _buffer_text(self.target_view)
        self.source_dd.select(new_src)
        self.target_dd.select(new_tgt)
        if translated:
            self.source_view.get_buffer().set_text(translated)

    def _on_lang_changed(self, *_):
        if self._keep_defaults:
            return
        cfg = self.app.config
        cfg.source_lang, cfg.target_lang = self.source_dd.code, self.target_dd.code
        cfg.save()
        self._translate_now()

    def _on_source_changed(self, *_):
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._translate_now)

    def _on_open_main(self, *_):
        # deepl.com only pre-fills the text when the source language is explicit.
        source = self.source_dd.code or (self._last_result[1] if self._last_result else "")
        self.app.show_main(_buffer_text(self.source_view), source, self.target_dd.code)
        self.close()

    # ----- translation

    def _translate_now(self) -> bool:
        self._debounce_id = 0
        text = _buffer_text(self.source_view).strip()
        if not text:
            self.target_view.get_buffer().set_text("")
            return False
        key = self.app.config.effective_api_key
        if not key:
            self.refresh_key_banner()
            self.status.set_label("Çeviri için API anahtarı gerekli.")
            return False

        self._generation += 1
        gen = self._generation
        src, tgt, formality = self.source_dd.code, self.target_dd.code, self.app.config.formality
        self.spinner.set_visible(True)
        self.status.set_label("Çevriliyor…")

        def work():
            try:
                result = DeepLClient(key).translate(text, tgt, src or None, formality)
                GLib.idle_add(self._show_result, gen, text, src, tgt, result, None)
            except DeepLError as e:
                GLib.idle_add(self._show_result, gen, text, src, tgt, None, str(e))

        threading.Thread(target=work, daemon=True).start()
        return False

    def _show_result(self, gen, text, src, tgt, result, error):
        if gen != self._generation:
            return False  # a newer request superseded this one
        self.spinner.set_visible(False)
        if error:
            self.status.set_label(error)
            return False
        self.target_view.get_buffer().set_text(result.text)
        detected = result.detected_source_language
        self._last_result = (result.text, detected)
        name = languages.SOURCE.get(detected, detected)
        self.status.set_label(f"{name} → {languages.TARGET.get(tgt, tgt)} · {len(text)} karakter")
        self.app.record_history(text, result.text, src or detected, tgt)
        return False


def _menu(items) -> Gio.Menu:
    menu = Gio.Menu()
    for label, action in items:
        menu.append(label, action)
    return menu


def _buffer_text(view: Gtk.TextView) -> str:
    buf = view.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


def _target_for(source_code: str) -> str:
    """Map a source language code to a valid target code (EN → EN-US, PT → PT-PT …)."""
    if not source_code:
        return ""
    special = {"EN": "EN-US", "PT": "PT-PT", "ZH": "ZH-HANS"}
    code = special.get(source_code, source_code)
    return code if code in languages.TARGET else ""
