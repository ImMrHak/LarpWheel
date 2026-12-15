"""Live settings: the schema the menu edits and the bridge's control socket.

Why a socket. Feel is tuned by driving: change the damping, take a corner,
change it again. Restarting the bridge for each try would drop the pad out
of the game. So the bridge serves a Unix stream socket (default
``$XDG_RUNTIME_DIR/wheelbridge.sock``, which only this user can reach)
from its existing ``select`` loop. It stays single-threaded and nonblocking:
a stalled or misbehaving client is dropped and can never stall a frame.

Protocol: one JSON object per line, one reply line per request.

* ``{"cmd": "get"}`` -> ``{"ok": true, "values": {"steering.lock_deg": 360.0, ...}}``
* ``{"cmd": "set", "values": {"steering.lock_deg": 450}}`` -> ``{"ok": true}`` or
  ``{"ok": false, "error": "steering.lock_deg = 5 is outside 10.0..3600.0"}``
* ``{"cmd": "status"}`` -> ``{"ok": true, "status": {"line": "...", ...}}``

"set" is validated by the same :func:`config.parse_config` as wheel.toml
(the values are written into a copy of the file's TOML tables and the whole
thing is parsed again), so the menu can never apply something the file would
reject. Only keys in :data:`SETTINGS` are accepted live. The others (device
selection, axis and button codes, the pad identity) need a restart, since
changing them means reopening devices.
"""

from __future__ import annotations

import copy
import errno
import json
import logging
import os
import socket
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import BridgeConfig, ConfigError, config_from_data

log = logging.getLogger(__name__)

MAX_LINE = 64 * 1024
MAX_CLIENTS = 8


# --------------------------------------------------------------------------- schema


@dataclass(frozen=True)
class Setting:
    """One live-editable key. ``low``/``high`` bound the menu's slider and may
    be narrower than what config.py accepts. The menu widens the slider to
    fit a value from the file, and config.py stays the authority."""

    key: str  # dotted path as in wheel.toml
    kind: str  # "float" | "int" | "bool" | "choice"
    section: str  # menu page
    label: str
    get: Callable[[BridgeConfig], Any]
    low: float = 0.0
    high: float = 1.0
    step: float = 0.01
    digits: int = 2
    choices: tuple[str, ...] = ()
    help: str = ""


STEERING = "Steering"
PEDALS = "Pedals"
SHIFTER = "Shifter & clutch"
FFB = "Force feedback"


def _pedal_settings(name: str, attr: str) -> list[Setting]:
    def pedal(c: BridgeConfig):
        return c.clutch.pedal if attr == "clutch" else getattr(c, attr)

    return [
        Setting(f"{name}.deadzone", "float", PEDALS, f"{name.title()} dead zone", lambda c: pedal(c).settings.deadzone,
                0.0, 0.3, 0.01, 2, help="ignore this much travel at the top"),
        Setting(f"{name}.saturation", "float", PEDALS, f"{name.title()} saturation", lambda c: pedal(c).settings.saturation,
                0.5, 1.0, 0.01, 2, help="this much travel and beyond = fully pressed"),
        Setting(f"{name}.curve", "choice", PEDALS, f"{name.title()} curve", lambda c: pedal(c).settings.curve.kind,
                choices=("linear", "gamma")),
        Setting(f"{name}.gamma", "float", PEDALS, f"{name.title()} gamma", lambda c: pedal(c).settings.curve.gamma,
                0.3, 3.0, 0.05, 2, help="with curve = gamma: >1 = finer control at the top of the travel"),
    ]


