"""Finding the wheel (and optional pedal / shifter boxes) among /dev/input/event*.

Detection order: explicit ``device.path`` > ``device.vid_pid`` >
``device.name`` > the known-wheel table > a generic heuristic (a joystick-
class device with a wide ABS_X plus at least two more absolute axes). Our own
virtual pad (phys ``wheelbridge/...``) is always skipped, or the bridge would
find itself on restart.

``rotation_deg`` in the table is the factory lock-to-lock range; if you change
it in Oversteer / the wheel's tuning menu, set ``steering.rotation_deg`` to match.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import codes
from .config import DeviceSettings, ExtraDevice


@dataclass(frozen=True)
class KnownWheel:
    label: str
    vendor: int
    products: frozenset[int]  # empty = any product of this vendor (with a name hint)
    name_hints: tuple[str, ...]
    rotation_deg: float


KNOWN_WHEELS: tuple[KnownWheel, ...] = (
    KnownWheel("Logitech G29", 0x046D, frozenset({0xC24F}), ("G29",), 900),
    KnownWheel("Logitech G920", 0x046D, frozenset({0xC262}), ("G920",), 900),
    KnownWheel("Logitech G923", 0x046D, frozenset({0xC266, 0xC267, 0xC26D, 0xC26E}), ("G923",), 900),
    KnownWheel("Logitech G27/G25/DFGT/DFP", 0x046D, frozenset({0xC29B, 0xC299, 0xC29A, 0xC298, 0xC294}),
               ("G27", "G25", "Driving Force"), 900),
    KnownWheel("Thrustmaster T300RS", 0x044F, frozenset({0xB66D, 0xB66E, 0xB66F}), ("T300",), 1080),
    KnownWheel("Thrustmaster T500RS", 0x044F, frozenset({0xB65E}), ("T500",), 1080),
    KnownWheel("Thrustmaster T150/TMX/TX/T248", 0x044F, frozenset({0xB677, 0xB67F, 0xB669, 0xB696}),
               ("T150", "TMX", "TX Racing", "T248"), 900),
    KnownWheel("Fanatec (any base)", 0x0EB7, frozenset(), ("FANATEC", "CSL", "ClubSport", "Podium"), 1080),
    KnownWheel("Moza (any base)", 0x346E, frozenset(), ("MOZA", "Gudsen"), 900),
)


@dataclass(frozen=True)
class DeviceRecord:
    """What detection needs from a device, so the logic is testable without one."""

    path: str
    name: str
    vendor: int
    product: int
    phys: str = ""
    abs_axes: dict[int, tuple[int, int]] = field(default_factory=dict)  # code -> (min, max)
    keys: frozenset[int] = frozenset()
    ff: frozenset[int] = frozenset()

    @property
    def vid_pid(self) -> str:
        return f"{self.vendor:04x}:{self.product:04x}"


@dataclass(frozen=True)
class Match:
    record: DeviceRecord
    reason: str
    rotation_deg: float | None
    score: int


def known_wheel_for(record: DeviceRecord) -> KnownWheel | None:
    for wheel in KNOWN_WHEELS:
        if record.vendor != wheel.vendor:
            continue
        if wheel.products:
            if record.product in wheel.products:
                return wheel
        elif any(hint.lower() in record.name.lower() for hint in wheel.name_hints):
            return wheel
    return None


def is_own_virtual_pad(record: DeviceRecord) -> bool:
    return record.phys.startswith("wheelbridge")


def looks_like_wheel(record: DeviceRecord) -> bool:
    """Generic fallback: a wide ABS_X (>= 10 bits; pads' sticks are centred
    16-bit too, so also require joystick-block buttons rather than BTN_A)
    and two more absolute axes for pedals."""
    if codes.ABS_X not in record.abs_axes or len(record.abs_axes) < 3:
        return False
    low, high = record.abs_axes[codes.ABS_X]
    wide = high - low >= 1023
    joystick_buttons = any(codes.BTN_JOYSTICK <= key <= codes.BTN_DEAD for key in record.keys)
    gamepad = codes.BTN_A in record.keys
    named = any(word in record.name.lower() for word in ("wheel", "racing", "steering"))
    return wide and (named or (joystick_buttons and not gamepad))


def parse_vid_pid(text: str) -> tuple[int, int | None]:
    vendor, _, product = text.strip().lower().partition(":")
    try:
        return int(vendor, 16), (int(product, 16) if product else None)
    except ValueError:
        raise ValueError(f"vid_pid {text!r} must look like 046d:c24f") from None


def matches_spec(record: DeviceRecord, spec: str) -> bool:
    """For [[device.extra]] ``match``: a /dev path, vid:pid, or a name substring."""
    spec = spec.strip()
    if spec.startswith("/"):
        return os.path.realpath(spec) == os.path.realpath(record.path)
    if len(spec) >= 6 and ":" in spec and all(c in "0123456789abcdefABCDEF:" for c in spec):
        vendor, product = parse_vid_pid(spec)
        return record.vendor == vendor and (product is None or record.product == product)
    return spec.lower() in record.name.lower()


def pick_wheel(records: list[DeviceRecord], settings: DeviceSettings) -> Match | None:
    candidates = [r for r in records if not is_own_virtual_pad(r)]
    if settings.path:
        target = os.path.realpath(settings.path)
        for record in candidates:
            if os.path.realpath(record.path) == target:
                wheel = known_wheel_for(record)
                return Match(record, f"device.path = {settings.path}", wheel.rotation_deg if wheel else None, 100)
        return None
    scored: list[Match] = []
    for record in candidates:
        wheel = known_wheel_for(record)
        rotation = wheel.rotation_deg if wheel else None
        if settings.vid_pid:
            vendor, product = parse_vid_pid(settings.vid_pid)
            if record.vendor == vendor and (product is None or record.product == product):
                scored.append(Match(record, f"device.vid_pid = {settings.vid_pid}", rotation, 90))
            continue
        if settings.name:
            if settings.name.lower() in record.name.lower():
                scored.append(Match(record, f"device.name contains {settings.name!r}", rotation, 80))
            continue
        if wheel is not None:
            # Prefer the node that carries the steering axis (some wheels
            # expose a second, button-only event node).
            score = 70 + (5 if codes.ABS_X in record.abs_axes else 0)
            scored.append(Match(record, f"known wheel: {wheel.label}", rotation, score))
        elif looks_like_wheel(record):
            scored.append(Match(record, "generic wheel heuristic", None, 40))
    if not scored:
        return None
    return max(scored, key=lambda match: (match.score, -len(match.record.path), match.record.path))


def pick_extra(records: list[DeviceRecord], extra: ExtraDevice, taken: set[str]) -> DeviceRecord | None:
    for record in records:
        if record.path not in taken and not is_own_virtual_pad(record) and matches_spec(record, extra.match):
            return record
    return None


# --------------------------------------------------------------------------- evdev glue


def record_from_device(device) -> DeviceRecord:  # device: evdev.InputDevice
    caps = device.capabilities(absinfo=True)
    abs_axes: dict[int, tuple[int, int]] = {}
    for code, info in caps.get(codes.EV_ABS, []):
        abs_axes[code] = (info.min, info.max)
    return DeviceRecord(
        path=device.path,
        name=device.name or "",
        vendor=device.info.vendor,
        product=device.info.product,
        phys=device.phys or "",
        abs_axes=abs_axes,
        keys=frozenset(caps.get(codes.EV_KEY, [])),
        ff=frozenset(caps.get(codes.EV_FF, [])),
    )


def scan() -> tuple[list[DeviceRecord], list[str]]:
    """All readable event devices, plus a note per node we could not open."""
    import evdev  # type: ignore[import-not-found]

    records: list[DeviceRecord] = []
    problems: list[str] = []
    for path in sorted(evdev.list_devices(), key=_event_number):
        try:
            device = evdev.InputDevice(path)
        except PermissionError:
            problems.append(f"{path}: permission denied (see README: wheel permissions)")
            continue
        except OSError as exc:
            problems.append(f"{path}: {exc.strerror or exc}")
            continue
        try:
            records.append(record_from_device(device))
        finally:
            device.close()
    unreadable = [p for p in (f"/dev/input/{n}" for n in os.listdir("/dev/input") if n.startswith("event"))
                  if not os.access(p, os.R_OK)]
    if unreadable and not problems:
        problems.append(
            f"{len(unreadable)} event node(s) are not readable by this user (normal for keyboards/mice; "
            "wheels/joysticks are usually readable through systemd's uaccess)"
        )
    return records, problems


def _event_number(path: str) -> int:
    tail = path.rsplit("event", 1)[-1]
    return int(tail) if tail.isdigit() else 1 << 30


def describe(record: DeviceRecord) -> str:
    wheel = known_wheel_for(record)
    tags = []
    if wheel:
        tags.append(f"known: {wheel.label}")
    elif looks_like_wheel(record):
        tags.append("wheel-like")
    if is_own_virtual_pad(record):
        tags.append("this bridge's virtual pad")
    if record.ff:
        ff_names = {codes.FF_RUMBLE: "rumble", codes.FF_PERIODIC: "periodic", codes.FF_CONSTANT: "constant",
                    codes.FF_AUTOCENTER: "autocenter", codes.FF_SPRING: "spring"}
        tags.append("FF: " + ",".join(n for c, n in ff_names.items() if c in record.ff))
    axes = " ".join(f"{codes.name_of(codes.EV_ABS, c)}[{lo}..{hi}]" for c, (lo, hi) in sorted(record.abs_axes.items()))
    suffix = f"  ({'; '.join(tags)})" if tags else ""
    return f"{record.path}  {record.vid_pid}  {record.name!r}{suffix}\n    axes: {axes or '-'}  buttons: {len(record.keys)}"
