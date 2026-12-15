import math
import unittest
from unittest import mock

from wheelbridge import codes
from wheelbridge.config import FfbSettings
from wheelbridge.ffb import (
    RumbleMixer,
    Strategy,
    _ioc,
    choose_strategy,
    periodic_magnitude,
    rumble_magnitudes,
    scaled_level,
)

try:
    from evdev import ff  # noqa: F401

    HAVE_EVDEV = True
except ImportError:
    HAVE_EVDEV = False


class MixerTests(unittest.TestCase):
    def test_upload_play_stop(self):
        mixer = RumbleMixer(weak_weight=0.5)
        self.assertTrue(mixer.upload(0, codes.FF_RUMBLE, 0xFFFF, 0, 0))
        self.assertEqual(mixer.level(0.0), 0.0)  # uploaded, not playing
        mixer.play(0, 1, 0.0)
        self.assertEqual(mixer.level(5.0), 1.0)  # length 0 = until stopped
        mixer.play(0, 0, 5.0)
        self.assertEqual(mixer.level(5.0), 0.0)

    def test_weak_motor_weighted(self):
        mixer = RumbleMixer(weak_weight=0.5)
        mixer.upload(1, codes.FF_RUMBLE, 0, 0xFFFF, 0)
        mixer.play(1, 1, 0.0)
        self.assertAlmostEqual(mixer.level(0.0), 0.5)

    def test_overlapping_effects_take_max(self):
        mixer = RumbleMixer(weak_weight=1.0)
        mixer.upload(0, codes.FF_RUMBLE, 0x8000, 0, 0)
        mixer.upload(1, codes.FF_RUMBLE, 0x4000, 0, 0)
        mixer.play(0, 1, 0.0)
        mixer.play(1, 1, 0.0)
        self.assertAlmostEqual(mixer.level(0.0), 0x8000 / 0xFFFF)

    def test_length_expires_and_reports_expiry(self):
        mixer = RumbleMixer()
        mixer.upload(0, codes.FF_RUMBLE, 0xFFFF, 0, 200)
        mixer.play(0, 2, 10.0)  # played twice = 400 ms
        self.assertAlmostEqual(mixer.next_expiry(10.0), 10.4)
        self.assertGreater(mixer.level(10.39), 0.0)
        self.assertEqual(mixer.level(10.41), 0.0)
        self.assertIsNone(mixer.next_expiry(10.41))

    def test_reupload_keeps_playing_state(self):
        mixer = RumbleMixer()
        mixer.upload(0, codes.FF_RUMBLE, 0x1000, 0, 0)
        mixer.play(0, 1, 0.0)
        mixer.upload(0, codes.FF_RUMBLE, 0xFFFF, 0, 0)  # SDL updates in place
        self.assertEqual(mixer.level(1.0), 1.0)

    def test_gain_and_erase(self):
        mixer = RumbleMixer()
        mixer.upload(0, codes.FF_RUMBLE, 0xFFFF, 0, 0)
        mixer.play(0, 1, 0.0)
        mixer.set_gain(0x8000)
        self.assertAlmostEqual(mixer.level(0.0), 0x8000 / 0xFFFF, places=4)
        mixer.erase(0)
        self.assertEqual(mixer.level(0.0), 0.0)

    def test_non_rumble_ignored_and_unknown_play_harmless(self):
        mixer = RumbleMixer()
        self.assertFalse(mixer.upload(0, codes.FF_PERIODIC, 0, 0, 0))
        mixer.play(0, 1, 0.0)
        mixer.play(42, 1, 0.0)
        self.assertEqual(mixer.level(0.0), 0.0)


