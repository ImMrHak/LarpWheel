import unittest

from wheelbridge.mapping import (
    STICK_MAX,
    STICK_MIN,
    CenteredRange,
    Curve,
    PedalRange,
    PedalSettings,
    SteeringSettings,
    apply_anti_deadzone,
    apply_centered_deadzone,
    apply_curve,
    apply_pedal_window,
    expand_target,
    normalize_centered,
    normalize_pedal,
    pedal_to_unit,
    steering_angle_deg,
    steering_to_stick,
    to_stick,
    to_trigger,
)

G29 = CenteredRange(0, 32768, 65535)


class NormalizeTests(unittest.TestCase):
    def test_centre_and_ends(self):
        self.assertEqual(normalize_centered(32768, G29), 0.0)
        self.assertEqual(normalize_centered(0, G29), -1.0)
        self.assertEqual(normalize_centered(65535, G29), 1.0)

    def test_off_centre_middle_scales_each_half(self):
        rng = CenteredRange(0, 400, 1000)  # centre is not the arithmetic mid
        self.assertEqual(normalize_centered(400, rng), 0.0)
        self.assertAlmostEqual(normalize_centered(200, rng), -0.5)
        self.assertAlmostEqual(normalize_centered(700, rng), 0.5)

    def test_out_of_range_raw_is_clamped(self):
        self.assertEqual(normalize_centered(-50, G29), -1.0)
        self.assertEqual(normalize_centered(70000, G29), 1.0)

    def test_inverted_pedal(self):
        rng = PedalRange(rest=255, full=0)
        self.assertEqual(normalize_pedal(255, rng), 0.0)
        self.assertEqual(normalize_pedal(0, rng), 1.0)
        self.assertAlmostEqual(normalize_pedal(51, rng), 0.8)

    def test_pedal_past_rest_reads_zero(self):
        self.assertEqual(normalize_pedal(-5, PedalRange(0, 1023)), 0.0)

    def test_invalid_ranges(self):
        with self.assertRaises(ValueError):
            CenteredRange(10, 5, 10)
        with self.assertRaises(ValueError):
            CenteredRange(10, 10, 10)
        with self.assertRaises(ValueError):
            PedalRange(3, 3)


class ShapingTests(unittest.TestCase):
    def test_deadzone_is_continuous_at_its_edge(self):
        self.assertEqual(apply_centered_deadzone(0.1, 0.1), 0.0)
        self.assertAlmostEqual(apply_centered_deadzone(0.1001, 0.1), 0.0001 / 0.9, places=6)
        self.assertEqual(apply_centered_deadzone(1.0, 0.1), 1.0)
        self.assertEqual(apply_centered_deadzone(-1.0, 0.1), -1.0)
        self.assertAlmostEqual(apply_centered_deadzone(-0.55, 0.1), -0.5)

    def test_pedal_window(self):
        self.assertEqual(apply_pedal_window(0.02, 0.03, 0.97), 0.0)
        self.assertEqual(apply_pedal_window(0.98, 0.03, 0.97), 1.0)
        self.assertAlmostEqual(apply_pedal_window(0.5, 0.0, 0.5), 1.0)
        self.assertAlmostEqual(apply_pedal_window(0.5, 0.25, 0.75), 0.5)
        with self.assertRaises(ValueError):
            apply_pedal_window(0.5, 0.6, 0.5)

    def test_gamma_preserves_sign_and_ends(self):
        curve = Curve("gamma", 2.0)
        self.assertAlmostEqual(apply_curve(0.5, curve), 0.25)
        self.assertAlmostEqual(apply_curve(-0.5, curve), -0.25)
        self.assertEqual(apply_curve(1.0, curve), 1.0)
        self.assertEqual(apply_curve(0.0, curve), 0.0)

    def test_linear_ignores_gamma(self):
        self.assertEqual(apply_curve(0.3, Curve("linear", 3.0)), 0.3)

    def test_bad_curve(self):
        with self.assertRaises(ValueError):
            Curve("cubic")
        with self.assertRaises(ValueError):
            Curve("gamma", 0.0)

    def test_anti_deadzone(self):
        self.assertEqual(apply_anti_deadzone(0.0, 0.24), 0.0)
        self.assertAlmostEqual(apply_anti_deadzone(0.001, 0.24), 0.24 + 0.76 * 0.001)
        self.assertAlmostEqual(apply_anti_deadzone(-1.0, 0.24), -1.0)
        self.assertAlmostEqual(apply_anti_deadzone(0.5, 0.0), 0.5)


class WireUnitsTests(unittest.TestCase):
    def test_stick_extremes_and_zero(self):
        self.assertEqual(to_stick(0.0), 0)
        self.assertEqual(to_stick(1.0), STICK_MAX)
        self.assertEqual(to_stick(-1.0), STICK_MIN)
        self.assertEqual(to_stick(2.0), STICK_MAX)
        self.assertEqual(to_stick(-7.0), STICK_MIN)

    def test_stick_is_symmetric_per_half(self):
        self.assertEqual(to_stick(0.5), 16384)  # round(16383.5) banker's -> 16384
        self.assertEqual(to_stick(-0.5), -16384)

    def test_trigger(self):
        self.assertEqual(to_trigger(0.0), 0)
        self.assertEqual(to_trigger(1.0), 255)
        self.assertEqual(to_trigger(1.5), 255)
        self.assertEqual(to_trigger(-0.2), 0)
        self.assertEqual(to_trigger(0.5), 128)


