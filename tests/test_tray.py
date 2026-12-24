import unittest
from types import SimpleNamespace
from unittest import mock

from gi.repository import Gio, GLib

from deepl_linux import tray


class FakeConnection:
    def __init__(self):
        self.objects = {}  # registration id -> (path, interface info, call handler, property getter)
        self.unregistered = []
        self.calls = []

    def register_object(self, path, info, call, get_property, _set_property):
        registration = len(self.objects) + 1
        self.objects[registration] = (path, info, call, get_property)
        return registration

    def unregister_object(self, registration):
        self.unregistered.append(registration)

    def get_unique_name(self):
        return ":1.42"

    def call(self, *args):
        self.calls.append(args)


class FakeInvocation:
    def __init__(self):
        self.replies = []  # ("value", Variant or None) or ("error", name)

    def return_value(self, value):
        self.replies.append(("value", value))

    def return_dbus_error(self, name, _message):
        self.replies.append(("error", name))


class TrayTest(unittest.TestCase):
    def setUp(self):
        self.idle, self.watches, self.unwatched = [], [], []
        self.clicked, self.activated = [], []

        def watch(connection, name, flags, appeared, vanished):
            self.watches.append((connection, name, appeared))
            return 7

        gio = SimpleNamespace(DBusNodeInfo=Gio.DBusNodeInfo, BusNameWatcherFlags=Gio.BusNameWatcherFlags,
                              DBusCallFlags=Gio.DBusCallFlags, bus_watch_name_on_connection=watch,
                              bus_unwatch_name=self.unwatched.append)
        glib = SimpleNamespace(Variant=GLib.Variant, idle_add=self.idle.append)
        patcher = mock.patch.multiple(tray, Gio=gio, GLib=glib)
        patcher.start()
        self.addCleanup(patcher.stop)

        def click(name, result=None):
            return lambda: self.clicked.append(name) or result

        self.connection = FakeConnection()
        self.tray = tray.TrayIcon(
            self.connection, "deepl-linux", "/icons", on_activate=lambda: self.activated.append(True),
            items=[("Bir", click("bir", True)), (None, None), ("İki", click("iki"))])

    # ----- helpers

    def interface(self, path):
        return next(o for o in self.connection.objects.values() if o[0] == path)

    def call(self, method, signature=None, *args, path=tray.MENU_PATH):
        """Call a method as D-Bus would, and check the reply against the introspection data."""
        _, info, handler, _ = self.interface(path)
        params = GLib.Variant(signature, args) if signature else None
        invocation = FakeInvocation()
        handler(self.connection, ":1.1", path, info.name, method, params, invocation)
        self.assertEqual(len(invocation.replies), 1, "every call needs exactly one reply")
        kind, value = invocation.replies[0]
        if kind == "value":
            out = "".join(a.signature for a in info.lookup_method(method).out_args)
            if out:
                self.assertEqual(value.get_type_string(), f"({out})")
            else:
                self.assertIsNone(value)
        return kind, value

    def reply(self, method, signature=None, *args):
        kind, value = self.call(method, signature, *args)
        self.assertEqual(kind, "value")
        return value.unpack() if value is not None else None

    def run_idle(self):
        results = [function() for function in self.idle]
        self.idle.clear()
        return results

    # ----- registration

    def test_registers_both_objects_and_announces_itself(self):
        self.assertEqual([o[0] for o in self.connection.objects.values()], [tray.SNI_PATH, tray.MENU_PATH])
        (connection, name, appeared), = self.watches
        self.assertEqual(name, "org.kde.StatusNotifierWatcher")
        appeared(connection, name, ":1.9")
        (bus_name, path, interface, method, params, *_), = self.connection.calls
        self.assertEqual((bus_name, path, interface, method),
                         ("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                          "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem"))
        self.assertEqual(params.unpack(), (":1.42",))

    def test_every_declared_property_has_the_declared_type(self):
        for path in (tray.SNI_PATH, tray.MENU_PATH):
            _, info, _, get_property = self.interface(path)
            for prop in info.properties:
                with self.subTest(path=path, name=prop.name):
                    value = get_property(self.connection, ":1.1", path, info.name, prop.name)
                    self.assertEqual(value.get_type_string(), prop.signature)

    def test_icon_and_menu_properties(self):
        _, info, _, get_property = self.interface(tray.SNI_PATH)
        values = {name: get_property(None, None, None, None, name).unpack()
                  for name in ("IconName", "IconThemePath", "Menu", "ItemIsMenu")}
        self.assertEqual(values, {"IconName": "deepl-linux", "IconThemePath": "/icons",
                                  "Menu": tray.MENU_PATH, "ItemIsMenu": False})

    def test_activation_opens_and_context_menu_does_not(self):
        for method in ("Activate", "SecondaryActivate", "ContextMenu"):
            self.call(method, "(ii)", 1, 2, path=tray.SNI_PATH)
        self.call("Scroll", "(is)", 1, "vertical", path=tray.SNI_PATH)
        self.assertEqual(len(self.activated), 2)

    # ----- menu

    def test_layout(self):
        _revision, (root, props, children) = self.reply("GetLayout", "(iias)", 0, -1, [])
        self.assertEqual(root, 0)
        self.assertEqual(props, {"children-display": "submenu"})
        self.assertEqual(children, [
            (1, {"label": "Bir", "enabled": True, "visible": True}, []),
            (2, {"type": "separator"}, []),
            (3, {"label": "İki", "enabled": True, "visible": True}, []),
        ])

    def test_group_properties(self):
        (items,) = self.reply("GetGroupProperties", "(aias)", [3, 2], [])
        self.assertEqual([i for i, _ in items], [3, 2])
        self.assertEqual(items[0][1]["label"], "İki")
        self.assertEqual(items[1][1], {"type": "separator"})

    def test_group_properties_without_ids_returns_everything(self):
        (items,) = self.reply("GetGroupProperties", "(aias)", [], [])
        self.assertEqual([i for i, _ in items], [0, 1, 2, 3])

    def test_group_properties_leaves_out_unknown_ids(self):
        (items,) = self.reply("GetGroupProperties", "(aias)", [-1, 1, 4, 99], [])
        self.assertEqual([i for i, _ in items], [1])

    def test_single_property(self):
        self.assertEqual(self.reply("GetProperty", "(is)", 1, "label"), ("Bir",))
        self.assertEqual(self.reply("GetProperty", "(is)", 1, "no-such-property"), ("",))

    def test_single_property_of_an_unknown_id_is_answered(self):
        for item_id in (99, -1):
            self.assertEqual(self.reply("GetProperty", "(is)", item_id, "label"), ("",))

    def test_click_runs_the_callback_once(self):
        self.reply("Event", "(isvu)", 1, "clicked", GLib.Variant("i", 0), 0)
        self.assertEqual(self.clicked, [])  # not inside the D-Bus handler
        # The callback returns True, which must not make GLib call it again.
        self.assertEqual(self.run_idle(), [False])
        self.assertEqual(self.clicked, ["bir"])

    def test_other_events_do_nothing(self):
        for event in ("hovered", "opened", "closed"):
            self.reply("Event", "(isvu)", 1, event, GLib.Variant("i", 0), 0)
        self.assertEqual(self.idle, [])

    def test_clicks_on_separator_root_and_unknown_ids_do_nothing(self):
        for item in (-1, 0, 2, 4, 99):
            with self.subTest(item=item):
                self.reply("Event", "(isvu)", item, "clicked", GLib.Variant("i", 0), 0)
        self.assertEqual(self.idle, [])

    def test_event_group(self):
        data = GLib.Variant("i", 0)
        events = [(1, "clicked", data, 0), (99, "clicked", data, 0), (3, "hovered", data, 0),
                  (3, "clicked", data, 0)]
        self.reply("EventGroup", "(a(isvu))", events)
        self.run_idle()
        self.assertEqual(self.clicked, ["bir", "iki"])

    def test_about_to_show(self):
        self.assertEqual(self.reply("AboutToShow", "(i)", 0), (False,))
        self.assertEqual(self.reply("AboutToShowGroup", "(ai)", [0, 1]), ([], []))

    def test_unknown_method_is_an_error(self):
        _, _, handler, _ = self.interface(tray.MENU_PATH)
        invocation = FakeInvocation()
        handler(self.connection, ":1.1", tray.MENU_PATH, "com.canonical.dbusmenu", "Nope", None, invocation)
        self.assertEqual(invocation.replies, [("error", "org.freedesktop.DBus.Error.UnknownMethod")])

    def test_close(self):
        self.tray.close()
        self.assertEqual(self.unwatched, [7])
        self.assertEqual(self.connection.unregistered, list(self.connection.objects))


if __name__ == "__main__":
    unittest.main()
