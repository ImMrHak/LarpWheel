"""The settings menu's model, headless; and the GTK view if a display exists."""

import os
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path

from wheelbridge.config import ConfigError
from wheelbridge.control import ControlHandler, ControlServer, LiveConfig, effective_values
from wheelbridge.menu import MenuModel, diff

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "wheel.toml"


class Workspace:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "wheel.toml"
        self.config.write_text(TEMPLATE.read_text())
        self.socket = self.dir / "wb.sock"
        self.env = {"WHEELBRIDGE_SOCKET": str(self.socket)}

    def close(self):
        self.tmp.cleanup()


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.model = MenuModel(self.ws.config, env=self.ws.env)
        self.model.load()

    def tearDown(self):
        self.ws.close()

    def test_offline_shows_the_file_and_cannot_apply(self):
        self.assertFalse(self.model.connected)
        self.assertEqual(self.model.baseline()["steering.anti_deadzone"], 0.18)
        current = self.model.baseline()
        current["steering.lock_deg"] = 450.0
        self.assertEqual(self.model.pending_live(current), {})
        with self.assertRaises(Exception):
            self.model.apply_live(current)

    def test_save_writes_only_changes_and_keeps_comments(self):
        before = self.ws.config.read_text()
        current = self.model.baseline()
        current["ffb.feel.damping"] = 0.45
        current["shifter.require_clutch"] = False
        message = self.model.save(current)
        self.assertIn("2 value", message)
        after = self.ws.config.read_text()
        self.assertIn("damping = 0.45              # resistance at a brisk", after)
        self.assertIn("require_clutch = false       # H-pattern shifts need the clutch", after)
        self.assertEqual(len(after.splitlines()), len(before.splitlines()))
        self.assertEqual(diff(current, self.model.file_values), {})
        self.assertFalse(self.ws.config.with_name("wheel.toml.tmp").exists())
        self.assertIn("nothing to save", self.model.save(current))

    def test_invalid_save_leaves_the_file_alone(self):
        before = self.ws.config.read_text()
        current = self.model.baseline()
        current["shifter.gears"] = 3  # gates up to 6 are mapped
        with self.assertRaises(ConfigError):
            self.model.save(current)
        self.assertEqual(self.ws.config.read_text(), before)

    def test_save_merges_with_hand_edits_made_meanwhile(self):
        text = self.ws.config.read_text().replace("gamma = 1.3", "gamma = 1.6")
        self.ws.config.write_text(text)
        current = self.model.baseline()
        current["throttle.deadzone"] = 0.05
        self.model.save(current)
        data = tomllib.loads(self.ws.config.read_text())
        self.assertEqual((data["brake"]["gamma"], data["throttle"]["deadzone"]), (1.6, 0.05))


def _serve(server, stop):
    import select

    while not stop.is_set():
        readable, _, _ = select.select(server.fds(), [], [], 0.02)
        for fd in readable:
            server.handle(fd)


