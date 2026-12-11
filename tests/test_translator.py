"""End-to-end mapping with synthetic evdev events through the Translator."""

import unittest

from wheelbridge import codes
from wheelbridge.config import parse_config
from wheelbridge.mapping import STICK_MAX, STICK_MIN, CenteredRange, PedalRange
from wheelbridge.translator import (
    AxisInfo,
    Translator,
    resolve_axes,
    resolve_pedal_range,
    resolve_steering_range,
)

W = "wheel"
GATE1, GATE2, GATE_R = 0x12C, 0x12D, codes.BTN_TRIGGER_HAPPY1 + 2

BASE = {
    "calibration": {"file": ""},
    "steering": {"rotation_deg": 900, "lock_deg": 360, "range": [0, 32768, 65535]},
    "throttle": {"axis": "ABS_Z", "deadzone": 0.0, "saturation": 1.0, "range": [255, 0]},
    "brake": {"axis": "ABS_RZ", "deadzone": 0.0, "saturation": 1.0, "range": [255, 0]},
    "clutch": {"axis": "ABS_Y", "deadzone": 0.0, "saturation": 1.0, "range": [255, 0], "threshold": 0.5},
}


def make(extra=None):
    data = {k: dict(v) for k, v in BASE.items()}
    for section, values in (extra or {}).items():
        data.setdefault(section, {}).update(values)
    config = parse_config(data)
    t = Translator(config, resolve_axes(config, {}, None))
    for code in (codes.ABS_Z, codes.ABS_RZ, codes.ABS_Y):
        t.feed(W, codes.EV_ABS, code, 255, 0.0)
    return t


class SteeringAndPedalTests(unittest.TestCase):
    def test_no_events_is_neutral(self):
        config = parse_config({"calibration": {"file": ""}, "steering": {"range": [0, 50, 100]}})
        t = Translator(config, resolve_axes(config, {}, None))
        state = t.frame(0.0)
        self.assertEqual((state.lx, state.lt, state.rt, state.buttons), (0, 0, 0, frozenset()))

    def test_steering_and_pedals(self):
        t = make()
        t.feed(W, codes.EV_ABS, codes.ABS_X, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_RZ, 128, 0.0)
        state = t.frame(0.0)
        self.assertEqual(state.lx, STICK_MIN)
        self.assertEqual(state.rt, 255)
        self.assertIn(state.lt, (126, 127, 128))

    def test_unrelated_axes_ignored(self):
        t = make()
        t.feed(W, codes.EV_ABS, codes.ABS_RX, 999, 0.0)
        self.assertEqual(t.frame(0.0).rx, 0)

    def test_extra_device_role(self):
        t = make({"device": {"extra": [{"role": "pedals", "match": "x"}]}, "brake": {"axis": "pedals:ABS_Y"}})
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)  # wheel's ABS_Y is the clutch, not the brake
        self.assertEqual(t.frame(0.0).lt, 0)
        t.feed("pedals", codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        self.assertEqual(t.frame(0.0).lt, 255)


class ButtonTests(unittest.TestCase):
    def test_button_map_and_release(self):
        t = make({"buttons": {"BTN_TRIGGER": "HANDBRAKE", "BTN_THUMB": ["HORN", "LOOK_BEHIND"]}})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_THUMB, 1, 0.0)
        self.assertEqual(t.frame(0.0).buttons, {"A", "L3", "R3"})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 0, 0.0)
        self.assertEqual(t.frame(0.0).buttons, {"L3", "R3"})

    def test_two_wheel_buttons_same_target(self):
        t = make({"buttons": {"BTN_TRIGGER": "A", "BTN_THUMB": "A"}})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_THUMB, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 0, 0.0)
        self.assertEqual(t.frame(0.0).buttons, {"A"})

    def test_autorepeat_ignored(self):
        t = make({"buttons": {"BTN_TRIGGER": "A"}})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 2, 0.0)
        self.assertEqual(t.frame(0.0).buttons, frozenset())

    def test_hat_passthrough_and_dpad_target(self):
        t = make({"buttons": {"BTN_TRIGGER": "RADIO"}})
        t.feed(W, codes.EV_ABS, codes.ABS_HAT0Y, -1, 0.0)
        state = t.frame(0.0)
        self.assertEqual((state.hat_x, state.hat_y), (0, -1))
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        state = t.frame(0.0)
        self.assertEqual((state.hat_x, state.hat_y), (-1, -1))

    def test_hat_passthrough_off(self):
        t = make({"dpad": {"passthrough": False}})
        t.feed(W, codes.EV_ABS, codes.ABS_HAT0X, 1, 0.0)
        self.assertEqual(t.frame(0.0).hat_x, 0)

    def test_lean_and_look_targets(self):
        t = make({"buttons": {"BTN_TRIGGER": "LEAN_BACK", "BTN_THUMB": "LOOK_LEFT", "BTN_THUMB2": "LOOK_RIGHT"}})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_THUMB, 1, 0.0)
        state = t.frame(0.0)
        self.assertEqual((state.ly, state.rx), (STICK_MAX, STICK_MIN))
        t.feed(W, codes.EV_KEY, codes.BTN_THUMB2, 1, 0.0)
        self.assertEqual(t.frame(0.0).rx, 0)  # both directions cancel

    def test_clutch_button_mode(self):
        t = make({"clutch": {"mode": "button", "button": "HANDBRAKE"}})
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 200, 0.0)  # ~22%: under threshold
        self.assertEqual(t.frame(0.0).buttons, frozenset())
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 20, 0.0)
        self.assertEqual(t.frame(0.0).buttons, {"A"})

    def test_clutch_key_counts_as_clutch(self):
        t = make({"clutch": {"axis": "", "mode": "button", "button": "B", "keys": ["BTN_BASE"]}})
        t.feed(W, codes.EV_KEY, codes.BTN_BASE, 1, 0.0)
        self.assertEqual(t.frame(0.0).buttons, {"B"})


