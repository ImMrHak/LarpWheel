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
        self.assertEqual(config.actions.action_for(ShiftKind.DOWNSHIFT).kind, "brake_tap")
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
