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
    LowPass,
    PadState,
    PedalRange,
    SteeringSettings,
    apply_anti_deadzone,
    apply_centered_deadzone,
    apply_curve,
    clamp,
    expand_target,
    normalize_centered,
    pedal_to_unit,
    steering_angle_deg,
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
    ShiftKind,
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
    shifts: int = 0
    grinds: int = 0


# While the steering filter is still converging, ask the loop for a frame at
# least this often, so the pad keeps moving after the wheel stops reporting.
SMOOTHING_FRAME_S = 0.004


def shape_steering(fraction: float, settings: SteeringSettings) -> float:
    """Lock fraction (angle / half lock, -1..1) -> stick deflection: the
    dead zone, curve and anti-dead-zone half of ``steering_to_unit``. Split
    out so the low-pass can sit between the angle and the shaping: smoothing
    the shaped value would blur the anti-dead-zone's crisp edge at centre."""
    unit = apply_centered_deadzone(fraction, settings.deadzone_deg / (settings.lock_deg / 2.0))
    unit = apply_curve(unit, settings.curve)
    return apply_anti_deadzone(unit, settings.anti_deadzone)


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
        self._clutch_press = 0.0  # pedal travel past the top, 0..1
        self._drive_load = 0.0  # pedal effort for the FFB weight, 0..1
        self._shifts = 0  # gears engaged so far (any direction)
        self._grinds = 0  # shifts refused for want of the clutch
        self._motion = 0.0  # synthetic 0..1 speed estimate for overgear_from
        self._disengaged_since: float | None = None  # when N / clutch-in began
        self._steer_filter = LowPass(config.steering.smoothing_ms)
        self._last_frame: float | None = None

    def reconfigure(self, config: BridgeConfig, axes: ResolvedAxes, now: float) -> None:
        """Swap settings while driving (settings menu "Apply live").

        Everything that is *state* survives: raw axes, held keys, the
        simulated gear, running pulses and the filter's current value, so the
        next frame continues from where the last one was instead of jumping.
        Settings are validated before anything is touched (SteeringSettings
        raises ValueError), so a rejected change leaves the translator as it was.
        """
        steering_settings = config.steering.settings(axes.rotation_deg)
        self.config = config
        self.axes = axes
        self.steering_settings = steering_settings
        self._steer_filter.tau_ms = config.steering.smoothing_ms
        self._handle_shifts(self.shifter.reconfigure(config.shifter), now)
        # A new clutch threshold can flip "clutch in" without the pedal moving.
        self._update_clutch(now)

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
        dt = 0.0 if self._last_frame is None else max(0.0, min(0.25, now - self._last_frame))
        self._pulses = [p for p in self._pulses if p.until > now]
        self._last_frame = now
        cfg = self.config

        steering = self._smoothed_steering(now)
        lx = to_stick(shape_steering(steering, self.steering_settings)) if steering is not None else 0

        throttle = self._pedal(cfg.throttle, self.axes.throttle)
        brake = self._pedal(cfg.brake, self.axes.brake)
        hold_handbrake = False
        if self._shifter_active:
            gear = self.shifter.gear
            self._drive_load = max(throttle, brake)
            engagement = self._clutch_engagement() if cfg.actions.clutch_cuts_throttle else 1.0
            in_neutral = gear == NEUTRAL
            disengaged = in_neutral or engagement <= 0.0
            # The handbrake hold waits out neutral_handbrake_delay_ms: a shift
            # dips the clutch and passes through N, and grabbing the handbrake
            # for that moment braked the car on every gear change.
            if disengaged:
                if self._disengaged_since is None:
                    self._disengaged_since = now
            else:
                self._disengaged_since = None
            hold = (
                cfg.actions.neutral_handbrake
                and disengaged
                and self._disengaged_since is not None
                and now - self._disengaged_since >= cfg.actions.neutral_handbrake_delay_ms / 1000.0
            )
            if hold:
                # Neutral, or the clutch held fully in: the engine answers the
                # throttle (revs) while the handbrake holds the car, like a
                # standing car with the clutch down. No drive reaches the road.
                hold_handbrake = True
            else:
                if gear == REVERSE and cfg.actions.reverse_swaps_pedals:
                    # The title reverses on the brake trigger; with the simulated
                    # box in R the throttle pedal drives backwards.
                    brake, throttle = max(brake, throttle), 0.0
                if engagement < 1.0:
                    # Releasing the clutch through clutch.slip lets the drive
                    # in progressively, like a launch.
                    brake *= engagement
                    throttle *= engagement
                if in_neutral:
                    if cfg.actions.neutral_cuts_throttle or cfg.actions.neutral_handbrake:
                        throttle = 0.0
                elif gear >= 1:
                    if (
                        cfg.actions.overgear_from > 0
                        and gear >= cfg.actions.overgear_from
                        and self._motion < 0.15
                    ):
                        # A high gear engaged from a standstill would stall:
                        # no pull until the car is rolling in a lower gear.
                        throttle = 0.0
                    else:
                        # A low gear only gets part of the engine; shifting up
                        # unlocks the rest, so the shifter drives the car.
                        throttle = min(throttle, cfg.actions.throttle_cap(gear))
                    # Coasting in gear drags the engine (low gears most).
                    if cfg.actions.engine_brake > 0.0 and throttle < 0.02 and engagement > 0.5:
                        brake = max(brake, cfg.actions.engine_brake_for(gear, cfg.shifter.gears))
        else:
            self._drive_load = max(throttle, brake)

        targets: set[str] = set()
        for key in self.keys_down:
            targets.update(cfg.buttons.get(key, ()))
        if hold_handbrake:
            targets.update(expand_target("HANDBRAKE"))
        if cfg.clutch.mode == "button" and self._clutch_engaged:
            targets.update(cfg.clutch.button)
        for pulse in self._pulses:
            brake = max(brake, pulse.brake)
            targets.update(pulse.targets)

        # Synthetic speed for overgear_from: the game exposes no speed, so the
        # bridge integrates what it sends - drive builds it, drag and braking
        # bleed it. Only the "is it rolling" threshold relies on it.
        self._motion = min(1.0, max(0.0, self._motion + dt * (0.9 * throttle - 0.35 * self._motion - 1.2 * brake)))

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
        """When the loop must emit the next frame: a pulse ends, or the
        steering filter has not yet caught up with the wheel."""
        deadlines = [p.until for p in self._pulses]
        if not self._steer_filter.settled(self._steering_fraction()):
            deadlines.append((self._last_frame or 0.0) + SMOOTHING_FRAME_S)
        return min(deadlines, default=None)

    def ffb_position(self) -> float | None:
        """Physical wheel position for the force model: the angle as a
        fraction of half the lock, clamped to ±1, in *device* direction
        (``steering.invert`` ignored, since a force acts on the device axis),
        with no dead zone, curve or smoothing."""
        raw = self.raw_axes.get(self.config.steering.axis)
        if raw is None:
            return None
        s = self.steering_settings
        angle = normalize_centered(raw, self.axes.steering) * s.rotation_deg / 2.0
        return clamp(angle / (s.lock_deg / 2.0), -1.0, 1.0)

    def telemetry(self) -> Telemetry:
        cfg = self.config
        steer_raw = self.raw_axes.get(cfg.steering.axis)
        steering_deg = (
            steering_angle_deg(steer_raw, self.axes.steering, self.steering_settings) if steer_raw is not None else 0.0
        )
        # What the pad got on the last frame (filtered), not a fresh value:
        # telemetry must not advance the filter.
        filtered = self._steer_filter.value
        steering = shape_steering(filtered, self.steering_settings) if steer_raw is not None and filtered is not None else 0.0
        return Telemetry(
            steering_deg=steering_deg,
            steering=steering,
            throttle=self._pedal(cfg.throttle, self.axes.throttle),
            brake=self._pedal(cfg.brake, self.axes.brake),
            clutch=self._pedal(cfg.clutch.pedal, self.axes.clutch),
            clutch_engaged=self._clutch_engaged,
            gear=gear_label(self.shifter.gear),
            shifter_active=self._shifter_active,
            shifts=self._shifts,
            grinds=self._grinds,
        )

    # -- internals -----------------------------------------------------------

    def _steering_fraction(self) -> float | None:
        """Angle / half lock, clamped: the value the low-pass filters."""
        raw = self.raw_axes.get(self.config.steering.axis)
        if raw is None:
            return None
        angle = steering_angle_deg(raw, self.axes.steering, self.steering_settings)
        return clamp(angle / (self.steering_settings.lock_deg / 2.0), -1.0, 1.0)

    def _smoothed_steering(self, now: float) -> float | None:
        target = self._steering_fraction()
        if target is None:
            self._steer_filter.reset()
            return None
        return self._steer_filter.update(target, now)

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
        by_key = any(key in self.keys_down for key in clutch.keys)
        pedal = self._pedal(clutch.pedal, self.axes.clutch)
        self._clutch_press = 1.0 if by_key else pedal
        engaged = self._clutch_press >= clutch.threshold
        if engaged != self._clutch_engaged:
            self._clutch_engaged = engaged
            if clutch.mode == "gate":
                self._handle_shifts(self.shifter.set_clutch(engaged), now)

    def _clutch_engagement(self) -> float:
        """Drive not cut by the clutch: 1 fully engaged, 0 fully disengaged.
        Between threshold - slip and threshold it slips linearly."""
        clutch = self.config.clutch
        slip = min(clutch.slip, clutch.threshold)
        if slip <= 0.0:
            return 0.0 if self._clutch_engaged else 1.0
        press = self._clutch_press
        if press >= clutch.threshold:
            return 0.0
        low = clutch.threshold - slip
        if press <= low:
            return 1.0
        return (clutch.threshold - press) / slip

    def ffb_load(self) -> float:
        """Driver pedal effort 0..1 for the FFB weight (heavy under throttle
        or brake, light coasting or parked)."""
        return self._drive_load

    def _handle_shifts(self, events: list[ShiftEvent], now: float) -> None:
        actions = self.config.actions
        for event in events:
            self._pending_shifts.append(event)
            if event.kind == ShiftKind.GRIND:
                self._grinds += 1
            elif event.kind != ShiftKind.NEUTRAL:
                self._shifts += 1  # a gear engaged (any direction)
            action = actions.action_for(event.kind)
            if action.kind == "brake_tap":
                self._pulses.append(_Pulse(until=now + actions.brake_tap_ms / 1000.0, brake=actions.brake_tap_strength))
            elif action.kind == "tap":
                self._pulses.append(_Pulse(until=now + actions.tap_ms / 1000.0, targets=action.targets))
