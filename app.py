#!/usr/bin/env python3
"""Installed Apps: see everything installed on this computer, in one place."""
import os
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import inventory  # noqa: E402

APP_ID = "io.github.edvinazz.InstalledApps"

SOURCE_ICONS = {
    "all": "view-app-grid-symbolic",
    "apt": "package-x-generic-symbolic",
    "snap": "system-software-install-symbolic",
    "flatpak": "application-x-addon-symbolic",
    "appimage": "application-x-executable-symbolic",
    "steam": "input-gaming-symbolic",
    "webapp": "web-browser-symbolic",
    "manual": "folder-symbolic",
    "cli": "utilities-terminal-symbolic",
}
SORTS = [("name", "Name"), ("size", "Size"), ("installed", "Recently installed")]


def fmt_size(n):
    return GLib.format_size(n) if n >= 0 else "—"


def fmt_date(ts):
    if not ts:
        return ""
    days = (time.time() - ts) / 86400
    if days < 1:
        return "today"
    if days < 2:
        return "yesterday"
    if days < 30:
        return f"{int(days)} days ago"
    t = time.localtime(ts)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[t.tm_mon - 1]
    return f"{month} {t.tm_year}" if days > 330 else f"{t.tm_mday} {month}"


def gicon(name):
    if name and not (name.startswith("/") and not os.path.exists(name)):
        try:
            return Gio.Icon.new_for_string(name)
        except GLib.Error:
            pass
    return Gio.ThemedIcon.new("application-x-executable")


def compare(a, b):
    return (a > b) - (a < b)


