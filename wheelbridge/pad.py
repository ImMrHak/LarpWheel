"""The virtual Xbox 360 pad on /dev/uinput.

Why this identity: Wine's XInput only lists devices it considers Xbox pads.
Under Proton/umu, winebus reads host pads through SDL, and SDL maps
045e:028e (``Microsoft X-Box 360 pad``, the name the kernel's xpad driver
uses) with its built-in Xbox 360 mapping. The game then sees an ordinary
XInput controller via larp's ``host`` source (``XInputGetState``), or via
SDL3.dll if that is installed. The capabilities copy xpad's: ABS_X/Y/RX/RY
-32768..32767, ABS_Z/RZ 0..255 triggers, a hat for the D-pad, eleven buttons
in xpad order, and FF_RUMBLE.
"""

from __future__ import annotations

import os
from typing import Callable

from . import codes
from .config import OutputSettings
from .mapping import NEUTRAL_PAD, STICK_MAX, STICK_MIN, TRIGGER_MAX, PadState

BUTTON_CODES: dict[str, int] = {
    "A": codes.BTN_A,
    "B": codes.BTN_B,
    "X": codes.BTN_X,
    "Y": codes.BTN_Y,
    "LB": codes.BTN_TL,
    "RB": codes.BTN_TR,
    "BACK": codes.BTN_SELECT,
    "START": codes.BTN_START,
    "GUIDE": codes.BTN_MODE,
    "L3": codes.BTN_THUMBL,
    "R3": codes.BTN_THUMBR,
}

PHYS = "wheelbridge/virtual-x360"

UDEV_HELP = """\
/dev/uinput is not writable by this user, so the virtual Xbox pad can't be created.
One-time fix (run by an administrator, from the wheelbridge directory; see README "uinput access"):

  sudo install -m 0644 udev/70-wheelbridge-uinput.rules /etc/udev/rules.d/
  echo uinput | sudo tee /etc/modules-load.d/uinput.conf
  sudo udevadm control --reload-rules && sudo udevadm trigger --name-match=uinput

No re-login is needed: the rule's TAG+="uaccess" grants the logged-in desktop user. Check:
  ls -l /dev/uinput     ->  crw-rw----+ root wheel ...
  getfacl /dev/uinput   ->  user:<you>:rw-
(No "wheel" group on this machine? Edit the rule to GROUP="input" first; see README.)"""


class UinputUnavailable(RuntimeError):
    """/dev/uinput missing or not writable; the message says how to fix it."""


class PadEmitter:
    """Writes only what changed since the last frame, then one SYN_REPORT.
    Separated from uinput so the diffing is tested with a list as the sink."""

    def __init__(self, write: Callable[[int, int, int], None], syn: Callable[[], None]) -> None:
        self._write = write
        self._syn = syn
        self.last: PadState | None = None

    def emit(self, state: PadState) -> int:
        """Returns the number of events written (0 = nothing changed)."""
        last = self.last
        written = 0
        axes = (
            (codes.ABS_X, state.lx, None if last is None else last.lx),
            (codes.ABS_Y, state.ly, None if last is None else last.ly),
            (codes.ABS_RX, state.rx, None if last is None else last.rx),
            (codes.ABS_RY, state.ry, None if last is None else last.ry),
            (codes.ABS_Z, state.lt, None if last is None else last.lt),
            (codes.ABS_RZ, state.rt, None if last is None else last.rt),
            (codes.ABS_HAT0X, state.hat_x, None if last is None else last.hat_x),
            (codes.ABS_HAT0Y, state.hat_y, None if last is None else last.hat_y),
        )
        for code, value, previous in axes:
            if value != previous:
                self._write(codes.EV_ABS, code, value)
                written += 1
        previous_buttons = frozenset() if last is None else last.buttons
        for name, code in BUTTON_CODES.items():
            down = name in state.buttons
            if last is None or down != (name in previous_buttons):
                if last is None and not down:
                    continue
                self._write(codes.EV_KEY, code, int(down))
                written += 1
        if written:
            self._syn()
        self.last = state
        return written


def capabilities() -> dict[int, list]:
    from evdev import AbsInfo  # type: ignore[import-not-found]

    def stick(code: int):
        return (code, AbsInfo(value=0, min=STICK_MIN, max=STICK_MAX, fuzz=16, flat=128, resolution=0))

    def trigger(code: int):
        return (code, AbsInfo(value=0, min=0, max=TRIGGER_MAX, fuzz=0, flat=0, resolution=0))

    def hat(code: int):
        return (code, AbsInfo(value=0, min=-1, max=1, fuzz=0, flat=0, resolution=0))

    return {
        codes.EV_KEY: list(BUTTON_CODES.values()),
        codes.EV_ABS: [
            stick(codes.ABS_X), stick(codes.ABS_Y), trigger(codes.ABS_Z),
            stick(codes.ABS_RX), stick(codes.ABS_RY), trigger(codes.ABS_RZ),
            hat(codes.ABS_HAT0X), hat(codes.ABS_HAT0Y),
        ],
        codes.EV_FF: [codes.FF_RUMBLE, codes.FF_GAIN],
    }


def check_uinput_access(devnode: str = "/dev/uinput") -> None:
    if not os.path.exists(devnode):
        raise UinputUnavailable(
            f"{devnode} does not exist: the uinput kernel module is not loaded.\n"
            "Load it now with `sudo modprobe uinput`, and at boot with\n"
            "  echo uinput | sudo tee /etc/modules-load.d/uinput.conf\n\n" + UDEV_HELP
        )
    if not os.access(devnode, os.R_OK | os.W_OK):
        raise UinputUnavailable(UDEV_HELP)


class VirtualPad:
    """Owns the uinput device. ``close()`` centres everything first, so the
    game never sees a stuck throttle when the bridge exits."""

    def __init__(self, output: OutputSettings, devnode: str = "/dev/uinput") -> None:
        check_uinput_access(devnode)
        from evdev import UInput  # type: ignore[import-not-found]
        from evdev.uinput import UInputError  # type: ignore[import-not-found]

        try:
            self.ui = UInput(
                events=capabilities(),
                name=output.name,
                vendor=output.vendor,
                product=output.product,
                version=output.version,
                bustype=codes.BUS_USB,
                devnode=devnode,
                phys=PHYS,
                max_effects=16,
            )
        except PermissionError as exc:
            raise UinputUnavailable(f"{exc}\n\n{UDEV_HELP}") from None
        except (OSError, UInputError) as exc:
            raise UinputUnavailable(f"creating the virtual pad failed: {exc}\n\n{UDEV_HELP}") from None
        self.emitter = PadEmitter(self.ui.write, self.ui.syn)
        self.closed = False
        self.emit(NEUTRAL_PAD)

    @property
    def fd(self) -> int:
        return self.ui.fd

    @property
    def devnode(self) -> str:
        device = getattr(self.ui, "device", None)
        return getattr(device, "path", "?") if device is not None else "?"

    def emit(self, state: PadState) -> int:
        return self.emitter.emit(state)

    def read_requests(self):
        """Pending FF events from the game (non-blocking fd)."""
        try:
            return list(self.ui.read())
        except BlockingIOError:
            return []

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.emit(NEUTRAL_PAD)
        except OSError:
            pass
        self.ui.close()