class LiveTests(unittest.TestCase):
    """A stand-in bridge: LiveConfig + ControlServer, as bridge.py wires them."""

    def setUp(self):
        self.ws = Workspace()
        data = tomllib.loads(self.ws.config.read_text())
        self.live = LiveConfig(data, self.ws.config)
        self.config, _ = self.live.candidate({"steering.lock_deg": 360})

        def apply(values):
            config, merged = self.live.candidate(values)
            self.live.commit(merged)
            self.config = config

        handler = ControlHandler(lambda: effective_values(self.config), apply, lambda: {"line": "gear N (sim)"})
        self.server = ControlServer(self.ws.socket, handler)
        self.assertTrue(self.server.open())
        self.stop = threading.Event()
        self.thread = threading.Thread(target=_serve, args=(self.server, self.stop), daemon=True)
        self.thread.start()
        self.model = MenuModel(self.ws.config, env=self.ws.env)
        self.model.load()

    def tearDown(self):
        self.stop.set()
        self.thread.join(1)
        self.server.close()
        self.ws.close()

    def test_apply_live_sends_only_changes_and_does_not_save(self):
        self.assertTrue(self.model.connected)
        before = self.ws.config.read_text()
        current = self.model.baseline()
        current["ffb.feel.self_center"] = 0.55
        self.assertEqual(self.model.pending_live(current), {"ffb.feel.self_center": 0.55})
        self.assertIn("applied live", self.model.apply_live(current))
        self.assertEqual(self.config.ffb.feel.self_center, 0.55)
        self.assertEqual(self.ws.config.read_text(), before)
        self.assertEqual(self.model.pending_live(current), {})
        self.assertEqual(self.model.pending_save(current), {"ffb.feel.self_center": 0.55})

    def test_bridge_error_comes_back_verbatim(self):
        current = self.model.baseline()
        current["shifter.gears"] = 2
        with self.assertRaises(ConfigError) as ctx:
            self.model.apply_live(current)
        self.assertIn("shifter.gears = 2", str(ctx.exception))

    def test_revert_puts_the_bridge_back_to_the_file(self):
        current = self.model.baseline()
        current["steering.smoothing_ms"] = 30.0
        self.model.apply_live(current)
        values, message = self.model.revert()
        self.assertEqual(values["steering.smoothing_ms"], 12.0)
        self.assertEqual(self.config.steering.smoothing_ms, 12.0)
        self.assertIn("running bridge", message)

    def test_status_and_disconnect(self):
        self.assertEqual(self.model.status(), {"line": "gear N (sim)"})
        self.stop.set()
        self.thread.join(1)
        self.server.close()
        self.assertIsNone(self.model.status())
        self.assertFalse(self.model.connected)


class HeadlessImportTests(unittest.TestCase):
    def test_cli_and_menu_import_without_gi(self):
        # A Python that cannot import gi (blocked via a meta path hook) must
        # still import the menu module and run `list`'s parser.
        code = (
            "import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'gi' or name.startswith('gi.'):\n"
            "            raise ImportError('blocked for the test')\n"
            "sys.meta_path.insert(0, Block())\n"
            "import wheelbridge.menu, wheelbridge.cli\n"
            "wheelbridge.cli.build_parser().parse_args(['menu'])\n"
            "wheelbridge.cli.build_parser().parse_args(['settings'])\n"
            "print('ok')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "ok", result.stderr)

    def test_menu_without_gi_explains_instead_of_crashing(self):
        code = (
            "import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'gi' or name.startswith('gi.'):\n"
            "            raise ImportError('blocked for the test')\n"
            "sys.meta_path.insert(0, Block())\n"
            "from wheelbridge.menu import run_menu\n"
            "from pathlib import Path\n"
            "sys.exit(run_menu(Path('wheel.toml')))\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("GTK 4", result.stdout)


def _gtk():
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return None
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import GLib, Gtk

        if not Gtk.init_check():
            return None
        try:
            gi.require_version("Adw", "1")
            from gi.repository import Adw

            Adw.init()
        except (ImportError, ValueError):
            Adw = None
        return Gtk, GLib, Adw
    except (ImportError, ValueError):
        return None


GTK = _gtk()


@unittest.skipUnless(GTK, "no GTK 4 / display")
class ViewTests(unittest.TestCase):
    """Builds the widgets (never shows a window) and round-trips values."""

    def test_every_setting_has_a_control_that_round_trips(self):
        from wheelbridge.control import SETTINGS
        from wheelbridge.menu import _MenuView

        ws = Workspace()
        try:
            model = MenuModel(ws.config, env=ws.env)
            model.load()
            Gtk, GLib, Adw = GTK
            for adw in ({Adw} - {None}) | {None}:
                with self.subTest(libadwaita=adw is not None):
                    view = _MenuView(model, Gtk, GLib, adw)
                    view.build_widgets()
                    self.assertEqual(set(view.controls), {s.key for s in SETTINGS})
                    self.assertEqual(diff(view.current(), model.file_values), {})
                    view.controls["steering.lock_deg"][1](1440.0)  # beyond the slider: widened, not clamped
                    view.controls["ffb.mode"][1]("constant")
                    self.assertEqual(model.pending_save(view.current()), {"steering.lock_deg": 1440.0, "ffb.mode": "constant"})
                    self.assertFalse(view.apply_button.get_sensitive())  # offline
                    self.assertEqual(view.save_button.get_label(), "Save (2)")
        finally:
            ws.close()


if __name__ == "__main__":
    unittest.main()
