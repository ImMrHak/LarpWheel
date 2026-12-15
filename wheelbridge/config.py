"""Configuration: ``wheel.toml`` (hand-edited) + ``calibration.json`` (written by
``calibrate``). Unknown keys are errors, so a typo such as ``deadzon`` fails
loudly instead of silently doing nothing.

Event references in the config are ``"CODE"`` or ``"ROLE:CODE"``, where ROLE
is ``wheel`` (the auto-detected device, default) or the ``role`` of a
``[[device.extra]]`` entry (separate pedals, a standalone shifter).
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import codes
from .ffb_model import FeelSettings
from .mapping import (
    CenteredRange,
    Curve,
    PedalRange,
    PedalSettings,
    SteeringSettings,
    expand_target,
)
from .shifter import (
    REVERSE,
    Action,
    Key,
    ShiftActions,
    ShifterMode,
    ShifterSettings,
    ShiftKind,
)

PRIMARY_ROLE = "wheel"
_VID_PID = re.compile(r"[0-9a-fA-F]{1,4}(:[0-9a-fA-F]{1,4})?")


class ConfigError(ValueError):
    """A config problem, phrased for the operator (file + key + what to do)."""


# --------------------------------------------------------------------------- references


def parse_key(text: str | int, where: str) -> Key:
    """``"BTN_TRIGGER"`` -> ("wheel", 288); ``"shifter:0x12c"`` -> ("shifter", 300)."""
    try:
        if isinstance(text, str) and ":" in text:
            role, _, code = text.partition(":")
            role = role.strip().lower()
            if not role:
                raise ValueError("empty role before ':'")
            return role, codes.code_from_name(code)
        return PRIMARY_ROLE, codes.code_from_name(text)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from None


def format_key(key: Key, event_type: int = codes.EV_KEY) -> str:
    role, code = key
    name = codes.name_of(event_type, code)
    if name.startswith("0x"):
        name = hex(code)
    return name if role == PRIMARY_ROLE else f"{role}:{name}"


# --------------------------------------------------------------------------- sections


@dataclass(frozen=True)
class ExtraDevice:
    role: str
    match: str  # name substring, "vvvv:pppp", or a /dev/input path
    grab: bool = True


@dataclass(frozen=True)
class DeviceSettings:
    path: str = ""
    name: str = ""
    vid_pid: str = ""
    grab: bool = True
    extra: tuple[ExtraDevice, ...] = ()


@dataclass(frozen=True)
class SteeringConfig:
    axis: Key = (PRIMARY_ROLE, codes.ABS_X)
    rotation_deg: float = 0.0  # 0 = from the known-wheel table, else 900
    lock_deg: float = 360.0
    deadzone_deg: float = 0.0
    invert: bool = False
    curve: Curve = field(default_factory=Curve)
    anti_deadzone: float = 0.0
    # One-pole low-pass on the steering angle, in ms (0 = off). Applied in the
    # Translator because it needs time; the mapping math stays stateless.
    smoothing_ms: float = 0.0
    range: CenteredRange | None = None

    def settings(self, rotation_deg: float) -> SteeringSettings:
        return SteeringSettings(
            rotation_deg=rotation_deg,
            lock_deg=min(self.lock_deg, rotation_deg),
            deadzone_deg=self.deadzone_deg,
            invert=self.invert,
            curve=self.curve,
            anti_deadzone=self.anti_deadzone,
        )


@dataclass(frozen=True)
class PedalConfig:
    axis: Key | None
    settings: PedalSettings = field(default_factory=PedalSettings)
    range: PedalRange | None = None


@dataclass(frozen=True)
class ClutchConfig:
    pedal: PedalConfig = field(default_factory=lambda: PedalConfig(axis=None))
    # "gate": the clutch gates the shifter (require_clutch); "button": past the
    # threshold it holds `button`; "none": read but unused.
    mode: str = "gate"
    threshold: float = 0.6
    # Depth below threshold over which the clutch slips instead of cutting
    # the drive outright: 0 = on/off cut, 0.2 = progressive launch.
    slip: float = 0.0
    button: tuple[str, ...] = ()
    # Shifter-mounted / wheel buttons that count as "clutch in" too.
    keys: frozenset[Key] = frozenset()


@dataclass(frozen=True)
class FfbSettings:
    enabled: bool = True
    mode: str = "auto"  # auto | rumble | periodic | constant | off
    rumble_scale: float = 0.6
    weak_weight: float = 0.5
    periodic_period_ms: int = 50
    min_update_ms: int = 20
    gain: float = 1.0
    autocenter: float = 0.15  # 0..1; negative leaves the driver's setting alone
    # Synthesized spring/damping/vibration for constant-force-only wheels.
    feel: FeelSettings = field(default_factory=FeelSettings)


@dataclass(frozen=True)
class OutputSettings:
    name: str = "Microsoft X-Box 360 pad"
    vendor: int = 0x045E
    product: int = 0x028E
    version: int = 0x0110


@dataclass(frozen=True)
class StatusSettings:
    interval_ms: int = 100
    file: str = ""


@dataclass(frozen=True)
class ControlSettings:
    # Unix socket the settings menu talks to. "" = $WHEELBRIDGE_SOCKET or
    # $XDG_RUNTIME_DIR/wheelbridge.sock; "off" = no socket.
    socket: str = ""


@dataclass(frozen=True)
class BridgeConfig:
    device: DeviceSettings = field(default_factory=DeviceSettings)
    calibration_file: Path | None = None
    steering: SteeringConfig = field(default_factory=SteeringConfig)
    throttle: PedalConfig = field(default_factory=lambda: PedalConfig(axis=(PRIMARY_ROLE, codes.ABS_Z)))
    brake: PedalConfig = field(default_factory=lambda: PedalConfig(axis=(PRIMARY_ROLE, codes.ABS_RZ)))
    clutch: ClutchConfig = field(default_factory=ClutchConfig)
    shifter: ShifterSettings = field(default_factory=ShifterSettings)
    actions: ShiftActions = field(default_factory=ShiftActions)
    buttons: dict[Key, tuple[str, ...]] = field(default_factory=dict)
    dpad_passthrough: bool = True
    ffb: FfbSettings = field(default_factory=FfbSettings)
    output: OutputSettings = field(default_factory=OutputSettings)
    status: StatusSettings = field(default_factory=StatusSettings)
    control: ControlSettings = field(default_factory=ControlSettings)
    source: Path | None = None

    @property
    def roles(self) -> tuple[str, ...]:
        return (PRIMARY_ROLE,) + tuple(extra.role for extra in self.device.extra)


# --------------------------------------------------------------------------- parsing helpers


class _Section:
    """Typed reads from one TOML table that remember which keys were used."""

    def __init__(self, data: Any, path: str) -> None:
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ConfigError(f"[{path}] must be a table")
        self.data = data
        self.path = path
        self.used: set[str] = set()

    def _get(self, key: str, default: Any) -> Any:
        self.used.add(key)
        return self.data.get(key, default)

    def where(self, key: str) -> str:
        return f"{self.path}.{key}"

    def bool(self, key: str, default: bool) -> bool:
        value = self._get(key, default)
        if not isinstance(value, bool):
            raise ConfigError(f"{self.where(key)} must be true or false, got {value!r}")
        return value

    def number(self, key: str, default: float, low: float | None = None, high: float | None = None) -> float:
        value = self._get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{self.where(key)} must be a number, got {value!r}")
        if (low is not None and value < low) or (high is not None and value > high):
            raise ConfigError(f"{self.where(key)} = {value} is outside {low}..{high}")
        return float(value)

    def integer(self, key: str, default: int, low: int | None = None, high: int | None = None) -> int:
        value = self.number(key, default, low, high)
        if value != int(value):
            raise ConfigError(f"{self.where(key)} must be a whole number, got {value}")
        return int(value)

    def string(self, key: str, default: str) -> str:
        value = self._get(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"{self.where(key)} must be a string, got {value!r}")
        return value

    def hex_id(self, key: str, default: int) -> int:
        value = self._get(key, default)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str):
            try:
                return int(value, 16)
            except ValueError:
                pass
        raise ConfigError(f"{self.where(key)} must be a hex id like \"045e\", got {value!r}")

    def sub(self, key: str) -> "_Section":
        return _Section(self._get(key, {}), self.where(key))

    def raw(self, key: str, default: Any = None) -> Any:
        return self._get(key, default)

    def finish(self) -> None:
        unknown = sorted(set(self.data) - self.used)
        if unknown:
            raise ConfigError(f"[{self.path}] has unknown key(s): {', '.join(unknown)}")


def _curve(section: _Section) -> Curve:
    try:
        return Curve(section.string("curve", "linear"), section.number("gamma", 1.0))
    except ValueError as exc:
        raise ConfigError(f"[{section.path}] {exc}") from None


def _gear_throttle(section: _Section) -> tuple[float, ...]:
    raw = section.raw("gear_throttle", [])
    if not isinstance(raw, list) or not all(
        isinstance(value, (int, float)) and not isinstance(value, bool) for value in raw
    ):
        raise ConfigError(f"{section.where('gear_throttle')} must be a list of numbers 0..1")
    values = tuple(float(value) for value in raw)
    if any(not 0.0 <= value <= 1.0 for value in values):
        raise ConfigError(f"{section.where('gear_throttle')} values must be 0..1")
    return values


def _optional_axis(section: _Section, default: str) -> Key | None:
    text = section.string("axis", default)
    return None if text.strip() == "" else parse_key(text, section.where("axis"))


def _targets(value: Any, where: str) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ConfigError(f"{where} must be a target name or a list of them")
    try:
        result: list[str] = []
        for item in items:
            result.extend(expand_target(item))
        return tuple(dict.fromkeys(result))
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from None


def _pedal(section: _Section, default_axis: str) -> PedalConfig:
    axis = _optional_axis(section, default_axis)
    try:
        settings = PedalSettings(
            deadzone=section.number("deadzone", 0.03, 0.0, 0.9),
            saturation=section.number("saturation", 0.97, 0.1, 1.0),
            curve=_curve(section),
        )
    except ValueError as exc:
        raise ConfigError(f"[{section.path}] {exc}") from None
    raw_range = section.raw("range", None)
    pedal_range = None
    if raw_range is not None:
        if not (isinstance(raw_range, list) and len(raw_range) == 2 and all(isinstance(v, int) for v in raw_range)):
            raise ConfigError(f"{section.where('range')} must be [rest, full] integers")
        try:
            pedal_range = PedalRange(*raw_range)
        except ValueError as exc:
            raise ConfigError(f"{section.where('range')}: {exc}") from None
    return PedalConfig(axis=axis, settings=settings, range=pedal_range)


# --------------------------------------------------------------------------- top-level load


def parse_config(data: dict[str, Any], source: Path | None = None) -> BridgeConfig:
    root = _Section(data, "root")

    # [device]
    dev = root.sub("device")
    extras: list[ExtraDevice] = []
    raw_extra = dev.raw("extra", [])
    if not isinstance(raw_extra, list):
        raise ConfigError("[[device.extra]] must be an array of tables")
    for index, item in enumerate(raw_extra):
        extra = _Section(item, f"device.extra[{index}]")
        role = extra.string("role", "").strip().lower()
        if not role or role == PRIMARY_ROLE or ":" in role:
            raise ConfigError(f"device.extra[{index}].role must be a new name such as \"pedals\" or \"shifter\"")
        extras.append(ExtraDevice(role, extra.string("match", ""), extra.bool("grab", True)))
        if not extras[-1].match:
            raise ConfigError(f"device.extra[{index}].match is required (name, vid:pid or /dev path)")
        extra.finish()
    device = DeviceSettings(
        path=dev.string("path", ""),
        name=dev.string("name", ""),
        vid_pid=dev.string("vid_pid", ""),
        grab=dev.bool("grab", True),
        extra=tuple(extras),
    )
    dev.finish()
    if device.vid_pid and not _VID_PID.fullmatch(device.vid_pid.strip()):
        # Checked here so `list` / `run` report a config error instead of a traceback.
        raise ConfigError(f"device.vid_pid = {device.vid_pid!r} must look like \"046d:c24f\" (or a bare vendor \"046d\")")
    roles = {PRIMARY_ROLE} | {extra.role for extra in extras}

    # [calibration]
    cal = root.sub("calibration")
    cal_name = cal.string("file", "calibration.json")
    cal.finish()
    base_dir = source.parent if source else Path.cwd()
    calibration_file = (base_dir / cal_name) if cal_name else None

    # [steering]
    st = root.sub("steering")
    steer_range = None
    raw_range = st.raw("range", None)
    if raw_range is not None:
        if not (isinstance(raw_range, list) and len(raw_range) == 3 and all(isinstance(v, int) for v in raw_range)):
            raise ConfigError("steering.range must be [min, mid, max] integers")
        try:
            steer_range = CenteredRange(*raw_range)
        except ValueError as exc:
            raise ConfigError(f"steering.range: {exc}") from None
    steering = SteeringConfig(
        axis=parse_key(st.string("axis", "ABS_X"), "steering.axis"),
        rotation_deg=st.number("rotation_deg", 0.0, 0.0, 3600.0),
        lock_deg=st.number("lock_deg", 360.0, 10.0, 3600.0),
        deadzone_deg=st.number("deadzone_deg", 0.0, 0.0, 90.0),
        invert=st.bool("invert", False),
        curve=_curve(st),
        anti_deadzone=st.number("anti_deadzone", 0.0, 0.0, 0.9),
        smoothing_ms=st.number("smoothing_ms", 0.0, 0.0, 200.0),
        range=steer_range,
    )
    st.finish()

    th = root.sub("throttle")
    throttle = _pedal(th, "ABS_Z")
    th.finish()
    br = root.sub("brake")
    brake = _pedal(br, "ABS_RZ")
    br.finish()

    cl = root.sub("clutch")
    clutch_pedal = _pedal(cl, "")
    clutch_mode = cl.string("mode", "gate").lower()
    if clutch_mode not in ("gate", "button", "none"):
        raise ConfigError("clutch.mode must be \"gate\", \"button\" or \"none\"")
    clutch_button_raw = cl.raw("button", [])
    clutch_button = _targets(clutch_button_raw, "clutch.button") if clutch_button_raw else ()
    if clutch_mode == "button" and not clutch_button:
        raise ConfigError("clutch.mode = \"button\" needs clutch.button, e.g. \"HANDBRAKE\"")
    clutch_keys_raw = cl.raw("keys", [])
    if not isinstance(clutch_keys_raw, list):
        raise ConfigError("clutch.keys must be a list of button codes")
    clutch = ClutchConfig(
        pedal=clutch_pedal,
        mode=clutch_mode,
        threshold=cl.number("threshold", 0.6, 0.05, 1.0),
        slip=cl.number("slip", 0.0, 0.0, 1.0),
        button=clutch_button,
        keys=frozenset(parse_key(k, "clutch.keys") for k in clutch_keys_raw),
    )
    cl.finish()

    # [shifter] + sub-tables
    sh = root.sub("shifter")
    mode_text = sh.string("mode", "none").lower()
    try:
        mode = ShifterMode(mode_text)
    except ValueError:
        raise ConfigError("shifter.mode must be none, hpattern, sequential or both") from None
    hp = sh.sub("hpattern")
    gates: dict[Key, int] = {}
    for gate_name in list(hp.data):
        code_text = hp.string(gate_name, "")
        if not code_text:
            continue
        lowered = gate_name.lower()
        if lowered in ("r", "reverse"):
            gear = REVERSE
        elif lowered.startswith("gear") and lowered[4:].isdigit():
            gear = int(lowered[4:])
        else:
            raise ConfigError(f"shifter.hpattern.{gate_name}: name gates gear1..gear10 or reverse")
        key = parse_key(code_text, hp.where(gate_name))
        if key in gates:
            raise ConfigError(f"shifter.hpattern: {code_text} is bound to two gates")
        gates[key] = gear
    hp.finish()
    seq = sh.sub("sequential")

    def key_list(section: _Section, name: str) -> frozenset[Key]:
        value = section.raw(name, [])
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list):
            raise ConfigError(f"{section.where(name)} must be a code or list of codes")
        return frozenset(parse_key(item, section.where(name)) for item in items if item != "")

    seq_up = key_list(seq, "up")
    seq_down = key_list(seq, "down")
    seq.finish()
    try:
        shifter = ShifterSettings(
            mode=mode,
            gears=sh.integer("gears", 6, 1, 10),
            require_clutch=sh.bool("require_clutch", False),
            sequential_needs_clutch=sh.bool("sequential_needs_clutch", False),
            sequential_reverse=sh.bool("sequential_reverse", True),
            hpattern_gates=gates,
            sequential_up=seq_up,
            sequential_down=seq_down,
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    for flag in ("require_clutch", "sequential_needs_clutch"):
        if not getattr(shifter, flag):
            continue
        if clutch_mode != "gate":
            raise ConfigError(f"shifter.{flag} = true needs clutch.mode = \"gate\"")
        if clutch_pedal.axis is None and not clutch.keys:
            raise ConfigError(f"shifter.{flag} = true but no clutch axis or clutch.keys is configured")

    act = sh.sub("actions")
    table: dict[ShiftKind, Action] = {}
    for kind in ShiftKind:
        text = act.string(kind.value, "none")
        try:
            table[kind] = Action.parse(text)
        except ValueError as exc:
            raise ConfigError(f"shifter.actions.{kind.value}: {exc}") from None
    act.finish()
    beh = sh.sub("behaviour")
    try:
        actions = ShiftActions(
            table=table,
            reverse_swaps_pedals=beh.bool("reverse_swaps_pedals", True),
            neutral_cuts_throttle=beh.bool("neutral_cuts_throttle", False),
            clutch_cuts_throttle=beh.bool("clutch_cuts_throttle", False),
            gear_throttle=_gear_throttle(beh),
            engine_brake=beh.number("engine_brake", 0.0, 0.0, 0.5),
            neutral_handbrake=beh.bool("neutral_handbrake", False),
            neutral_handbrake_delay_ms=beh.integer("neutral_handbrake_delay_ms", 0, 0, 3000),
            overgear_from=beh.integer("overgear_from", 0, 0, 10),
            brake_tap_ms=beh.integer("brake_tap_ms", 120, 10, 2000),
            brake_tap_strength=beh.number("brake_tap_strength", 0.35, 0.01, 1.0),
            tap_ms=beh.integer("tap_ms", 80, 10, 2000),
            engage_clunk=beh.number("engage_clunk", 0.35, 0.0, 1.0),
            grind_clunk=beh.number("grind_clunk", 0.25, 0.0, 1.0),
            clunk_ms=beh.integer("clunk_ms", 60, 10, 500),
            grind_ms=beh.integer("grind_ms", 250, 10, 2000),
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    beh.finish()
    sh.finish()

    # [buttons]
    btn = root.sub("buttons")
    buttons: dict[Key, tuple[str, ...]] = {}
    for code_text in list(btn.data):
        key = parse_key(code_text, f"buttons.{code_text}")
        buttons[key] = _targets(btn.raw(code_text), f"buttons.{code_text}")
    btn.finish()
    for key in buttons:
        if shifter.owns_key(key):
            raise ConfigError(
                f"buttons.{format_key(key)} is also a shifter input; remove it from one of the two"
            )

    dp = root.sub("dpad")
    dpad_passthrough = dp.bool("passthrough", True)
    dp.finish()

    ff = root.sub("ffb")
    ffb_mode = ff.string("mode", "auto").lower()
    if ffb_mode not in ("auto", "rumble", "periodic", "constant", "off"):
        raise ConfigError("ffb.mode must be auto, rumble, periodic, constant or off")
    fe = ff.sub("feel")
    defaults = FeelSettings()
    try:
        feel = FeelSettings(
            self_center=fe.number("self_center", defaults.self_center, 0.0, 1.0),
            damping=fe.number("damping", defaults.damping, 0.0, 1.0),
            friction=fe.number("friction", defaults.friction, 0.0, 1.0),
            vibration_from_rumble=fe.number("vibration_from_rumble", defaults.vibration_from_rumble, 0.0, 1.0),
            vibration_hz=fe.number("vibration_hz", defaults.vibration_hz, 1.0, 200.0),
            weight_from_load=fe.number("weight_from_load", defaults.weight_from_load, 0.0, 1.0),
            constant_invert=fe.bool("constant_invert", defaults.constant_invert),
            update_ms=fe.integer("update_ms", defaults.update_ms, 2, 100),
            deadband=fe.number("deadband", defaults.deadband, 0.0, 0.2),
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    fe.finish()
    ffb = FfbSettings(
        enabled=ff.bool("enabled", True),
        mode=ffb_mode,
        rumble_scale=ff.number("rumble_scale", 0.6, 0.0, 1.0),
        weak_weight=ff.number("weak_weight", 0.5, 0.0, 1.0),
        periodic_period_ms=ff.integer("periodic_period_ms", 50, 5, 1000),
        min_update_ms=ff.integer("min_update_ms", 20, 0, 1000),
        gain=ff.number("gain", 1.0, 0.0, 1.0),
        autocenter=ff.number("autocenter", 0.15, -1.0, 1.0),
        feel=feel,
    )
    ff.finish()

    out = root.sub("output")
    output = OutputSettings(
        name=out.string("name", "Microsoft X-Box 360 pad"),
        vendor=out.hex_id("vendor", 0x045E),
        product=out.hex_id("product", 0x028E),
        version=out.hex_id("version", 0x0110),
    )
    out.finish()

    stat = root.sub("status")
    status = StatusSettings(interval_ms=stat.integer("interval_ms", 100, 0, 10000), file=stat.string("file", ""))
    stat.finish()

    ctl = root.sub("control")
    control = ControlSettings(socket=ctl.string("socket", ""))
    ctl.finish()
    root.finish()

    config = BridgeConfig(
        device=device,
        calibration_file=calibration_file,
        steering=steering,
        throttle=throttle,
        brake=brake,
        clutch=clutch,
        shifter=shifter,
        actions=actions,
        buttons=buttons,
        dpad_passthrough=dpad_passthrough,
        ffb=ffb,
        output=output,
        status=status,
        control=control,
        source=source,
    )
    _check_roles(config, roles)
    return config


def _check_roles(config: BridgeConfig, roles: set[str]) -> None:
    referenced: list[tuple[str, Key]] = [("steering.axis", config.steering.axis)]
    for name, pedal in (("throttle", config.throttle), ("brake", config.brake), ("clutch", config.clutch.pedal)):
        if pedal.axis is not None:
            referenced.append((f"{name}.axis", pedal.axis))
    referenced += [("buttons", key) for key in config.buttons]
    referenced += [("shifter.hpattern", key) for key in config.shifter.hpattern_gates]
    referenced += [("shifter.sequential", key) for key in config.shifter.sequential_up | config.shifter.sequential_down]
    referenced += [("clutch.keys", key) for key in config.clutch.keys]
    for where, (role, _code) in referenced:
        if role not in roles:
            raise ConfigError(
                f"{where} uses role {role!r}, but only {sorted(roles)} exist; add a [[device.extra]] with role = \"{role}\""
            )


def read_config_data(path: Path) -> dict[str, Any]:
    """The raw TOML tables. The live-settings path keeps these, so a value
    changed from the menu is validated by the very same :func:`parse_config`."""
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"config file {path} not found; copy wheel.toml from the project or pass --config") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: TOML syntax error: {exc}") from None


def config_from_data(data: dict[str, Any], path: Path | None) -> BridgeConfig:
    """parse_config + the calibration overlay, as ``load_config`` does."""
    try:
        config = parse_config(data, source=path.resolve() if path else None)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}" if path else str(exc)) from None
    if config.calibration_file and config.calibration_file.exists():
        config = apply_calibration(config, load_calibration(config.calibration_file))
    return config


def load_config(path: Path) -> BridgeConfig:
    return config_from_data(read_config_data(path), path)


# --------------------------------------------------------------------------- calibration file


CALIBRATION_VERSION = 1


def load_calibration(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: not valid JSON ({exc}); delete it and re-run calibrate") from None
    if not isinstance(data, dict) or data.get("version") != CALIBRATION_VERSION:
        raise ConfigError(f"{path}: unknown calibration format; delete it and re-run calibrate")
    return data


def apply_calibration(config: BridgeConfig, data: dict[str, Any]) -> BridgeConfig:
    """Overlay measured axes/ranges/shifter codes on the config. Calibration
    wins over wheel.toml for the values it holds; everything else stays."""
    where = str(config.calibration_file or "calibration")
    try:
        steering = config.steering
        if isinstance(data.get("steering"), dict):
            st = data["steering"]
            steering = replace(
                steering,
                axis=parse_key(st.get("axis", format_key(steering.axis, codes.EV_ABS)), f"{where}: steering.axis"),
                range=CenteredRange(int(st["min"]), int(st["mid"]), int(st["max"])),
            )

        def pedal(name: str, current: PedalConfig) -> PedalConfig:
            entry = data.get(name)
            if not isinstance(entry, dict):
                return current
            return replace(
                current,
                axis=parse_key(entry["axis"], f"{where}: {name}.axis"),
                range=PedalRange(int(entry["rest"]), int(entry["full"])),
            )

        throttle = pedal("throttle", config.throttle)
        brake = pedal("brake", config.brake)
        clutch = replace(config.clutch, pedal=pedal("clutch", config.clutch.pedal))

        shifter = config.shifter
        sh = data.get("shifter")
        if isinstance(sh, dict):
            gates = dict(shifter.hpattern_gates)
            if isinstance(sh.get("gates"), dict) and sh["gates"]:
                gates = {}
                for gear_name, code_text in sh["gates"].items():
                    gear = REVERSE if gear_name.upper() == "R" else int(gear_name)
                    gates[parse_key(code_text, f"{where}: shifter.gates.{gear_name}")] = gear
            up = frozenset(parse_key(k, f"{where}: shifter.up") for k in sh.get("up", [])) or shifter.sequential_up
            down = frozenset(parse_key(k, f"{where}: shifter.down") for k in sh.get("down", [])) or shifter.sequential_down
            shifter = replace(shifter, hpattern_gates=gates, sequential_up=up, sequential_down=down)
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: bad calibration entry ({exc}); re-run calibrate") from None

    buttons = {key: targets for key, targets in config.buttons.items() if not shifter.owns_key(key)}
    return replace(config, steering=steering, throttle=throttle, brake=brake, clutch=clutch, shifter=shifter, buttons=buttons)


def save_calibration(path: Path, data: dict[str, Any]) -> None:
    payload = {"version": CALIBRATION_VERSION, **data}
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    temp.replace(path)  # atomic: a crash mid-write never leaves half a file
