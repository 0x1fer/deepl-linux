"""Browse and search the local translation history."""

import time

from gi.repository import Adw, GLib, Gtk, Pango

from . import capture, languages


class HistoryWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Çeviri Geçmişi", default_width=640, default_height=640)
        self.set_hide_on_close(True)
        self.app = app

        self.search = Gtk.SearchEntry(placeholder_text="Geçmişte ara", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.refresh())
        header = Adw.HeaderBar(title_widget=self.search)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"],
                                valign=Gtk.Align.START)
        self.list.connect("row-activated", self._on_row_activated)
        self.empty = Adw.StatusPage(icon_name="document-open-recent-symbolic", title="Geçmiş boş")

        clamp = Adw.Clamp(child=self.list, maximum_size=760, margin_top=12, margin_bottom=12,
                          margin_start=12, margin_end=12)
        self.stack = Gtk.Stack()
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, vexpand=True), "list")
        self.stack.add_named(self.empty, "empty")

        self.toasts = Adw.ToastOverlay(child=self.stack)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        self.set_content(view)

        self.connect("notify::visible", lambda *_: self.get_visible() and self.refresh())

    def refresh(self) -> None:
        self.list.remove_all()
        entries = self.app.history.search(self.search.get_text().strip())
        for e in entries:
            self.list.append(self._row(e))
        self.stack.set_visible_child_name("list" if entries else "empty")

    def _row(self, e) -> Gtk.Widget:
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(e.created))
        langs = f"{languages.SOURCE.get(e.source_lang, e.source_lang)} → {languages.TARGET.get(e.target_lang, e.target_lang)}"
        row = Adw.ActionRow(title=GLib.markup_escape_text(_short(e.source_text)),
                            subtitle=GLib.markup_escape_text(_short(e.target_text)), activatable=True)
        row.set_title_lines(2)
        row.set_subtitle_lines(3)
        row.entry = e
        meta = Gtk.Label(label=f"{langs}\n{when}", css_classes=["dim-label", "caption"],
                         justify=Gtk.Justification.RIGHT, ellipsize=Pango.EllipsizeMode.END)
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Çeviriyi kopyala",
                          valign=Gtk.Align.CENTER, css_classes=["flat"])
        copy.connect("clicked", lambda *_: self._copy(e.target_text))
        delete = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Sil",
                            valign=Gtk.Align.CENTER, css_classes=["flat"])
        delete.connect("clicked", lambda *_: (self.app.history.delete(e.id), self.refresh()))
        for w in (meta, copy, delete):
            row.add_suffix(w)
        return row

    def _copy(self, text: str) -> None:
        try:
            capture.copy_to_clipboard(text)
        except capture.CaptureError as e:
            self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(str(e))))
            return
        self.toasts.add_toast(Adw.Toast(title="Kopyalandı", timeout=2))

    def _on_row_activated(self, _list, row):
        e = row.entry
        self.app.show_quick(e.source_text, source=e.source_lang if e.source_lang in languages.SOURCE else "",
                            target=e.target_lang)


def _short(text: str, limit: int = 220) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"
