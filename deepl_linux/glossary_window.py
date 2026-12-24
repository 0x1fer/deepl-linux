"""Edit the glossary: saved locally at once, then sent to DeepL in the background."""

import threading

from gi.repository import Adw, GLib, Gtk

from . import languages
from .api import DeepLClient, DeepLError
from .config import DATA_DIR
from .quick import LanguageDropDown


class GlossaryWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Terim Sözlüğü", default_width=620, default_height=640)
        self.set_hide_on_close(True)
        self.app = app
        self._syncing = False
        self._changed_while_syncing = False

        # Glossaries know no regional variants.
        choices = {code: name for code, name in languages.SOURCE.items() if code and "-" not in code}
        self.source_dd = LanguageDropDown(choices, "EN")
        self.target_dd = LanguageDropDown(choices, "TR")
        self.source_entry = Gtk.Entry(placeholder_text="Terim", hexpand=True)
        self.target_entry = Gtk.Entry(placeholder_text="Karşılığı", hexpand=True)
        self.add_btn = Gtk.Button(label="Ekle", css_classes=["suggested-action"], halign=Gtk.Align.END)
        self.add_btn.connect("clicked", self._on_add)
        for entry in (self.source_entry, self.target_entry):
            entry.connect("activate", self._on_add)

        form = Gtk.Grid(row_spacing=6, column_spacing=6)
        form.attach(self.source_dd, 0, 0, 1, 1)
        form.attach(self.source_entry, 1, 0, 1, 1)
        form.attach(self.target_dd, 0, 1, 1, 1)
        form.attach(self.target_entry, 1, 1, 1, 1)
        form.attach(self.add_btn, 1, 2, 1, 1)
        self.hint = Gtk.Label(label="Sözlük çeviride her zaman, belge çevirisinde yalnız kaynak dil "
                                    "seçiliyken uygulanır.",
                              xalign=0, wrap=True, css_classes=["dim-label", "caption"])
        self.warning = Gtk.Label(
            label="Sözlük dosyası bozuk olduğu için terimlerin bir kısmı okunamamış olabilir. Eski "
                  f"dosya burada saklandı: {DATA_DIR / 'glossary.json.bak'}\nBir terim ekleyene veya "
                  "silene kadar DeepL'deki sözlük değiştirilmez.",
            xalign=0, wrap=True, selectable=True, visible=False, css_classes=["warning", "caption"])

        self.search = Gtk.SearchEntry(placeholder_text="Terim ara")
        self.search.connect("search-changed", lambda *_: self.refresh())

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"],
                                valign=Gtk.Align.START, margin_top=2, margin_bottom=2,
                                margin_start=2, margin_end=2)
        self.stack = Gtk.Stack(vexpand=True)
        self.stack.add_named(Gtk.ScrolledWindow(child=self.list), "list")
        self.stack.add_named(Adw.StatusPage(
            icon_name="accessories-dictionary-symbolic", title="Henüz terim yok",
            description="Buraya eklediğiniz terimler çevirilerde hep aynı karşılıkla kullanılır."), "empty")
        self.stack.add_named(Adw.StatusPage(icon_name="system-search-symbolic",
                                            title="Eşleşen terim yok"), "nothing")

        self.status = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["dim-label", "caption"])
        self.retry_btn = Gtk.Button(label="Yeniden dene", visible=False)
        self.retry_btn.connect("clicked", lambda *_: self._sync())
        bottom = Gtk.Box(spacing=6)
        bottom.append(self.status)
        bottom.append(self.retry_btn)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                       margin_top=8, margin_bottom=12, margin_start=12, margin_end=12)
        for widget in (self.warning, form, self.hint, self.search, self.stack, bottom):
            body.append(widget)

        self.toasts = Adw.ToastOverlay(child=Adw.Clamp(child=body, maximum_size=760))
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)

        self.connect("notify::visible", lambda *_: self.get_visible() and self._on_opened())
        self.refresh()

    def refresh(self) -> None:
        self.warning.set_visible(self.app.glossary.damaged)
        self.list.remove_all()
        terms = self.app.glossary.terms
        wanted = _fold(self.search.get_text().strip())
        found = [t for t in terms if wanted in _fold(t.source) or wanted in _fold(t.target)]
        for term in found:
            self.list.append(self._row(term))
        self.stack.set_visible_child_name("list" if found else "nothing" if terms else "empty")

    def _row(self, term) -> Adw.ActionRow:
        names = [languages.SOURCE.get(code, code) for code in (term.source_lang, term.target_lang)]
        row = Adw.ActionRow(title=GLib.markup_escape_text(f"{term.source} → {term.target}"),
                            subtitle=" → ".join(names))
        row.delete_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Sil",
                                    valign=Gtk.Align.CENTER, css_classes=["flat"])
        row.delete_btn.connect("clicked", lambda *_: self._on_delete(term))
        row.add_suffix(row.delete_btn)
        return row

    def _on_opened(self) -> None:
        self.refresh()
        if self.app.glossary.pending and not self._syncing:
            self._sync()

    def _on_add(self, *_):
        from .glossary import GlossaryError, Term

        term = Term(self.source_dd.code, self.target_dd.code,
                    self.source_entry.get_text().strip(), self.target_entry.get_text().strip())
        try:
            self.app.glossary.add(term)
        except (GlossaryError, OSError) as e:
            self._toast(str(e))
            return
        self.source_entry.set_text("")
        self.target_entry.set_text("")
        self.source_entry.grab_focus()
        self.refresh()
        self._sync()

    def _on_delete(self, term) -> None:
        from .glossary import GlossaryError

        try:
            self.app.glossary.remove(term)
        except (GlossaryError, OSError) as e:
            self._toast(str(e))
            return
        self.refresh()
        self._sync()

    def _toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(message)))

    # ----- synchronisation

    def _sync(self) -> None:
        """Send the glossary to DeepL, one request at a time."""
        if self._syncing:
            self._changed_while_syncing = True
            return
        self.retry_btn.set_visible(False)
        if self.app.glossary.damaged:  # sync() would do nothing: do not report success
            self.status.set_label("DeepL ile eşitleme durduruldu.")
            return
        key = self.app.config.effective_api_key
        if not key:
            self.status.set_label("Yerel olarak kaydedildi. DeepL'e göndermek için API anahtarı girin.")
            self.retry_btn.set_visible(True)
            return
        self._syncing = True
        self.status.set_label("Kaydediliyor…")

        def work():
            from .glossary import GlossaryError

            error = None
            try:
                self.app.glossary.sync(DeepLClient(key))
            except (DeepLError, GlossaryError) as e:
                error = str(e)
            except Exception as e:
                error = f"Beklenmeyen hata: {type(e).__name__}"
            GLib.idle_add(self._sync_done, error)

        threading.Thread(target=work, daemon=True).start()

    def _sync_done(self, error):
        self._syncing = False
        if self._changed_while_syncing:
            self._changed_while_syncing = False
            self._sync()
        elif error:
            self.status.set_label(f"Eşitlenemedi: {error}")
            self.retry_btn.set_visible(True)
        else:
            self.status.set_label("DeepL ile eşitlendi")
        return False


def _fold(text: str) -> str:
    """For searching: ignore case, and treat all four Turkish and English "i" letters alike."""
    return text.replace("İ", "i").casefold().replace("ı", "i")
