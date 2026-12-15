"""``wheelbridge test``: a hardware-free self-test.

Part 1 drives a fixed G29-like synthetic wheel through the real Translator
and PadEmitter (the same objects ``run`` uses) and checks each pad value.
Part 2 sweeps *your* wheel.toml (and calibration) end to end, checking that
the steering is monotonic and centred and that every output stays in range.
No /dev/uinput or wheel is touched.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from . import codes
from .config import BridgeConfig, parse_config
from .mapping import STICK_MAX, STICK_MIN, PadState
from .pad import PadEmitter
from .shifter import ShifterMode
from .translator import AxisInfo, Translator, resolve_axes

W = "wheel"

SYNTHETIC_TOML = {
    "steering": {"axis": "ABS_X", "rotation_deg": 900, "lock_deg": 360, "deadzone_deg": 0, "range": [0, 32768, 65535]},
    "throttle": {"axis": "ABS_Z", "deadzone": 0.0, "saturation": 1.0, "range": [255, 0]},
    "brake": {"axis": "ABS_RZ", "deadzone": 0.0, "saturation": 1.0, "range": [255, 0]},
    "clutch": {"axis": "ABS_Y", "range": [255, 0], "mode": "gate", "threshold": 0.6, "deadzone": 0.0, "saturation": 1.0},
    "shifter": {
        "mode": "both",
        "require_clutch": True,
        "sequential_needs_clutch": True,
        "gears": 6,
        "hpattern": {"gear1": "BTN_JOY12", "gear2": "BTN_JOY13", "reverse": "BTN_TRIGGER_HAPPY3"},
        "sequential": {"up": "BTN_TOP2", "down": "BTN_PINKIE"},
        "actions": {"downshift": "brake_tap", "grind": "tap:HORN"},
        "behaviour": {"brake_tap_ms": 120, "brake_tap_strength": 0.4, "tap_ms": 80, "reverse_swaps_pedals": True},
    },
    "buttons": {"BTN_TRIGGER": "HANDBRAKE", "BTN_BASE5": "LOOK_BEHIND", "BTN_TOP": ["LARP_MENU"], "BTN_BASE": "LEAN_FWD"},
    "calibration": {"file": ""},
}


class _Run:
    def __init__(self) -> None:
        self.failures = 0
        self.count = 0

    def check(self, label: str, ok: bool, detail: str) -> None:
        self.count += 1
        if not ok:
            self.failures += 1
        print(f"  [{'ok' if ok else 'FAIL'}] {label:<48} {detail}")


def _synthetic_scenario(run: _Run) -> None:
    config = parse_config(SYNTHETIC_TOML)
    axes = resolve_axes(config, {}, None)
    t = Translator(config, axes)
    written: list[tuple[int, int, int]] = []
    emitter = PadEmitter(lambda ty, c, v: written.append((ty, c, v)), lambda: None)
    clock = [0.0]

    def send(event_type: int, code: int, value: int) -> PadState:
        t.feed(W, event_type, code, value, clock[0])
        state = t.frame(clock[0])
        emitter.emit(state)
        return state

    # Pedals at rest (inverted Logitech-style: 255 = released).
    for code in (codes.ABS_Z, codes.ABS_RZ, codes.ABS_Y):
        send(codes.EV_ABS, code, 255)
    s = send(codes.EV_ABS, codes.ABS_X, 32768)
    run.check("wheel centred -> LX 0", s.lx == 0, s.describe())
    s = send(codes.EV_ABS, codes.ABS_X, 0)
    run.check("full left lock (-450°) -> LX -32768", s.lx == STICK_MIN, f"LX={s.lx}")
    # 90° right of centre with 900° rotation: 90/450 of the right half.
    raw_90_right = 32768 + round((65535 - 32768) * 90 / 450)
    s = send(codes.EV_ABS, codes.ABS_X, raw_90_right)
    expected = round(90 / 180 * STICK_MAX)
    run.check("90° right, 360° lock -> LX half right", abs(s.lx - expected) <= 40, f"LX={s.lx} expected~{expected}")
    s = send(codes.EV_ABS, codes.ABS_X, 32768 + round((65535 - 32768) * 200 / 450))
    run.check("200° right (past 180° lock) -> LX saturates", s.lx == STICK_MAX, f"LX={s.lx}")
    send(codes.EV_ABS, codes.ABS_X, 32768)

    s = send(codes.EV_ABS, codes.ABS_Z, 128)
    run.check("throttle half (inverted pedal) -> RT ~127", 125 <= s.rt <= 129, f"RT={s.rt}")
    s = send(codes.EV_ABS, codes.ABS_RZ, 0)
    run.check("brake floored -> LT 255", s.lt == 255, f"LT={s.lt}")
    send(codes.EV_ABS, codes.ABS_RZ, 255)
    send(codes.EV_ABS, codes.ABS_Z, 255)

    s = send(codes.EV_KEY, codes.BTN_TRIGGER, 1)
    run.check("BTN_TRIGGER -> HANDBRAKE (A)", s.buttons == {"A"}, s.describe())
    s = send(codes.EV_KEY, codes.BTN_TRIGGER, 0)
    s = send(codes.EV_KEY, codes.BTN_TOP, 1)
    run.check("LARP_MENU -> BACK + START together", s.buttons == {"BACK", "START"}, s.describe())
    send(codes.EV_KEY, codes.BTN_TOP, 0)
    s = send(codes.EV_KEY, codes.BTN_BASE, 1)
    run.check("LEAN_FWD -> left stick up (evdev -Y)", s.ly == STICK_MIN, f"LY={s.ly}")
    send(codes.EV_KEY, codes.BTN_BASE, 0)

    # H-pattern without clutch: grind, gear stays N, the grind action honks.
    s = send(codes.EV_KEY, codes.BTN_JOYSTICK + 12, 1)
    run.check("gate 1 without clutch -> grind, gear N", t.shifter.gear == 0, f"gear={t.telemetry().gear}")
    run.check("grind action tap:HORN -> L3 pulse", "L3" in s.buttons, s.describe())
    clock[0] += 0.1
    s = t.frame(clock[0])
    run.check("horn pulse ends after tap_ms", "L3" not in s.buttons, s.describe())
    s = send(codes.EV_ABS, codes.ABS_Y, 0)
    run.check("clutch in while in gate 1 -> gear 1", t.shifter.gear == 1, f"gear={t.telemetry().gear}")
    send(codes.EV_KEY, codes.BTN_JOYSTICK + 12, 0)
    send(codes.EV_KEY, codes.BTN_JOYSTICK + 13, 1)
    run.check("clutch held, gate 2 -> gear 2", t.shifter.gear == 2, f"gear={t.telemetry().gear}")
    send(codes.EV_KEY, codes.BTN_JOYSTICK + 13, 0)
    send(codes.EV_KEY, codes.BTN_JOYSTICK + 12, 1)
    s = t.frame(clock[0])
    run.check("downshift 2->1 -> brake tap LT ~102", 100 <= s.lt <= 104, f"LT={s.lt} gear={t.telemetry().gear}")
    clock[0] += 0.2
    s = t.frame(clock[0])
    run.check("brake tap released after brake_tap_ms", s.lt == 0, f"LT={s.lt}")
    send(codes.EV_KEY, codes.BTN_JOYSTICK + 12, 0)
    send(codes.EV_KEY, codes.BTN_TRIGGER_HAPPY1 + 2, 1)
    send(codes.EV_ABS, codes.ABS_Y, 255)
    s = send(codes.EV_ABS, codes.ABS_Z, 0)
    run.check("reverse + throttle -> LT (game reverses on brake)", s.lt == 255 and s.rt == 0, f"LT={s.lt} RT={s.rt}")
    send(codes.EV_ABS, codes.ABS_Z, 255)
    send(codes.EV_KEY, codes.BTN_TRIGGER_HAPPY1 + 2, 0)
    t.drain_shift_events()
    send(codes.EV_KEY, codes.BTN_TOP2, 1)
    kinds = [e.kind.value for e in t.drain_shift_events()]
    run.check("paddle up without clutch -> grind, stays N", t.shifter.gear == 0 and kinds == ["grind"],
              f"gear={t.telemetry().gear} events={kinds}")
    send(codes.EV_KEY, codes.BTN_TOP2, 0)
    send(codes.EV_ABS, codes.ABS_Y, 0)
    send(codes.EV_KEY, codes.BTN_TOP2, 1)
    run.check("paddle up with clutch in -> 1", t.shifter.gear == 1, f"gear={t.telemetry().gear}")
    send(codes.EV_KEY, codes.BTN_TOP2, 0)
    send(codes.EV_ABS, codes.ABS_Y, 255)

    before = len(written)
    emitter.emit(t.frame(clock[0]))
    run.check("unchanged frame writes nothing", len(written) == before, f"{len(written) - before} writes")


def _sweep_user_config(run: _Run, config: BridgeConfig) -> None:
    steer_info = None
    if config.steering.range is None:
        steer_info = AxisInfo(0, 65535, 32768)
        print("  (no steering range calibrated: assuming a 0..65535 axis for the sweep)")
    infos = {config.steering.axis: steer_info} if steer_info else {}
    for pedal in (config.throttle, config.brake, config.clutch.pedal):
        if pedal.axis is not None and pedal.range is None:
            infos[pedal.axis] = AxisInfo(0, 255, 255)
    # Test the raw mapping: with the shifter off, a simulated N (with
    # neutral_cuts_throttle) or R (with reverse_swaps_pedals) can't zero or
    # swap the pedals mid-sweep and report a valid config as broken.
    # Smoothing is time-based and the sweep samples at one instant, so it is
    # off here; the sweep checks the static mapping.
    sweep_config = replace(
        config,
        buttons={},
        shifter=replace(config.shifter, mode=ShifterMode.NONE),
        steering=replace(config.steering, smoothing_ms=0.0),
    )
    try:
        axes = resolve_axes(sweep_config, infos, None)
        t = Translator(sweep_config, axes)
    except ValueError as exc:
        # e.g. deadzone_deg not smaller than half of a lock clamped to rotation_deg
        run.check("steering settings usable", False, str(exc))
        return
    rng = axes.steering
    previous = STICK_MIN - 1
    monotonic = True
    in_range = True
    samples = 401
    for i in range(samples):
        raw = rng.minimum + (rng.maximum - rng.minimum) * i // (samples - 1)
        t.feed(config.steering.axis[0], codes.EV_ABS, config.steering.axis[1], raw, 0.0)
        lx = t.frame(0.0).lx
        in_range &= STICK_MIN <= lx <= STICK_MAX
        if config.steering.invert:
            lx = -lx
        monotonic &= lx >= previous
        previous = lx
    run.check("steering sweep is monotonic", monotonic, f"rotation {axes.rotation_deg:g}°, lock {config.steering.lock_deg:g}°")
    run.check("steering stays in -32768..32767", in_range, "")
    t.feed(config.steering.axis[0], codes.EV_ABS, config.steering.axis[1], rng.middle, 0.0)
    centre = t.frame(0.0).lx
    run.check("calibrated centre -> LX 0", centre == 0, f"LX={centre}")

    for name, pedal, pedal_range, attr in (
        ("throttle", config.throttle, axes.throttle, "rt"),
        ("brake", config.brake, axes.brake, "lt"),
    ):
        if pedal.axis is None or pedal_range is None:
            run.check(f"{name} configured", False, "no axis; the game will get no " + name)
            continue
        values = []
        for raw in (pedal_range.rest, (pedal_range.rest + pedal_range.full) // 2, pedal_range.full):
            t.feed(pedal.axis[0], codes.EV_ABS, pedal.axis[1], raw, 0.0)
            values.append(getattr(t.frame(0.0), attr))
        t.feed(pedal.axis[0], codes.EV_ABS, pedal.axis[1], pedal_range.rest, 0.0)
        ok = values[0] == 0 and values[2] == 255 and 0 <= values[1] <= 255
        run.check(f"{name}: rest/half/full -> 0/x/255", ok, f"{attr.upper()}={values}")


def run_selftest(config: BridgeConfig | None, out: Callable[[str], None] = print) -> int:
    run = _Run()
    out("Synthetic G29-like wheel through the real translator:")
    _synthetic_scenario(run)
    if config is not None:
        out(f"\nYour config ({config.source or 'defaults'}):")
        _sweep_user_config(run, config)
    out(f"\n{run.count - run.failures}/{run.count} checks passed.")
    return 0 if run.failures == 0 else 1
