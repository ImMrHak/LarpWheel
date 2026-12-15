"""Pure mapping math: raw wheel/pedal values -> Xbox 360 pad values.

Nothing here touches a device, so every function is unit-tested with
synthetic numbers. The output ranges are what XInput carries and what larp
forwards to the title untouched (larp's ``host::convert`` divides the thumb
by 32767 and the triggers by 255, and applies no dead zone of its own, the
title does):

* sticks: -32768..32767 (positive X = right; evdev Y positive = *down*)
* triggers: 0..255
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

STICK_MIN = -32768
STICK_MAX = 32767
TRIGGER_MAX = 255

# The title's own stick dead zone, as larp documents it
# (`gameinput/mouse.rs`: "The game's stick dead zone ... DRAG_DEAD_ZONE = 0.24").
# Setting `steering.anti_deadzone` near this makes the first degree of wheel
# rotation move the car instead of vanishing into that dead zone.
GAME_STICK_DEAD_ZONE = 0.24


# --------------------------------------------------------------------------- ranges


@dataclass(frozen=True)
class CenteredRange:
    """Raw extents of a centred axis (steering). ``mid`` is where the wheel rests."""

    minimum: int
    middle: int
    maximum: int

    def __post_init__(self) -> None:
        if not self.minimum < self.maximum:
            raise ValueError(f"steering range needs min < max, got {self.minimum}..{self.maximum}")
        if not self.minimum <= self.middle <= self.maximum:
            raise ValueError(
                f"steering centre {self.middle} lies outside {self.minimum}..{self.maximum}"
            )


@dataclass(frozen=True)
class PedalRange:
    """Raw value at rest and fully pressed. ``rest > full`` means an inverted pedal
    (Logitech pedals read 255 released, 0 floored), handled without a flag."""

    rest: int
    full: int

    def __post_init__(self) -> None:
        if self.rest == self.full:
            raise ValueError(f"pedal range is empty (rest == full == {self.rest})")


def normalize_centered(raw: int, rng: CenteredRange) -> float:
    """Map raw to -1..1 with each half scaled separately, so an off-centre
    ``middle`` (a wheel whose centre is not the arithmetic mid) still reads 0
    at rest and reaches +/-1 at each end stop."""
    if raw >= rng.middle:
        span = rng.maximum - rng.middle
        value = (raw - rng.middle) / span if span else 0.0
    else:
        span = rng.middle - rng.minimum
        value = (raw - rng.middle) / span if span else 0.0
    return clamp(value, -1.0, 1.0)


def normalize_pedal(raw: int, rng: PedalRange) -> float:
    """Map raw to 0..1 travel, 0 at rest."""
    return clamp((raw - rng.rest) / (rng.full - rng.rest), 0.0, 1.0)


# --------------------------------------------------------------------------- shaping


@dataclass(frozen=True)
class Curve:
    """Response curve. ``gamma`` > 1 softens the centre (fine control at small
    inputs), < 1 sharpens it. ``linear`` ignores gamma."""

    kind: str = "linear"
    gamma: float = 1.0

    def __post_init__(self) -> None:
        if self.kind not in ("linear", "gamma"):
            raise ValueError(f"curve must be 'linear' or 'gamma', got {self.kind!r}")
        if not (0.1 <= self.gamma <= 10.0):
            raise ValueError(f"gamma {self.gamma} outside 0.1..10")


def apply_curve(value: float, curve: Curve) -> float:
    """Shape a signed or unsigned unit value; the sign is preserved."""
    if curve.kind == "linear" or value == 0.0:
        return value
    return math.copysign(abs(value) ** curve.gamma, value)


def apply_centered_deadzone(value: float, deadzone: float) -> float:
    """Zero inside ``deadzone`` and rescale the rest so the output still spans
    the full range (no jump at the edge of the dead zone)."""
    if not 0.0 <= deadzone < 1.0:
        raise ValueError(f"deadzone {deadzone} outside 0..<1")
    magnitude = abs(value)
    if magnitude <= deadzone:
        return 0.0
    return math.copysign((magnitude - deadzone) / (1.0 - deadzone), value)


def apply_pedal_window(value: float, deadzone: float, saturation: float) -> float:
    """Ignore the first ``deadzone`` of travel and treat ``saturation`` and
    beyond as fully pressed (worn pedals and load cells rarely hit 100%; larp
    does the same for DualSense triggers at 95%)."""
    if not 0.0 <= deadzone < saturation <= 1.0:
        raise ValueError(f"pedal window needs 0 <= deadzone < saturation <= 1, got {deadzone}, {saturation}")
    if value <= deadzone:
        return 0.0
    if value >= saturation:
        return 1.0
    return (value - deadzone) / (saturation - deadzone)


def apply_anti_deadzone(value: float, anti_deadzone: float) -> float:
    """Lift any non-zero input past the *game's* dead zone: output magnitude
    starts at ``anti_deadzone`` and still ends at 1."""
    if not 0.0 <= anti_deadzone < 1.0:
        raise ValueError(f"anti_deadzone {anti_deadzone} outside 0..<1")
    if value == 0.0 or anti_deadzone == 0.0:
        return value
    return math.copysign(anti_deadzone + (1.0 - anti_deadzone) * abs(value), value)


def clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def to_stick(value: float) -> int:
    """-1..1 -> -32768..32767, symmetric about 0 (each half scaled to its own end)."""
    value = clamp(value, -1.0, 1.0)
    scaled = round(value * (STICK_MAX if value >= 0 else -STICK_MIN))
    return int(clamp(scaled, STICK_MIN, STICK_MAX))


def to_trigger(value: float) -> int:
    return int(round(clamp(value, 0.0, 1.0) * TRIGGER_MAX))


# --------------------------------------------------------------------------- steering / pedals


@dataclass(frozen=True)
class SteeringSettings:
    """``rotation_deg``: the physical lock-to-lock range the raw axis covers
    (set on the wheel/driver, e.g. 900 on a G29). ``lock_deg``: lock-to-lock
    degrees that produce full stick; less than rotation means you reach full
    stick before the end stop, which suits an arcade handling model."""

    rotation_deg: float = 900.0
    lock_deg: float = 360.0
    deadzone_deg: float = 0.0
    invert: bool = False
    curve: Curve = field(default_factory=Curve)
    anti_deadzone: float = 0.0

    def __post_init__(self) -> None:
        if self.rotation_deg <= 0:
            raise ValueError("steering.rotation_deg must be > 0")
        if not 0 < self.lock_deg <= self.rotation_deg:
            raise ValueError(
                f"steering.lock_deg ({self.lock_deg}) must be > 0 and <= rotation_deg ({self.rotation_deg})"
            )
        if not 0 <= self.deadzone_deg < self.lock_deg / 2:
            raise ValueError("steering.deadzone_deg must be >= 0 and smaller than half the lock")


def steering_angle_deg(raw: int, rng: CenteredRange, settings: SteeringSettings) -> float:
    """Wheel angle in degrees, negative = left."""
    unit = normalize_centered(raw, rng)
    if settings.invert:
        unit = -unit
    return unit * settings.rotation_deg / 2.0


def steering_to_unit(raw: int, rng: CenteredRange, settings: SteeringSettings) -> float:
    """Raw steering -> -1..1 stick deflection (before integer scaling)."""
    angle = steering_angle_deg(raw, rng, settings)
    half_lock = settings.lock_deg / 2.0
    unit = clamp(angle / half_lock, -1.0, 1.0)
    unit = apply_centered_deadzone(unit, settings.deadzone_deg / half_lock)
    unit = apply_curve(unit, settings.curve)
    return apply_anti_deadzone(unit, settings.anti_deadzone)


def steering_to_stick(raw: int, rng: CenteredRange, settings: SteeringSettings) -> int:
    return to_stick(steering_to_unit(raw, rng, settings))


@dataclass(frozen=True)
class PedalSettings:
    deadzone: float = 0.03
    saturation: float = 0.97
    curve: Curve = field(default_factory=Curve)

    def __post_init__(self) -> None:
        apply_pedal_window(0.5, self.deadzone, self.saturation)  # validates the window


def pedal_to_unit(raw: int, rng: PedalRange, settings: PedalSettings) -> float:
    travel = normalize_pedal(raw, rng)
    travel = apply_pedal_window(travel, settings.deadzone, settings.saturation)
    return apply_curve(travel, settings.curve)


# --------------------------------------------------------------------------- smoothing


@dataclass
class LowPass:
    """One-pole low-pass with a time constant, for the steering angle.

    Why: the pad only carries what the game samples once a frame, so jitter
    of a count or two and the staircase of a fast turn read as twitch in the
    car. A short time constant (``steering.smoothing_ms``, ~12 ms) rounds
    those off while adding less than one 60 fps frame of lag. The update is
    exact for any step size (``1 - exp(-dt/tau)``), so it behaves the same
    whether the wheel reports at 125 Hz or 1 kHz. ``tau_ms == 0`` is a plain
    pass-through. The response to a step is monotonic: no overshoot.
    """

    tau_ms: float = 0.0
    value: float | None = None
    last_time: float | None = None

    # Closer than this to the target counts as there (< 1 stick count).
    SETTLE = 1.0 / 65536

    def reset(self) -> None:
        self.value = None
        self.last_time = None

    def update(self, target: float, now: float) -> float:
        if self.tau_ms <= 0.0 or self.value is None or self.last_time is None:
            self.value, self.last_time = target, now
            return target
        dt = now - self.last_time
        if dt > 0.0:
            self.value += (target - self.value) * (1.0 - math.exp(-dt * 1000.0 / self.tau_ms))
            self.last_time = now
        if abs(target - self.value) < self.SETTLE:
            self.value = target
        return self.value

    def settled(self, target: float | None) -> bool:
        return target is None or self.value is None or self.value == target


# --------------------------------------------------------------------------- pad vocabulary

# Real pad buttons of the virtual Xbox 360 pad.
PAD_BUTTONS: tuple[str, ...] = ("A", "B", "X", "Y", "LB", "RB", "BACK", "START", "GUIDE", "L3", "R3")
# Pseudo targets that drive the hat or a stick axis.
DPAD_TARGETS: dict[str, tuple[int, int]] = {
    "DPAD_UP": (0, -1),
    "DPAD_DOWN": (0, 1),
    "DPAD_LEFT": (-1, 0),
    "DPAD_RIGHT": (1, 0),
}
STICK_TARGETS: dict[str, tuple[str, int]] = {
    # Lean on bikes is the left stick's Y (larp: Shift / Ctrl lean = stick up / down).
    "LEAN_FWD": ("ly", -1),
    "LEAN_BACK": ("ly", 1),
    # Swing the camera; right stick X.
    "LOOK_LEFT": ("rx", -1),
    "LOOK_RIGHT": ("rx", 1),
}

# What the title does with each button at the wheel, taken from larp's
# Classic PC profile, which uses the game's Default controller scheme
# (`gameinput/mouse.rs` CONTROLS + `eval_buttons`, docs/controls-and-input.md).
SEMANTIC_ALIASES: dict[str, tuple[str, ...]] = {
    "HANDBRAKE": ("A",),          # "jump on foot ... handbrake in vehicles"
    "HORN": ("L3",),              # "sprint on foot, horn in vehicles" / NOS on boost cars
    "LOOK_BEHIND": ("R3",),       # "Right stick click: look behind you"
    "HEADLIGHTS": ("X",),         # "toggles headlights (presses X)"
    "RADIO": ("DPAD_LEFT",),      # "D-pad Left ... indicator / vehicle menu at the wheel"
    "ENTER_EXIT": ("Y",),         # "Xbox Y: enter, hijack, or exit vehicles"
    "FIRE": ("RB",),              # "fire from vehicles"
    "WEAPON_WHEEL": ("LB",),
    "PHONE": ("DPAD_UP",),
    "MAP": ("BACK",),
    "PAUSE": ("START",),
    "FOCUS": ("L3", "R3"),        # larp: Focus / Special = LS + RS click
    "LARP_MENU": ("BACK", "START"),  # larp: View + Menu opens the F10 overlay
}

ALL_PRIMITIVE_TARGETS: frozenset[str] = frozenset(PAD_BUTTONS) | frozenset(DPAD_TARGETS) | frozenset(STICK_TARGETS)


def expand_target(target: str) -> tuple[str, ...]:
    """Resolve a config target (``"HANDBRAKE"``, ``"a"``, ``"dpad_left"``) to primitives."""
    key = target.strip().upper()
    if key in SEMANTIC_ALIASES:
        return SEMANTIC_ALIASES[key]
    if key in ALL_PRIMITIVE_TARGETS:
        return (key,)
    known = sorted(ALL_PRIMITIVE_TARGETS | set(SEMANTIC_ALIASES))
    raise ValueError(f"unknown pad target {target!r}; known: {', '.join(known)}")


@dataclass(frozen=True)
class PadState:
    """One frame of the virtual pad, already in wire units."""

    lx: int = 0
    ly: int = 0
    rx: int = 0
    ry: int = 0
    lt: int = 0
    rt: int = 0
    hat_x: int = 0
    hat_y: int = 0
    buttons: frozenset[str] = frozenset()

    def describe(self) -> str:
        pressed = ",".join(sorted(self.buttons)) or "-"
        return (
            f"LX={self.lx:+6d} LY={self.ly:+6d} RX={self.rx:+6d} LT={self.lt:3d} RT={self.rt:3d} "
            f"hat=({self.hat_x:+d},{self.hat_y:+d}) btn={pressed}"
        )


NEUTRAL_PAD = PadState()
