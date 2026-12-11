"""Force feedback, best effort: the game's pad rumble, forwarded to the wheel.

What actually arrives. The title calls GameInput's ``SetRumbleState`` with
four motor levels. larp keeps the low and high frequency motors, drops the
trigger motors (gameinput.rs: "trigger motors are dropped. XInput has none")
and calls ``XInputSetState``. Wine turns that into an ``FF_RUMBLE`` upload +
play on our uinput pad, which reaches this module as ``EV_UINPUT`` /
``EV_FF`` events. So the only signal is two vibration levels. There is no
road feel, no tyre load and no self-aligning torque. Real wheel FFB would
need the game's physics state, which nothing outside the engine exposes.

What we do with it. Sum the playing rumble effects to one 0..1 level
(:class:`RumbleMixer`), then render it on the wheel with whatever its driver
supports (:func:`choose_strategy`): a native ``FF_RUMBLE`` effect if it has
one, else an ``FF_PERIODIC`` sine (hid-logitech-hidpp, hid-pidff, hid-tmff2
and Moza's PIDFF driver do), else nothing, logged. ``FF_AUTOCENTER`` is set
independently so the wheel has a centring spring while driving. Logitech's
lg4ff (G29 / G27) exposes only FF_CONSTANT + FF_AUTOCENTER, so on those wheels
the rumble path is off. We don't fake it with a buzzing constant force.
"""

from __future__ import annotations

import ctypes
import fcntl
import logging
import math
from dataclasses import dataclass, field

from . import codes
from .config import FfbSettings

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- pure logic


@dataclass
class _StoredEffect:
    strong: int  # 0..65535
    weak: int
    length_ms: int  # 0 = until stopped
    playing_until: float | None = None  # None = not playing; inf = until stopped


@dataclass
class RumbleMixer:
    """Tracks the virtual pad's uploaded rumble effects and which are playing."""

    weak_weight: float = 0.5
    gain: float = 1.0  # FF_GAIN sent to the virtual pad, 0..1
    effects: dict[int, _StoredEffect] = field(default_factory=dict)

    def upload(self, effect_id: int, effect_type: int, strong: int, weak: int, length_ms: int) -> bool:
        """Store an uploaded effect. Only rumble is meaningful from an Xbox pad;
        other types are accepted (so the client doesn't error) and ignored."""
        if effect_type != codes.FF_RUMBLE:
            self.effects.pop(effect_id, None)
            return False
        previous = self.effects.get(effect_id)
        playing = previous.playing_until if previous else None
        self.effects[effect_id] = _StoredEffect(strong, weak, length_ms, playing)
        return True

    def erase(self, effect_id: int) -> None:
        self.effects.pop(effect_id, None)

    def play(self, effect_id: int, count: int, now: float) -> None:
        effect = self.effects.get(effect_id)
        if effect is None:
            return
        if count <= 0:
            effect.playing_until = None
        elif effect.length_ms > 0:
            effect.playing_until = now + count * effect.length_ms / 1000.0
        else:
            effect.playing_until = math.inf

    def set_gain(self, raw_gain: int) -> None:
        self.gain = max(0.0, min(1.0, raw_gain / 0xFFFF))

    def level(self, now: float) -> float:
        """Combined 0..1 rumble level. Effects overlap, so take the strongest
        rather than adding; the weak (high-frequency) motor counts less, since a
        wheel can't reproduce a fine buzz and full weight would make it saw."""
        best = 0.0
        for effect in self.effects.values():
            if effect.playing_until is None or effect.playing_until <= now:
                continue
            strong = effect.strong / 0xFFFF
            weak = effect.weak / 0xFFFF * self.weak_weight
            best = max(best, strong, weak)
        return best * self.gain

    def next_expiry(self, now: float) -> float | None:
        ends = [e.playing_until for e in self.effects.values() if e.playing_until and now < e.playing_until < math.inf]
        return min(ends, default=None)


class Strategy:
    RUMBLE = "rumble"
    PERIODIC = "periodic"
    NONE = "none"


