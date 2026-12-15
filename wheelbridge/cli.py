"""Command line: ``list``, ``calibrate``, ``run`` (default), ``test``, ``menu``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import ConfigError, config_from_data, load_config, read_config_data

def _default_config() -> Path:
    """wheel.toml beside the source tree (a clone), else one in the current
    directory (e.g. after `pip install`, run from a folder holding a config)."""
    repo = Path(__file__).resolve().parent.parent / "wheel.toml"
    if repo.is_file():
        return repo
    local = Path.cwd() / "wheel.toml"
    return local if local.is_file() else repo


DEFAULT_CONFIG = _default_config()


def _need_evdev() -> None:
    try:
        import evdev  # noqa: F401
    except ImportError:
        raise SystemExit(
            f"python-evdev is not importable from {sys.executable}.\n"
            "On Arch: `sudo pacman -S python-evdev`, then run with /usr/bin/python3 "
            "(./wheelbridge.sh does this for you)."
        ) from None


def cmd_list(args: argparse.Namespace) -> int:
    _need_evdev()
    from .devices import describe, pick_wheel, scan
    from .config import DeviceSettings

    records, problems = scan()
    if not records:
        print("no readable input event devices")
    for record in records:
        print(describe(record))
    for problem in problems:
        print(f"note: {problem}")
    settings = DeviceSettings()
    try:
        settings = load_config(args.config).device
    except ConfigError as exc:
        print(f"note: config not used for detection ({exc})")
    match = pick_wheel(records, settings)
    print()
    if match:
        print(f"would use: {match.record.path} {match.record.name!r} ({match.reason})")
    else:
        print("would use: nothing. No known or wheel-like device; set [device] path/name/vid_pid in wheel.toml")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    _need_evdev()
    from .calibrate import open_for_calibration, run_calibration

    config = load_config(args.config)
    devices = open_for_calibration(config)
    try:
        run_calibration(config, devices, gears=args.gears)
    finally:
        for device in devices.values():
            device.close()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    _need_evdev()
    from .bridge import Bridge
    from .pad import UinputUnavailable

    data = read_config_data(args.config)
    config = config_from_data(data, args.config)
    try:
        # The raw tables go along so the control socket can validate live
        # changes exactly as this file was validated.
        return Bridge(config, wait_for_wheel=not args.no_wait, raw_data=data).run()
    except UinputUnavailable as exc:
        logging.getLogger("wheelbridge").error("%s", exc)
        return 3


def cmd_test(args: argparse.Namespace) -> int:
    from .selftest import run_selftest

    config = None
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"config not loaded, synthetic part only: {exc}")
    status = run_selftest(config)
    if args.unit:
        import unittest

        tests_dir = Path(__file__).resolve().parent.parent / "tests"
        suite = unittest.defaultTestLoader.discover(str(tests_dir), top_level_dir=str(tests_dir.parent))
        result = unittest.TextTestRunner(verbosity=1).run(suite)
        status = status or (0 if result.wasSuccessful() else 1)
    return status


def cmd_menu(args: argparse.Namespace) -> int:
    # Imported here, and gi only inside it, so `list`/`run`/`test` never need
    # PyGObject or a display.
    from .menu import run_menu

    return run_menu(args.config)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wheelbridge",
        description="Steering wheel -> virtual Xbox 360 pad bridge for games under Wine/larp.",
    )
    parser.add_argument("-c", "--config", type=Path, default=DEFAULT_CONFIG, help=f"config file (default {DEFAULT_CONFIG})")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("list", help="enumerate input event devices and show which would be used")
    cal = sub.add_parser("calibrate", help="interactive range / axis / shifter capture -> calibration.json")
    cal.add_argument("--gears", type=int, default=None, help="forward gears on the H-pattern (default shifter.gears)")
    run = sub.add_parser("run", help="run the bridge (default)")
    run.add_argument("--no-wait", action="store_true", help="exit instead of waiting when no wheel is connected")
    test = sub.add_parser("test", help="hardware-free synthetic self-test")
    test.add_argument("--unit", action="store_true", help="also run the unit test suite")
    sub.add_parser("menu", aliases=["settings"], help="settings window (GTK 4): tune feel live, save wheel.toml")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    command = args.command or "run"
    if command == "run" and not hasattr(args, "no_wait"):
        args.no_wait = False
    handlers = {"list": cmd_list, "calibrate": cmd_calibrate, "run": cmd_run, "test": cmd_test,
                "menu": cmd_menu, "settings": cmd_menu}
    try:
        return handlers[command](args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
