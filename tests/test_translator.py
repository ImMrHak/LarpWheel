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

    def test_clutch_cuts_throttle(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "clutch_cuts_throttle": True}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # into 1st
        self.assertEqual(t.telemetry().gear, "1")
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored, clutch still in
        self.assertEqual(t.frame(0.0).rt, 0)            # drive disengaged: no pull
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)  # release the clutch
        self.assertEqual(t.frame(0.0).rt, 255)

    def test_gear_throttle_caps_low_gears(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "gear_throttle": [0.5, 1.0]}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        self.assertIn(t.frame(0.0).rt, (127, 128))      # half the engine in 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        self.assertEqual(t.frame(0.0).rt, 255)          # 2nd unlocks the rest

    def test_clutch_slip_eases_drive_in(self):
        cfg = {"clutch": {**BASE["clutch"], "threshold": 0.6, "slip": 0.2},
               "shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "clutch_cuts_throttle": True}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # into 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored
        self.assertEqual(t.frame(0.0).rt, 0)            # fully disengaged
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 127, 0.0)  # pedal half out: slipping
        rt = t.frame(0.0).rt
        self.assertGreater(rt, 0)                       # partial drive
        self.assertLess(rt, 255)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)  # released: full drive
        self.assertEqual(t.frame(0.0).rt, 255)

    def test_engine_brake_drags_less_in_higher_gears(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "engine_brake": 0.2}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 255, 0.0)  # throttle released
        lt1 = t.frame(0.0).lt
        self.assertAlmostEqual(lt1, 51, delta=2)        # 0.2 in 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        lt2 = t.frame(0.0).lt
        self.assertGreater(lt2, 0)
        self.assertLess(lt2, lt1)                       # 2nd drags less

    def test_neutral_revs_with_handbrake(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "neutral_handbrake": True}}}
        t = make(cfg)                                   # lever out = N
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored
        state = t.frame(0.0)
        self.assertEqual(t.telemetry().gear, "N")
        self.assertEqual(state.rt, 255)                 # engine revs: throttle passes
        self.assertIn("A", state.buttons)               # handbrake holds the car

    def test_clutch_held_in_gear_revs_with_handbrake(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"],
                                         "clutch_cuts_throttle": True, "neutral_handbrake": True,
                                         "gear_throttle": [0.35, 0.50, 0.65, 0.80, 0.90, 1.00]}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # into 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored
        state = t.frame(0.0)
        self.assertEqual(t.telemetry().gear, "1")
        self.assertEqual(state.rt, 255)                 # revs, no drive
        self.assertIn("A", state.buttons)               # handbrake held
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)  # release the clutch
        state = t.frame(0.0)
        self.assertNotIn("A", state.buttons)            # handbrake off
        self.assertEqual(state.rt, 89)                  # 1st gear cap 0.35

    def test_shift_and_grind_counters(self):
        t = make(SHIFTER)                               # require_clutch
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # no clutch: grind
        self.assertEqual(t.telemetry().grinds, 1)
        self.assertEqual(t.telemetry().shifts, 0)
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # engage 1
        self.assertEqual(t.telemetry().shifts, 1)
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)          # upshift to 2
        self.assertEqual(t.telemetry().shifts, 2)
        self.assertEqual(t.telemetry().grinds, 1)

    def test_neutral_handbrake_waits_out_a_shift(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"], "neutral_handbrake": True,
                                         "neutral_handbrake_delay_ms": 350}}}
        t = make(cfg)                                   # in N
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored
        state = t.frame(0.0)
        self.assertNotIn("A", state.buttons)            # not held yet
        self.assertEqual(state.rt, 0)                   # brief: drive cut, no rev
        state = t.frame(0.4)                            # dwell passed
        self.assertIn("A", state.buttons)               # handbrake holds
        self.assertEqual(state.rt, 255)                 # engine revs

    def test_shift_dip_does_not_grab_the_handbrake(self):
        cfg = {"shifter": {**SHIFTER["shifter"],
                           "behaviour": {**SHIFTER["shifter"]["behaviour"],
                                         "clutch_cuts_throttle": True, "neutral_handbrake": True,
                                         "neutral_handbrake_delay_ms": 350,
                                         "gear_throttle": [0.35, 0.50, 0.65, 0.80, 0.90, 1.00]}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)  # clutch out
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle
        t.frame(0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.05)   # dip the clutch
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.05)         # through N
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.05)         # into 2nd
        mid = t.frame(0.05)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.1)  # clutch out again
        after = t.frame(0.15)
        self.assertEqual(t.telemetry().gear, "2")
        self.assertNotIn("A", mid.buttons)              # no handbrake mid-shift
        self.assertNotIn("A", after.buttons)

    def test_overgear_stalls_from_rest(self):
        cfg = {"shifter": {**MANUAL["shifter"],
                           "behaviour": {"overgear_from": 3,
                                         "gear_throttle": [0.35, 0.50, 0.65, 0.80, 0.90, 1.00]}}}
        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)    # clutch in
        t.feed(W, codes.EV_KEY, GATE3, 1, 0.0)          # straight into 3rd
        self.assertEqual(t.telemetry().gear, "3")
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)    # throttle floored
        self.assertEqual(t.frame(0.0).rt, 0)            # high gear from rest: no pull

        t = make(cfg)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)          # 1st
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, 0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_Z, 0, 0.0)
        now = 0.0
        for _ in range(30):                             # 3 s rolling in 1st
            t.frame(now)
            now += 0.1
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, now)
        t.feed(W, codes.EV_KEY, GATE1, 0, now)
        t.feed(W, codes.EV_KEY, GATE3, 1, now)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 255, now)
        self.assertEqual(t.telemetry().gear, "3")
        self.assertEqual(t.frame(now + 0.01).rt, 166)   # rolling: 3rd pulls, capped 65%


