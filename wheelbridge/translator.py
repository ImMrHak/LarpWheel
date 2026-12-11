"""The hardware-free heart of the bridge: raw evdev events in, pad frames out.

The live bridge feeds it events read from the wheel and writes each frame to
the virtual pad; the tests and ``wheelbridge test`` feed it synthetic events
with a fake clock. Same code path, so the tests prove the real mapping.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from . import codes
from .config import BridgeConfig, PedalConfig
from .mapping import (
    DPAD_TARGETS,
    STICK_TARGETS,
    CenteredRange,
    PadState,
    PedalRange,
    clamp,
    pedal_to_unit,
    steering_angle_deg,
    steering_to_unit,
    to_stick,
    to_trigger,
)
from .shifter import (
    NEUTRAL,
    REVERSE,
    Key,
    ShifterMode,
    ShifterModel,
    ShiftEvent,
    gear_label,
)

DEFAULT_ROTATION_DEG = 900.0


# --------------------------------------------------------------------------- range resolution


@dataclass(frozen=True)
class AxisInfo:
    """The slice of evdev's AbsInfo the bridge needs."""

    minimum: int
    maximum: int
    value: int


def resolve_steering_range(configured: CenteredRange | None, info: AxisInfo | None) -> CenteredRange:
    if configured is not None:
        return configured
    if info is None or info.minimum >= info.maximum:
        raise ValueError("steering axis has no usable range; run calibrate or set steering.range")
    return CenteredRange(info.minimum, (info.minimum + info.maximum) // 2, info.maximum)


def resolve_pedal_range(configured: PedalRange | None, info: AxisInfo | None) -> PedalRange | None:
    """Uncalibrated pedals: the end nearest the value at start-up is taken as
    "released", because nobody starts the bridge with a pedal floored. That
    handles inverted pedals (Logitech: 255 = released) with no flag."""
    if configured is not None:
        return configured
    if info is None or info.minimum >= info.maximum:
        return None
    if abs(info.value - info.minimum) <= abs(info.value - info.maximum):
        return PedalRange(info.minimum, info.maximum)
    return PedalRange(info.maximum, info.minimum)


@dataclass(frozen=True)
class ResolvedAxes:
    steering: CenteredRange
    throttle: PedalRange | None
    brake: PedalRange | None
    clutch: PedalRange | None
    rotation_deg: float


def resolve_axes(config: BridgeConfig, infos: dict[Key, AxisInfo], known_rotation: float | None) -> ResolvedAxes:
    def pedal(pedal_config: PedalConfig) -> PedalRange | None:
        if pedal_config.axis is None:
            return None
        return resolve_pedal_range(pedal_config.range, infos.get(pedal_config.axis))

    rotation = config.steering.rotation_deg or known_rotation or DEFAULT_ROTATION_DEG
    return ResolvedAxes(
        steering=resolve_steering_range(config.steering.range, infos.get(config.steering.axis)),
        throttle=pedal(config.throttle),
        brake=pedal(config.brake),
        clutch=pedal(config.clutch.pedal),
        rotation_deg=rotation,
    )


# --------------------------------------------------------------------------- translator


@dataclass
class _Pulse:
    until: float
    brake: float = 0.0
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class Telemetry:
    """Human-facing numbers for the status line."""

    steering_deg: float
    steering: float
    throttle: float
    brake: float
    clutch: float
    clutch_engaged: bool
    gear: str
    shifter_active: bool


class Translator:
    def __init__(self, config: BridgeConfig, axes: ResolvedAxes) -> None:
        self.config = config
        self.axes = axes
        self.steering_settings = config.steering.settings(axes.rotation_deg)
        self.raw_axes: dict[Key, int] = {}
        self.keys_down: set[Key] = set()
        self.hat: dict[int, int] = {codes.ABS_HAT0X: 0, codes.ABS_HAT0Y: 0}
        self.shifter = ShifterModel(config.shifter)
        self._pending_shifts: deque[ShiftEvent] = deque(maxlen=64)
        self._pulses: list[_Pulse] = []
        self._clutch_engaged = False

    # -- input ---------------------------------------------------------------

    def resync(self, role: str, axes: dict[int, int], keys: set[int], now: float) -> None:
        """Adopt one device's full current state (start-up, after SYN_DROPPED,
        after a reconnect). Differences go through :meth:`feed`, so a shifter
        already in a gate at start-up is seen as that gear."""
        for code, value in axes.items():
            self.feed(role, codes.EV_ABS, code, value, now)
        for key in [k for k in self.keys_down if k[0] == role and k[1] not in keys]:
            self.feed(role, codes.EV_KEY, key[1], 0, now)
        for code in keys:
            if (role, code) not in self.keys_down:
                self.feed(role, codes.EV_KEY, code, 1, now)

    def release_role(self, role: str, now: float) -> None:
        """A device went away: let go of everything it was holding."""
        self.resync(role, {}, set(), now)
        for key in [k for k in self.raw_axes if k[0] == role]:
            del self.raw_axes[key]
            if key[1] in self.hat:
                self.hat[key[1]] = 0
        self._update_clutch(now)

    def feed(self, role: str, event_type: int, code: int, value: int, now: float) -> None:
        if event_type == codes.EV_ABS:
            self.raw_axes[(role, code)] = value
            if code in self.hat:
                self.hat[code] = int(clamp(value, -1, 1))
            if (role, code) == self.config.clutch.pedal.axis:
                self._update_clutch(now)
        elif event_type == codes.EV_KEY:
            if value == 2:  # autorepeat; a held button is already held
                return
            key: Key = (role, code)
            pressed = value != 0
            if pressed:
                self.keys_down.add(key)
            else:
                self.keys_down.discard(key)
            if key in self.config.clutch.keys:
                self._update_clutch(now)
            if self.config.shifter.owns_key(key):
                self._handle_shifts(self.shifter.on_key(key, pressed), now)

    # -- output --------------------------------------------------------------

    def frame(self, now: float) -> PadState:
        self._pulses = [p for p in self._pulses if p.until > now]
        cfg = self.config

        steer_raw = self.raw_axes.get(cfg.steering.axis)
        lx = to_stick(steering_to_unit(steer_raw, self.axes.steering, self.steering_settings)) if steer_raw is not None else 0

        throttle = self._pedal(cfg.throttle, self.axes.throttle)
        brake = self._pedal(cfg.brake, self.axes.brake)
        if self._shifter_active:
            gear = self.shifter.gear
            if gear == REVERSE and cfg.actions.reverse_swaps_pedals:
                # The title reverses on the brake trigger; with the simulated
                # box in R the throttle pedal drives backwards.
                brake, throttle = max(brake, throttle), 0.0
            elif gear == NEUTRAL and cfg.actions.neutral_cuts_throttle:
                throttle = 0.0

        targets: set[str] = set()
        for key in self.keys_down:
            targets.update(cfg.buttons.get(key, ()))
        if cfg.clutch.mode == "button" and self._clutch_engaged:
            targets.update(cfg.clutch.button)
        for pulse in self._pulses:
            brake = max(brake, pulse.brake)
            targets.update(pulse.targets)

        hat_x = self.hat[codes.ABS_HAT0X] if cfg.dpad_passthrough else 0
        hat_y = self.hat[codes.ABS_HAT0Y] if cfg.dpad_passthrough else 0
        sticks = {"ly": 0, "rx": 0}
        buttons: set[str] = set()
        for target in targets:
            if target in DPAD_TARGETS:
                dx, dy = DPAD_TARGETS[target]
                hat_x, hat_y = hat_x or dx, hat_y or dy
            elif target in STICK_TARGETS:
                axis, sign = STICK_TARGETS[target]
                sticks[axis] += sign
            else:
                buttons.add(target)

        return PadState(
            lx=lx,
            ly=to_stick(clamp(sticks["ly"], -1, 1)),
            rx=to_stick(clamp(sticks["rx"], -1, 1)),
            ry=0,
            lt=to_trigger(brake),
            rt=to_trigger(throttle),
            hat_x=hat_x,
            hat_y=hat_y,
            buttons=frozenset(buttons),
        )

    def drain_shift_events(self) -> list[ShiftEvent]:
        """Shift events since the last call (for the log / status line)."""
        events = list(self._pending_shifts)
        self._pending_shifts.clear()
        return events

    def next_deadline(self) -> float | None:
        """When the next pulse ends (the loop must emit a frame then)."""
        return min((p.until for p in self._pulses), default=None)

    def telemetry(self) -> Telemetry:
        cfg = self.config
        steer_raw = self.raw_axes.get(cfg.steering.axis)
        steering_deg = (
            steering_angle_deg(steer_raw, self.axes.steering, self.steering_settings) if steer_raw is not None else 0.0
        )
        steering = steering_to_unit(steer_raw, self.axes.steering, self.steering_settings) if steer_raw is not None else 0.0
        return Telemetry(
            steering_deg=steering_deg,
            steering=steering,
            throttle=self._pedal(cfg.throttle, self.axes.throttle),
            brake=self._pedal(cfg.brake, self.axes.brake),
            clutch=self._pedal(cfg.clutch.pedal, self.axes.clutch),
            clutch_engaged=self._clutch_engaged,
            gear=gear_label(self.shifter.gear),
            shifter_active=self._shifter_active,
        )

    # -- internals -----------------------------------------------------------

    @property
    def _shifter_active(self) -> bool:
        return self.config.shifter.mode != ShifterMode.NONE

    def _pedal(self, pedal_config: PedalConfig, rng: PedalRange | None) -> float:
        if pedal_config.axis is None or rng is None:
            return 0.0
        raw = self.raw_axes.get(pedal_config.axis)
        return 0.0 if raw is None else pedal_to_unit(raw, rng, pedal_config.settings)

    def _update_clutch(self, now: float) -> None:
        clutch = self.config.clutch
        engaged = any(key in self.keys_down for key in clutch.keys)
        if not engaged and clutch.pedal.axis is not None:
            engaged = self._pedal(clutch.pedal, self.axes.clutch) >= clutch.threshold
        if engaged != self._clutch_engaged:
            self._clutch_engaged = engaged
            if clutch.mode == "gate":
                self._handle_shifts(self.shifter.set_clutch(engaged), now)

    def _handle_shifts(self, events: list[ShiftEvent], now: float) -> None:
        actions = self.config.actions
        for event in events:
            self._pending_shifts.append(event)
            action = actions.action_for(event.kind)
            if action.kind == "brake_tap":
                self._pulses.append(_Pulse(until=now + actions.brake_tap_ms / 1000.0, brake=actions.brake_tap_strength))
            elif action.kind == "tap":
                self._pulses.append(_Pulse(until=now + actions.tap_ms / 1000.0, targets=action.targets))
