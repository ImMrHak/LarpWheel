"""The synthesized constant-force feel, driven with a fake clock."""

import unittest

from wheelbridge.ffb_model import (
    DAMPING_FULL_SPEED,
    DIRECTION_POSITIVE_X,
    LEVEL_MAX,
    FeelSettings,
    ForceModel,
    Pulse,
    PulseKind,
    clunk_for_shift,
    constant_effect_params,
    pulse_force,
)

ONLY = dict(self_center=0.0, damping=0.0, friction=0.0, vibration_from_rumble=0.0)


def model(**overrides):
    return ForceModel(FeelSettings(**{**ONLY, **overrides}))


def run(m, positions, rumble=0.0, start=0.0):
    """Step once per tick through ``positions``; returns the forces."""
    out = []
    t = start
    for position in positions:
        out.append(m.step(position, rumble, t))
        t += m.settings.tick_s
    return out


class SpringTests(unittest.TestCase):
    def test_pushes_back_towards_centre_proportionally(self):
        m = model(self_center=0.4)
        self.assertAlmostEqual(m.step(0.5, 0.0, 0.0), -0.2)
        m = model(self_center=0.4)
        self.assertAlmostEqual(m.step(-1.0, 0.0, 0.0), 0.4)
        m = model(self_center=0.4)
        self.assertEqual(m.step(0.0, 0.0, 0.0), 0.0)

    def test_no_position_means_no_spring_and_no_velocity(self):
        m = model(self_center=1.0, damping=1.0)
        run(m, [0.0, 0.5])
        self.assertEqual(m.step(None, 0.0, 1.0), 0.0)
        self.assertEqual(m.velocity, 0.0)

    def test_weight_from_load_heavier_under_pedals(self):
        m = model(self_center=0.4, weight_from_load=0.5)
        self.assertAlmostEqual(m.step(0.5, 0.0, 0.0, load=0.0), -0.2)
        m = model(self_center=0.4, weight_from_load=0.5)
        self.assertAlmostEqual(m.step(0.5, 0.0, 0.0, load=1.0), -0.3)
        m = model(self_center=0.4, weight_from_load=0.5)
        self.assertAlmostEqual(m.step(-0.5, 0.0, 0.0, load=0.5), 0.25)


class DampingFrictionTests(unittest.TestCase):
    def test_damping_opposes_motion_both_ways(self):
        m = model(damping=0.5)
        right = run(m, [i * 0.01 for i in range(20)])  # 1 lock-width/s to the right
        self.assertLess(right[-1], 0.0)
        m = model(damping=0.5)
        left = run(m, [-i * 0.01 for i in range(20)])
        self.assertGreater(left[-1], 0.0)
        self.assertAlmostEqual(right[-1], -left[-1])

    def test_damping_scales_with_speed_and_saturates(self):
        slow = run(model(damping=0.5), [i * 0.005 for i in range(30)])[-1]
        fast = run(model(damping=0.5), [i * 0.02 for i in range(30)])[-1]
        self.assertLess(slow, 0.0)
        self.assertLess(fast, slow)  # faster = more resistance
        # Steady at 1 lock-width/s: damping * v / DAMPING_FULL_SPEED.
        self.assertAlmostEqual(slow * 2, -0.5 * 1.0 / DAMPING_FULL_SPEED, places=2)
        flying = run(model(damping=0.5), [i * 0.2 for i in range(30)])[-1]  # 20/s
        self.assertAlmostEqual(flying, -0.5, places=3)

    def test_velocity_filter_smooths_a_one_count_wobble(self):
        m = model(damping=1.0)
        forces = run(m, [0.0, 0.0001, 0.0, 0.0001, 0.0, 0.0001] * 5)
        self.assertLess(max(abs(f) for f in forces), 0.01)

    def test_friction_opposes_motion_and_fades_at_rest(self):
        m = model(friction=0.1)
        moving = run(m, [i * 0.01 for i in range(20)])[-1]
        self.assertAlmostEqual(moving, -0.1 * 0.9999, places=2)
        m = model(friction=0.1)
        still = run(m, [0.3] * 20)[-1]
        self.assertAlmostEqual(still, 0.0, places=6)

    def test_wheel_stops_model_goes_idle(self):
        m = model(damping=0.5)
        t = 0.0
        for i in range(10):
            m.step(i * 0.02, 0.0, t)
            t += 0.01
        self.assertTrue(m.active(t, 0.0, 0.18))
        for _ in range(60):
            m.step(0.18, 0.0, t)
            t += 0.01
        self.assertFalse(m.active(t, 0.0, 0.18))
        self.assertTrue(m.active(t, 0.0, 0.19))  # moved since the last tick
        self.assertTrue(m.active(t, 0.2, 0.18))  # rumbling


class VibrationTests(unittest.TestCase):
    def test_square_wave_from_rumble_level(self):
        m = model(vibration_from_rumble=0.5, vibration_hz=50, update_ms=10)
        self.assertEqual(m.settings.vibration_half_ticks, 1)
        forces = run(m, [0.0] * 6, rumble=0.8)
        self.assertEqual([round(f, 6) for f in forces], [-0.4, 0.4, -0.4, 0.4, -0.4, 0.4])

    def test_frequency_snaps_to_tick(self):
        s = FeelSettings(vibration_hz=45, update_ms=10)
        self.assertEqual(s.vibration_half_ticks, 1)
        self.assertAlmostEqual(s.effective_vibration_hz, 50.0)
        s = FeelSettings(vibration_hz=25, update_ms=10)
        self.assertEqual(s.vibration_half_ticks, 2)
        forces = run(ForceModel(FeelSettings(**{**ONLY, "vibration_from_rumble": 1.0, "vibration_hz": 25})), [0.0] * 8, 1.0)
        signs = [f > 0 for f in forces]
        self.assertEqual(signs, [True, False, False, True, True, False, False, True])  # 2 ticks per half wave

    def test_no_rumble_no_vibration_and_scale_zero_off(self):
        self.assertEqual(run(model(vibration_from_rumble=1.0), [0.0] * 4, rumble=0.0), [0.0] * 4)
        self.assertEqual(run(model(vibration_from_rumble=0.0), [0.0] * 4, rumble=1.0), [0.0] * 4)

    def test_total_is_clipped(self):
        m = model(self_center=1.0, vibration_from_rumble=1.0)
        forces = run(m, [-1.0] * 4, rumble=1.0)
        self.assertTrue(all(-1.0 <= f <= 1.0 for f in forces))
        self.assertIn(1.0, forces)