class StrategyTests(unittest.TestCase):
    def test_auto_prefers_rumble_then_sine(self):
        s = FfbSettings()
        self.assertEqual(choose_strategy({codes.FF_RUMBLE, codes.FF_PERIODIC, codes.FF_SINE}, s), Strategy.RUMBLE)
        self.assertEqual(choose_strategy({codes.FF_PERIODIC, codes.FF_SINE, codes.FF_CONSTANT}, s), Strategy.PERIODIC)

    def test_lg4ff_style_wheel_gets_synthesized_feel(self):
        # G29 / G27 under lg4ff: constant force + autocenter only. No rumble
        # strategy fits, so auto falls back to the synthesized constant feel
        # (this used to be NONE before ffb_model existed).
        lg4ff = {codes.FF_CONSTANT, codes.FF_AUTOCENTER}
        self.assertEqual(choose_strategy(lg4ff, FfbSettings()), Strategy.CONSTANT)
        self.assertEqual(choose_strategy({codes.FF_AUTOCENTER}, FfbSettings()), Strategy.NONE)
        self.assertEqual(choose_strategy(lg4ff, FfbSettings(mode="rumble")), Strategy.NONE)

    def test_rumble_wheels_keep_their_strategy(self):
        caps = {codes.FF_RUMBLE, codes.FF_CONSTANT}
        self.assertEqual(choose_strategy(caps, FfbSettings()), Strategy.RUMBLE)
        self.assertEqual(choose_strategy(caps, FfbSettings(mode="constant")), Strategy.CONSTANT)
        self.assertEqual(choose_strategy({codes.FF_RUMBLE}, FfbSettings(mode="constant")), Strategy.NONE)

    def test_periodic_needs_sine(self):
        self.assertEqual(choose_strategy({codes.FF_PERIODIC}, FfbSettings()), Strategy.NONE)

    def test_forced_modes_and_off(self):
        caps = {codes.FF_RUMBLE, codes.FF_PERIODIC, codes.FF_SINE}
        self.assertEqual(choose_strategy(caps, FfbSettings(mode="periodic")), Strategy.PERIODIC)
        self.assertEqual(choose_strategy({codes.FF_PERIODIC, codes.FF_SINE}, FfbSettings(mode="rumble")), Strategy.NONE)
        self.assertEqual(choose_strategy(caps, FfbSettings(mode="off")), Strategy.NONE)
        self.assertEqual(choose_strategy(caps, FfbSettings(enabled=False)), Strategy.NONE)

    def test_scaling(self):
        self.assertAlmostEqual(scaled_level(1.0, FfbSettings(rumble_scale=0.6)), 0.6)
        self.assertEqual(periodic_magnitude(1.0), 0x7FFF)
        self.assertEqual(periodic_magnitude(-1.0), 0)
        self.assertEqual(rumble_magnitudes(1.0), (0xFFFF, 0x7FFF))


class IoctlNumberTests(unittest.TestCase):
    def test_matches_linux_uinput_h_on_64_bit(self):
        # sizeof(struct uinput_ff_upload) == 0x68, uinput_ff_erase == 0x0c
        self.assertEqual(_ioc(3, 200, 0x68), 0xC06855C8)
        self.assertEqual(_ioc(1, 201, 0x68), 0x406855C9)
        self.assertEqual(_ioc(3, 202, 0x0C), 0xC00C55CA)
        self.assertEqual(_ioc(1, 203, 0x0C), 0x400C55CB)


@unittest.skipUnless(HAVE_EVDEV, "python-evdev not installed")
class FFServerTests(unittest.TestCase):
    """UinputFFServer against a fake kernel (ioctl patched)."""

    def test_upload_play_erase_round_trip(self):
        from wheelbridge.ffb import UinputFFServer

        mixer = RumbleMixer(weak_weight=0.0)
        server = UinputFFServer(uinput_fd=99, mixer=mixer)
        calls = []

        def fake_ioctl(fd, request, struct, mutate):
            calls.append((request, getattr(struct, "request_id", None)))
            if request == server.UI_BEGIN_FF_UPLOAD:
                struct.effect.type = codes.FF_RUMBLE
                struct.effect.id = 3
                struct.effect.u.ff_rumble_effect.strong_magnitude = 0xFFFF
                struct.effect.ff_replay.length = 0
            elif request == server.UI_BEGIN_FF_ERASE:
                struct.effect_id = 3
            return 0

        with mock.patch("wheelbridge.ffb.fcntl.ioctl", side_effect=fake_ioctl):
            server.handle(codes.EV_UINPUT, codes.UI_FF_UPLOAD, 7, now=0.0)
            server.handle(codes.EV_FF, 3, 1, now=0.0)
            self.assertEqual(mixer.level(1.0), 1.0)
            server.handle(codes.EV_FF, codes.FF_GAIN, 0, now=1.0)
            self.assertEqual(mixer.level(1.0), 0.0)
            server.handle(codes.EV_FF, codes.FF_GAIN, 0xFFFF, now=1.0)
            server.handle(codes.EV_UINPUT, codes.UI_FF_ERASE, 8, now=2.0)
        self.assertEqual(mixer.effects, {})
        # The request id from the EV_UINPUT event must reach both ioctls.
        self.assertEqual(calls[0], (server.UI_BEGIN_FF_UPLOAD, 7))
        self.assertEqual(calls[1], (server.UI_END_FF_UPLOAD, 7))
        self.assertEqual(calls[2], (server.UI_BEGIN_FF_ERASE, 8))