GATE3 = 0x12E
PADDLE_UP, PADDLE_DOWN = codes.BTN_TOP2, codes.BTN_PINKIE
MANUAL = {
    "shifter": {
        "mode": "both",
        "require_clutch": True,
        "sequential_needs_clutch": True,
        "hpattern": {"gear1": "BTN_JOY12", "gear2": "BTN_JOY13", "gear3": "BTN_JOY14", "reverse": "BTN_TRIGGER_HAPPY3"},
        "sequential": {"up": "BTN_TOP2", "down": "BTN_PINKIE"},
        "actions": {"downshift": "brake_tap"},
    },
}


class ManualClutchTests(unittest.TestCase):
    """The shipped G29 setup: H-pattern and paddles both need the clutch."""

    def clutch(self, t, pressed, now=0.0):
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0 if pressed else 255, now)

    def kinds(self, t):
        return [(e.kind.value, e.from_gear, e.to_gear) for e in t.drain_shift_events()]

    def test_hpattern_grinds_without_clutch_engages_with_it(self):
        t = make(MANUAL)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.assertEqual(t.telemetry().gear, "N")
        self.assertEqual(self.kinds(t), [("grind", 0, 1)])
        self.clutch(t, True)  # lever still in gate 1: slots in
        self.assertEqual(t.telemetry().gear, "1")
        self.assertEqual(self.kinds(t), [("upshift", 0, 1)])

    def test_paddles_grind_without_clutch_and_stay_put(self):
        t = make(MANUAL)
        t.feed(W, codes.EV_KEY, PADDLE_UP, 1, 0.0)
        t.feed(W, codes.EV_KEY, PADDLE_UP, 0, 0.0)
        self.assertEqual(t.telemetry().gear, "N")
        self.assertEqual(self.kinds(t), [("grind", 0, 1)])
        self.clutch(t, True)  # a paddle is momentary: no late engage
        self.assertEqual(t.telemetry().gear, "N")
        t.feed(W, codes.EV_KEY, PADDLE_UP, 1, 0.0)
        self.assertEqual(t.telemetry().gear, "1")
        t.feed(W, codes.EV_KEY, PADDLE_UP, 0, 0.0)
        self.clutch(t, False)
        t.feed(W, codes.EV_KEY, PADDLE_DOWN, 1, 0.0)
        self.assertEqual(t.telemetry().gear, "1")
        self.assertEqual(self.kinds(t)[-1], ("grind", 1, 0))

    def test_hpattern_three_to_two_through_neutral_is_a_downshift(self):
        t = make(MANUAL)
        self.clutch(t, True)
        t.feed(W, codes.EV_KEY, GATE3, 1, 0.0)
        self.clutch(t, False)
        t.feed(W, codes.EV_KEY, GATE3, 0, 1.0)  # out of gear: N, no clutch needed
        self.assertEqual(t.telemetry().gear, "N")
        self.clutch(t, True, 1.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 1.0)
        self.assertEqual(t.telemetry().gear, "2")
        self.assertEqual(self.kinds(t)[-1], ("downshift", 3, 2))
        self.assertGreater(t.frame(1.0).lt, 0)  # the downshift brake tap fires

    def test_grind_while_in_gear_drops_to_neutral(self):
        t = make(MANUAL)
        self.clutch(t, True)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)
        self.clutch(t, False)
        t.feed(W, codes.EV_KEY, GATE1, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)
        self.assertEqual(t.telemetry().gear, "N")
        self.assertEqual(self.kinds(t)[-1], ("grind", 0, 2))