class PulseTests(unittest.TestCase):
    def test_engage_clunk_shape_and_timing(self):
        pulse = Pulse(PulseKind.ENGAGE, 0.4, start=1.0, duration=0.06)
        self.assertEqual(pulse_force(pulse, 0.999, 0), 0.0)  # not yet
        self.assertAlmostEqual(pulse_force(pulse, 1.0, 0), 0.4)  # full jolt at once
        self.assertGreater(pulse_force(pulse, 1.02, 0), 0.0)
        self.assertLess(pulse_force(pulse, 1.04, 0), 0.0)  # rebound
        self.assertLess(abs(pulse_force(pulse, 1.04, 0)), pulse_force(pulse, 1.02, 0))  # decaying
        self.assertEqual(pulse_force(pulse, 1.06, 0), 0.0)  # over exactly at the end

    def test_grind_buzzes_at_tick_rate(self):
        pulse = Pulse(PulseKind.GRIND, 0.3, start=0.0, duration=0.25)
        values = [pulse_force(pulse, 0.01, tick) for tick in range(4)]
        self.assertEqual([v > 0 for v in values], [True, False, True, False])
        self.assertAlmostEqual(abs(values[0]), 0.3 * (1 - 0.01 / 0.25))

    def test_which_shifts_clunk(self):
        self.assertEqual(clunk_for_shift("upshift", 0.35, 0.25, 60, 250, 2.0), Pulse(PulseKind.ENGAGE, 0.35, 2.0, 0.06))
        for kind in ("downshift", "engage", "reverse"):
            self.assertEqual(clunk_for_shift(kind, 0.35, 0.25, 60, 250, 0.0).kind, PulseKind.ENGAGE)
        self.assertEqual(clunk_for_shift("grind", 0.35, 0.25, 60, 250, 0.0), Pulse(PulseKind.GRIND, 0.25, 0.0, 0.25))
        self.assertIsNone(clunk_for_shift("neutral", 0.35, 0.25, 60, 250, 0.0))
        self.assertIsNone(clunk_for_shift("upshift", 0.0, 0.25, 60, 250, 0.0))
        self.assertIsNone(clunk_for_shift("grind", 0.35, 0.0, 60, 250, 0.0))

    def test_pulse_rides_on_top_of_the_model_and_expires(self):
        m = model(self_center=0.4)
        m.step(0.5, 0.0, 0.0)
        m.add_pulse(clunk_for_shift("upshift", 0.3, 0.0, 60, 250, 0.01))
        self.assertAlmostEqual(m.step(0.5, 0.0, 0.01), -0.2 + 0.3)
        self.assertTrue(m.active(0.02, 0.0, 0.5))
        for t in (0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08):
            m.step(0.5, 0.0, t)
        self.assertAlmostEqual(m.step(0.5, 0.0, 0.09), -0.2)
        self.assertEqual(m.pulses, [])
        self.assertFalse(m.active(0.1, 0.0, 0.5))


class OutputParamTests(unittest.TestCase):
    def test_sign_convention_and_invert(self):
        self.assertEqual(constant_effect_params(1.0, False), (LEVEL_MAX, DIRECTION_POSITIVE_X))
        self.assertEqual(constant_effect_params(-0.5, False), (-16384, 0x4000))
        self.assertEqual(constant_effect_params(0.5, True), (-16384, 0x4000))
        self.assertEqual(constant_effect_params(3.0, False)[0], LEVEL_MAX)
        self.assertEqual(constant_effect_params(0.0, True)[0], 0)

    def test_centring_force_points_at_centre_in_wheel_terms(self):
        # Wheel turned right (raw above centre): the spring must push left,
        # i.e. a negative level at the +X direction.
        level, direction = constant_effect_params(model(self_center=0.5).step(0.6, 0.0, 0.0), False)
        self.assertLess(level, 0)
        self.assertEqual(direction, DIRECTION_POSITIVE_X)


class SettingsTests(unittest.TestCase):
    def test_validation_names_the_key(self):
        for kwargs, key in (
            ({"damping": 1.5}, "ffb.feel.damping"),
            ({"vibration_hz": 0.0}, "ffb.feel.vibration_hz"),
            ({"update_ms": 1}, "ffb.feel.update_ms"),
            ({"deadband": 0.5}, "ffb.feel.deadband"),
        ):
            with self.assertRaises(ValueError) as ctx:
                FeelSettings(**kwargs)
            self.assertIn(key, str(ctx.exception))

    def test_defaults_feel_weighted(self):
        s = FeelSettings()
        self.assertGreater(s.self_center, 0.2)
        self.assertGreater(s.damping, 0.1)
        self.assertLessEqual(s.self_center + s.damping + s.friction, 1.0)
        self.assertLessEqual(s.update_ms, 15)


if __name__ == "__main__":
    unittest.main()
