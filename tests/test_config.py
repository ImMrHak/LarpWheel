import copy
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from wheelbridge import codes
from wheelbridge.config import (
    ConfigError,
    apply_calibration,
    format_key,
    load_calibration,
    load_config,
    parse_config,
    parse_key,
    save_calibration,
)
from wheelbridge.shifter import REVERSE, ShifterMode, ShiftKind

TEMPLATE = Path(__file__).resolve().parent.parent / "wheel.toml"


def template_data():
    with TEMPLATE.open("rb") as handle:
        return tomllib.load(handle)


class TemplateTests(unittest.TestCase):
    def test_shipped_template_parses(self):
        config = parse_config(template_data(), source=TEMPLATE)
        self.assertEqual(config.steering.axis, ("wheel", codes.ABS_X))
        self.assertEqual(config.shifter.mode, ShifterMode.BOTH)
        self.assertEqual(config.shifter.hpattern_gates[("wheel", codes.BTN_TRIGGER_HAPPY1 + 2)], REVERSE)
        self.assertEqual(config.shifter.hpattern_gates[("wheel", 0x12C)], 1)
        self.assertEqual(config.buttons[("wheel", codes.BTN_TRIGGER)], ("A",))
        self.assertEqual(config.actions.action_for(ShiftKind.DOWNSHIFT).kind, "none")
        self.assertEqual((config.output.vendor, config.output.product), (0x045E, 0x028E))
        self.assertEqual(config.calibration_file, TEMPLATE.parent / "calibration.json")

    def test_empty_config_uses_defaults(self):
        config = parse_config({})
        self.assertEqual(config.shifter.mode, ShifterMode.NONE)
        self.assertEqual(config.throttle.axis, ("wheel", codes.ABS_Z))
        self.assertIsNone(config.clutch.pedal.axis)


class ErrorTests(unittest.TestCase):
    def assertConfigError(self, data, fragment):
        with self.assertRaises(ConfigError) as ctx:
            parse_config(data)
        self.assertIn(fragment, str(ctx.exception))

    def test_unknown_key_named(self):
        self.assertConfigError({"steering": {"deadzon": 1}}, "deadzon")

    def test_unknown_section(self):
        self.assertConfigError({"wheel": {}}, "wheel")

    def test_wrong_type(self):
        self.assertConfigError({"steering": {"invert": "yes"}}, "steering.invert")

    def test_out_of_range(self):
        self.assertConfigError({"throttle": {"deadzone": 2}}, "throttle.deadzone")

    def test_bad_code(self):
        self.assertConfigError({"steering": {"axis": "ABS_NOPE"}}, "steering.axis")

    def test_bad_target(self):
        self.assertConfigError({"buttons": {"BTN_TRIGGER": "TURBO"}}, "buttons.BTN_TRIGGER")

    def test_unknown_role(self):
        self.assertConfigError({"brake": {"axis": "pedals:ABS_Y"}}, "pedals")

    def test_extra_role_is_accepted(self):
        config = parse_config({
            "device": {"extra": [{"role": "pedals", "match": "Fanatec"}]},
            "brake": {"axis": "pedals:ABS_Y"},
        })
        self.assertEqual(config.brake.axis, ("pedals", codes.ABS_Y))
        self.assertEqual(config.roles, ("wheel", "pedals"))

    def test_require_clutch_needs_a_clutch(self):
        self.assertConfigError({"shifter": {"mode": "hpattern", "require_clutch": True}}, "clutch")

    def test_button_mode_needs_button(self):
        self.assertConfigError({"clutch": {"mode": "button"}}, "clutch.button")

    def test_shifter_key_cannot_also_be_a_button(self):
        self.assertConfigError(
            {"shifter": {"mode": "sequential", "sequential": {"up": "BTN_TOP2"}}, "buttons": {"BTN_TOP2": "A"}},
            "shifter input",
        )

    def test_bad_gate_name(self):
        self.assertConfigError({"shifter": {"hpattern": {"first": "BTN_JOY12"}}}, "first")

    def test_bad_action(self):
        self.assertConfigError({"shifter": {"actions": {"upshift": "blip"}}}, "shifter.actions.upshift")

    def test_steering_range_validation(self):
        self.assertConfigError({"steering": {"range": [10, 5, 1]}}, "steering.range")


