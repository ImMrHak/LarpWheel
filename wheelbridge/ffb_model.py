"""Synthesized force feedback for wheels that only take a constant force.

Why this exists. The game sends nothing but two rumble motor levels (see
:mod:`wheelbridge.ffb`). Logitech's lg4ff driver (G29, G27, DFGT) cannot play
rumble at all: it exposes ``FF_CONSTANT``, ``FF_GAIN`` and ``FF_AUTOCENTER``
only. Without help the rim is a loose, weightless potentiometer. That is
what "it's loose, not like a racing game" means.

What we can do without the game's physics is what a wheel needs to *feel*
like a car's steering, computed from the wheel's own motion:

* **self-centring** (caster): a spring towards centre, proportional to the
  steering angle. This is the weight you lean against in a corner.
* **damping**: a force against steering *speed*. It removes twitch and the
  "free spinning" feel, and makes quick corrections feel deliberate.
* **friction**: a small constant resistance against motion, like a steering
  rack's seals. It hides the wheel's own gear cogging at low speed.
* **vibration from rumble**: the game's rumble level (skids, crashes, rough
  ground) rendered as a square-wave wobble of the same constant force. A
  constant-force-only wheel has no other way to shake.
* **shift pulses**: a short "clunk" when the simulated gear engages and a
  rough buzz when it grinds, so the H-pattern can be felt in the hands.

All of it adds up to *one* signed number per tick, played as a single
``FF_CONSTANT`` effect that is re-uploaded in place. Everything in this module
is pure (no evdev, no clock reads), so the tests drive it with a fake clock.

Limits that no tuning fixes: the force does not know the car's speed, grip
or tyre load. It weighs the same parked as at 200 km/h and does not go light
when the front tyres slide. That would need the game's physics state.

Sign convention (positive force pushes the rim towards *increasing raw
steering*, i.e. clockwise / right on a G29). See :func:`constant_effect_params`
for how that maps onto the kernel's ``direction`` field, and
``ffb.feel.constant_invert`` for wheels that turn out the other way round.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Steering speed (in lock-widths per second, see ForceModel.step) at which
# damping reaches its configured strength. A brisk 180° correction on a
# 360°-lock setup is ~1 lock-width in a quarter second = 4/s.
DAMPING_FULL_SPEED = 4.0
# Speed at which friction is fully developed. Below it the friction term fades
# in smoothly (tanh) so a wheel held still does not chatter between +f and -f.
FRICTION_RAMP_SPEED = 0.25
# Velocity is the low-passed finite difference of the position. Raw
# differences of a 16-bit axis read at tick rate jump by whole counts; this
# keeps that quantisation out of the damping force.
VELOCITY_FILTER_S = 0.015
# Below this the wheel counts as still (the model stops asking for ticks).
STILL_SPEED = 0.01
# The ±32767 range of ff_constant_effect.level.
LEVEL_MAX = 0x7FFF

# ``struct ff_effect.direction``: linux/input.h labels 0x4000 "left" and
# 0xC000 "right". As in DirectInput (and SDL's haptic docs), a direction names
# the side the force comes *from*. ff-memless turns a constant force into
# x = sin(direction) * level, so 0x4000 gives x = +level, and lg4ff sends
# 0x80 + x to the wheel. A positive level at 0x4000 therefore pushes towards
# +X (right). Not yet confirmed on a real G29, hence `constant_invert`.
DIRECTION_POSITIVE_X = 0x4000


@dataclass(frozen=True)
class FeelSettings:
    """``[ffb.feel]``. Strengths are fractions of the wheel's full constant
    force (after ``ffb.gain``); see wheel.toml for what each one feels like."""

    self_center: float = 0.40
    damping: float = 0.30
    friction: float = 0.06
    vibration_from_rumble: float = 0.35
    vibration_hz: float = 45.0
    # Extra self-centring under throttle/brake load: 0 = one constant weight,
    # 0.6 = 60% heavier while the pedals are buried (the car is moving), light
    # again when coasting or parked.
    weight_from_load: float = 0.0
    constant_invert: bool = False
    update_ms: int = 10
    deadband: float = 0.01

    def __post_init__(self) -> None:
        for name in ("self_center", "damping", "friction", "vibration_from_rumble", "weight_from_load"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"ffb.feel.{name} must be 0..1, got {value}")
        if not 1.0 <= self.vibration_hz <= 200.0:
            raise ValueError(f"ffb.feel.vibration_hz must be 1..200, got {self.vibration_hz}")
        if not 2 <= self.update_ms <= 100:
            raise ValueError(f"ffb.feel.update_ms must be 2..100, got {self.update_ms}")
        if not 0.0 <= self.deadband <= 0.2:
            raise ValueError(f"ffb.feel.deadband must be 0..0.2, got {self.deadband}")

    @property
    def tick_s(self) -> float:
        return self.update_ms / 1000.0

    @property
    def vibration_half_ticks(self) -> int:
        """Ticks per half wave. The force can only change once per tick, so
        the frequency snaps to what the tick can draw: an even square wave
        beats a sampled sine that aliases into a 10 Hz wobble."""
        return max(1, round(1.0 / (2.0 * self.vibration_hz * self.tick_s)))

    @property
    def effective_vibration_hz(self) -> float:
        return 1.0 / (2.0 * self.vibration_half_ticks * self.tick_s)


# --------------------------------------------------------------------------- pulses


class PulseKind:
    ENGAGE = "engage"  # one jolt and a smaller rebound: the gear dropping in
    GRIND = "grind"  # tick-rate buzz: teeth that will not mesh


@dataclass(frozen=True)
class Pulse:
    kind: str
    strength: float  # 0..1
    start: float  # seconds (same clock as step())
    duration: float  # seconds

    def end(self) -> float:
        return self.start + self.duration


def pulse_force(pulse: Pulse, now: float, tick_index: int) -> float:
    """Signed force of one pulse at ``now``; 0 outside it. The envelope decays
    linearly so the pulse ends without a step the hands would read as a
    second knock."""
    elapsed = now - pulse.start
    if elapsed < 0.0 or elapsed >= pulse.duration or pulse.strength <= 0.0:
        return 0.0
    envelope = pulse.strength * (1.0 - elapsed / pulse.duration)
    if pulse.kind == PulseKind.GRIND:
        return envelope if tick_index % 2 == 0 else -envelope
    # ENGAGE: push one way for the first half, rebound for the second.
    return envelope if elapsed < pulse.duration / 2.0 else -envelope


def clunk_for_shift(kind: str, engage: float, grind: float, clunk_ms: int, grind_ms: int, now: float) -> Pulse | None:
    """Which pulse a shift event earns. ``kind`` is a ShiftKind value.
    Moving *into* a gear (any direction, reverse included) clunks; a grind
    buzzes; popping out to neutral is silent, as it is in a real box."""
    if kind == "grind":
        return Pulse(PulseKind.GRIND, grind, now, grind_ms / 1000.0) if grind > 0 else None
    if kind in ("upshift", "downshift", "engage", "reverse"):
        return Pulse(PulseKind.ENGAGE, engage, now, clunk_ms / 1000.0) if engage > 0 else None
    return None


# --------------------------------------------------------------------------- model


@dataclass
class ForceBreakdown:
    """The parts of the last computed force, for the status/menu readout."""

    spring: float = 0.0
    damping: float = 0.0
    friction: float = 0.0
    vibration: float = 0.0
    pulses: float = 0.0
    total: float = 0.0


@dataclass
class ForceModel:
    """Turns (steering position, rumble level, time) into one signed force.

    ``position`` is the physical wheel angle as a fraction of half the
    configured lock, in *device* direction (positive = raw value above
    centre), clamped to ±1. It deliberately skips the dead zone, curve,
    anti-dead-zone and smoothing that shape the pad output: the
    anti-dead-zone jumps to 0.18 one count off centre, and a spring that
    followed it would kick the rim back and forth around centre.
    """

    settings: FeelSettings = field(default_factory=FeelSettings)
    velocity: float = 0.0  # lock-widths per second, filtered
    last_position: float | None = None
    last_tick: float | None = None
    ticks: int = 0
    pulses: list[Pulse] = field(default_factory=list)
    last: ForceBreakdown = field(default_factory=ForceBreakdown)

    def reconfigure(self, settings: FeelSettings) -> None:
        self.settings = settings

    def add_pulse(self, pulse: Pulse | None) -> None:
        if pulse is not None and pulse.strength > 0.0 and pulse.duration > 0.0:
            self.pulses.append(pulse)

    def due(self, now: float) -> bool:
        return self.last_tick is None or now - self.last_tick >= self.settings.tick_s - 1e-6

    def active(self, now: float, rumble: float, position: float | None) -> bool:
        """Whether the force can still change without new input. While true
        the loop must keep calling :meth:`step` every tick."""
        return (
            rumble > 0.0
            or any(p.end() > now for p in self.pulses)
            or abs(self.velocity) > STILL_SPEED
            or (position is not None and position != self.last_position)
            or self.last.vibration != 0.0
            or self.last.pulses != 0.0
        )

    def next_tick(self) -> float:
        return (self.last_tick or 0.0) + self.settings.tick_s

    def step(self, position: float | None, rumble: float, now: float, load: float = 0.0) -> float:
        """Advance one tick and return the signed force in -1..1. ``load`` is
        the driver's pedal effort 0..1 (0 coasting/parked, 1 buried) and only
        scales the self-centring weight."""
        s = self.settings
        dt = s.tick_s if self.last_tick is None else max(1e-4, min(0.1, now - self.last_tick))
        self.last_tick = now
        self.ticks += 1

        if position is None:
            # No steering axis (wheel lost / never seen): no spring, and the
            # velocity is unknown, so drop it instead of guessing.
            self.velocity = 0.0
            self.last_position = None
        else:
            if self.last_position is not None:
                raw_velocity = (position - self.last_position) / dt
                alpha = dt / (VELOCITY_FILTER_S + dt)
                self.velocity += alpha * (raw_velocity - self.velocity)
            self.last_position = position

        load = max(0.0, min(1.0, load))
        spring = -s.self_center * (1.0 + s.weight_from_load * load) * position if position is not None else 0.0
        damping = -s.damping * max(-1.0, min(1.0, self.velocity / DAMPING_FULL_SPEED))
        friction = -s.friction * math.tanh(self.velocity / FRICTION_RAMP_SPEED)

        amplitude = max(0.0, min(1.0, rumble)) * s.vibration_from_rumble
        vibration = 0.0
        if amplitude > 0.0:
            # Flip every half wave, counted in ticks (see vibration_half_ticks).
            phase = (self.ticks // s.vibration_half_ticks) % 2
            vibration = amplitude if phase == 0 else -amplitude

        self.pulses = [p for p in self.pulses if p.end() > now]
        pulses = sum(pulse_force(p, now, self.ticks) for p in self.pulses)

        total = max(-1.0, min(1.0, spring + damping + friction + vibration + pulses))
        self.last = ForceBreakdown(spring, damping, friction, vibration, pulses, total)
        return total


def constant_effect_params(force: float, invert: bool) -> tuple[int, int]:
    """Signed -1..1 force -> (``ff_constant_effect.level``, ``direction``).
    Direction is fixed and the level carries the sign, so re-uploads only
    ever change one field."""
    force = max(-1.0, min(1.0, force))
    if invert:
        force = -force
    return int(round(force * LEVEL_MAX)), DIRECTION_POSITIVE_X
