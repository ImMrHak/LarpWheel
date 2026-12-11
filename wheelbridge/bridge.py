"""The long-running bridge: wheel evdev -> Translator -> virtual Xbox pad.

Event loop: one ``select`` over the wheel (and extra devices), the virtual
pad's uinput fd (FF requests from the game) and a self-pipe that SIGINT /
SIGTERM write to. Signals only set a flag, so a frame is never cut in half;
``finally`` always centres and destroys the pad, ungrabs the wheel and stops
any rumble. Unplugging the wheel neutralises the pad and waits for it to come
back. The pad stays, so the game keeps the same XInput slot.
"""

from __future__ import annotations

import errno
import logging
import os
import select
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import codes
from .config import PRIMARY_ROLE, BridgeConfig
from .devices import Match, pick_extra, pick_wheel, scan
from .ffb import RumbleMixer, UinputFFServer, WheelForceOutput
from .mapping import NEUTRAL_PAD
from .pad import VirtualPad
from .shifter import gear_label
from .translator import AxisInfo, Translator, resolve_axes

log = logging.getLogger(__name__)

RESCAN_SECONDS = 2.0


class DeviceLost(Exception):
    pass


@dataclass
class OpenDevices:
    match: Match
    by_role: dict[str, object] = field(default_factory=dict)  # role -> evdev.InputDevice
    by_fd: dict[int, tuple[str, object]] = field(default_factory=dict)


def _axis_infos(devices: OpenDevices) -> dict[tuple[str, int], AxisInfo]:
    infos: dict[tuple[str, int], AxisInfo] = {}
    for role, device in devices.by_role.items():
        for code, info in device.capabilities(absinfo=True).get(codes.EV_ABS, []):
            infos[(role, code)] = AxisInfo(info.min, info.max, info.value)
    return infos


def _device_state(device) -> tuple[dict[int, int], set[int]]:
    axes = {code: info.value for code, info in device.capabilities(absinfo=True).get(codes.EV_ABS, [])}
    return axes, set(device.active_keys())


class StatusLine:
    """Simulated gear and inputs, on the terminal (and optionally a file that a
    bar such as waybar can show while the game is fullscreen)."""

    def __init__(self, config: BridgeConfig) -> None:
        self.interval = config.status.interval_ms / 1000.0
        self.file = Path(config.status.file).expanduser() if config.status.file else None
        self.tty = sys.stdout.isatty()
        self.next_at = 0.0
        self.width = 0

    def update(self, translator: Translator, now: float, force: bool = False) -> None:
        if self.interval <= 0 or (now < self.next_at and not force):
            return
        self.next_at = now + self.interval
        t = translator.telemetry()
        gear = f"gear {t.gear:>2} (sim)" if t.shifter_active else "gear  -"
        clutch = "IN " if t.clutch_engaged else "out"
        line = (
            f"{gear} | steer {t.steering_deg:+7.1f}° -> {t.steering:+.2f} | thr {t.throttle:4.2f} "
            f"| brk {t.brake:4.2f} | clutch {t.clutch:4.2f} {clutch}"
        )
        if self.tty:
            pad = max(0, self.width - len(line))
            sys.stdout.write("\r" + line + " " * pad)
            sys.stdout.flush()
            self.width = len(line)
        if self.file:
            try:
                tmp = self.file.with_name(self.file.name + ".tmp")
                tmp.write_text(line + "\n")
                tmp.replace(self.file)
            except OSError as exc:
                log.warning("status file %s: %s (disabled)", self.file, exc)
                self.file = None

    def newline(self) -> None:
        if self.tty and self.width:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.width = 0

    def close(self) -> None:
        self.newline()
        if self.file:
            try:
                self.file.unlink()
            except OSError:
                pass


