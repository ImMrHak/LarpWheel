"""Live settings: schema, JSON protocol, loopback socket, bridge-side apply.
No hardware, no GTK: the socket is a real Unix socket in a temp dir."""

import json
import socket
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path

from wheelbridge import codes
from wheelbridge.config import ConfigError, parse_config
from wheelbridge.control import (
    MAX_LINE,
    SETTINGS,
    SETTINGS_BY_KEY,
    BridgeUnavailable,
    ControlHandler,
    ControlServer,
    LiveConfig,
    effective_values,
    request,
    resolve_socket_path,
    with_values,
)

TEMPLATE = Path(__file__).resolve().parent.parent / "wheel.toml"


def template_data():
    with TEMPLATE.open("rb") as handle:
        data = tomllib.load(handle)
    data["calibration"] = {"file": ""}  # never pick up a real calibration.json
    return data


class SchemaTests(unittest.TestCase):
    def test_every_key_round_trips_through_the_real_parser(self):
        # Slider ends must be values wheel.toml accepts, and each getter must
        # read back exactly the key it claims to edit.
        base = template_data()
        for setting in SETTINGS:
            if setting.kind == "bool":
                samples = [True, False]
            elif setting.kind == "choice":
                samples = list(setting.choices)
            elif setting.key == "shifter.gears":
                samples = [6, 10]  # the template maps gates up to gear 6 (see the next test)
            elif setting.kind == "int":
                samples = [int(setting.low), int(setting.high)]
            else:
                samples = [setting.low, setting.high]
            for value in samples:
                with self.subTest(key=setting.key, value=value):
                    config = parse_config(with_values(base, {setting.key: value}))
                    self.assertEqual(effective_values(config)[setting.key], value)

    def test_fewer_gears_than_mapped_gates_is_explained(self):
        with self.assertRaises(ConfigError) as ctx:
            parse_config(with_values(template_data(), {"shifter.gears": 5}))
        self.assertIn("shifter.gears = 5", str(ctx.exception))
        self.assertIn("gear6", str(ctx.exception))

    def test_template_holds_every_live_key(self):
        data = template_data()
        for key in SETTINGS_BY_KEY:
            table = data
            for part in key.split(".")[:-1]:
                table = table[part]
            self.assertIn(key.rsplit(".", 1)[1], table, f"{key} missing from wheel.toml")

    def test_effective_values_types(self):
        values = effective_values(parse_config(template_data()))
        self.assertEqual(set(values), set(SETTINGS_BY_KEY))
        self.assertIsInstance(values["shifter.gears"], int)
        self.assertIsInstance(values["steering.lock_deg"], float)
        self.assertIs(values["shifter.require_clutch"], True)
        self.assertEqual(values["steering.curve"], "linear")

    def test_with_values_does_not_touch_the_original(self):
        data = {"steering": {"lock_deg": 360}}
        result = with_values(data, {"steering.lock_deg": 450, "ffb.feel.damping": 0.5})
        self.assertEqual(data, {"steering": {"lock_deg": 360}})
        self.assertEqual(result["ffb"]["feel"]["damping"], 0.5)
        with self.assertRaises(ConfigError):
            with_values({"ffb": 5}, {"ffb.gain": 1.0})