class FeelAndManualKeyTests(unittest.TestCase):
    def test_shipped_template_is_a_weighted_manual_g29(self):
        config = parse_config(template_data(), source=TEMPLATE)
        self.assertEqual(config.steering.anti_deadzone, 0.22)
        self.assertFalse(config.actions.neutral_cuts_throttle)
        self.assertTrue(config.actions.neutral_handbrake)
        self.assertEqual(config.actions.neutral_handbrake_delay_ms, 400)
        self.assertEqual(config.actions.overgear_from, 3)
        self.assertTrue(config.actions.clutch_cuts_throttle)
        self.assertEqual(config.actions.engine_brake, 0.08)
        self.assertEqual(config.clutch.slip, 0.2)
        self.assertEqual(config.ffb.feel.weight_from_load, 0.5)
        self.assertEqual(len(config.actions.gear_throttle), 6)
        self.assertEqual(config.actions.gear_throttle[-1], 1.0)
        self.assertEqual(config.steering.smoothing_ms, 12)
        self.assertTrue(config.shifter.require_clutch)
        self.assertTrue(config.shifter.sequential_needs_clutch)
        self.assertEqual(config.clutch.pedal.axis, ("wheel", codes.ABS_Y))
        self.assertEqual(config.ffb.mode, "auto")
        self.assertGreater(config.ffb.feel.self_center, 0.0)
        self.assertGreater(config.actions.engage_clunk, 0.0)
        self.assertEqual(config.control.socket, "")
        # The shifter lives on the wheel's own device: no extra device needed.
        self.assertEqual(config.device.extra, ())
        self.assertTrue(all(role == "wheel" for role, _code in config.shifter.hpattern_gates))

    def test_defaults_without_a_file(self):
        config = parse_config({})
        self.assertEqual(config.steering.smoothing_ms, 0.0)
        self.assertEqual(config.ffb.feel.update_ms, 10)
        self.assertEqual(config.actions.clunk_ms, 60)

    def test_feel_keys_parse(self):
        config = parse_config({"ffb": {"mode": "constant", "feel": {
            "self_center": 0.6, "damping": 0.2, "friction": 0.0, "vibration_from_rumble": 0.5,
            "vibration_hz": 30, "constant_invert": True, "update_ms": 12, "deadband": 0.02}}})
        feel = config.ffb.feel
        self.assertEqual((feel.self_center, feel.vibration_hz, feel.constant_invert, feel.update_ms), (0.6, 30.0, True, 12))
        self.assertEqual(config.ffb.mode, "constant")

    def test_errors_name_the_exact_key(self):
        for data, key in (
            ({"ffb": {"feel": {"damping": 2}}}, "ffb.feel.damping"),
            ({"ffb": {"feel": {"vibration_hz": 0}}}, "ffb.feel.vibration_hz"),
            ({"ffb": {"feel": {"update_ms": 1}}}, "ffb.feel.update_ms"),
            ({"ffb": {"feel": {"update_ms": 10.5}}}, "ffb.feel.update_ms"),
            ({"ffb": {"feel": {"constant_invert": "yes"}}}, "ffb.feel.constant_invert"),
            ({"ffb": {"feel": {"dampnig": 0.1}}}, "dampnig"),
            ({"ffb": {"mode": "spring"}}, "ffb.mode"),
            ({"steering": {"smoothing_ms": -1}}, "steering.smoothing_ms"),
            ({"steering": {"smoothing_ms": 500}}, "steering.smoothing_ms"),
            ({"shifter": {"behaviour": {"engage_clunk": 1.5}}}, "shifter.behaviour.engage_clunk"),
            ({"shifter": {"behaviour": {"grind_clunk": -0.1}}}, "shifter.behaviour.grind_clunk"),
            ({"shifter": {"behaviour": {"clunk_ms": 0}}}, "shifter.behaviour.clunk_ms"),
            ({"shifter": {"behaviour": {"grind_ms": 5000}}}, "shifter.behaviour.grind_ms"),
            ({"control": {"socket": 5}}, "control.socket"),
            ({"control": {"sokcet": ""}}, "sokcet"),
        ):
            with self.subTest(key=key):
                with self.assertRaises(ConfigError) as ctx:
                    parse_config(data)
                self.assertIn(key, str(ctx.exception))

    def test_sequential_clutch_needs_a_clutch(self):
        with self.assertRaises(ConfigError) as ctx:
            parse_config({"shifter": {"mode": "sequential", "sequential_needs_clutch": True}})
        self.assertIn("sequential_needs_clutch", str(ctx.exception))