SHIFTER = {
    "shifter": {
        "mode": "hpattern",
        "require_clutch": True,
        "hpattern": {"gear1": "BTN_JOY12", "gear2": "BTN_JOY13", "reverse": "BTN_TRIGGER_HAPPY3"},
        "actions": {"downshift": "brake_tap", "upshift": "tap:LOOK_BEHIND", "grind": "tap:HORN"},
        "behaviour": {"brake_tap_ms": 100, "brake_tap_strength": 0.5, "tap_ms": 50},
    },
}


class ShifterPipelineTests(unittest.TestCase):
    def test_shift_pulses_and_deadlines(self):
        t = make(SHIFTER)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 1.0)  # clutch in
        t.feed(W, codes.EV_KEY, GATE2, 1, 1.0)
        self.assertEqual(t.telemetry().gear, "2")
        self.assertIn("R3", t.frame(1.0).buttons)  # upshift tap
        self.assertAlmostEqual(t.next_deadline(), 1.05)
        self.assertNotIn("R3", t.frame(1.06).buttons)
        self.assertIsNone(t.next_deadline())

        t.feed(W, codes.EV_KEY, GATE2, 0, 2.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 2.0)
        self.assertEqual(t.frame(2.0).lt, 128)  # brake tap 0.5
        self.assertEqual(t.frame(2.11).lt, 0)

    def test_brake_tap_never_lowers_real_brake(self):
        t = make(SHIFTER)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_RZ, 0, 0.0)  # brake floored
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.assertEqual(t.frame(0.0).lt, 255)

    def test_grind_without_clutch(self):
        t = make(SHIFTER)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.assertEqual(t.telemetry().gear, "N")
        self.assertIn("L3", t.frame(0.0).buttons)
        kinds = [e.kind.value for e in t.drain_shift_events()]
        self.assertEqual(kinds, ["grind"])
        self.assertEqual(t.drain_shift_events(), [])

    def test_shifter_keys_are_not_pad_buttons(self):
        t = make({**SHIFTER, "buttons": {"BTN_TRIGGER": "A"}})
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.assertNotIn("A", t.frame(5.0).buttons)

    def test_reverse_swaps_pedals(self):
        t = make(SHIFTER)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE_R, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        state = t.frame(1.0)
        self.assertEqual((state.lt, state.rt), (255, 0))

    def test_reverse_swap_can_be_disabled(self):
        cfg = {"shifter": {**SHIFTER["shifter"], "behaviour": {"reverse_swaps_pedals": False}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE_R, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        self.assertEqual(t.frame(1.0).rt, 255)

    def test_neutral_cuts_throttle(self):
        cfg = {"shifter": {**SHIFTER["shifter"], "behaviour": {"neutral_cuts_throttle": True}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        self.assertEqual(t.frame(0.0).rt, 0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.assertEqual(t.frame(1.0).rt, 255)

    def test_without_shifter_gear_never_matters(self):
        t = make({"shifter": {"behaviour": {"neutral_cuts_throttle": True}}})
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        self.assertEqual(t.frame(0.0).rt, 255)
        self.assertFalse(t.telemetry().shifter_active)


class ResyncTests(unittest.TestCase):
    def test_resync_releases_missing_keys_and_engages_held_gate(self):
        t = make({**SHIFTER, "buttons": {"BTN_TRIGGER": "A"}})
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        t.resync(W, {codes.ABS_X: 32768, codes.ABS_Y: 0}, {GATE1}, 0.0)
        self.assertNotIn("A", t.frame(1.0).buttons)
        self.assertEqual(t.telemetry().gear, "1")

    def test_release_role_neutralises(self):
        t = make({"buttons": {"BTN_TRIGGER": "A"}})
        t.feed(W, codes.EV_ABS, codes.ABS_X, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_HAT0X, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        t.release_role(W, 0.0)
        state = t.frame(0.0)
        self.assertEqual((state.lx, state.rt, state.hat_x, state.buttons), (0, 0, 0, frozenset()))


class RangeResolutionTests(unittest.TestCase):
    def test_steering_from_absinfo(self):
        self.assertEqual(resolve_steering_range(None, AxisInfo(0, 1023, 400)), CenteredRange(0, 511, 1023))

    def test_steering_configured_wins(self):
        rng = CenteredRange(1, 2, 3)
        self.assertIs(resolve_steering_range(rng, AxisInfo(0, 1023, 0)), rng)

    def test_steering_without_info_is_an_error(self):
        with self.assertRaises(ValueError):
            resolve_steering_range(None, None)

    def test_pedal_rest_guessed_from_current_value(self):
        self.assertEqual(resolve_pedal_range(None, AxisInfo(0, 255, 255)), PedalRange(255, 0))
        self.assertEqual(resolve_pedal_range(None, AxisInfo(0, 1023, 3)), PedalRange(0, 1023))
        self.assertIsNone(resolve_pedal_range(None, None))

    def test_rotation_precedence(self):
        config = parse_config({"calibration": {"file": ""}, "steering": {"range": [0, 5, 10]}})
        self.assertEqual(resolve_axes(config, {}, 1080).rotation_deg, 1080)
        self.assertEqual(resolve_axes(config, {}, None).rotation_deg, 900)
        config = parse_config({"calibration": {"file": ""}, "steering": {"range": [0, 5, 10], "rotation_deg": 540}})
        self.assertEqual(resolve_axes(config, {}, 1080).rotation_deg, 540)

    def test_lock_clamped_to_rotation(self):
        config = parse_config({"calibration": {"file": ""}, "steering": {"range": [0, 5, 10], "lock_deg": 1000, "rotation_deg": 270}})
        t = Translator(config, resolve_axes(config, {}, None))
        self.assertEqual(t.steering_settings.lock_deg, 270)


if __name__ == "__main__":
    unittest.main()