class SteeringTests(unittest.TestCase):
    def raw_at(self, degrees, rotation=900.0):
        half = rotation / 2
        if degrees >= 0:
            return 32768 + round((65535 - 32768) * degrees / half)
        return 32768 + round(32768 * degrees / half)

    def test_angle(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=360)
        self.assertAlmostEqual(steering_angle_deg(65535, G29, settings), 450.0)
        self.assertAlmostEqual(steering_angle_deg(0, G29, settings), -450.0)

    def test_lock_sets_full_stick_point(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=360)
        self.assertEqual(steering_to_stick(self.raw_at(180), G29, settings), STICK_MAX)
        self.assertEqual(steering_to_stick(self.raw_at(-180), G29, settings), STICK_MIN)
        self.assertAlmostEqual(steering_to_stick(self.raw_at(90), G29, settings), 16384, delta=40)
        self.assertEqual(steering_to_stick(self.raw_at(300), G29, settings), STICK_MAX)

    def test_lock_equal_to_rotation_uses_whole_wheel(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=900)
        self.assertAlmostEqual(steering_to_stick(self.raw_at(225), G29, settings), 16384, delta=40)

    def test_invert(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=360, invert=True)
        self.assertEqual(steering_to_stick(self.raw_at(-180), G29, settings), STICK_MAX)

    def test_deadzone_in_degrees(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=360, deadzone_deg=2.0)
        self.assertEqual(steering_to_stick(self.raw_at(1.9), G29, settings), 0)
        self.assertGreater(steering_to_stick(self.raw_at(3.0), G29, settings), 0)
        self.assertEqual(steering_to_stick(self.raw_at(180), G29, settings), STICK_MAX)

    def test_gamma_softens_centre(self):
        linear = SteeringSettings(rotation_deg=900, lock_deg=360)
        soft = SteeringSettings(rotation_deg=900, lock_deg=360, curve=Curve("gamma", 2.0))
        raw = self.raw_at(45)
        self.assertLess(steering_to_stick(raw, G29, soft), steering_to_stick(raw, G29, linear))

    def test_anti_deadzone_lifts_small_angles_past_game_dead_zone(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=360, anti_deadzone=0.24)
        small = steering_to_stick(self.raw_at(1.0), G29, settings)
        self.assertGreater(small / STICK_MAX, 0.24)
        self.assertEqual(steering_to_stick(32768, G29, settings), 0)

    def test_monotonic_over_full_sweep(self):
        settings = SteeringSettings(rotation_deg=900, lock_deg=540, deadzone_deg=1.0, curve=Curve("gamma", 1.5))
        values = [steering_to_stick(raw, G29, settings) for raw in range(0, 65536, 97)]
        self.assertEqual(values, sorted(values))

    def test_settings_validation(self):
        with self.assertRaises(ValueError):
            SteeringSettings(rotation_deg=900, lock_deg=1000)
        with self.assertRaises(ValueError):
            SteeringSettings(rotation_deg=900, lock_deg=360, deadzone_deg=180)


class PedalTests(unittest.TestCase):
    def test_full_pipeline(self):
        settings = PedalSettings(deadzone=0.05, saturation=0.95, curve=Curve("gamma", 2.0))
        rng = PedalRange(255, 0)
        self.assertEqual(pedal_to_unit(250, rng, settings), 0.0)  # 2% < deadzone
        self.assertEqual(pedal_to_unit(5, rng, settings), 1.0)  # 98% > saturation
        self.assertAlmostEqual(pedal_to_unit(127.5, rng, settings), 0.25, places=3)


class TargetTests(unittest.TestCase):
    def test_larp_driving_semantics(self):
        self.assertEqual(expand_target("handbrake"), ("A",))
        self.assertEqual(expand_target("HORN"), ("L3",))
        self.assertEqual(expand_target("look_behind"), ("R3",))
        self.assertEqual(expand_target("RADIO"), ("DPAD_LEFT",))
        self.assertEqual(expand_target("LARP_MENU"), ("BACK", "START"))

    def test_primitives(self):
        self.assertEqual(expand_target("rb"), ("RB",))
        self.assertEqual(expand_target("LEAN_FWD"), ("LEAN_FWD",))

    def test_unknown(self):
        with self.assertRaises(ValueError) as ctx:
            expand_target("NITRO")
        self.assertIn("HANDBRAKE", str(ctx.exception))


class LowPassTests(unittest.TestCase):
    def test_zero_tau_passes_through(self):
        from wheelbridge.mapping import LowPass

        lp = LowPass(0.0)
        for i, value in enumerate([0.0, 1.0, -0.3, 0.7]):
            self.assertEqual(lp.update(value, i * 0.001), value)

    def test_exact_for_any_step_size(self):
        from wheelbridge.mapping import LowPass
        import math as _math

        coarse, fine = LowPass(10.0), LowPass(10.0)
        coarse.update(0.0, 0.0)
        fine.update(0.0, 0.0)
        coarse.update(1.0, 0.008)
        for i in range(1, 9):
            fine.update(1.0, i * 0.001)
        self.assertAlmostEqual(coarse.value, fine.value, places=9)
        self.assertAlmostEqual(coarse.value, 1 - _math.exp(-0.8), places=9)

    def test_first_sample_and_reset_adopt_the_value(self):
        from wheelbridge.mapping import LowPass

        lp = LowPass(50.0)
        self.assertEqual(lp.update(0.6, 3.0), 0.6)
        lp.reset()
        self.assertEqual(lp.update(-0.2, 4.0), -0.2)

    def test_settles_exactly(self):
        from wheelbridge.mapping import LowPass

        lp = LowPass(5.0)
        lp.update(0.0, 0.0)
        lp.update(0.5, 0.2)  # 40 time constants
        self.assertEqual(lp.value, 0.5)
        self.assertTrue(lp.settled(0.5))
        self.assertEqual(lp.update(0.5, 0.2), 0.5)  # dt = 0: no change, no division


if __name__ == "__main__":
    unittest.main()