class KeyTests(unittest.TestCase):
    def test_parse_key_forms(self):
        self.assertEqual(parse_key("BTN_TRIGGER", "x"), ("wheel", 0x120))
        self.assertEqual(parse_key("shifter:0x12c", "x"), ("shifter", 0x12C))
        self.assertEqual(parse_key("BTN_JOY12", "x"), ("wheel", 0x12C))
        self.assertEqual(parse_key(704, "x"), ("wheel", 704))

    def test_format_round_trip(self):
        for key in [("wheel", 0x120), ("wheel", 0x12C), ("pedals", codes.BTN_TRIGGER_HAPPY1 + 3)]:
            self.assertEqual(parse_key(format_key(key), "x"), key)
        self.assertEqual(parse_key(format_key(("pedals", codes.ABS_RZ), codes.EV_ABS), "x"), ("pedals", codes.ABS_RZ))


class CalibrationTests(unittest.TestCase):
    CAL = {
        "steering": {"axis": "ABS_X", "min": 100, "mid": 32000, "max": 65000},
        "throttle": {"axis": "ABS_Y", "rest": 255, "full": 3},
        "brake": {"axis": "ABS_RZ", "rest": 250, "full": 10},
        "shifter": {"gates": {"1": "BTN_JOY12", "2": "BTN_JOY13", "R": "BTN_THUMB"}, "up": ["BTN_TOP2"]},
    }

    def test_overlay(self):
        config = parse_config(template_data(), source=TEMPLATE)
        result = apply_calibration(config, copy.deepcopy(self.CAL))
        self.assertEqual(result.steering.range.middle, 32000)
        self.assertEqual(result.throttle.axis, ("wheel", codes.ABS_Y))
        self.assertEqual(result.throttle.range.full, 3)
        self.assertEqual(result.shifter.hpattern_gates, {("wheel", 0x12C): 1, ("wheel", 0x12D): 2, ("wheel", 0x121): REVERSE})
        # BTN_THUMB became the reverse gate, so its [buttons] entry yields.
        self.assertNotIn(("wheel", 0x121), result.buttons)
        self.assertEqual(result.steering.lock_deg, config.steering.lock_deg)

    def test_round_trip_through_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "wheel.toml").write_text(TEMPLATE.read_text())
            save_calibration(root / "calibration.json", copy.deepcopy(self.CAL))
            loaded = load_calibration(root / "calibration.json")
            self.assertEqual(loaded["version"], 1)
            config = load_config(root / "wheel.toml")
            self.assertEqual(config.brake.range.rest, 250)
            self.assertFalse((root / "calibration.json.tmp").exists())

    def test_corrupt_calibration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calibration.json"
            path.write_text("{not json")
            with self.assertRaises(ConfigError):
                load_calibration(path)
            path.write_text(json.dumps({"version": 99}))
            with self.assertRaises(ConfigError):
                load_calibration(path)

    def test_bad_entry(self):
        config = parse_config({})
        with self.assertRaises(ConfigError):
            apply_calibration(config, {"steering": {"axis": "ABS_X", "min": 5}})

    def test_missing_config_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config(Path("/nonexistent/wheel.toml"))
        self.assertIn("not found", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