class Bridge:
    def __init__(self, config: BridgeConfig, wait_for_wheel: bool = True) -> None:
        self.config = config
        self.wait_for_wheel = wait_for_wheel
        self.stop_requested = False
        self.pad: VirtualPad | None = None
        self.mixer = RumbleMixer(weak_weight=config.ffb.weak_weight)
        self.ff_server: UinputFFServer | None = None
        self.status = StatusLine(config)

    # -- lifecycle -----------------------------------------------------------

    def run(self) -> int:
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        previous_wakeup = signal.set_wakeup_fd(wake_w)
        previous_handlers = {sig: signal.signal(sig, self._on_signal) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            self.pad = VirtualPad(self.config.output)
            log.info("virtual pad created: %r %04x:%04x at %s", self.config.output.name,
                     self.config.output.vendor, self.config.output.product, self.pad.devnode)
            if self.config.ffb.enabled:
                self.ff_server = UinputFFServer(self.pad.fd, self.mixer)
            while not self.stop_requested:
                devices = self._find_devices()
                if devices is None:
                    if not self.wait_for_wheel:
                        log.error("no wheel found; run `wheelbridge list` and set [device] in wheel.toml")
                        return 2
                    self._idle(wake_r, RESCAN_SECONDS)
                    continue
                try:
                    self._drive(devices, wake_r)
                except ValueError as exc:
                    # Range/settings that only fail against the real device
                    # (no steering axis on it, dead zone wider than the lock).
                    log.error("cannot map %s: %s", devices.match.record.path, exc)
                    log.error("check [device] / steering.axis with `wheelbridge list`, or run `wheelbridge calibrate`")
                    return 2
                except DeviceLost as exc:
                    self.status.newline()
                    log.warning("wheel lost (%s); pad centred, waiting for it to return", exc)
                    self.pad.emit(NEUTRAL_PAD)
            return 0
        finally:
            self.status.close()
            if self.pad is not None:
                self.pad.close()
                log.info("virtual pad destroyed")
            signal.set_wakeup_fd(previous_wakeup)
            for sig, handler in previous_handlers.items():
                signal.signal(sig, handler)
            os.close(wake_r)
            os.close(wake_w)

    def _on_signal(self, signum: int, _frame) -> None:
        self.stop_requested = True

    # -- devices ---------------------------------------------------------------

    def _find_devices(self) -> OpenDevices | None:
        import evdev  # type: ignore[import-not-found]

        records, problems = scan()
        match = pick_wheel(records, self.config.device)
        if match is None:
            if not getattr(self, "_warned_missing", False):
                for problem in problems:
                    log.info("scan: %s", problem)
                log.warning("no wheel found yet (rescanning every %.0fs; Ctrl+C to quit)", RESCAN_SECONDS)
                self._warned_missing = True
            return None
        self._warned_missing = False
        opened = OpenDevices(match)
        try:
            plan = [(PRIMARY_ROLE, match.record, self.config.device.grab)]
            taken = {match.record.path}
            for extra in self.config.device.extra:
                record = pick_extra(records, extra, taken)
                if record is None:
                    log.warning("extra device %r (match %r) not found; its inputs stay idle", extra.role, extra.match)
                    continue
                taken.add(record.path)
                plan.append((extra.role, record, extra.grab))
            for role, record, grab in plan:
                device = evdev.InputDevice(record.path)
                if grab:
                    try:
                        device.grab()
                    except OSError as exc:
                        log.warning(
                            "could not grab %s (%s): another program holds it, so the game may see the raw wheel too",
                            record.path, exc.strerror or exc,
                        )
                opened.by_role[role] = device
                opened.by_fd[device.fd] = (role, device)
                log.info("%s: %s %r (%s)", role, record.path, record.name,
                         match.reason if role == PRIMARY_ROLE else "extra")
        except OSError as exc:
            self._close_devices(opened)
            log.error("opening %s failed: %s", match.record.path, exc)
            return None
        return opened

    @staticmethod
    def _close_devices(devices: OpenDevices) -> None:
        for device in devices.by_role.values():
            try:
                device.ungrab()
            except OSError:
                pass
            try:
                device.close()
            except OSError:
                pass

    # -- main loop -------------------------------------------------------------

    def _drive(self, devices: OpenDevices, wake_r: int) -> None:
        assert self.pad is not None
        force: WheelForceOutput | None = None
        # Everything after opening, including range resolution that can raise
        # ValueError, sits inside this try so the wheel is always ungrabbed.
        try:
            infos = _axis_infos(devices)
            axes = resolve_axes(self.config, infos, devices.match.rotation_deg)
            log.info(
                "steering: raw %d/%d/%d, %g° wheel, full stick at ±%g°; pedals: thr=%s brk=%s clutch=%s",
                axes.steering.minimum, axes.steering.middle, axes.steering.maximum, axes.rotation_deg,
                min(self.config.steering.lock_deg, axes.rotation_deg) / 2,
                axes.throttle, axes.brake, axes.clutch,
            )
            if self.config.calibration_file is None or not self.config.calibration_file.exists():
                log.info("no calibration file; ranges come from the driver (run `wheelbridge calibrate` for exact ones)")
            translator = Translator(self.config, axes)
            now = time.monotonic()
            for role, device in devices.by_role.items():
                translator.resync(role, *_device_state(device), now)

            if self.config.ffb.enabled:
                force = WheelForceOutput(devices.by_role[PRIMARY_ROLE], self.config.ffb)
                log.info("force feedback: %s", force.describe())

            self.pad.emit(translator.frame(now))
            self._log_shifts(translator)
            while not self.stop_requested:
                now = time.monotonic()
                pulses_were_active = translator.next_deadline() is not None
                deadlines = [d for d in (translator.next_deadline(), self.mixer.next_expiry(now)) if d is not None]
                if self.status.interval > 0:
                    deadlines.append(self.status.next_at)
                timeout = max(0.0, min(deadlines) - now) if deadlines else 1.0
                # Rebuilt every pass: a lost extra device drops out of by_fd.
                watched = [*devices.by_fd, self.pad.fd, wake_r]
                readable, _, _ = select.select(watched, [], [], min(timeout, 1.0))
                now = time.monotonic()
                dirty = False
                for fd in readable:
                    if fd == wake_r:
                        _drain(wake_r)
                    elif fd == self.pad.fd:
                        self._serve_ff(now)
                    elif fd in devices.by_fd:
                        role, device = devices.by_fd[fd]
                        dirty |= self._read_device(translator, devices, role, device, now)
                # Emit on each complete wheel report, and while a shift pulse
                # runs or has just ended (so its release reaches the game).
                if dirty or pulses_were_active or translator.next_deadline() is not None:
                    self.pad.emit(translator.frame(now))
                if force is not None:
                    force.update(self.mixer.level(now), now)
                self._log_shifts(translator)
                self.status.update(translator, now)
        finally:
            if force is not None:
                force.close()
            self._close_devices(devices)

    def _read_device(self, translator: Translator, devices: OpenDevices, role: str, device, now: float) -> bool:
        dirty = False
        try:
            for event in device.read():
                if event.type == codes.EV_SYN:
                    if event.code == codes.SYN_REPORT:
                        dirty = True
                    elif event.code == codes.SYN_DROPPED:
                        # The kernel buffer overflowed; events were lost.
                        # Re-read the whole state instead of trusting deltas.
                        translator.resync(role, *_device_state(device), now)
                        dirty = True
                elif event.type in (codes.EV_ABS, codes.EV_KEY):
                    translator.feed(role, event.type, event.code, event.value, now)
        except BlockingIOError:
            pass
        except OSError as exc:
            if exc.errno in (errno.ENODEV, errno.EIO, errno.EBADF):
                translator.release_role(role, now)
                if role == PRIMARY_ROLE:
                    raise DeviceLost(f"{device.path}: {exc.strerror}") from None
                log.warning("extra device %r lost (%s); its inputs are released", role, exc.strerror)
                # Stop selecting on the dead fd, or select() reports it
                # readable forever and the loop spins at 100% CPU.
                devices.by_fd.pop(device.fd, None)
                devices.by_role.pop(role, None)
                try:
                    device.close()
                except OSError:
                    pass
                return True
            raise
        return dirty

    def _log_shifts(self, translator: Translator) -> None:
        for event in translator.drain_shift_events():
            self.status.newline()
            log.info("shift: %-9s %s -> %s  (simulated gear; the game's gearbox stays automatic)",
                     event.kind.value, gear_label(event.from_gear), gear_label(event.to_gear))

    def _serve_ff(self, now: float) -> None:
        assert self.pad is not None
        for event in self.pad.read_requests():
            if self.ff_server is None:
                continue
            try:
                self.ff_server.handle(event.type, event.code, event.value, now)
            except OSError as exc:
                log.warning("FF request from the game failed: %s", exc)

    def _idle(self, wake_r: int, seconds: float) -> None:
        """Wait for a rescan while still answering FF requests (Wine may
        upload rumble effects even when no wheel is attached)."""
        assert self.pad is not None
        deadline = time.monotonic() + seconds
        while not self.stop_requested:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            readable, _, _ = select.select([self.pad.fd, wake_r], [], [], remaining)
            if wake_r in readable:
                _drain(wake_r)
            if self.pad.fd in readable:
                self._serve_ff(time.monotonic())


def _drain(fd: int) -> None:
    try:
        while os.read(fd, 512):
            pass
    except BlockingIOError:
        pass
