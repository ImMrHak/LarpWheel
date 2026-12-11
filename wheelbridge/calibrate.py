"""``wheelbridge calibrate``: interactive range and control discovery.

Each step asks for one physical action and watches *every* axis and button.
The control that moved the most is the one being calibrated. You don't need
to know whether your pedals are ABS_Y or ABS_RZ; the calibration finds out and
records the axis code together with its measured rest / full / centre values in
``calibration.json``, which the bridge overlays on ``wheel.toml``.

The analysis functions at the top are pure and unit-tested; the interactive
part below them only gathers samples.
"""

from __future__ import annotations

import select
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import codes
from .config import PRIMARY_ROLE, BridgeConfig, format_key, save_calibration
from .mapping import CenteredRange, PedalRange
from .shifter import Key

# A control must sweep at least this share of its axis range to count as moved
# (filters pedal noise and a bumped wheel while pressing a pedal).
MIN_MOVEMENT = 0.25


# --------------------------------------------------------------------------- pure analysis


@dataclass
class PhaseCapture:
    """Everything seen during one calibration step."""

    extremes: dict[Key, tuple[int, int]] = field(default_factory=dict)
    pressed: list[Key] = field(default_factory=list)  # keys pressed, in order
    final_axes: dict[Key, int] = field(default_factory=dict)
    final_keys: set[Key] = field(default_factory=set)

    def axis(self, key: Key, value: int) -> None:
        low, high = self.extremes.get(key, (value, value))
        self.extremes[key] = (min(low, value), max(high, value))
        self.final_axes[key] = value

    def key(self, key: Key, value: int) -> None:
        if value == 1:
            self.pressed.append(key)
            self.final_keys.add(key)
        elif value == 0:
            self.final_keys.discard(key)


def pick_moving_axis(
    capture: PhaseCapture,
    baseline: dict[Key, int],
    axis_ranges: dict[Key, tuple[int, int]],
    exclude: set[Key] = frozenset(),
) -> Key | None:
    """The axis that travelled furthest (relative to its own range), counting
    the baseline value so a pedal pressed then released still shows its sweep.
    Hats and excluded axes are ignored."""
    best: tuple[float, Key] | None = None
    for key, (low, high) in capture.extremes.items():
        if key in exclude or key[1] in (codes.ABS_HAT0X, codes.ABS_HAT0Y):
            continue
        rest = baseline.get(key)
        if rest is not None:
            low, high = min(low, rest), max(high, rest)
        lo_range, hi_range = axis_ranges.get(key, (low, high))
        span = hi_range - lo_range
        if span <= 0:
            continue
        movement = (high - low) / span
        if movement >= MIN_MOVEMENT and (best is None or movement > best[0]):
            best = (movement, key)
    return None if best is None else best[1]


def steering_range(capture: PhaseCapture, key: Key, centre: int) -> CenteredRange:
    low, high = capture.extremes[key]
    low, high = min(low, centre), max(high, centre)
    return CenteredRange(low, centre, high)


def pedal_range(capture: PhaseCapture, key: Key, rest: int) -> PedalRange:
    """Full travel is whichever recorded extreme is furthest from rest."""
    low, high = capture.extremes[key]
    full = low if abs(low - rest) > abs(high - rest) else high
    return PedalRange(rest, full)


def new_held_key(capture: PhaseCapture, baseline_keys: set[Key], exclude: set[Key] = frozenset()) -> Key | None:
    """For an H-pattern gate: the button still held at the end of the step
    that was not held at rest. Falls back to the last pressed key, for gates
    that pulse rather than hold."""
    held = sorted(capture.final_keys - baseline_keys - exclude)
    if len(held) == 1:
        return held[0]
    for key in reversed(capture.pressed):
        if key not in exclude:
            return key
    return held[0] if held else None


def first_pressed_key(capture: PhaseCapture, exclude: set[Key] = frozenset()) -> Key | None:
    for key in capture.pressed:
        if key not in exclude:
            return key
    return None


def centre_warning(rng: CenteredRange) -> str | None:
    arithmetic = (rng.minimum + rng.maximum) / 2
    span = rng.maximum - rng.minimum
    off = abs(rng.middle - arithmetic) / span
    if off > 0.05:
        return (
            f"centre {rng.middle} is {off:.0%} away from the arithmetic middle {arithmetic:.0f}; "
            "that's fine if the wheel really rests there (the bridge scales each half separately)"
        )
    return None


# --------------------------------------------------------------------------- interactive


class _Session:
    def __init__(self, devices: dict[str, Any]) -> None:
        self.devices = devices
        self.by_fd = {device.fd: (role, device) for role, device in devices.items()}
        self.axis_ranges: dict[Key, tuple[int, int]] = {}
        for role, device in devices.items():
            for code, info in device.capabilities(absinfo=True).get(codes.EV_ABS, []):
                self.axis_ranges[(role, code)] = (info.min, info.max)

    def current(self) -> tuple[dict[Key, int], set[Key]]:
        axes: dict[Key, int] = {}
        keys: set[Key] = set()
        for role, device in self.devices.items():
            for code, info in device.capabilities(absinfo=True).get(codes.EV_ABS, []):
                axes[(role, code)] = info.value
            keys |= {(role, code) for code in device.active_keys()}
        return axes, keys

    def step(self, prompt: str) -> tuple[PhaseCapture, str]:
        """Print the prompt, record events until the operator presses Enter.
        Returns the capture and what they typed (for 's' = skip)."""
        print(f"\n>> {prompt}")
        print("   (press Enter when done)", flush=True)
        capture = PhaseCapture()
        axes, keys = self.current()
        capture.final_axes.update(axes)
        capture.final_keys |= keys
        stdin = sys.stdin.fileno()
        while True:
            readable, _, _ = select.select([stdin, *self.by_fd], [], [])
            for fd in readable:
                if fd == stdin:
                    return capture, sys.stdin.readline().strip().lower()
                role, device = self.by_fd[fd]
                try:
                    for event in device.read():
                        if event.type == codes.EV_ABS:
                            capture.axis((role, event.code), event.value)
                        elif event.type == codes.EV_KEY:
                            capture.key((role, event.code), event.value)
                except BlockingIOError:
                    pass


