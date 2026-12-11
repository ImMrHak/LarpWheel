import unittest

from wheelbridge import codes
from wheelbridge.config import DeviceSettings, ExtraDevice
from wheelbridge.devices import (
    DeviceRecord,
    known_wheel_for,
    looks_like_wheel,
    matches_spec,
    parse_vid_pid,
    pick_extra,
    pick_wheel,
)

JOY_BUTTONS = frozenset(range(codes.BTN_JOYSTICK, codes.BTN_JOYSTICK + 16))

HEADSET = DeviceRecord("/dev/input/event5", "Logitech PRO X 2 LIGHTSPEED", 0x046D, 0x0AF7,
                       keys=frozenset({115, 114}))
G29 = DeviceRecord("/dev/input/event20", "Logitech G29 Driving Force Racing Wheel", 0x046D, 0xC24F,
                   abs_axes={codes.ABS_X: (0, 65535), codes.ABS_Y: (0, 255), codes.ABS_Z: (0, 255),
                             codes.ABS_RZ: (0, 255)},
                   keys=JOY_BUTTONS, ff=frozenset({codes.FF_CONSTANT, codes.FF_AUTOCENTER}))
X360 = DeviceRecord("/dev/input/event21", "Microsoft X-Box 360 pad", 0x045E, 0x028E,
                    abs_axes={codes.ABS_X: (-32768, 32767), codes.ABS_Y: (-32768, 32767), codes.ABS_Z: (0, 255)},
                    keys=frozenset({codes.BTN_A, codes.BTN_B}))
OWN_PAD = DeviceRecord("/dev/input/event22", "Microsoft X-Box 360 pad", 0x045E, 0x028E,
                       phys="wheelbridge/virtual-x360", abs_axes=X360.abs_axes, keys=X360.keys)
GENERIC = DeviceRecord("/dev/input/event23", "Some Racing Wheel", 0x1234, 0x5678,
                       abs_axes={codes.ABS_X: (0, 4095), codes.ABS_Y: (0, 255), codes.ABS_Z: (0, 255)},
                       keys=JOY_BUTTONS)
FANATEC = DeviceRecord("/dev/input/event24", "FANATEC CSL Elite Wheel Base", 0x0EB7, 0x0E03,
                       abs_axes={codes.ABS_X: (0, 65535), codes.ABS_Y: (0, 65535), codes.ABS_Z: (0, 65535)},
                       keys=JOY_BUTTONS)
TH8A = DeviceRecord("/dev/input/event25", "Thrustmaster TH8A Shifter", 0x044F, 0xB660, keys=JOY_BUTTONS)


class KnownWheelTests(unittest.TestCase):
    def test_lookup(self):
        self.assertEqual(known_wheel_for(G29).label, "Logitech G29")
        self.assertEqual(known_wheel_for(G29).rotation_deg, 900)
        self.assertEqual(known_wheel_for(FANATEC).label, "Fanatec (any base)")
        self.assertIsNone(known_wheel_for(HEADSET))  # same vendor, not a wheel

    def test_vendor_wide_entry_needs_name_hint(self):
        nameless = DeviceRecord("/dev/input/event9", "Unknown", 0x0EB7, 0x9999)
        self.assertIsNone(known_wheel_for(nameless))


class HeuristicTests(unittest.TestCase):
    def test_generic_wheel_recognised(self):
        self.assertTrue(looks_like_wheel(GENERIC))

    def test_xbox_pad_is_not_a_wheel(self):
        self.assertFalse(looks_like_wheel(X360))

    def test_needs_three_axes(self):
        self.assertFalse(looks_like_wheel(TH8A))


class PickTests(unittest.TestCase):
    def test_today_no_wheel_only_headset(self):
        self.assertIsNone(pick_wheel([HEADSET], DeviceSettings()))

    def test_known_beats_generic_and_own_pad_skipped(self):
        match = pick_wheel([HEADSET, OWN_PAD, X360, GENERIC, G29], DeviceSettings())
        self.assertEqual(match.record, G29)
        self.assertEqual(match.rotation_deg, 900)

    def test_own_virtual_pad_never_chosen(self):
        self.assertIsNone(pick_wheel([OWN_PAD], DeviceSettings(name="X-Box")))

    def test_generic_fallback(self):
        match = pick_wheel([HEADSET, GENERIC], DeviceSettings())
        self.assertEqual(match.record, GENERIC)
        self.assertIsNone(match.rotation_deg)

    def test_overrides(self):
        self.assertEqual(pick_wheel([G29, GENERIC], DeviceSettings(vid_pid="1234:5678")).record, GENERIC)
        self.assertEqual(pick_wheel([G29, GENERIC], DeviceSettings(name="some racing")).record, GENERIC)
        self.assertEqual(pick_wheel([G29, GENERIC], DeviceSettings(path="/dev/input/event23")).record, GENERIC)
        self.assertIsNone(pick_wheel([G29], DeviceSettings(path="/dev/input/event99")))
        self.assertIsNone(pick_wheel([G29], DeviceSettings(vid_pid="dead:beef")))

    def test_vendor_only_vid_pid(self):
        self.assertEqual(pick_wheel([HEADSET, FANATEC], DeviceSettings(vid_pid="0eb7")).record, FANATEC)

    def test_extra_devices(self):
        extra = ExtraDevice(role="shifter", match="TH8A")
        self.assertEqual(pick_extra([G29, TH8A], extra, taken={G29.path}), TH8A)
        self.assertEqual(pick_extra([G29, TH8A], ExtraDevice("s", "044f:b660"), taken=set()), TH8A)
        self.assertIsNone(pick_extra([TH8A], extra, taken={TH8A.path}))


class SpecTests(unittest.TestCase):
    def test_parse_vid_pid(self):
        self.assertEqual(parse_vid_pid("046D:C24F"), (0x046D, 0xC24F))
        self.assertEqual(parse_vid_pid("0eb7"), (0x0EB7, None))
        with self.assertRaises(ValueError):
            parse_vid_pid("zz:top")

    def test_matches_spec(self):
        self.assertTrue(matches_spec(G29, "g29"))
        self.assertTrue(matches_spec(G29, "046d:c24f"))
        self.assertFalse(matches_spec(G29, "046d:c262"))
        self.assertTrue(matches_spec(G29, "/dev/input/event20"))


if __name__ == "__main__":
    unittest.main()