def frames_after_step(smoothing_ms, times):
    t = make({"steering": {"smoothing_ms": smoothing_ms}})
    t.feed(W, codes.EV_ABS, codes.ABS_X, 32768, 0.0)
    t.frame(0.0)
    raw_90_right = 32768 + round((65535 - 32768) * 90 / 450)  # half of the 360° lock
    t.feed(W, codes.EV_ABS, codes.ABS_X, raw_90_right, 0.0)
    return t, [t.frame(now).lx for now in times]


class SmoothingTests(unittest.TestCase):
    def test_zero_is_pass_through(self):
        _t, values = frames_after_step(0, [0.0])
        self.assertAlmostEqual(values[0], STICK_MAX // 2, delta=40)

    def test_step_response_is_a_monotonic_exponential(self):
        times = [i * 0.002 for i in range(1, 90)]  # settling to < 1 count takes ~11 tau
        t, values = frames_after_step(12, times)
        target = STICK_MAX // 2
        self.assertEqual(values, sorted(values))  # monotonic, no overshoot
        self.assertLessEqual(values[-1], target + 40)
        at_tau = values[5]  # t = 12 ms
        self.assertAlmostEqual(at_tau / target, 1 - 2.718281828 ** -1, delta=0.02)
        self.assertAlmostEqual(values[-1], target, delta=40)
        self.assertIsNone(t.next_deadline())  # settled: no more frames needed

    def test_loop_is_asked_for_frames_until_settled(self):
        t = make({"steering": {"smoothing_ms": 12}})
        t.feed(W, codes.EV_ABS, codes.ABS_X, 32768, 0.0)
        t.frame(0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_X, 40000, 0.0)
        t.frame(0.001)
        self.assertAlmostEqual(t.next_deadline(), 0.005)

    def test_smoothing_keeps_the_anti_deadzone_edge_crisp(self):
        # Filtering before shaping: one frame after leaving centre the stick
        # already sits at the anti-dead-zone, not somewhere inside the game's.
        t = make({"steering": {"smoothing_ms": 12, "anti_deadzone": 0.18}})
        t.feed(W, codes.EV_ABS, codes.ABS_X, 32768, 0.0)
        t.frame(0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_X, 32768 + 2000, 0.0)
        self.assertGreaterEqual(t.frame(0.002).lx, round(0.18 * STICK_MAX))

    def test_lost_axis_resets_the_filter(self):
        t = make({"steering": {"smoothing_ms": 50}})
        t.feed(W, codes.EV_ABS, codes.ABS_X, 0, 0.0)
        t.frame(0.0)
        t.release_role(W, 0.0)
        self.assertEqual(t.frame(0.001).lx, 0)
        t.feed(W, codes.EV_ABS, codes.ABS_X, 65535, 1.0)
        self.assertEqual(t.frame(1.0).lx, STICK_MAX)  # starts fresh, not from the old left lock


class FfbPositionTests(unittest.TestCase):
    def test_device_direction_without_shaping(self):
        t = make({"steering": {"anti_deadzone": 0.2, "deadzone_deg": 5}})
        self.assertIsNone(t.ffb_position())
        t.feed(W, codes.EV_ABS, codes.ABS_X, 32768 + round((65535 - 32768) * 45 / 450), 0.0)
        self.assertAlmostEqual(t.ffb_position(), 0.25, places=3)  # 45° of a 180° half lock
        t.feed(W, codes.EV_ABS, codes.ABS_X, 0, 0.0)
        self.assertEqual(t.ffb_position(), -1.0)  # clamped past the lock

    def test_invert_does_not_flip_the_force_axis(self):
        t = make({"steering": {"invert": True}})
        t.feed(W, codes.EV_ABS, codes.ABS_X, 65535, 0.0)
        self.assertEqual(t.ffb_position(), 1.0)
        self.assertEqual(t.frame(0.0).lx, STICK_MIN)


class ReconfigureTests(unittest.TestCase):
    def reconfigured(self, t, overrides, now=1.0):
        from wheelbridge.control import with_values

        data = with_values({k: dict(v) for k, v in BASE.items()}, overrides)
        config = parse_config(data)
        t.reconfigure(config, resolve_axes(config, {}, None), now)

    def test_lock_change_applies_without_losing_state(self):
        t = make({**MANUAL, "buttons": {"BTN_TRIGGER": "A"}})
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE2, 1, 0.0)
        t.feed(W, codes.EV_KEY, codes.BTN_TRIGGER, 1, 0.0)
        raw_90 = 32768 + round((65535 - 32768) * 90 / 450)
        t.feed(W, codes.EV_ABS, codes.ABS_X, raw_90, 0.0)
        self.assertAlmostEqual(t.frame(0.0).lx, STICK_MAX // 2, delta=40)
        self.reconfigured(t, {**{f"shifter.{k}": v for k, v in MANUAL["shifter"].items() if k not in ("hpattern", "sequential", "actions")},
                              "shifter.hpattern.gear2": "BTN_JOY13", "buttons.BTN_TRIGGER": "A",
                              "steering.lock_deg": 180})
        state = t.frame(1.0)
        self.assertAlmostEqual(state.lx, STICK_MAX, delta=4)  # 90° is now full lock
        self.assertEqual(state.buttons, {"A"})  # still held
        self.assertEqual(t.telemetry().gear, "2")  # gear kept

    def test_fewer_gears_or_no_shifter_drops_to_neutral(self):
        t = make(MANUAL)
        t.feed(W, codes.EV_ABS, codes.ABS_Y, 0, 0.0)
        t.feed(W, codes.EV_KEY, GATE3, 1, 0.0)
        self.reconfigured(t, {"shifter.mode": "none"})
        self.assertEqual(t.telemetry().gear, "N")
        self.assertFalse(t.telemetry().shifter_active)

    def test_clutch_rule_dropped_while_lever_waits_in_gate(self):
        t = make(MANUAL)
        t.feed(W, codes.EV_KEY, GATE1, 1, 0.0)  # grinds
        self.assertEqual(t.telemetry().gear, "N")
        self.reconfigured(t, {"shifter.mode": "hpattern", "shifter.gears": 6,
                              "shifter.hpattern.gear1": "BTN_JOY12", "shifter.require_clutch": False})
        self.assertEqual(t.telemetry().gear, "1")

    def test_smoothing_change_is_live(self):
        t = make()
        t.feed(W, codes.EV_ABS, codes.ABS_X, 32768, 0.0)
        t.frame(0.0)
        self.reconfigured(t, {"steering.smoothing_ms": 30}, now=0.0)
        t.feed(W, codes.EV_ABS, codes.ABS_X, 65535, 0.0)
        self.assertLess(t.frame(0.005).lx, STICK_MAX // 2)

    def test_invalid_steering_combo_leaves_translator_untouched(self):
        t = make()
        before = t.steering_settings
        with self.assertRaises(ValueError):
            self.reconfigured(t, {"steering.lock_deg": 20, "steering.deadzone_deg": 15})
        self.assertIs(t.steering_settings, before)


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