def run_calibration(config: BridgeConfig, devices: dict[str, Any], gears: int | None = None) -> Path:
    """Interactive; returns where the calibration was written."""
    if config.calibration_file is None:
        raise SystemExit("calibration.file is empty in wheel.toml; set it to e.g. \"calibration.json\"")
    session = _Session(devices)
    out: dict[str, Any] = {"device": {role: dev.name for role, dev in devices.items()}}

    def show(key: Key) -> str:
        return format_key(key, codes.EV_ABS)

    _capture, _ = session.step("Centre the wheel, take your hands and feet off everything.")
    baseline, baseline_keys = session.current()

    capture, _ = session.step("Turn the wheel slowly to FULL LEFT lock, then FULL RIGHT lock.")
    steer = pick_moving_axis(capture, baseline, session.axis_ranges)
    if steer is None:
        raise SystemExit("no axis moved far enough; is this the right device? (try `wheelbridge list`)")
    _c, _ = session.step("Return the wheel to centre and let go.")
    centre = session.current()[0][steer]
    rng = steering_range(capture, steer, centre)
    print(f"   steering = {show(steer)}  min {rng.minimum}  centre {rng.middle}  max {rng.maximum}")
    if warning := centre_warning(rng):
        print(f"   note: {warning}")
    out["steering"] = {"axis": show(steer), "min": rng.minimum, "mid": rng.middle, "max": rng.maximum}
    used = {steer}

    for pedal in ("throttle", "brake", "clutch"):
        optional = pedal == "clutch"
        capture, answer = session.step(
            f"Press the {pedal.upper()} pedal all the way down, then release it."
            + ("  (no clutch? just press Enter)" if optional else "")
        )
        key = pick_moving_axis(capture, baseline, session.axis_ranges, exclude=used)
        if key is None:
            print(f"   {pedal}: nothing moved, skipped")
            continue
        prange = pedal_range(capture, key, baseline[key])
        used.add(key)
        out[pedal] = {"axis": show(key), "rest": prange.rest, "full": prange.full}
        print(f"   {pedal} = {show(key)}  rest {prange.rest}  full {prange.full}")

    _c, answer = session.step("Calibrate an H-pattern shifter? Type y + Enter, or just Enter to skip.")
    shifter: dict[str, Any] = {}
    if answer.startswith("y"):
        gates: dict[str, str] = {}
        taken: set[Key] = set()
        total = gears or config.shifter.gears
        for gear in [*(str(g) for g in range(1, total + 1)), "R"]:
            capture, answer = session.step(f"Put the shifter in gear {gear} and keep it there. (s + Enter skips)")
            if answer.startswith("s"):
                continue
            key = new_held_key(capture, baseline_keys, exclude=taken)
            if key is None:
                print(f"   gear {gear}: no button seen, skipped")
                continue
            taken.add(key)
            gates[gear] = format_key(key)
            print(f"   gear {gear} = {format_key(key)}")
        if gates:
            shifter["gates"] = gates
        session.step("Move the shifter back to neutral.")

    _c, answer = session.step("Calibrate sequential paddles / stick? Type y + Enter, or just Enter to skip.")
    if answer.startswith("y"):
        for direction in ("up", "down"):
            capture, _ = session.step(f"Pull the shift-{direction.upper()} paddle once.")
            key = first_pressed_key(capture, exclude=set())
            if key is None:
                print(f"   shift {direction}: no button seen, skipped")
                continue
            shifter[direction] = [format_key(key)]
            print(f"   shift {direction} = {format_key(key)}")
    if shifter:
        out["shifter"] = shifter

    capture, _ = session.step(
        "Optional: press each wheel button you want to map, one at a time (their codes are printed)."
    )
    if capture.pressed:
        print("   buttons pressed (use these names in [buttons] of wheel.toml):")
        for key in dict.fromkeys(capture.pressed):
            print(f"     {format_key(key)}")

    save_calibration(config.calibration_file, out)
    print(f"\nSaved {config.calibration_file}.")
    if "shifter" in out and config.shifter.mode.value == "none":
        print("Set shifter.mode in wheel.toml (hpattern / sequential / both) to use the shifter codes.")
    return config.calibration_file


def open_for_calibration(config: BridgeConfig) -> dict[str, Any]:
    import evdev  # type: ignore[import-not-found]

    from .devices import pick_extra, pick_wheel, scan

    records, problems = scan()
    match = pick_wheel(records, config.device)
    if match is None:
        for problem in problems:
            print(f"scan: {problem}")
        raise SystemExit("no wheel found. Connect it, or set [device] path/name/vid_pid in wheel.toml (see `list`).")
    print(f"wheel: {match.record.path} {match.record.name!r} ({match.reason})")
    devices = {PRIMARY_ROLE: evdev.InputDevice(match.record.path)}
    taken = {match.record.path}
    for extra in config.device.extra:
        record = pick_extra(records, extra, taken)
        if record is not None:
            taken.add(record.path)
            devices[extra.role] = evdev.InputDevice(record.path)
            print(f"{extra.role}: {record.path} {record.name!r}")
        else:
            print(f"{extra.role}: not found (match {extra.match!r}); skipped")
    return devices
