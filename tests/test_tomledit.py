import tomllib
import unittest
from pathlib import Path

from wheelbridge.control import SETTINGS, effective_values
from wheelbridge.config import parse_config
from wheelbridge.tomledit import format_value, set_values

TEMPLATE = Path(__file__).resolve().parent.parent / "wheel.toml"

SAMPLE = """\
# top comment
[throttle]                  # -> RT
deadzone = 0.03             # ignore the first 3%
curve = "linear"

[brake]
deadzone = 0.03
saturation = 0.90           # load cells rarely reach the end

[[device.extra]]
deadzone = 1

[shifter]
gears = 6

[shifter.behaviour]
clunk_ms = 60
"""


class SetValuesTests(unittest.TestCase):
    def test_replaces_value_keeps_comment_and_spacing(self):
        out = set_values(SAMPLE, {"throttle.deadzone": 0.05})
        self.assertIn("deadzone = 0.05             # ignore the first 3%", out)
        self.assertIn("[brake]\ndeadzone = 0.03\n", out)  # same key in another table untouched
        self.assertIn("[[device.extra]]\ndeadzone = 1", out)  # array tables never matched
        self.assertIn("# top comment", out)

    def test_sub_table_is_not_its_parent(self):
        out = set_values(SAMPLE, {"shifter.behaviour.clunk_ms": 90, "shifter.gears": 7})
        data = tomllib.loads(out)
        self.assertEqual(data["shifter"], {"gears": 7, "behaviour": {"clunk_ms": 90}})

    def test_missing_key_inserted_into_its_table(self):
        out = set_values(SAMPLE, {"throttle.gamma": 1.4})
        lines = out.splitlines()
        self.assertEqual(lines[lines.index('curve = "linear"') + 1], "gamma = 1.4")
        self.assertEqual(tomllib.loads(out)["throttle"]["gamma"], 1.4)

    def test_missing_table_appended(self):
        out = set_values(SAMPLE, {"ffb.feel.damping": 0.5, "ffb.feel.constant_invert": True})
        data = tomllib.loads(out)
        self.assertEqual(data["ffb"]["feel"], {"damping": 0.5, "constant_invert": True})
        self.assertEqual(out.count("[ffb.feel]"), 1)

    def test_strings_and_booleans(self):
        out = set_values(SAMPLE, {"throttle.curve": "gamma", "brake.weird": 'a "quoted" # not a comment'})
        data = tomllib.loads(out)
        self.assertEqual(data["throttle"]["curve"], "gamma")
        self.assertEqual(data["brake"]["weird"], 'a "quoted" # not a comment')
        self.assertEqual(format_value(True), "true")

    def test_float_formatting(self):
        self.assertEqual(format_value(0.18000000000000002), "0.18")
        self.assertEqual(format_value(360.0), "360")
        self.assertEqual(format_value(12), "12")
        with self.assertRaises(ValueError):
            format_value(float("nan"))
        with self.assertRaises(ValueError):
            format_value([1])

    def test_template_round_trip_keeps_every_comment(self):
        text = TEMPLATE.read_text()
        config = parse_config(tomllib.loads(text))
        values = effective_values(config)
        changed = {s.key: (not values[s.key]) if s.kind == "bool" else values[s.key] for s in SETTINGS}
        changed["ffb.feel.damping"] = 0.45
        changed["steering.lock_deg"] = 450.0
        out = set_values(text, changed)
        new = effective_values(parse_config(tomllib.loads(out)))
        for setting in SETTINGS:
            self.assertEqual(new[setting.key], changed[setting.key], setting.key)
        comments = [line for line in text.splitlines() if line.lstrip().startswith("#")]
        for comment in comments:
            self.assertIn(comment, out)
        self.assertEqual(len(out.splitlines()), len(text.splitlines()))  # nothing inserted: all keys exist


if __name__ == "__main__":
    unittest.main()
