import unittest

from wheelbridge.shifter import (
    NEUTRAL,
    REVERSE,
    Action,
    ShiftActions,
    ShifterMode,
    ShifterModel,
    ShifterSettings,
    ShiftKind,
    gear_label,
)

W = "wheel"
G1, G2, G3, GR = (W, 300), (W, 301), (W, 302), (W, 706)
UP, DOWN = (W, 292), (W, 293)


def model(mode=ShifterMode.BOTH, **kwargs):
    defaults = dict(
        mode=mode,
        gears=6,
        hpattern_gates={G1: 1, G2: 2, G3: 3, GR: REVERSE},
        sequential_up=frozenset({UP}),
        sequential_down=frozenset({DOWN}),
    )
    defaults.update(kwargs)
    return ShifterModel(ShifterSettings(**defaults))


def kinds(events):
    return [e.kind for e in events]


class HPatternTests(unittest.TestCase):
    def test_gate_engages_and_release_is_neutral(self):
        m = model()
        self.assertEqual(kinds(m.on_key(G1, True)), [ShiftKind.UPSHIFT])
        self.assertEqual(m.gear, 1)
        self.assertEqual(kinds(m.on_key(G1, False)), [ShiftKind.NEUTRAL])
        self.assertEqual(m.gear, NEUTRAL)

    def test_downshift_through_neutral_is_a_downshift(self):
        m = model()
        m.on_key(G3, True)
        m.on_key(G3, False)
        events = m.on_key(G2, True)
        self.assertEqual(kinds(events), [ShiftKind.DOWNSHIFT])
        self.assertEqual((events[0].from_gear, events[0].to_gear), (3, 2))

    def test_back_into_same_gear_is_engage(self):
        m = model()
        m.on_key(G2, True)
        m.on_key(G2, False)
        self.assertEqual(kinds(m.on_key(G2, True)), [ShiftKind.ENGAGE])

    def test_reverse(self):
        m = model()
        self.assertEqual(kinds(m.on_key(GR, True)), [ShiftKind.REVERSE])
        self.assertEqual(gear_label(m.gear), "R")
        m.on_key(GR, False)
        self.assertEqual(kinds(m.on_key(G1, True)), [ShiftKind.UPSHIFT])

    def test_overlapping_gate_switches_settle_on_held_gate(self):
        m = model()
        m.on_key(G1, True)
        m.on_key(G2, True)  # fast throw: 2 closes before 1 opens
        self.assertEqual(m.gear, 2)
        self.assertEqual(m.on_key(G1, False), [])  # still in 2
        self.assertEqual(m.gear, 2)


class ClutchGateTests(unittest.TestCase):
    def test_grind_without_clutch_then_engage_on_clutch(self):
        m = model(require_clutch=True)
        events = m.on_key(G1, True)
        self.assertEqual(kinds(events), [ShiftKind.GRIND])
        self.assertEqual(m.gear, NEUTRAL)
        events = m.set_clutch(True)
        self.assertEqual(kinds(events), [ShiftKind.UPSHIFT])
        self.assertEqual(m.gear, 1)

    def test_grind_out_of_gear_goes_to_neutral(self):
        m = model(require_clutch=True)
        m.set_clutch(True)
        m.on_key(G2, True)
        m.set_clutch(False)
        m.on_key(G2, False)
        self.assertEqual(m.gear, NEUTRAL)  # leaving a gate never needs the clutch
        events = m.on_key(G3, True)
        self.assertEqual(kinds(events), [ShiftKind.GRIND])
        self.assertEqual(m.gear, NEUTRAL)

    def test_leaving_blocked_gate_cancels_pending_engage(self):
        m = model(require_clutch=True)
        m.on_key(G1, True)
        m.on_key(G1, False)
        self.assertEqual(m.set_clutch(True), [])
        self.assertEqual(m.gear, NEUTRAL)

    def test_with_clutch_held_shifts_are_clean(self):
        m = model(require_clutch=True)
        m.set_clutch(True)
        self.assertEqual(kinds(m.on_key(G1, True)), [ShiftKind.UPSHIFT])

    def test_paddles_ignore_clutch_by_default(self):
        m = model(require_clutch=True)
        self.assertEqual(kinds(m.on_key(UP, True)), [ShiftKind.UPSHIFT])

    def test_paddles_can_need_clutch(self):
        m = model(require_clutch=True, sequential_needs_clutch=True)
        self.assertEqual(kinds(m.on_key(UP, True)), [ShiftKind.GRIND])
        self.assertEqual(m.gear, NEUTRAL)
        m.set_clutch(True)
        self.assertEqual(kinds(m.on_key(UP, True)), [ShiftKind.UPSHIFT])


class SequentialTests(unittest.TestCase):
    def test_up_to_top_and_stop(self):
        m = model(mode=ShifterMode.SEQUENTIAL, gears=3)
        for expected in (1, 2, 3, 3):
            m.on_key(UP, True)
            m.on_key(UP, False)
            self.assertEqual(m.gear, expected)

    def test_down_into_reverse(self):
        m = model(mode=ShifterMode.SEQUENTIAL)
        m.on_key(UP, True)
        self.assertEqual(kinds(m.on_key(DOWN, True)), [ShiftKind.NEUTRAL])
        self.assertEqual(kinds(m.on_key(DOWN, True)), [ShiftKind.REVERSE])
        self.assertEqual(m.on_key(DOWN, True), [])  # R is the bottom

    def test_no_reverse_when_disabled(self):
        m = model(mode=ShifterMode.SEQUENTIAL, sequential_reverse=False)
        self.assertEqual(m.on_key(DOWN, True), [])
        self.assertEqual(m.gear, NEUTRAL)

    def test_release_does_nothing(self):
        m = model(mode=ShifterMode.SEQUENTIAL)
        self.assertEqual(m.on_key(UP, False), [])

    def test_hpattern_keys_ignored_in_sequential_mode(self):
        m = model(mode=ShifterMode.SEQUENTIAL)
        self.assertEqual(m.on_key(G3, True), [])
        self.assertFalse(m.settings.owns_key(G3))
        self.assertTrue(m.settings.owns_key(UP))


class SettingsAndActionTests(unittest.TestCase):
    def test_gate_outside_gear_count(self):
        with self.assertRaises(ValueError):
            ShifterSettings(gears=4, hpattern_gates={G1: 5})

    def test_action_parse(self):
        self.assertEqual(Action.parse("none").kind, "none")
        self.assertEqual(Action.parse(" brake_tap ").kind, "brake_tap")
        tap = Action.parse("tap:HANDBRAKE")
        self.assertEqual((tap.kind, tap.targets), ("tap", ("A",)))
        with self.assertRaises(ValueError):
            Action.parse("rev_match")
        with self.assertRaises(ValueError):
            Action.parse("tap:NOPE")

    def test_action_table_default_is_none(self):
        actions = ShiftActions()
        self.assertEqual(actions.action_for(ShiftKind.UPSHIFT).kind, "none")

    def test_action_validation(self):
        with self.assertRaises(ValueError):
            ShiftActions(brake_tap_strength=0.0)


if __name__ == "__main__":
    unittest.main()