class LiveConfigTests(unittest.TestCase):
    def test_overrides_accumulate_and_validate_like_the_file(self):
        live = LiveConfig(template_data(), None)
        config, merged = live.candidate({"steering.lock_deg": 450})
        live.commit(merged)
        config, merged = live.candidate({"ffb.feel.damping": 0.5})
        self.assertEqual((config.steering.lock_deg, config.ffb.feel.damping), (450, 0.5))
        with self.assertRaises(ConfigError) as ctx:
            live.candidate({"steering.lock_deg": 5})
        self.assertIn("steering.lock_deg", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx:
            live.candidate({"device.path": "/dev/input/event3"})
        self.assertIn("restart", str(ctx.exception))
        self.assertEqual(live.overrides, {"steering.lock_deg": 450})  # failed candidates leave no trace

    def test_cross_key_rules_still_apply(self):
        live = LiveConfig({**template_data(), "clutch": {"axis": ""}, "shifter": {"mode": "hpattern"}}, None)
        with self.assertRaises(ConfigError) as ctx:
            live.candidate({"shifter.require_clutch": True})
        self.assertIn("clutch", str(ctx.exception))


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.applied = []
        self.handler = ControlHandler(
            get_values=lambda: {"steering.lock_deg": 360.0},
            apply=self._apply,
            status=lambda: {"line": "gear 3 (sim)"},
        )

    def _apply(self, values):
        if values.get("steering.lock_deg") == 5:
            raise ConfigError("steering.lock_deg = 5 is outside 10.0..3600.0")
        if values.get("steering.deadzone_deg") == 89:
            raise ValueError("steering.deadzone_deg must be >= 0 and smaller than half the lock")
        self.applied.append(values)

    def test_get_set_status(self):
        self.assertEqual(self.handler.handle_line('{"cmd":"get"}'), {"ok": True, "values": {"steering.lock_deg": 360.0}})
        self.assertEqual(self.handler.handle_line(b'{"cmd":"set","values":{"steering.lock_deg":450}}'), {"ok": True})
        self.assertEqual(self.applied, [{"steering.lock_deg": 450}])
        self.assertEqual(self.handler.handle_line('{"cmd":"status"}')["status"]["line"], "gear 3 (sim)")

    def test_errors_are_replies_not_exceptions(self):
        cases = {
            '{"cmd":"set","values":{"steering.lock_deg":5}}': "outside",
            '{"cmd":"set","values":{"steering.deadzone_deg":89}}': "half the lock",
            '{"cmd":"set","values":{"output.name":"x"}}': "can't be changed live",
            '{"cmd":"set","values":{}}': "non-empty",
            '{"cmd":"set"}': "non-empty",
            '{"cmd":"reboot"}': "unknown cmd",
            '[1,2]': "JSON object",
            '{"cmd": ': "not valid JSON",
            b'\xff\xfe': "not valid JSON",
        }
        for line, fragment in cases.items():
            with self.subTest(line=line):
                reply = self.handler.handle_line(line)
                self.assertFalse(reply["ok"])
                self.assertIn(fragment, reply["error"])
        self.assertEqual(self.applied, [])


def _serve(server, stop, rounds=None):
    """A minimal stand-in for the bridge loop: select on the server's fds."""
    import select

    while not stop.is_set():
        fds = server.fds()
        readable, _, _ = select.select(fds, [], [], 0.02)
        for fd in readable:
            server.handle(fd)


class SocketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "wb.sock"
        self.values = {"steering.lock_deg": 360.0}

        def apply(values):
            parse_config(with_values(template_data(), values))  # real validation
            self.values.update(values)

        self.server = ControlServer(self.path, ControlHandler(lambda: dict(self.values), apply, lambda: {"line": "ok"}))
        self.assertTrue(self.server.open())
        self.stop = threading.Event()
        self.thread = threading.Thread(target=_serve, args=(self.server, self.stop), daemon=True)
        self.thread.start()

    def tearDown(self):
        self.stop.set()
        self.thread.join(1)
        self.server.close()
        self.tmp.cleanup()

    def test_round_trips_over_a_real_socket(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(request(self.path, {"cmd": "get"})["values"], {"steering.lock_deg": 360.0})
        self.assertEqual(request(self.path, {"cmd": "set", "values": {"steering.lock_deg": 540}}), {"ok": True})
        self.assertEqual(request(self.path, {"cmd": "get"})["values"]["steering.lock_deg"], 540)
        reply = request(self.path, {"cmd": "set", "values": {"ffb.feel.damping": 3}})
        self.assertFalse(reply["ok"])
        self.assertIn("ffb.feel.damping", reply["error"])

    def test_several_requests_on_one_connection_and_split_writes(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(self.path))
            sock.sendall(b'{"cmd":"st')
            sock.sendall(b'atus"}\n{"cmd":"get"}\n')
            data = b""
            while data.count(b"\n") < 2:
                data += sock.recv(4096)
        first, second = data.decode().splitlines()
        self.assertEqual(json.loads(first)["status"], {"line": "ok"})
        self.assertIn("values", json.loads(second))

    def test_oversized_request_is_rejected_and_dropped(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(self.path))
            try:
                sock.sendall(b"x" * (MAX_LINE + 10))
            except OSError:
                pass  # the server may hang up before everything is written
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        self.assertIn(b"longer than", data)

    def test_a_second_bridge_does_not_steal_the_socket(self):
        other = ControlServer(self.path, ControlHandler(dict, lambda v: None, dict))
        self.assertFalse(other.open())
        self.assertEqual(request(self.path, {"cmd": "status"})["status"], {"line": "ok"})


class SocketLifecycleTests(unittest.TestCase):
    def test_stale_socket_is_replaced_and_removed_on_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wb.sock"
            stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            stale.bind(str(path))
            stale.close()  # file left behind, nobody listening
            server = ControlServer(path, ControlHandler(dict, lambda v: None, dict))
            self.assertTrue(server.open())
            server.close()
            self.assertFalse(path.exists())

    def test_regular_file_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wb.sock"
            path.write_text("precious")
            self.assertFalse(ControlServer(path, ControlHandler(dict, lambda v: None, dict)).open())
            self.assertEqual(path.read_text(), "precious")

    def test_client_reports_missing_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BridgeUnavailable):
                request(Path(tmp) / "nobody.sock", {"cmd": "get"})
        with self.assertRaises(BridgeUnavailable):
            request(None, {"cmd": "get"})

    def test_socket_path_resolution(self):
        self.assertEqual(resolve_socket_path("", {"XDG_RUNTIME_DIR": "/run/user/1000"}), Path("/run/user/1000/wheelbridge.sock"))
        self.assertEqual(resolve_socket_path("/tmp/x.sock", {"XDG_RUNTIME_DIR": "/run/user/1000"}), Path("/tmp/x.sock"))
        self.assertEqual(resolve_socket_path("/tmp/x.sock", {"WHEELBRIDGE_SOCKET": "/tmp/y.sock"}), Path("/tmp/y.sock"))
        self.assertIsNone(resolve_socket_path("off", {}))
        self.assertTrue(str(resolve_socket_path("", {})).startswith("/tmp/wheelbridge-"))


class BridgeApplyTests(unittest.TestCase):
    """Bridge._apply_live / _status_payload with a synthetic translator and
    a fake wheel: the part of the control path that touches running state."""

    def make_bridge(self, data=None, ffb_caps=(codes.FF_CONSTANT, codes.FF_AUTOCENTER, codes.FF_GAIN)):
        from wheelbridge.bridge import Bridge
        from wheelbridge.translator import Translator, resolve_axes

        data = data or {**template_data(), "steering": {**template_data()["steering"], "range": [0, 32768, 65535]}}
        config = parse_config(data)
        bridge = Bridge(config, raw_data=data)
        bridge._translator = Translator(config, resolve_axes(config, {}, None))
        bridge._translator.feed("wheel", codes.EV_ABS, codes.ABS_X, 40000, 0.0)
        try:
            from tests.test_ffb import FakeWheel
            from wheelbridge.ffb import WheelForceOutput

            import evdev  # noqa: F401
            self.wheel = FakeWheel(set(ffb_caps))
            bridge._force = WheelForceOutput(self.wheel, config.ffb)
        except ImportError:
            bridge._force = None
        return bridge

    def test_apply_reaches_translator_force_and_mixer(self):
        bridge = self.make_bridge()
        bridge._apply_live({"steering.lock_deg": 540, "ffb.feel.damping": 0.55, "shifter.gears": 7})
        self.assertEqual(bridge._translator.steering_settings.lock_deg, 540)
        self.assertEqual(bridge._translator.shifter.settings.gears, 7)
        self.assertEqual(bridge.config.steering.lock_deg, 540)
        if bridge._force is not None:
            self.assertEqual(bridge._force.model.settings.damping, 0.55)
        self.assertEqual(bridge._get_values()["steering.lock_deg"], 540)
        self.assertEqual(bridge.live.overrides["shifter.gears"], 7)

    def test_rejected_change_leaves_everything(self):
        bridge = self.make_bridge()
        before = (bridge.config, bridge._translator.steering_settings)
        with self.assertRaises(ValueError):
            # Valid per key, but the dead zone is wider than half the lock.
            bridge._apply_live({"steering.lock_deg": 20, "steering.deadzone_deg": 15})
        with self.assertRaises(ConfigError):
            bridge._apply_live({"steering.anti_deadzone": 0.95})
        self.assertEqual((bridge.config, bridge._translator.steering_settings), before)
        self.assertEqual(bridge.live.overrides, {})

    def test_status_payload(self):
        bridge = self.make_bridge()
        status = bridge._status_payload()
        self.assertTrue(status["connected"])
        self.assertIn("steer", status["line"])
        self.assertIn("gear", status["telemetry"])
        self.assertIn("lx", status["pad"])
        bridge._translator = None
        self.assertEqual(bridge._status_payload()["connected"], False)

    def test_waiting_for_wheel_still_accepts_settings(self):
        bridge = self.make_bridge()
        bridge._translator, bridge._force = None, None
        bridge._apply_live({"steering.smoothing_ms": 20})
        self.assertEqual(bridge.config.steering.smoothing_ms, 20)

    def test_without_raw_data_live_changes_are_refused(self):
        from wheelbridge.bridge import Bridge

        bridge = Bridge(parse_config({}))
        with self.assertRaises(ConfigError):
            bridge._apply_live({"steering.lock_deg": 540})

    def test_enabling_ffb_needs_a_restart_if_it_started_off(self):
        data = template_data()
        data["ffb"] = {**data["ffb"], "enabled": False}
        from wheelbridge.bridge import Bridge

        bridge = Bridge(parse_config(data), raw_data=data)
        with self.assertRaises(ConfigError) as ctx:
            bridge._apply_live({"ffb.enabled": True})
        self.assertIn("restart", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