class FakeWheel:
    def __init__(self, ff_caps):
        self.ff_caps = ff_caps
        self.writes = []
        self.uploads = []
        self.erased = []

    def capabilities(self):
        return {codes.EV_FF: list(self.ff_caps)}

    def write(self, event_type, code, value):
        self.writes.append((event_type, code, value))

    def upload_effect(self, effect):
        self.uploads.append(effect)
        return 5

    def erase_effect(self, effect_id):
        self.erased.append(effect_id)


@unittest.skipUnless(HAVE_EVDEV, "python-evdev not installed")
class WheelOutputTests(unittest.TestCase):
    def test_lg4ff_gets_autocenter_but_no_rumble(self):
        from wheelbridge.ffb import WheelForceOutput

        wheel = FakeWheel({codes.FF_CONSTANT, codes.FF_AUTOCENTER, codes.FF_GAIN})
        out = WheelForceOutput(wheel, FfbSettings(autocenter=0.5))
        self.assertIn((codes.EV_FF, codes.FF_AUTOCENTER, int(0.5 * 0xFFFF)), wheel.writes)
        out.update(1.0, 0.0)
        self.assertEqual(wheel.uploads, [])
        self.assertIn("no rumble-like effect", out.describe())

    def test_periodic_render_rate_limit_and_stop(self):
        from wheelbridge.ffb import WheelForceOutput

        wheel = FakeWheel({codes.FF_PERIODIC, codes.FF_SINE})
        out = WheelForceOutput(wheel, FfbSettings(rumble_scale=1.0, min_update_ms=20, autocenter=-1))
        out.update(0.5, 0.0)
        self.assertEqual(len(wheel.uploads), 1)
        effect = wheel.uploads[0]
        self.assertEqual(effect.type, codes.FF_PERIODIC)
        self.assertEqual(effect.u.ff_periodic_effect.magnitude, periodic_magnitude(0.5))
        self.assertIn((codes.EV_FF, 5, 1), wheel.writes)
        out.update(0.9, 0.005)  # inside min_update_ms
        self.assertEqual(len(wheel.uploads), 1)
        out.update(0.9, 0.05)
        self.assertEqual(len(wheel.uploads), 2)
        self.assertEqual(wheel.uploads[1].id, 5)  # updated in place
        out.update(0.0, 0.051)  # stops are never rate-limited
        self.assertEqual(wheel.writes[-1], (codes.EV_FF, 5, 0))
        out.close()
        self.assertEqual(wheel.erased, [5])

    def test_no_ff_interface(self):
        from wheelbridge.ffb import WheelForceOutput

        out = WheelForceOutput(FakeWheel(set()), FfbSettings())
        self.assertIn("no evdev force feedback", out.describe())

    def _g29(self, **feel):
        from wheelbridge.ffb import WheelForceOutput
        from wheelbridge.ffb_model import FeelSettings

        wheel = FakeWheel({codes.FF_CONSTANT, codes.FF_AUTOCENTER, codes.FF_GAIN})
        base = dict(self_center=0.5, damping=0.0, friction=0.0, vibration_from_rumble=0.5, update_ms=10, deadband=0.01)
        settings = FfbSettings(autocenter=-1, feel=FeelSettings(**{**base, **feel}))
        return wheel, WheelForceOutput(wheel, settings)

    def test_constant_feel_uploads_one_effect_in_place(self):
        wheel, out = self._g29()
        self.assertIn("synthesized feel", out.describe())
        self.assertIn("no rumble-like effect", out.describe())
        out.update(1.0, 0.0)  # the rumble path stays idle on this wheel
        self.assertEqual(wheel.uploads, [])
        out.feel(0.4, 0.0, 0.0)  # turned right -> push left
        effect = wheel.uploads[-1]
        self.assertEqual(effect.type, codes.FF_CONSTANT)
        self.assertEqual(effect.direction, 0x4000)
        self.assertEqual(effect.u.ff_constant_effect.level, round(-0.2 * 0x7FFF))
        self.assertEqual(effect.ff_replay.length, 0)  # until stopped
        self.assertEqual(wheel.writes.count((codes.EV_FF, 5, 1)), 1)
        out.feel(-0.4, 0.0, 0.010)
        self.assertEqual(wheel.uploads[-1].id, 5)  # updated in place
        self.assertGreater(wheel.uploads[-1].u.ff_constant_effect.level, 0)
        self.assertEqual(wheel.writes.count((codes.EV_FF, 5, 1)), 1)  # play sent once

    def test_constant_feel_rate_limit_and_deadband(self):
        wheel, out = self._g29()
        out.feel(0.4, 0.0, 0.0)
        out.feel(-0.4, 0.0, 0.004)  # inside update_ms: not even computed
        self.assertEqual(len(wheel.uploads), 1)
        out.feel(0.401, 0.0, 0.010)  # moved, but the force by < deadband
        self.assertEqual(len(wheel.uploads), 1)
        out.feel(0.5, 0.0, 0.020)
        self.assertEqual(len(wheel.uploads), 2)
        self.assertAlmostEqual(out.next_deadline(0.02, 0.5, 0.0), 0.03)  # velocity still decaying
        for i in range(3, 40):
            out.feel(0.5, 0.0, i * 0.01)
        self.assertIsNone(out.next_deadline(0.4, 0.5, 0.0))  # still, no rumble: idle
        self.assertAlmostEqual(out.next_deadline(0.4, 0.5, 0.7), 0.40)  # rumble keeps ticking

    def test_constant_feel_invert_and_vibration(self):
        wheel, out = self._g29(constant_invert=True, self_center=0.0)
        levels = []
        for i in range(4):
            out.feel(0.0, 1.0, i * 0.01)
            levels.append(wheel.uploads[-1].u.ff_constant_effect.level)
        self.assertEqual([lv > 0 for lv in levels], [True, False, True, False])  # inverted square wave
        self.assertEqual({abs(lv) for lv in levels}, {round(0.5 * 0x7FFF)})

    def test_clunk_reaches_the_rim(self):
        wheel, out = self._g29(self_center=0.0, vibration_from_rumble=0.0)
        out.feel(0.0, 0.0, 0.0)
        out.clunk("upshift", 0.35, 0.25, 60, 250, 0.01)
        self.assertIsNotNone(out.next_deadline(0.01, 0.0, 0.0))
        out.feel(0.0, 0.0, 0.01)
        self.assertEqual(wheel.uploads[-1].u.ff_constant_effect.level, round(0.35 * 0x7FFF))
        out.feel(0.0, 0.0, 0.05)
        self.assertLess(wheel.uploads[-1].u.ff_constant_effect.level, 0)  # rebound half
        out.feel(0.0, 0.0, 0.08)
        self.assertEqual(wheel.uploads[-1].u.ff_constant_effect.level, 0)  # over: back to zero

    def test_live_reconfigure_switches_strategy_cleanly(self):
        from dataclasses import replace

        wheel, out = self._g29()
        out.feel(0.4, 0.0, 0.0)
        out.reconfigure(replace(out.settings, mode="off"))
        self.assertEqual(out.strategy, "none")
        self.assertIn((codes.EV_FF, 5, 0), wheel.writes)  # old effect stopped ...
        self.assertEqual(wheel.erased, [5])  # ... and freed
        out.feel(0.4, 0.0, 1.0)
        self.assertEqual(len(wheel.uploads), 1)
        out.reconfigure(replace(out.settings, mode="auto", gain=0.5))
        self.assertIn((codes.EV_FF, codes.FF_GAIN, int(0.5 * 0xFFFF)), wheel.writes)
        out.feel(0.4, 0.0, 2.0)
        self.assertEqual(len(wheel.uploads), 2)
        self.assertEqual(wheel.uploads[-1].id, -1)  # a fresh effect after the stop

    def test_write_errors_are_contained(self):
        from wheelbridge.ffb import WheelForceOutput

        wheel = FakeWheel({codes.FF_RUMBLE, codes.FF_AUTOCENTER})
        wheel.write = mock.Mock(side_effect=OSError(5, "EIO"))
        wheel.upload_effect = mock.Mock(side_effect=OSError(22, "EINVAL"))
        out = WheelForceOutput(wheel, FfbSettings())
        out.update(1.0, 0.0)  # must not raise
        self.assertTrue(math.isfinite(out.current))


if __name__ == "__main__":
    unittest.main()
