"""Simulated transmission: H-pattern and sequential shifter state.

**What this is not:** the title drives every car through its own automatic
gearbox and exposes no gear state or manual-shift input to a gamepad (larp's
racing-wheel slot is a stub and XInput has no gear field). Nothing here
changes the car's real gear. The model keeps a *simulated* gear so the
shifter feels connected: it is shown in the status line, it can gate shifts on
the clutch, and its transitions can fire controls the game *does* have
(a short brake tap on a downshift, a handbrake flick, swapping the pedals
while in reverse, ...) through :class:`ShiftActions`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

REVERSE = -1
NEUTRAL = 0


class ShifterMode(str, Enum):
    NONE = "none"
    HPATTERN = "hpattern"
    SEQUENTIAL = "sequential"
    BOTH = "both"


class ShiftKind(str, Enum):
    UPSHIFT = "upshift"
    DOWNSHIFT = "downshift"
    REVERSE = "reverse"
    NEUTRAL = "neutral"
    ENGAGE = "engage"  # back into the same gear it left via neutral (2 -> N -> 2)
    GRIND = "grind"  # shift attempted without the clutch while require_clutch is on


@dataclass(frozen=True)
class ShiftEvent:
    kind: ShiftKind
    from_gear: int
    to_gear: int


def gear_label(gear: int) -> str:
    return "R" if gear == REVERSE else "N" if gear == NEUTRAL else str(gear)


Key = tuple[str, int]  # (device role, evdev code)


@dataclass(frozen=True)
class ShifterSettings:
    mode: ShifterMode = ShifterMode.NONE
    gears: int = 6
    require_clutch: bool = False
    # Sequential boxes do not need the clutch in real cars; keep paddles free
    # even when require_clutch gates the H-pattern.
    sequential_needs_clutch: bool = False
    sequential_reverse: bool = True
    hpattern_gates: dict[Key, int] = field(default_factory=dict)  # key -> gear (-1 = R)
    sequential_up: frozenset[Key] = frozenset()
    sequential_down: frozenset[Key] = frozenset()

    def __post_init__(self) -> None:
        if not 1 <= self.gears <= 10:
            raise ValueError(f"shifter.gears must be 1..10, got {self.gears}")
        for key, gear in self.hpattern_gates.items():
            if gear != REVERSE and not 1 <= gear <= self.gears:
                raise ValueError(
                    f"shifter.gears = {self.gears}, but shifter.hpattern maps a gate to gear {gear}; "
                    f"raise shifter.gears or remove gear{gear} from [shifter.hpattern]"
                )

    @property
    def uses_hpattern(self) -> bool:
        return self.mode in (ShifterMode.HPATTERN, ShifterMode.BOTH)

    @property
    def uses_sequential(self) -> bool:
        return self.mode in (ShifterMode.SEQUENTIAL, ShifterMode.BOTH)

    def owns_key(self, key: Key) -> bool:
        """Keys the shifter consumes (they are not also sent as pad buttons)."""
        return (self.uses_hpattern and key in self.hpattern_gates) or (
            self.uses_sequential and (key in self.sequential_up or key in self.sequential_down)
        )


class ShifterModel:
    """Tracks the simulated gear. Feed it key edges and clutch changes; it
    returns the :class:`ShiftEvent` list each input caused."""

    def __init__(self, settings: ShifterSettings) -> None:
        self.settings = settings
        self.gear = NEUTRAL
        # Last non-neutral gear. An H-pattern 3 -> 2 passes through neutral,
        # so direction is judged against this, not against N.
        self.last_engaged: int | None = None
        self.clutch_engaged = False
        # The H-pattern gate the lever sits in but could not engage (no clutch).
        self._blocked_gate: int | None = None
        self._held_gates: dict[Key, int] = {}
        self.last_event: ShiftEvent | None = None

    def reconfigure(self, settings: ShifterSettings) -> list[ShiftEvent]:
        """Adopt new settings live (from the settings menu). The gear is kept
        when it still exists; fewer gears or a disabled shifter drop it to N.
        Gate key codes are not live-editable, so held gates stay valid."""
        self.settings = settings
        events: list[ShiftEvent] = []
        if settings.mode == ShifterMode.NONE or (self.gear > settings.gears):
            self._blocked_gate = None
            events = self._move_to(NEUTRAL)
        elif not settings.require_clutch and self._blocked_gate is not None:
            # The lever waits in a gate that ground; with the clutch rule
            # gone it simply slots in.
            target, self._blocked_gate = self._blocked_gate, None
            events = self._move_to(target)
        return self._remember(events)

    # -- inputs -------------------------------------------------------------

    def on_key(self, key: Key, pressed: bool) -> list[ShiftEvent]:
        s = self.settings
        events: list[ShiftEvent] = []
        if s.uses_hpattern and key in s.hpattern_gates:
            events += self._on_gate(key, s.hpattern_gates[key], pressed)
        if s.uses_sequential and pressed:
            if key in s.sequential_up:
                events += self._sequential(+1)
            elif key in s.sequential_down:
                events += self._sequential(-1)
        return self._remember(events)

    def set_clutch(self, engaged: bool) -> list[ShiftEvent]:
        """Clutch pressed past its threshold (``engaged``) or released. Pressing
        it while the lever sits in a rejected gate completes that shift."""
        self.clutch_engaged = engaged
        if engaged and self._blocked_gate is not None:
            target = self._blocked_gate
            self._blocked_gate = None
            return self._remember(self._move_to(target))
        return []

    # -- internals ------------------------------------------------------------

    def _on_gate(self, key: Key, gate_gear: int, pressed: bool) -> list[ShiftEvent]:
        if pressed:
            self._held_gates[key] = gate_gear
            if self.settings.require_clutch and not self.clutch_engaged:
                # The lever left its previous gate (so the box is in neutral)
                # but this one would not go in: grind.
                self._blocked_gate = gate_gear
                events = self._move_to(NEUTRAL)
                events.append(ShiftEvent(ShiftKind.GRIND, self.gear, gate_gear))
                return events
            self._blocked_gate = None
            return self._move_to(gate_gear)
        self._held_gates.pop(key, None)
        if self._blocked_gate == gate_gear:
            self._blocked_gate = None
        if self._held_gates:
            # Some shifters overlap two gate switches during a fast throw;
            # settle on whichever gate is still held. If that gate already
            # holds the box (or already ground and is waiting for the clutch),
            # nothing changes, so don't report a second grind.
            held_key, held_gear = next(reversed(self._held_gates.items()))
            if held_gear == self.gear or held_gear == self._blocked_gate:
                return []
            return self._on_gate(held_key, held_gear, True)
        # Leaving a gate never needs the clutch.
        return self._move_to(NEUTRAL)

    def _sequential(self, step: int) -> list[ShiftEvent]:
        s = self.settings
        # Independent of require_clutch (which gates only the H-pattern), as
        # wheel.toml and the README describe it.
        if s.sequential_needs_clutch and not self.clutch_engaged:
            target = self._sequential_target(step)
            if target == self.gear:
                return []
            return [ShiftEvent(ShiftKind.GRIND, self.gear, target)]
        return self._move_to(self._sequential_target(step))

    def _sequential_target(self, step: int) -> int:
        lowest = REVERSE if self.settings.sequential_reverse else NEUTRAL
        return max(lowest, min(self.settings.gears, self.gear + step))

    def _move_to(self, target: int) -> list[ShiftEvent]:
        if target == self.gear:
            return []
        previous, self.gear = self.gear, target
        reference = previous
        if previous == NEUTRAL:
            reference = self.last_engaged if self.last_engaged is not None else NEUTRAL
        if target == REVERSE:
            kind = ShiftKind.REVERSE
        elif target == NEUTRAL:
            kind = ShiftKind.NEUTRAL
        elif target > reference:
            kind = ShiftKind.UPSHIFT
        elif target < reference:
            kind = ShiftKind.DOWNSHIFT
        else:
            kind = ShiftKind.ENGAGE
        if target != NEUTRAL:
            self.last_engaged = target
        # from_gear is the gear the driver came from (2 for 2 -> N -> 1), so the
        # log reads "downshift 2 -> 1" rather than "N -> 1".
        return [ShiftEvent(kind, reference, target)]

    def _remember(self, events: list[ShiftEvent]) -> list[ShiftEvent]:
        if events:
            self.last_event = events[-1]
        return events


# --------------------------------------------------------------------------- actions


@dataclass(frozen=True)
class Action:
    """What a shift event sends to the game: nothing, a brake (LT) pulse, or a
    short press of a pad target (``tap:HANDBRAKE``)."""

    kind: str  # "none" | "brake_tap" | "tap"
    targets: tuple[str, ...] = ()

    @staticmethod
    def parse(text: str) -> "Action":
        from .mapping import expand_target

        value = text.strip()
        lowered = value.lower()
        if lowered in ("", "none"):
            return Action("none")
        if lowered == "brake_tap":
            return Action("brake_tap")
        if lowered.startswith("tap:"):
            return Action("tap", expand_target(value[4:]))
        raise ValueError(f"shift action {text!r} must be 'none', 'brake_tap' or 'tap:<TARGET>'")


@dataclass(frozen=True)
class ShiftActions:
    table: dict[ShiftKind, Action] = field(default_factory=dict)
    reverse_swaps_pedals: bool = True
    neutral_cuts_throttle: bool = False
    # Clutch pedal down = drive disengaged: the car gets no throttle, like a
    # real manual. Without this the pedal only gates the shifter and the car
    # still pulls in gear.
    clutch_cuts_throttle: bool = False
    # Most throttle stick each forward gear may get, index 0 = gear 1. The
    # game's box is automatic, so this is what makes shifting matter: a low
    # gear only unlocks part of the engine, shifting up unlocks the rest.
    # Empty = no per-gear cap.
    gear_throttle: tuple[float, ...] = ()
    # Engine braking in gear with the throttle released: brake strength in
    # first gear (0..0.5); higher gears scale down from it. 0 = off.
    engine_brake: float = 0.0
    # In neutral, or with the clutch held fully in, pass the throttle through
    # (the engine revs) while holding the handbrake, instead of cutting the
    # throttle: the car stays put like a real car with the clutch down.
    neutral_handbrake: bool = False
    # How long N / the held-in clutch must last before the handbrake holds.
    # Without it every shift (clutch dipped, lever through N) grabbed the
    # handbrake and slowed the car. 0 = at once.
    neutral_handbrake_delay_ms: int = 0
    # Gears from this number up pull nothing while the car is (estimated)
    # stationary: launching straight into a high gear stalls instead of
    # driving off. 0 = off.
    overgear_from: int = 0
    brake_tap_ms: int = 120
    brake_tap_strength: float = 0.35
    tap_ms: int = 80
    # Force-feedback pulses on the wheel rim (0 = off). Only felt where the
    # synthesized constant-force feel runs (ffb.py, Strategy.CONSTANT).
    engage_clunk: float = 0.35
    grind_clunk: float = 0.25
    clunk_ms: int = 60
    grind_ms: int = 250

    def __post_init__(self) -> None:
        if not 0.0 < self.brake_tap_strength <= 1.0:
            raise ValueError("shifter.behaviour.brake_tap_strength must be in (0, 1]")
        if self.brake_tap_ms <= 0 or self.tap_ms <= 0:
            raise ValueError("shifter tap durations must be > 0 ms")
        for name in ("engage_clunk", "grind_clunk"):
            if not 0.0 <= getattr(self, name) <= 1.0:
                raise ValueError(f"shifter.behaviour.{name} must be 0..1")
        if self.clunk_ms <= 0 or self.grind_ms <= 0:
            raise ValueError("shifter.behaviour clunk_ms / grind_ms must be > 0 ms")
        for value in self.gear_throttle:
            if not 0.0 <= value <= 1.0:
                raise ValueError("shifter.behaviour.gear_throttle values must be 0..1")
        if not 0.0 <= self.engine_brake <= 0.5:
            raise ValueError("shifter.behaviour.engine_brake must be 0..0.5")
        if self.neutral_handbrake_delay_ms < 0:
            raise ValueError("shifter.behaviour.neutral_handbrake_delay_ms must be >= 0")
        if not 0 <= self.overgear_from <= 10:
            raise ValueError("shifter.behaviour.overgear_from must be 0..10")

    def throttle_cap(self, gear: int) -> float:
        """Most throttle stick (0..1) this forward gear may output."""
        if not self.gear_throttle or gear < 1:
            return 1.0
        return self.gear_throttle[min(gear - 1, len(self.gear_throttle) - 1)]

    def engine_brake_for(self, gear: int, gears: int) -> float:
        """Brake strength from engine braking in ``gear`` (low gears drag
        most). Scales linearly from ``engine_brake`` in 1st down to 1/gears
        in the top gear."""
        if self.engine_brake <= 0.0 or gear < 1 or gears < 1:
            return 0.0
        return self.engine_brake * (gears - min(gear, gears) + 1) / gears

    def action_for(self, kind: ShiftKind) -> Action:
        return self.table.get(kind, Action("none"))
