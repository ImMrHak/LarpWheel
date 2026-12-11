import os
import tempfile
import unittest

from wheelbridge import codes
from wheelbridge.mapping import PadState
from wheelbridge.pad import BUTTON_CODES, PadEmitter, UinputUnavailable, check_uinput_access

try:
    import evdev  # noqa: F401

    HAVE_EVDEV = True
except ImportError:
    HAVE_EVDEV = False


class Sink:
    def __init__(self):
        self.events = []
        self.syns = 0

    def write(self, event_type, code, value):
        self.events.append((event_type, code, value))

    def syn(self):
        self.syns += 1


class EmitterTests(unittest.TestCase):
    def test_first_frame_writes_axes_and_pressed_buttons_only(self):
        sink = Sink()
        emitter = PadEmitter(sink.write, sink.syn)
        emitter.emit(PadState(lx=5, buttons=frozenset({"A"})))
        axes = [e for e in sink.events if e[0] == codes.EV_ABS]
        keys = [e for e in sink.events if e[0] == codes.EV_KEY]
        self.assertEqual(len(axes), 8)
        self.assertEqual(keys, [(codes.EV_KEY, codes.BTN_A, 1)])
        self.assertEqual(sink.syns, 1)

    def test_only_changes_are_written(self):
        sink = Sink()
        emitter = PadEmitter(sink.write, sink.syn)
        emitter.emit(PadState())
        sink.events.clear()
        self.assertEqual(emitter.emit(PadState()), 0)
        self.assertEqual(sink.syns, 1)  # no SYN for an unchanged frame
        emitter.emit(PadState(rt=200, buttons=frozenset({"RB"})))
        self.assertEqual(sorted(sink.events), sorted([(codes.EV_ABS, codes.ABS_RZ, 200), (codes.EV_KEY, codes.BTN_TR, 1)]))
        sink.events.clear()
        emitter.emit(PadState(rt=200))
        self.assertEqual(sink.events, [(codes.EV_KEY, codes.BTN_TR, 0)])

    def test_trigger_axes_match_xpad(self):
        sink = Sink()
        PadEmitter(sink.write, sink.syn).emit(PadState(lt=10, rt=20, ly=-3))
        written = {code: value for _t, code, value in sink.events}
        self.assertEqual(written[codes.ABS_Z], 10)  # LT
        self.assertEqual(written[codes.ABS_RZ], 20)  # RT
        self.assertEqual(written[codes.ABS_Y], -3)


class IdentityTests(unittest.TestCase):
    def test_button_order_matches_sdl_x360_mapping(self):
        # SDL's Linux mapping for 045e:028e numbers buttons by ascending code:
        # a:b0 b:b1 x:b2 y:b3 lb:b4 rb:b5 back:b6 start:b7 guide:b8 ls:b9 rs:b10.
        order = [name for name, _ in sorted(BUTTON_CODES.items(), key=lambda kv: kv[1])]
        self.assertEqual(order, ["A", "B", "X", "Y", "LB", "RB", "BACK", "START", "GUIDE", "L3", "R3"])

    @unittest.skipUnless(HAVE_EVDEV, "python-evdev not installed")
    def test_capabilities_shape(self):
        from wheelbridge.pad import capabilities

        caps = capabilities()
        axes = {code: info for code, info in caps[codes.EV_ABS]}
        self.assertEqual((axes[codes.ABS_X].min, axes[codes.ABS_X].max), (-32768, 32767))
        self.assertEqual((axes[codes.ABS_Z].min, axes[codes.ABS_Z].max), (0, 255))
        self.assertEqual((axes[codes.ABS_HAT0Y].min, axes[codes.ABS_HAT0Y].max), (-1, 1))
        self.assertIn(codes.FF_RUMBLE, caps[codes.EV_FF])


class AccessTests(unittest.TestCase):
    def test_missing_node_explains_module(self):
        with self.assertRaises(UinputUnavailable) as ctx:
            check_uinput_access("/nonexistent/uinput")
        self.assertIn("modprobe uinput", str(ctx.exception))
        self.assertIn("70-wheelbridge-uinput.rules", str(ctx.exception))

    @unittest.skipIf(os.geteuid() == 0, "root can open anything")
    def test_unwritable_node_explains_udev(self):
        with tempfile.NamedTemporaryFile() as handle:
            os.chmod(handle.name, 0o400)
            with self.assertRaises(UinputUnavailable) as ctx:
                check_uinput_access(handle.name)
            self.assertIn("70-wheelbridge-uinput.rules", str(ctx.exception))
            self.assertIn("uaccess", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