SETTINGS: tuple[Setting, ...] = (
    # Steering
    Setting("steering.lock_deg", "float", STEERING, "Lock (lock-to-lock °)", lambda c: c.steering.lock_deg,
            90, 1080, 10, 0, help="degrees of wheel for full stick; lower = quicker steering"),
    Setting("steering.deadzone_deg", "float", STEERING, "Centre dead zone (°)", lambda c: c.steering.deadzone_deg,
            0, 10, 0.1, 1),
    Setting("steering.anti_deadzone", "float", STEERING, "Anti-dead-zone", lambda c: c.steering.anti_deadzone,
            0, 0.4, 0.01, 2, help="jumps past the game's own 0.24 stick dead zone; too high = twitchy centre"),
    Setting("steering.smoothing_ms", "float", STEERING, "Smoothing (ms)", lambda c: c.steering.smoothing_ms,
            0, 50, 1, 0, help="low-pass time constant; 0 = off, more = smoother but laggier"),
    Setting("steering.curve", "choice", STEERING, "Curve", lambda c: c.steering.curve.kind, choices=("linear", "gamma")),
    Setting("steering.gamma", "float", STEERING, "Gamma", lambda c: c.steering.curve.gamma,
            0.3, 3.0, 0.05, 2, help="with curve = gamma: >1 = gentler around centre"),
    Setting("steering.invert", "bool", STEERING, "Invert", lambda c: c.steering.invert),
    # Pedals
    *_pedal_settings("throttle", "throttle"),
    *_pedal_settings("brake", "brake"),
    *_pedal_settings("clutch", "clutch"),
    # Shifter & clutch
    Setting("shifter.mode", "choice", SHIFTER, "Shifter", lambda c: c.shifter.mode.value,
            choices=("none", "hpattern", "sequential", "both")),
    Setting("shifter.gears", "int", SHIFTER, "Forward gears", lambda c: c.shifter.gears, 1, 10, 1, 0),
    Setting("shifter.require_clutch", "bool", SHIFTER, "H-pattern needs clutch", lambda c: c.shifter.require_clutch,
            help="without the clutch an H-pattern shift grinds and stays in N"),
    Setting("shifter.sequential_needs_clutch", "bool", SHIFTER, "Paddles need clutch",
            lambda c: c.shifter.sequential_needs_clutch),
    Setting("shifter.sequential_reverse", "bool", SHIFTER, "Paddle down from N = R", lambda c: c.shifter.sequential_reverse),
    Setting("clutch.threshold", "float", SHIFTER, "Clutch bite point", lambda c: c.clutch.threshold,
            0.05, 1.0, 0.01, 2, help="clutch travel that counts as 'in'"),
    Setting("clutch.slip", "float", SHIFTER, "Clutch slip range", lambda c: c.clutch.slip,
            0.0, 0.5, 0.01, 2, help="depth below the bite point where the clutch slips instead of cutting the drive"),
    Setting("shifter.behaviour.reverse_swaps_pedals", "bool", SHIFTER, "Reverse swaps pedals",
            lambda c: c.actions.reverse_swaps_pedals, help="in simulated R the throttle drives LT (the game reverses on brake)"),
    Setting("shifter.behaviour.neutral_cuts_throttle", "bool", SHIFTER, "Neutral cuts throttle",
            lambda c: c.actions.neutral_cuts_throttle),
    Setting("shifter.behaviour.clutch_cuts_throttle", "bool", SHIFTER, "Clutch cuts throttle",
            lambda c: c.actions.clutch_cuts_throttle, help="clutch pedal down = no drive, like a real manual"),
    Setting("shifter.behaviour.engine_brake", "float", SHIFTER, "Engine braking (1st gear)", lambda c: c.actions.engine_brake,
            0.0, 0.3, 0.01, 2, help="brake drag coasting in gear; higher gears drag less"),
    Setting("shifter.behaviour.neutral_handbrake", "bool", SHIFTER, "Neutral revs on handbrake",
            lambda c: c.actions.neutral_handbrake, help="neutral or clutch held in: throttle revs, handbrake holds the car"),
    Setting("shifter.behaviour.neutral_handbrake_delay_ms", "int", SHIFTER, "Neutral hold delay (ms)",
            lambda c: c.actions.neutral_handbrake_delay_ms, 0, 2000, 50, 0,
            help="wait in N / clutch in before the handbrake holds; 0 = at once"),
    Setting("shifter.behaviour.overgear_from", "int", SHIFTER, "High gears stall from rest (from gear)",
            lambda c: c.actions.overgear_from, 0, 10, 1, 0,
            help="gears this and above pull nothing from a standstill; 0 = off"),
    Setting("shifter.behaviour.brake_tap_ms", "int", SHIFTER, "Downshift brake tap (ms)", lambda c: c.actions.brake_tap_ms,
            10, 500, 5, 0),
    Setting("shifter.behaviour.brake_tap_strength", "float", SHIFTER, "Downshift brake tap strength",
            lambda c: c.actions.brake_tap_strength, 0.01, 1.0, 0.01, 2),
    Setting("shifter.behaviour.engage_clunk", "float", SHIFTER, "Engage clunk (FFB)", lambda c: c.actions.engage_clunk,
            0, 1, 0.01, 2, help="rim jolt when a gear goes in; 0 = off"),
    Setting("shifter.behaviour.grind_clunk", "float", SHIFTER, "Grind buzz (FFB)", lambda c: c.actions.grind_clunk,
            0, 1, 0.01, 2, help="rim buzz when a shift grinds; 0 = off"),
    Setting("shifter.behaviour.clunk_ms", "int", SHIFTER, "Clunk length (ms)", lambda c: c.actions.clunk_ms, 10, 300, 5, 0),
    Setting("shifter.behaviour.grind_ms", "int", SHIFTER, "Grind length (ms)", lambda c: c.actions.grind_ms, 10, 1000, 10, 0),
    # Force feedback
    Setting("ffb.enabled", "bool", FFB, "Force feedback", lambda c: c.ffb.enabled),
    Setting("ffb.mode", "choice", FFB, "Mode", lambda c: c.ffb.mode, choices=("auto", "rumble", "periodic", "constant", "off"),
            help="auto = native rumble if the wheel has it, else the synthesized feel"),
    Setting("ffb.gain", "float", FFB, "Overall gain", lambda c: c.ffb.gain, 0, 1, 0.01, 2),
    Setting("ffb.autocenter", "float", FFB, "Hardware autocenter", lambda c: c.ffb.autocenter,
            -1, 1, 0.01, 2, help="the wheel's own spring; -1 leaves the driver's setting"),
    Setting("ffb.rumble_scale", "float", FFB, "Rumble scale (native rumble)", lambda c: c.ffb.rumble_scale, 0, 1, 0.01, 2),
    Setting("ffb.feel.self_center", "float", FFB, "Self-centring", lambda c: c.ffb.feel.self_center,
            0, 1, 0.01, 2, help="spring back to centre: the weight; too low = loose"),
    Setting("ffb.feel.damping", "float", FFB, "Damping", lambda c: c.ffb.feel.damping,
            0, 1, 0.01, 2, help="resists fast turning: smooth; too high = heavy / may chatter"),
    Setting("ffb.feel.friction", "float", FFB, "Friction", lambda c: c.ffb.feel.friction, 0, 1, 0.01, 2),
    Setting("ffb.feel.vibration_from_rumble", "float", FFB, "Vibration from rumble", lambda c: c.ffb.feel.vibration_from_rumble,
            0, 1, 0.01, 2, help="the game's rumble as a shake of the rim"),
    Setting("ffb.feel.vibration_hz", "float", FFB, "Vibration frequency (Hz)", lambda c: c.ffb.feel.vibration_hz,
            5, 100, 1, 0),
    Setting("ffb.feel.weight_from_load", "float", FFB, "Weight from pedals", lambda c: c.ffb.feel.weight_from_load,
            0, 1, 0.01, 2, help="extra self-centring under throttle/brake: heavy driving, light parked"),
    Setting("ffb.feel.update_ms", "int", FFB, "Update period (ms)", lambda c: c.ffb.feel.update_ms, 2, 50, 1, 0),
    Setting("ffb.feel.deadband", "float", FFB, "Update dead band", lambda c: c.ffb.feel.deadband, 0, 0.1, 0.005, 3),
    Setting("ffb.feel.constant_invert", "bool", FFB, "Invert force", lambda c: c.ffb.feel.constant_invert,
            help="turn on if the wheel pushes AWAY from centre"),
)

