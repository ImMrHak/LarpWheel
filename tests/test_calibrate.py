import unittest

from wheelbridge import codes
from wheelbridge.calibrate import (
    PhaseCapture,
    centre_warning,
    first_pressed_key,
    new_held_key,
    pedal_range,
    pick_moving_axis,
    steering_range,
)
from wheelbridge.mapping import CenteredRange, PedalRange

W = "wheel"
X, Y, Z, RZ, HAT = (W, codes.ABS_X), (W, codes.ABS_Y), (W, codes.ABS_Z), (W, codes.ABS_RZ), (W, codes.ABS_HAT0X)
RANGES = {X: (0, 65535), Y: (0, 255), Z: (0, 255), RZ: (0, 255), HAT: (-1, 1)}
BASELINE = {X: 32768, Y: 255, Z: 255, RZ: 255, HAT: 0}


def capture_of(*samples):
    capture = PhaseCapture()
    for key, value in samples:
        capture.axis(key, value)
    return capture


class AxisDiscoveryTests(unittest.TestCase):
    def test_steering_found_despite_pedal_noise(self):
        capture = capture_of((X, 100), (X, 65400), (Z, 250), (X, 32800))
        self.assertEqual(pick_moving_axis(capture, BASELINE, RANGES), X)

    def test_pedal_press_and_release_counts(self):
        # Pedal went 255 -> 0 -> 255: the sweep is in the extremes even though
        # it ended back at rest.
        capture = capture_of((RZ, 128), (RZ, 0), (RZ, 255), (X, 33000))
        self.assertEqual(pick_moving_axis(capture, BASELINE, RANGES, exclude={X}), RZ)

    def test_small_movement_ignored(self):
        capture = capture_of((Z, 230), (Z, 255))
        self.assertIsNone(pick_moving_axis(capture, BASELINE, RANGES))

    def test_excluded_and_hat_ignored(self):
        capture = capture_of((X, 0), (X, 65535), (HAT, -1), (HAT, 1))
        self.assertIsNone(pick_moving_axis(capture, BASELINE, RANGES, exclude={X}))

    def test_movement_relative_to_axis_range(self):
        # 300 raw units on a 0..255 pedal beats 20000 on a 16-bit wheel? No:
        # each is judged against its own range (pedal 100%, wheel 30%).
        ranges = {X: (0, 65535), Z: (0, 255)}
        capture = capture_of((X, 32768), (X, 52768), (Z, 0), (Z, 255))
        self.assertEqual(pick_moving_axis(capture, {X: 32768, Z: 255}, ranges), Z)


class RangeTests(unittest.TestCase):
    def test_steering_range_includes_centre(self):
        capture = capture_of((X, 120), (X, 65500))
        self.assertEqual(steering_range(capture, X, 32900), CenteredRange(120, 32900, 65500))

    def test_inverted_pedal_range(self):
        capture = capture_of((RZ, 128), (RZ, 2), (RZ, 255))
        self.assertEqual(pedal_range(capture, RZ, rest=255), PedalRange(255, 2))

    def test_normal_pedal_range(self):
        capture = capture_of((Z, 3), (Z, 1020))
        self.assertEqual(pedal_range(capture, Z, rest=3), PedalRange(3, 1020))

    def test_centre_warning(self):
        self.assertIsNone(centre_warning(CenteredRange(0, 32768, 65535)))
        self.assertIn("away from", centre_warning(CenteredRange(0, 20000, 65535)))


class KeyDiscoveryTests(unittest.TestCase):
    def test_gate_is_the_new_held_key(self):
        capture = PhaseCapture(final_keys={(W, 0x12C), (W, 0x120)})
        capture.pressed = [(W, 0x12C)]
        self.assertEqual(new_held_key(capture, baseline_keys={(W, 0x120)}), (W, 0x12C))

    def test_pulsing_gate_falls_back_to_last_press(self):
        capture = PhaseCapture()
        capture.key((W, 0x12D), 1)
        capture.key((W, 0x12D), 0)
        self.assertEqual(new_held_key(capture, baseline_keys=set()), (W, 0x12D))

    def test_already_assigned_gate_excluded(self):
        capture = PhaseCapture()
        capture.key((W, 0x12C), 1)
        self.assertIsNone(new_held_key(capture, set(), exclude={(W, 0x12C)}))

    def test_first_pressed(self):
        capture = PhaseCapture()
        capture.key((W, 0x124), 1)
        capture.key((W, 0x125), 1)
        self.assertEqual(first_pressed_key(capture), (W, 0x124))
        self.assertIsNone(first_pressed_key(PhaseCapture()))


if __name__ == "__main__":
    unittest.main()