def choose_strategy(wheel_ff: set[int], settings: FfbSettings) -> str:
    if not settings.enabled or settings.mode == "off":
        return Strategy.NONE
    can_rumble = codes.FF_RUMBLE in wheel_ff
    can_sine = codes.FF_PERIODIC in wheel_ff and codes.FF_SINE in wheel_ff
    if settings.mode == "rumble":
        return Strategy.RUMBLE if can_rumble else Strategy.NONE
    if settings.mode == "periodic":
        return Strategy.PERIODIC if can_sine else Strategy.NONE
    if can_rumble:
        return Strategy.RUMBLE
    if can_sine:
        return Strategy.PERIODIC
    return Strategy.NONE


def scaled_level(level: float, settings: FfbSettings) -> float:
    return max(0.0, min(1.0, level * settings.rumble_scale))


def periodic_magnitude(level: float) -> int:
    """0..1 -> FF_PERIODIC magnitude (s16)."""
    return int(round(max(0.0, min(1.0, level)) * 0x7FFF))


def rumble_magnitudes(level: float) -> tuple[int, int]:
    value = int(round(max(0.0, min(1.0, level)) * 0xFFFF))
    return value, value // 2


# --------------------------------------------------------------------------- uinput FF requests

# linux/uinput.h: UI_BEGIN_FF_UPLOAD = _IOWR('U', 200, struct uinput_ff_upload) etc.
# python-evdev's UInput.begin_upload() sets a field that does not exist on the
# struct (effect_id instead of request_id), so the request id the kernel
# matches on stays 0. We issue the ioctls ourselves.


def _ioc(direction: int, number: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("U") << 8) | number


def _uinput_structs():
    from evdev import ff  # type: ignore[import-not-found]

    return ff


class UinputFFServer:
    """Answers FF upload/erase requests on the virtual pad's uinput fd."""

    def __init__(self, uinput_fd: int, mixer: RumbleMixer) -> None:
        self.fd = uinput_fd
        self.mixer = mixer
        ff = _uinput_structs()
        self._ff = ff
        upload_size = ctypes.sizeof(ff.UInputUpload)
        erase_size = ctypes.sizeof(ff.UInputErase)
        self.UI_BEGIN_FF_UPLOAD = _ioc(3, 200, upload_size)
        self.UI_END_FF_UPLOAD = _ioc(1, 201, upload_size)
        self.UI_BEGIN_FF_ERASE = _ioc(3, 202, erase_size)
        self.UI_END_FF_ERASE = _ioc(1, 203, erase_size)

    def handle(self, event_type: int, code: int, value: int, now: float) -> None:
        if event_type == codes.EV_UINPUT and code == codes.UI_FF_UPLOAD:
            self._upload(value)
        elif event_type == codes.EV_UINPUT and code == codes.UI_FF_ERASE:
            self._erase(value)
        elif event_type == codes.EV_FF:
            if code == codes.FF_GAIN:
                self.mixer.set_gain(value)
            else:
                self.mixer.play(code, value, now)

    def _upload(self, request_id: int) -> None:
        upload = self._ff.UInputUpload()
        upload.request_id = request_id
        fcntl.ioctl(self.fd, self.UI_BEGIN_FF_UPLOAD, upload, True)
        effect = upload.effect
        rumble = effect.u.ff_rumble_effect
        self.mixer.upload(
            effect.id,
            effect.type,
            rumble.strong_magnitude,
            rumble.weak_magnitude,
            effect.ff_replay.length,
        )
        upload.retval = 0  # accept every effect; non-rumble ones are ignored
        fcntl.ioctl(self.fd, self.UI_END_FF_UPLOAD, upload, True)

    def _erase(self, request_id: int) -> None:
        erase = self._ff.UInputErase()
        erase.request_id = request_id
        fcntl.ioctl(self.fd, self.UI_BEGIN_FF_ERASE, erase, True)
        self.mixer.erase(erase.effect_id)
        erase.retval = 0
        fcntl.ioctl(self.fd, self.UI_END_FF_ERASE, erase, True)


# --------------------------------------------------------------------------- wheel output