SETTINGS_BY_KEY: dict[str, Setting] = {s.key: s for s in SETTINGS}


def effective_values(config: BridgeConfig) -> dict[str, Any]:
    """The value of every live key as the bridge actually uses it."""
    values: dict[str, Any] = {}
    for setting in SETTINGS:
        value = setting.get(config)
        if setting.kind == "float":
            value = float(value)
        elif setting.kind == "int":
            value = int(value)
        values[setting.key] = value
    return values


def with_values(data: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Copy of TOML tables with dotted keys set (``a.b.c`` -> data[a][b][c])."""
    result = copy.deepcopy(data)
    for dotted, value in values.items():
        parts = dotted.split(".")
        table = result
        for part in parts[:-1]:
            child = table.setdefault(part, {})
            if not isinstance(child, dict):
                raise ConfigError(f"{dotted}: {part} is not a table in the config")
            table = child
        table[parts[-1]] = value
    return result


def check_keys(values: Any) -> dict[str, Any]:
    if not isinstance(values, dict) or not values:
        raise ConfigError('"values" must be a non-empty object of {"section.key": value}')
    for key in values:
        if key not in SETTINGS_BY_KEY:
            raise ConfigError(f"{key} can't be changed live (or doesn't exist); edit wheel.toml and restart the bridge")
    return values


class LiveConfig:
    """The bridge's config as TOML tables + live overrides on top. Overrides
    are not written anywhere; the menu's Save does that."""

    def __init__(self, data: dict[str, Any], path: Path | None) -> None:
        self.data = copy.deepcopy(data)
        self.path = path
        self.overrides: dict[str, Any] = {}

    def candidate(self, values: dict[str, Any]) -> tuple[BridgeConfig, dict[str, Any]]:
        merged = {**self.overrides, **check_keys(values)}
        return config_from_data(with_values(self.data, merged), self.path), merged

    def commit(self, merged: dict[str, Any]) -> None:
        self.overrides = merged


# --------------------------------------------------------------------------- protocol


class ControlHandler:
    """Turns one request line into one reply object. Pure: the bridge passes
    callbacks, the tests pass fakes."""

    def __init__(
        self,
        get_values: Callable[[], dict[str, Any]],
        apply: Callable[[dict[str, Any]], None],
        status: Callable[[], dict[str, Any]],
    ) -> None:
        self.get_values = get_values
        self.apply = apply
        self.status = status

    def handle_line(self, line: str | bytes) -> dict[str, Any]:
        try:
            request = json.loads(line)
        except (ValueError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"not valid JSON: {exc}"}
        if not isinstance(request, dict):
            return {"ok": False, "error": 'request must be a JSON object such as {"cmd": "get"}'}
        cmd = request.get("cmd")
        try:
            if cmd == "get":
                return {"ok": True, "values": self.get_values()}
            if cmd == "status":
                return {"ok": True, "status": self.status()}
            if cmd == "set":
                self.apply(check_keys(request.get("values")))
                return {"ok": True}
        except (ConfigError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": f"unknown cmd {cmd!r}; use get, set or status"}


def encode(reply: dict[str, Any]) -> bytes:
    return (json.dumps(reply, separators=(",", ":")) + "\n").encode()


# --------------------------------------------------------------------------- socket


def resolve_socket_path(setting: str, env: dict[str, str] | None = None) -> Path | None:
    """``$WHEELBRIDGE_SOCKET`` > ``control.socket`` > the runtime dir. None = off."""
    env = os.environ if env is None else env
    chosen = env.get("WHEELBRIDGE_SOCKET") or setting
    if chosen.strip().lower() == "off":
        return None
    if chosen:
        return Path(chosen).expanduser()
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "wheelbridge.sock"
    return Path(f"/tmp/wheelbridge-{os.getuid()}.sock")


@dataclass
class _Client:
    sock: socket.socket
    buffer: bytearray


class ControlServer:
    """Nonblocking listener + clients, polled from the bridge's select loop."""

    def __init__(self, path: Path, handler: ControlHandler) -> None:
        self.path = path
        self.handler = handler
        self.listener: socket.socket | None = None
        self.clients: dict[int, _Client] = {}

    def open(self) -> bool:
        """Bind; False (logged) if another live bridge owns the path."""
        if self.path.exists() or self.path.is_symlink():
            if not stat.S_ISSOCK(self.path.lstat().st_mode):
                log.warning("control socket: %s exists and is not a socket; menu live-apply off", self.path)
                return False
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(str(self.path))
                log.warning("control socket: another bridge is listening on %s; menu live-apply off", self.path)
                return False
            except OSError:
                self.path.unlink()  # stale, from a bridge that was killed
            finally:
                probe.close()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)  # socket file 0600: only this user may change settings
        try:
            listener.bind(str(self.path))
        except OSError as exc:
            listener.close()
            log.warning("control socket: cannot bind %s (%s); menu live-apply off", self.path, exc)
            return False
        finally:
            os.umask(old_umask)
        listener.listen(4)
        listener.setblocking(False)
        self.listener = listener
        log.info("control socket: %s (wheelbridge menu applies settings live)", self.path)
        return True

    def fds(self) -> list[int]:
        if self.listener is None:
            return []
        return [self.listener.fileno(), *self.clients]

    def handle(self, fd: int) -> None:
        if self.listener is not None and fd == self.listener.fileno():
            self._accept()
        elif fd in self.clients:
            self._read(fd)

    def _accept(self) -> None:
        assert self.listener is not None
        try:
            sock, _ = self.listener.accept()
        except (BlockingIOError, InterruptedError):
            return
        if len(self.clients) >= MAX_CLIENTS:
            sock.close()
            return
        sock.setblocking(False)
        self.clients[sock.fileno()] = _Client(sock, bytearray())

    def _read(self, fd: int) -> None:
        client = self.clients[fd]
        try:
            chunk = client.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            chunk = b""
        if not chunk:
            self._drop(fd)
            return
        client.buffer += chunk
        while b"\n" in client.buffer:
            line, _, rest = bytes(client.buffer).partition(b"\n")
            client.buffer = bytearray(rest)
            if line.strip() and not self._reply(fd, self.handler.handle_line(line)):
                return
        if len(client.buffer) > MAX_LINE:
            self._reply(fd, {"ok": False, "error": f"request longer than {MAX_LINE} bytes"})
            self._drop(fd)

    def _reply(self, fd: int, reply: dict[str, Any]) -> bool:
        client = self.clients.get(fd)
        if client is None:
            return False
        try:
            # Replies are a few KB and the client waits for them, so the
            # socket buffer is empty; if it isn't, the client is not reading
            # and gets dropped rather than stalling the driving loop.
            client.sock.sendall(encode(reply))
            return True
        except (BlockingIOError, OSError):
            self._drop(fd)
            return False

    def _drop(self, fd: int) -> None:
        client = self.clients.pop(fd, None)
        if client is not None:
            client.sock.close()

    def close(self) -> None:
        for fd in list(self.clients):
            self._drop(fd)
        if self.listener is not None:
            self.listener.close()
            self.listener = None
            try:
                self.path.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------- client


class BridgeUnavailable(Exception):
    """No bridge is listening (not running, or socket disabled)."""


def request(path: Path | None, payload: dict[str, Any], timeout: float = 1.0) -> dict[str, Any]:
    """One blocking round trip, for the menu. Raises BridgeUnavailable."""
    if path is None:
        raise BridgeUnavailable("control socket disabled (control.socket = \"off\")")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect(str(path))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED):
                raise BridgeUnavailable(f"bridge not running (no listener on {path})") from None
            raise BridgeUnavailable(f"{path}: {exc}") from None
        try:
            sock.sendall(encode(payload))
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    raise BridgeUnavailable("bridge closed the connection")
                data += chunk
        except OSError as exc:
            raise BridgeUnavailable(f"bridge did not answer: {exc}") from None
        return json.loads(bytes(data).partition(b"\n")[0])
    finally:
        sock.close()