class ItemRow(Adw.ActionRow):
    def __init__(self, item, win):
        details = [inventory.SOURCES[item.source], item.version[:32], item.extra]
        super().__init__(title=item.name, subtitle=" · ".join(d for d in details if d),
                         use_markup=False, subtitle_lines=1)
        self.item, self.win = item, win
        self.set_tooltip_text(item.summary or None)

        img = Gtk.Image.new_from_gicon(gicon(item.icon))
        img.set_pixel_size(32)
        img.add_css_class("icon-dropshadow")
        self.add_prefix(img)

        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        size = Gtk.Label(label=fmt_size(item.size), xalign=1)
        size.add_css_class("numeric")
        date = Gtk.Label(label=fmt_date(item.installed), xalign=1)
        date.add_css_class("dim-label")
        date.add_css_class("caption")
        meta.append(size)
        meta.append(date)
        meta.set_size_request(90, -1)
        self.add_suffix(meta)

        can_remove = bool(item.remove or item.trash) and not item.builtin
        self._button("media-playback-start-symbolic", "Open", self.on_launch,
                     bool(item.desktop_id or item.exec_path or item.launch_uri))
        self._button("folder-open-symbolic", "Show in Files", self.on_reveal,
                     bool(item.path) and os.path.exists(item.path))
        self._button("user-trash-symbolic",
                     ("Uninstall" if item.remove else "Move to Trash") if can_remove else "Can't be removed from here",
                     lambda: win.confirm_remove(item), can_remove)

    def _button(self, icon, tooltip, callback, sensitive):
        button = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tooltip, sensitive=sensitive)
        button.add_css_class("flat")
        button.connect("clicked", lambda _b: callback())
        self.add_suffix(button)

    def on_launch(self):
        item = self.item
        try:
            app = Gio.DesktopAppInfo.new(item.desktop_id) if item.desktop_id else None
            if app:
                app.launch([], None)
            elif item.exec_path:
                subprocess.Popen([item.exec_path], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                Gio.AppInfo.launch_default_for_uri(item.launch_uri, None)
            self.win.toast(f"Opening {item.name}…")
        except (GLib.Error, OSError) as e:
            self.win.toast(f"Couldn't open {item.name}: {getattr(e, 'message', e)}")

    def on_reveal(self):
        """Open the file manager with the item selected; fall back to opening its folder."""
        uri = Gio.File.new_for_path(self.item.path).get_uri()
        try:
            Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None, "org.freedesktop.FileManager1",
                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1", None,
            ).call_sync("ShowItems", GLib.Variant("(ass)", ([uri], "")), Gio.DBusCallFlags.NONE, -1, None)
        except GLib.Error:
            folder = Gio.File.new_for_path(os.path.dirname(self.item.path)).get_uri()
            Gio.AppInfo.launch_default_for_uri(folder, None)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Installed Apps", default_width=1100, default_height=760)
        self.items, self.source, self.sort, self.show_builtin = [], "all", "name", False

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.split = Adw.NavigationSplitView(min_sidebar_width=240, max_sidebar_width=300)
        self.toasts.set_child(self.split)

        # Sidebar: one row per source, plus the built-in toggle
        side = Adw.ToolbarView()
        side_header = Adw.HeaderBar()
        side_header.set_title_widget(Adw.WindowTitle(title="Installed Apps"))
        side.add_top_bar(side_header)
        self.sources = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sources.add_css_class("navigation-sidebar")
        self.sources.connect("row-selected", self.on_source)
        self.source_rows = {}
        for key, label in [("all", "Everything"), *inventory.SOURCES.items()]:
            row = Adw.ActionRow(title=label)
            row.add_prefix(Gtk.Image.new_from_icon_name(SOURCE_ICONS[key]))
            count = Gtk.Label()
            count.add_css_class("dim-label")
            count.add_css_class("numeric")
            row.add_suffix(count)
            row.key, row.count = key, count
            self.sources.append(row)
            self.source_rows[key] = row
        scroll = Gtk.ScrolledWindow(vexpand=True, child=self.sources)
        side_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side_box.append(scroll)
        toggle = Adw.SwitchRow(title="Show built-in", subtitle="Ubuntu defaults, runtimes, helpers")
        toggle.connect("notify::active", self.on_builtin_toggled)
        toggle_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_start=6, margin_end=6,
                                 margin_bottom=6)
        toggle_box.add_css_class("boxed-list")
        toggle_box.append(toggle)
        side_box.append(toggle_box)
        side.set_content(side_box)
        self.split.set_sidebar(Adw.NavigationPage(title="Installed Apps", child=side))

        # Content: header, search, list
        content = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="Everything")
        header.set_title_widget(self.title)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Scan again")
        refresh.connect("clicked", lambda *_: self.load())
        header.pack_start(refresh)
        sort_model = Gtk.StringList.new([label for _, label in SORTS])
        self.sort_menu = Gtk.DropDown(model=sort_model, tooltip_text="Sort by")
        self.sort_menu.connect("notify::selected", self.on_sort)
        header.pack_end(self.sort_menu)
        content.add_top_bar(header)

        self.search = Gtk.SearchEntry(placeholder_text="Search apps, packages, paths…", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.refilter())
        search_bar = Adw.Clamp(maximum_size=900, child=self.search, margin_top=6, margin_bottom=6,
                               margin_start=12, margin_end=12)
        content.add_top_bar(search_bar)

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        self.list.set_filter_func(self.filter_row)
        self.list.set_sort_func(self.sort_rows)
        clamp = Adw.Clamp(maximum_size=900, child=self.list, margin_top=6, margin_bottom=24,
                          margin_start=12, margin_end=12)
        self.empty = Adw.StatusPage(icon_name="edit-find-symbolic", title="Nothing here",
                                    description="Try another search or category.")
        self.loading = Adw.StatusPage(title="Looking around…")
        self.loading.set_child(Adw.Spinner(width_request=32, height_request=32))
        self.stack = Gtk.Stack()
        self.stack.add_named(self.loading, "loading")
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, vexpand=True), "list")
        self.stack.add_named(self.empty, "empty")
        content.set_content(self.stack)
        self.split.set_content(Adw.NavigationPage(title="Everything", child=content))

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.sources.select_row(self.source_rows["all"])
        self.load()

    def load(self):
        self.stack.set_visible_child_name("loading")

        def work():
            items = inventory.scan(lambda msg: GLib.idle_add(self.loading.set_description, msg))
            GLib.idle_add(self.populate, items)
        threading.Thread(target=work, daemon=True).start()

    def populate(self, items):
        self.items = items
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        for item in items:
            self.list.append(ItemRow(item, self))
        self.refilter()

    def matches(self, item, source, query=""):
        if item.builtin and not self.show_builtin:
            return False
        if source != "all" and item.source != source:
            return False
        text = " ".join([item.name, item.extra, item.summary, item.version, item.path,
                         inventory.SOURCES[item.source]]).lower()
        return all(word in text for word in query.lower().split())

    def filter_row(self, row):
        return self.matches(row.item, self.source, self.search.get_text())

    def sort_rows(self, a, b):
        x, y = a.item, b.item
        if self.sort == "size":
            return compare(y.size, x.size)
        if self.sort == "installed":
            return compare(y.installed, x.installed)
        return compare(x.name.lower(), y.name.lower())

    def refilter(self):
        self.list.invalidate_filter()
        self.list.invalidate_sort()
        for key, row in self.source_rows.items():
            count = sum(self.matches(i, key) for i in self.items)
            row.count.set_label(str(count))
            row.set_visible(key == "all" or count > 0)
        shown = [i for i in self.items if self.matches(i, self.source, self.search.get_text())]
        self.title.set_title("Everything" if self.source == "all" else inventory.SOURCES[self.source])
        self.title.set_subtitle(f"{len(shown)} items · {fmt_size(sum(max(i.size, 0) for i in shown))}")
        self.stack.set_visible_child_name("list" if shown else "empty")

    def on_source(self, _lb, row):
        if row:
            self.source = row.key
            self.refilter()
            self.split.set_show_content(True)

    def on_builtin_toggled(self, sw, _p):
        self.show_builtin = sw.get_active()
        self.refilter()

    def on_sort(self, menu, _p):
        self.sort = SORTS[menu.get_selected()][0]
        self.list.invalidate_sort()

    def on_key(self, _ctrl, keyval, _code, state):
        """Typing anywhere starts a search."""
        char = chr(Gdk.keyval_to_unicode(keyval) or 0)
        modifiers = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        if char.isalnum() and not self.search.has_focus() and not state & modifiers:
            self.search.grab_focus()
            self.search.set_text(self.search.get_text() + char)
            self.search.set_position(-1)
            return True
        return False

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False, timeout=4))

    def confirm_remove(self, item):
        if item.remove:
            what = {"apt": "the Ubuntu package", "cli": "it", "snap": "the snap", "flatpak": "the Flatpak",
                    "steam": "it through Steam"}.get(item.source, "it")
            body = f"This uninstalls {what}. You may be asked for your password."
            if item.remove[0] == "pkexec":
                body += f"\n\nCommand: {' '.join(item.remove[1:])}"
            verb = "Uninstall"
        else:
            body = f"{item.trash.replace(os.path.expanduser('~'), '~')} will be moved to the Trash. " \
                   "You can restore it from there."
            verb = "Move to Trash"
        dialog = Adw.AlertDialog(heading=f"{verb} {item.name}?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", verb)
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, response: response == "remove" and self.remove(item))
        dialog.present(self)

    def remove(self, item):
        if item.remove:
            self.toast(f"Removing {item.name}…")
            threading.Thread(target=self._run_uninstall, args=(item,), daemon=True).start()
            return
        try:
            Gio.File.new_for_path(item.trash).trash(None)
            # An AppImage's launcher would be left pointing at nothing, so it goes too (if it's yours).
            app = Gio.DesktopAppInfo.new(item.desktop_id) if item.desktop_id else None
            launcher = app.get_filename() if app else ""
            if launcher and launcher.startswith(os.path.expanduser("~")) and launcher != item.trash:
                Gio.File.new_for_path(launcher).trash(None)
            self.toast(f"Moved {item.name} to the Trash")
        except GLib.Error as e:
            self.toast(f"Couldn't remove {item.name}: {e.message}")
        self.load()

    def _run_uninstall(self, item):
        try:
            result = subprocess.run(item.remove, capture_output=True, text=True, timeout=900)
            ok = result.returncode == 0
            error = ((result.stderr or result.stdout).strip().splitlines() or [""])[-1]
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, error = False, str(e)
        if item.source == "steam":  # Steam takes over from here and asks its own questions
            message = f"Steam is uninstalling {item.name}" if ok else f"Couldn't reach Steam: {error[:120]}"
        else:
            message = f"Removed {item.name}" if ok else f"Couldn't remove {item.name}: {error[:120]}"
        GLib.idle_add(self.toast, message)
        if ok and item.source != "steam":
            GLib.idle_add(self.load)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        win = self.get_active_window() or Window(self)
        win.present()


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