class WheelForceOutput:
    """Renders one rumble level on the wheel. All writes swallow OSError after
    logging once, so a wheel that rejects an effect never stops driving."""

    def __init__(self, device, settings: FfbSettings) -> None:  # device: evdev.InputDevice
        self.device = device
        self.settings = settings
        caps = device.capabilities().get(codes.EV_FF, [])
        self.wheel_ff = set(caps)
        self.strategy = choose_strategy(self.wheel_ff, settings)
        self.effect_id: int | None = None
        self.current = 0.0
        self.last_update = -math.inf
        self._failed = False
        self._apply_static()

    def describe(self) -> str:
        if not self.wheel_ff:
            return "wheel has no evdev force feedback interface; rumble forwarding off"
        if self.strategy == Strategy.NONE:
            return (
                "wheel FF has no rumble-like effect (needs FF_RUMBLE or FF_PERIODIC+FF_SINE); "
                "rumble forwarding off, autocenter still applied"
            )
        return f"rumble forwarded as {self.strategy}"

    def _write(self, event_type: int, code: int, value: int) -> None:
        try:
            self.device.write(event_type, code, value)
        except OSError as exc:
            self._fail(f"write FF code {code:#x}", exc)

    def _fail(self, what: str, exc: OSError) -> None:
        if not self._failed:
            log.warning("force feedback: %s failed (%s); further FF errors are silenced", what, exc)
        self._failed = True

    def _apply_static(self) -> None:
        if codes.FF_GAIN in self.wheel_ff:
            self._write(codes.EV_FF, codes.FF_GAIN, int(self.settings.gain * 0xFFFF))
        if codes.FF_AUTOCENTER in self.wheel_ff and self.settings.autocenter >= 0:
            self._write(codes.EV_FF, codes.FF_AUTOCENTER, int(self.settings.autocenter * 0xFFFF))

    def update(self, level: float, now: float) -> None:
        if self.strategy == Strategy.NONE:
            return
        level = scaled_level(level, self.settings)
        changed = abs(level - self.current) >= 0.02 or (level == 0.0) != (self.current == 0.0)
        # Wheels apply each upload over USB; flooding them at the game's rumble
        # rate stalls some firmware. Stops are never rate-limited.
        too_soon = (now - self.last_update) < self.settings.min_update_ms / 1000.0
        if not changed or (too_soon and level != 0.0):
            return
        self.current = level
        self.last_update = now
        if level == 0.0:
            if self.effect_id is not None:
                self._write(codes.EV_FF, self.effect_id, 0)
            return
        self._upload_and_play(level)

    def _upload_and_play(self, level: float) -> None:
        from evdev import ff  # type: ignore[import-not-found]

        if self.strategy == Strategy.RUMBLE:
            strong, weak = rumble_magnitudes(level)
            effect = ff.Effect(
                codes.FF_RUMBLE, -1 if self.effect_id is None else self.effect_id, 0,
                ff.Trigger(0, 0), ff.Replay(0, 0),
                ff.EffectType(ff_rumble_effect=ff.Rumble(strong, weak)),
            )
        else:
            periodic = ff.Periodic(
                codes.FF_SINE, self.settings.periodic_period_ms, periodic_magnitude(level), 0, 0,
                ff.Envelope(0, 0, 0, 0),
            )
            effect = ff.Effect(
                codes.FF_PERIODIC, -1 if self.effect_id is None else self.effect_id, 0x4000,
                ff.Trigger(0, 0), ff.Replay(0, 0),
                ff.EffectType(ff_periodic_effect=periodic),
            )
        try:
            # Re-uploading with the same id updates a playing effect in place.
            self.effect_id = self.device.upload_effect(effect)
            self._write(codes.EV_FF, self.effect_id, 1)
        except OSError as exc:
            self._fail("upload effect", exc)

    def close(self) -> None:
        if self.effect_id is not None:
            self._write(codes.EV_FF, self.effect_id, 0)
            try:
                self.device.erase_effect(self.effect_id)
            except OSError:
                pass
            self.effect_id = None
