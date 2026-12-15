"""Linux input event codes, without needing python-evdev.

The mapping core and the tests import only this module, so they run on any
Python >= 3.11, including interpreters that lack python-evdev. Values are from
``linux/input-event-codes.h`` and ``linux/uinput.h``. When evdev *is*
importable, :func:`code_from_name` and :func:`name_of` also accept every name
evdev knows, so config files may use any ``ABS_*`` / ``BTN_*`` / ``KEY_*``.
"""

from __future__ import annotations

# Event types
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
EV_FF = 0x15
EV_UINPUT = 0x0101

SYN_REPORT = 0
SYN_DROPPED = 3

# uinput FF requests delivered as EV_UINPUT events on the virtual device
UI_FF_UPLOAD = 1
UI_FF_ERASE = 2

# Absolute axes
ABS_X = 0x00
ABS_Y = 0x01
ABS_Z = 0x02
ABS_RX = 0x03
ABS_RY = 0x04
ABS_RZ = 0x05
ABS_THROTTLE = 0x06
ABS_RUDDER = 0x07
ABS_WHEEL = 0x08
ABS_GAS = 0x09
ABS_BRAKE = 0x0A
ABS_HAT0X = 0x10
ABS_HAT0Y = 0x11

# Buttons used by the virtual Xbox 360 pad (xpad's layout; BTN_X == BTN_NORTH)
BTN_A = 0x130
BTN_B = 0x131
BTN_X = 0x133
BTN_Y = 0x134
BTN_TL = 0x136
BTN_TR = 0x137
BTN_SELECT = 0x13A
BTN_START = 0x13B
BTN_MODE = 0x13C
BTN_THUMBL = 0x13D
BTN_THUMBR = 0x13E

# Joystick button block: HID buttons 1..16 land on 0x120..0x12f, the rest on
# BTN_TRIGGER_HAPPY1.. (see hid-input.c). 0x12c..0x12e have no kernel names.
BTN_JOYSTICK = 0x120
BTN_TRIGGER = 0x120
BTN_THUMB = 0x121
BTN_THUMB2 = 0x122
BTN_TOP = 0x123
BTN_TOP2 = 0x124
BTN_PINKIE = 0x125
BTN_BASE = 0x126
BTN_BASE2 = 0x127
BTN_BASE3 = 0x128
BTN_BASE4 = 0x129
BTN_BASE5 = 0x12A
BTN_BASE6 = 0x12B
BTN_DEAD = 0x12F
BTN_TRIGGER_HAPPY1 = 0x2C0

# Force feedback
FF_RUMBLE = 0x50
FF_PERIODIC = 0x51
FF_CONSTANT = 0x52
FF_SPRING = 0x53
FF_SINE = 0x5A
FF_GAIN = 0x60
FF_AUTOCENTER = 0x61

BUS_USB = 0x03

_LOCAL_NAMES: dict[str, int] = {
    name: value
    for name, value in globals().items()
    if name.isupper() and isinstance(value, int) and name.startswith(("ABS_", "BTN_", "FF_"))
}
# Names for every joystick-block and TRIGGER_HAPPY code, so the unnamed
# 0x12c..0x12e can still be written in a config as "BTN_JOY12" etc.
for _index in range(16):
    _LOCAL_NAMES.setdefault(f"BTN_JOY{_index}", BTN_JOYSTICK + _index)
for _index in range(1, 41):
    _LOCAL_NAMES[f"BTN_TRIGGER_HAPPY{_index}"] = BTN_TRIGGER_HAPPY1 + _index - 1


def _evdev_ecodes():
    try:
        from evdev import ecodes  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - absent or broken evdev both mean "no extras"
        return None
    return ecodes


def code_from_name(text: str | int) -> int:
    """Resolve ``"ABS_X"``, ``"BTN_TRIGGER_HAPPY3"``, ``"0x12c"`` or ``300`` to an int.

    Raises ``ValueError`` with the offending text, so config errors point at
    the exact entry the operator typed.
    """
    if isinstance(text, bool):
        raise ValueError(f"event code must be a name or number, got {text!r}")
    if isinstance(text, int):
        return text
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("empty event code")
    try:
        return int(cleaned, 0)
    except ValueError:
        pass
    upper = cleaned.upper()
    if upper in _LOCAL_NAMES:
        return _LOCAL_NAMES[upper]
    ecodes = _evdev_ecodes()
    if ecodes is not None and isinstance(getattr(ecodes, upper, None), int):
        return int(getattr(ecodes, upper))
    raise ValueError(
        f"unknown event code {text!r}; use an evdev name such as ABS_X / BTN_TRIGGER, "
        "BTN_JOY<n> for 0x120+n, BTN_TRIGGER_HAPPY<n>, or a number like 0x12c"
    )


def name_of(event_type: int, code: int) -> str:
    """Best human name for a code (used in `list`, `calibrate` and logs)."""
    ecodes = _evdev_ecodes()
    if ecodes is not None:
        if event_type == EV_ABS:
            name = ecodes.ABS.get(code)
        elif event_type == EV_KEY:
            name = ecodes.BTN.get(code) or ecodes.KEY.get(code)
        else:
            name = None
        if isinstance(name, (list, tuple)):
            name = name[0]
        if name:
            return str(name)
    prefix = "ABS_" if event_type == EV_ABS else "BTN_"
    for local_name, value in _LOCAL_NAMES.items():
        if value == code and local_name.startswith(prefix):
            return local_name
    if event_type == EV_KEY and BTN_JOYSTICK <= code <= BTN_DEAD:
        return f"BTN_JOY{code - BTN_JOYSTICK}"
    return hex(code)
