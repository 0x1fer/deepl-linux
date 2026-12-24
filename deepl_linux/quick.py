"""Compact pop-up translator, the counterpart of the Windows app's "Quick Translate"."""

import threading
import time
from collections import OrderedDict

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import capture, languages
from .api import DeepLClient, DeepLError
from .config import base_lang

QUICK_TITLE = "DeepL Hızlı Çeviri"
DEBOUNCE_MS = 600
CACHE_SIZE = 50
USAGE_INTERVAL = 600  # seconds between two quota requests
MAX_QUOTA = 1_000_000_000  # Pro accounts report a huge number instead of a real limit
_now = time.monotonic


class LanguageDropDown(Gtk.DropDown):
    def __init__(self, choices: dict[str, str], selected: str):
        self.codes = list(choices)
        super().__init__(model=Gtk.StringList.new(list(choices.values())))
        self.set_enable_search(True)
        self.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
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
        self._last_result: tuple[str, str, str] | None = None  # text, detected source, target
        self._detected = ""  # language detected in the current typing session, without variant
        self._usage_key = app.config.effective_api_key  # the key the quota below belongs to
        self._usage: list[int] | None = None  # used and allowed characters
        self._usage_time: float | None = None  # when the quota was last asked for
        self._billed: dict[str, int] = {}  # characters translated here, per key
        self._keep_defaults = False
        self._temporary_langs = False  # the dropdowns show the languages of one history entry
        self._history_id: int | None = None  # entry of the current typing session
        self._cache: OrderedDict = OrderedDict()  # (text, source, target, formality) -> Translation
        self._variants: dict[str, str] = {}  # preferred target per language, e.g. EN -> EN-GB

        cfg = app.config
        self._remember_variant(cfg.target_lang)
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

        self.status = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], ellipsize=3, hexpand=True)
        self.quota = Gtk.Label(css_classes=["dim-label", "caption"], visible=False)
        self.spinner = Adw.Spinner(visible=False)

        open_main = Gtk.Button(label="deepl.com'da aç")
        open_main.connect("clicked", self._on_open_main)
        self.copy_btn = Gtk.Button(label="Kopyala", css_classes=["suggested-action"], tooltip_text="Ctrl+Enter")
        self.copy_btn.connect("clicked", lambda *_: self.copy_translation())

        status_row = Gtk.Box(spacing=6)
        status_row.append(self.spinner)
        status_row.append(self.status)
        status_row.append(self.quota)

        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        actions.append(open_main)
        actions.append(self.copy_btn)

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
        self._refresh_usage()
        # Languages picked for a single text (e.g. from history) should not become the defaults,
        # nor stay for the next text.
        cfg = self.app.config
        self._temporary_langs = False
        self._select_languages(cfg.source_lang if source is None else source,
                               cfg.target_lang if target is None else target)
        self.source_view.get_buffer().set_text(text)
        # Set only now: replacing the old text empties the buffer for a moment.
        self._temporary_langs = source is not None or target is not None
        self._history_id = None
        self._detected = ""
        self.present()
        self.source_view.grab_focus()
        if text.strip():
            self._translate_now()
        else:
            self._clear_session()

    def refresh_key_banner(self) -> None:
        key = self.app.config.effective_api_key
        self.banner.set_revealed(not key)
        if key != self._usage_key:  # another account: its quota is unknown so far
            self._usage_key, self._usage, self._usage_time = key, None, None
            self._show_usage()
            self._refresh_usage()

    def copy_translation(self) -> None:
        if self._debounce_id:  # the shown translation belongs to the previous text
            self._toast("Çeviri henüz güncellenmedi, biraz bekleyin.")
            return
        text = _buffer_text(self.target_view)
        if not text:
            return
        try:
            capture.copy_to_clipboard(text)
        except capture.CaptureError as e:
            self._toast(str(e))
            return
        if self.app.config.close_on_copy:
            self.close()
        else:
            self.toasts.add_toast(Adw.Toast(title="Çeviri kopyalandı", timeout=2))

    # ----- quota

    def _refresh_usage(self) -> None:
        """Ask for the quota in the background, at most once per USAGE_INTERVAL."""
        key = self._usage_key
        if not key or (self._usage_time is not None and _now() - self._usage_time < USAGE_INTERVAL):
            return
        self._usage_time = _now()
        billed = self._billed.get(key, 0)

        def work():
            try:
                usage = DeepLClient(key).usage()
            except Exception:  # the indicator is optional: keep what is shown
                return
            GLib.idle_add(self._usage_done, key, usage, billed)

        threading.Thread(target=work, daemon=True).start()

    def _usage_done(self, key, usage, billed_before):
        if key == self._usage_key:
            used, limit = usage
            # The answer may not include what was translated while it was on its way.
            self._usage = [used + self._billed.get(key, 0) - billed_before, limit]
            self._show_usage()
        return False

    def _show_usage(self) -> None:
        used, limit = self._usage or (0, 0)
        self.quota.set_visible(0 < limit <= MAX_QUOTA)
        if not 0 < limit <= MAX_QUOTA:
            return
        percent = used * 100 // limit  # rounded down: 100 only when nothing is left
        self.quota.set_label(f"Kota: %{percent}")
        self.quota.set_tooltip_text(f"{used:,} / {limit:,} karakter".replace(",", "."))
        self.quota.remove_css_class("warning")
        self.quota.remove_css_class("error")
        if percent >= 90:
            self.quota.add_css_class("error" if percent >= 100 else "warning")

    # ----- state helpers

    def _toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(message)))

    def _select_languages(self, source: str, target: str) -> None:
        """Change both dropdowns without saving defaults or translating."""
        self._keep_defaults = True
        try:
            self.source_dd.select(source)
            self.target_dd.select(target)
        finally:
            self._keep_defaults = False

    def _remember_variant(self, target: str) -> None:
        if "-" in target:
            self._variants[target.split("-")[0]] = target

    def _cancel_debounce(self) -> None:
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = 0

    def _discard_result(self) -> None:
        """Drop the shown translation and ignore any response still on its way."""
        self._generation += 1
        self._last_result = None
        self.spinner.set_visible(False)
        self.target_view.get_buffer().set_text("")

    def _clear_session(self) -> None:
        """The source text is gone: the next one is a new typing session."""
        self._cancel_debounce()
        self._discard_result()
        self._history_id = None
        self._detected = ""
        self.status.set_label("Çevrilecek metni yazın veya yapıştırın.")
        if self._temporary_langs:
            self._temporary_langs = False
            self._select_languages(self.app.config.source_lang, self.app.config.target_lang)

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
        src, tgt = self.source_dd.code, self._shown_target()
        src = src or (self._last_result[1] if self._last_result else "")
        new_src = tgt.split("-")[0]
        if not self._temporary_langs:
            self._remember_variant(tgt)
        new_tgt = self._variants.get(src) or _target_for(src)
        if not src:
            self._toast("Diller değiştirilemiyor: kaynak dil henüz bilinmiyor.")
            return
        if not new_tgt or new_src not in languages.SOURCE:
            self._toast("Diller değiştirilemiyor: bu dil hedef olarak desteklenmiyor.")
            return
        if new_src == src:
            self._toast("Diller değiştirilemiyor: kaynak ve hedef aynı dil.")
            return
        # While a newer text is waiting, the shown translation is outdated: keep what was typed.
        translated = "" if self._debounce_id else _buffer_text(self.target_view)
        temporary = self._temporary_langs
        self._temporary_langs = False
        self._select_languages(new_src, new_tgt)
        if not temporary:  # the languages of a history entry never become the defaults
            cfg = self.app.config
            cfg.source_lang = new_src
            cfg.set_target(new_tgt)
            cfg.save()
        if translated:
            self.source_view.get_buffer().set_text(translated)
        # Set only now: replacing the old text empties the buffer for a moment.
        self._temporary_langs = temporary
        self._translate_now()

    def _on_lang_changed(self, dropdown=None, _pspec=None):
        if self._keep_defaults:
            return
        # Save only what the user picked: the other one may belong to a history entry.
        cfg = self.app.config
        if dropdown is self.source_dd:
            cfg.source_lang = dropdown.code
        else:
            cfg.set_target(self.target_dd.code)
            self._remember_variant(cfg.target_lang)
        cfg.save()
        self._translate_now()

    def _on_source_changed(self, *_):
        self._cancel_debounce()
        if not _buffer_text(self.source_view).strip():
            self._clear_session()
            return
        self._generation += 1  # an answer for the previous text is outdated
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._on_debounce)

    def _on_debounce(self) -> bool:
        self._debounce_id = 0  # the source is removed by returning False
        self._translate_now()
        return False

    def _on_open_main(self, *_):
        # deepl.com only pre-fills the text when the source language is explicit.
        source = self.source_dd.code or (self._last_result[1] if self._last_result else "")
        self.app.show_main(_buffer_text(self.source_view), source, self._shown_target())
        self.close()

    def _shown_target(self) -> str:
        """The language of the shown translation, which may be the second one."""
        return self._last_result[2] if self._last_result else self.target_dd.code

    # ----- translation

    def _translate_now(self) -> bool:
        self._cancel_debounce()
        self._discard_result()  # the old translation must not be copied for the new text
        text = _buffer_text(self.source_view).strip()
        if not text:
            return False
        key = self.app.config.effective_api_key
        if not key:
            self.refresh_key_banner()
            self.status.set_label("Çeviri için API anahtarı gerekli.")
            return False

        cfg = self.app.config
        src, tgt = self.source_dd.code, self.target_dd.code
        # `home` is the selected target while the second language may replace it, else "".
        home = tgt if cfg.smart_target and not src and not self._temporary_langs else ""
        # Text of this session was already found to be in the target language: skip that request.
        if home and self._detected == base_lang(home) != base_lang(cfg.second_for(home)):
            tgt = cfg.second_for(home)
        self._request(self._generation, key, (text, src, tgt, cfg.formality), home)
        return False

    def _request(self, gen: int, key: str, request: tuple, home: str) -> None:
        """Answer one request, from the cache if possible."""
        if request in self._cache:
            self._on_response(gen, key, request, home, self._cache[request], None, cached=True)
            return
        self.spinner.set_visible(True)
        self.status.set_label("Çevriliyor…")
        text, src, tgt, formality = request

        def work():
            result = error = None
            try:
                result = DeepLClient(key).translate(text, tgt, src or None, formality)
            except DeepLError as e:
                error = str(e)
            except Exception as e:
                error = f"Beklenmeyen hata: {type(e).__name__}"
            GLib.idle_add(self._on_response, gen, key, request, home, result, error)

        threading.Thread(target=work, daemon=True).start()

    def _on_response(self, gen, key, request, home, result, error, cached=False):
        if result is not None:
            # Late answers were billed too.
            if not cached:
                self._billed[key] = self._billed.get(key, 0) + len(request[0])
                if self._usage and key == self._usage_key:
                    self._usage[0] += len(request[0])
                    self._show_usage()
            if gen == self._generation:
                self._cache[request] = result
            else:  # a late answer must not replace a newer one
                self._cache.setdefault(request, result)
            self._cache.move_to_end(request)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        if gen != self._generation:
            return False  # a newer request superseded this one
        if home and result is not None:
            text, src, tgt, formality = request
            self._detected = base_lang(result.detected_source_language)
            second = self.app.config.second_for(home)
            wanted = second if self._detected == base_lang(home) != base_lang(second) else home
            cfg = self.app.config  # the settings may have changed while waiting
            # One more request at most: its answer is shown as it is.
            if wanted != tgt and cfg.smart_target and cfg.effective_api_key == key:
                self._request(gen, key, (text, src, wanted, formality), "")
                return False
        self._show_result(request, result, error)
        return False

    def _show_result(self, request, result, error) -> None:
        self.spinner.set_visible(False)
        if error:
            self.status.set_label(error)
            return
        text, src, tgt, _formality = request
        self.target_view.get_buffer().set_text(result.text)
        detected = result.detected_source_language
        self._last_result = (result.text, detected, tgt)
        name = languages.SOURCE.get(detected, detected)
        self.status.set_label(f"{name} → {languages.TARGET.get(tgt, tgt)} · {len(text)} karakter")
        self._history_id = self.app.record_history(text, result.text, src or detected, tgt,
                                                   replace_id=self._history_id)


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
