"""``wheelbridge menu``: a settings window for feel, pedals, shifter and FFB.

Two halves. :class:`MenuModel` is plain Python: it loads wheel.toml, talks
to the running bridge over the control socket, works out what changed, and
saves with comments intact (:mod:`wheelbridge.tomledit`). The tests drive
it with no display. :func:`run_menu` is the GTK 4 view on top (libadwaita
when it is installed, plain GTK otherwise). ``gi`` is imported only inside
it, so the CLI and the tests never need PyGObject or a display.

Two targets, kept apart on purpose:

* **Apply live** sends the changed values to the running bridge. They take
  effect on the next frame and last until the bridge stops. This is the tuning loop.
* **Save** writes wheel.toml (validated exactly like at start-up). With no
  bridge running this is the only target, and the window says so.
"""

from __future__ import annotations

import logging
import os
import tomllib
from pathlib import Path
from typing import Any

from .config import ConfigError, config_from_data, read_config_data
from .control import (
    SETTINGS,
    BridgeUnavailable,
    effective_values,
    request,
    resolve_socket_path,
)
from .tomledit import set_values

log = logging.getLogger(__name__)

STATUS_POLL_MS = 100  # live readout refresh while the bridge answers
RECONNECT_POLL_MS = 2000  # how often to look for a bridge that is not running yet


def values_differ(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or isinstance(a, str) or isinstance(b, str):
        return a != b
    return abs(float(a) - float(b)) > 1e-9


def diff(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in current.items() if k not in baseline or values_differ(v, baseline[k])}


class MenuModel:
    """State behind the window: the file, the bridge, and what differs."""

    def __init__(self, config_path: Path, env: dict[str, str] | None = None) -> None:
        self.path = config_path
        self.env = env
        self.text = ""
        self.file_values: dict[str, Any] = {}
        self.live_values: dict[str, Any] | None = None  # None = bridge not reachable
        self.socket: Path | None = None

    # -- loading ---------------------------------------------------------------

    def load(self) -> None:
        """(Re)read wheel.toml and, if it answers, the bridge's live values."""
        self.text = self.path.read_text()
        config = config_from_data(read_config_data(self.path), self.path)
        self.file_values = effective_values(config)
        self.socket = resolve_socket_path(config.control.socket, self.env)
        self.refresh_live()

    def refresh_live(self) -> bool:
        try:
            reply = request(self.socket, {"cmd": "get"}, timeout=0.5)
        except BridgeUnavailable:
            self.live_values = None
            return False
        self.live_values = reply.get("values") if reply.get("ok") else None
        return self.live_values is not None

    @property
    def connected(self) -> bool:
        return self.live_values is not None

    def baseline(self) -> dict[str, Any]:
        """What the widgets show after a load: what is in effect right now."""
        return dict(self.live_values if self.live_values is not None else self.file_values)

    # -- actions ---------------------------------------------------------------

    def pending_live(self, current: dict[str, Any]) -> dict[str, Any]:
        return diff(current, self.live_values) if self.live_values is not None else {}

    def pending_save(self, current: dict[str, Any]) -> dict[str, Any]:
        return diff(current, self.file_values)

    def apply_live(self, current: dict[str, Any]) -> str:
        """Send what differs from the bridge. Returns a message; raises
        ConfigError with the bridge's own error text if it refused."""
        changes = self.pending_live(current)
        if self.live_values is None:
            raise BridgeUnavailable("bridge not running; use Save, the values apply on its next start")
        if not changes:
            return "nothing to apply: the bridge already uses these values"
        reply = request(self.socket, {"cmd": "set", "values": changes})
        if not reply.get("ok"):
            raise ConfigError(reply.get("error", "bridge refused the change"))
        self.live_values.update(changes)
        return f"applied live: {', '.join(sorted(changes))} (not saved yet)"

    def save(self, current: dict[str, Any]) -> str:
        """Write what differs from wheel.toml, keeping its comments. The new
        text is validated like a start-up load before it replaces the file."""
        changes = self.pending_save(current)
        if not changes:
            return f"nothing to save: {self.path.name} already has these values"
        # Re-read first: the file may have been edited by hand since loading.
        text = self.path.read_text()
        new_text = set_values(text, changes)
        try:
            data = tomllib.loads(new_text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"refusing to save, the edit would break the file: {exc}") from None
        config = config_from_data(data, self.path)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(new_text)
        os.chmod(temp, self.path.stat().st_mode & 0o777)
        temp.replace(self.path)  # atomic: a crash never leaves half a config
        self.text = new_text
        self.file_values = effective_values(config)
        return f"saved {len(changes)} value(s) to {self.path}"

    def revert(self) -> tuple[dict[str, Any], str]:
        """Back to wheel.toml. If the bridge runs with live changes, it is
        put back to the file's values too, so window and car agree."""
        self.text = self.path.read_text()
        self.file_values = effective_values(config_from_data(read_config_data(self.path), self.path))
        message = f"reverted to {self.path.name}"
        if self.live_values is not None:
            changes = diff(self.file_values, self.live_values)
            if changes:
                reply = request(self.socket, {"cmd": "set", "values": changes})
                if not reply.get("ok"):
                    raise ConfigError(reply.get("error", "bridge refused the revert"))
                self.live_values.update(changes)
                message += " (and on the running bridge)"
        return dict(self.file_values), message

    def status(self) -> dict[str, Any] | None:
        try:
            reply = request(self.socket, {"cmd": "status"}, timeout=0.05)
        except BridgeUnavailable:
            self.live_values = None
            return None
        return reply.get("status") if reply.get("ok") else None


# --------------------------------------------------------------------------- GTK view


GROUP_TITLES = {
    "steering": "Steering",
    "throttle": "Throttle (RT)",
    "brake": "Brake (LT)",
    "clutch": "Clutch",
    "shifter": "Simulated gearbox",
    "shifter.behaviour": "Shift effects",
    "ffb": "Force feedback",
    "ffb.feel": "Synthesized feel (constant-force wheels: G29, G27)",
}

CONNECTED_NOTE = (
    "Connected to the running bridge. Apply live changes it immediately (until it stops); "
    "Save writes wheel.toml."
)
OFFLINE_NOTE = (
    "Bridge not running: changes go to wheel.toml only (Save) and take effect when it starts. "
    "Apply live is off."
)


def run_menu(config_path: Path) -> int:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import GLib, Gtk  # type: ignore[import-not-found]
    except (ImportError, ValueError) as exc:
        print(f"the settings menu needs PyGObject with GTK 4 ({exc}). On Arch: python-gobject + gtk4")
        return 2
    Adw = None
    try:
        gi.require_version("Adw", "1")
        from gi.repository import Adw  # type: ignore[import-not-found,no-redef]
    except (ImportError, ValueError):
        pass
    if not Gtk.init_check():
        print("the settings menu needs a graphical session (no Wayland/X11 display found)")
        return 2

    model = MenuModel(config_path)
    try:
        model.load()
    except (ConfigError, OSError) as exc:
        print(f"cannot load {config_path}: {exc}")
        return 2

    app_class = Adw.Application if Adw else Gtk.Application
    app = app_class(application_id="io.github.wheelbridge.Menu")
    view = _MenuView(model, Gtk, GLib, Adw)
    app.connect("activate", view.build)
    return app.run([])


class _MenuView:
    """The window. All values go through ``self.controls[key]`` (get, set)."""

    def __init__(self, model: MenuModel, Gtk, GLib, Adw) -> None:
        self.model = model
        self.Gtk, self.GLib, self.Adw = Gtk, GLib, Adw
        self.controls: dict[str, tuple[Any, Any]] = {}
        self.loading = False
        self.status_timer: int | None = None

    # -- building ---------------------------------------------------------------

    def build(self, app) -> None:
        Gtk, Adw = self.Gtk, self.Adw
        window_class = Adw.ApplicationWindow if Adw else Gtk.ApplicationWindow
        self.window = window_class(application=app, title="wheelbridge settings")
        self.window.set_default_size(760, 820)
        header, body = self.build_widgets()
        if Adw:
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(header)
            toolbar.set_content(body)
            self.window.set_content(toolbar)
        else:
            self.window.set_titlebar(header)
            self.window.set_child(body)
        self.window.connect("close-request", self._on_close)
        self.window.present()
        self._schedule_status(STATUS_POLL_MS)

    def build_widgets(self) -> tuple[Any, Any]:
        """Header bar + body, filled with the model's values. Separate from
        :meth:`build` so a test can build it all without showing a window."""
        Gtk, Adw = self.Gtk, self.Adw
        header = Adw.HeaderBar() if Adw else Gtk.HeaderBar()
        self.revert_button = self._button("Revert", "Back to wheel.toml (also on the running bridge)", self.on_revert)
        self.reload_button = self._button("Reload", "Re-read wheel.toml and the bridge; discards unapplied edits", self.on_reload)
        self.save_button = self._button("Save", "Write the changed values to wheel.toml (comments are kept)", self.on_save)
        self.apply_button = self._button("Apply live", "Send the changed values to the running bridge", self.on_apply)
        self.apply_button.add_css_class("suggested-action")
        header.pack_start(self.revert_button)
        header.pack_start(self.reload_button)
        header.pack_end(self.apply_button)
        header.pack_end(self.save_button)

        stack = Adw.ViewStack() if Adw else Gtk.Stack()
        for section in dict.fromkeys(s.section for s in SETTINGS):
            stack.add_titled(self._section_page(section), section, section)
        stack.add_titled(self._status_page(), "status", "Live status")
        if Adw:
            switcher = Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE)
            header.set_title_widget(switcher)
        else:
            header.set_title_widget(Gtk.StackSwitcher(stack=stack))

        self.banner = Gtk.Label(wrap=True, xalign=0.0, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        self.message = Gtk.Label(wrap=True, xalign=0.0, selectable=True, margin_start=12, margin_end=12,
                                 margin_top=4, margin_bottom=8)
        self.message.add_css_class("dim-label")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.banner)
        stack.set_vexpand(True)
        body.append(stack)
        body.append(self.message)

        self._show_values(self.model.baseline())
        self._update_connection()
        return header, body

    def _button(self, label: str, tooltip: str, handler):
        button = self.Gtk.Button(label=label, tooltip_text=tooltip)
        button.connect("clicked", lambda _b: handler())
        return button

    def _section_page(self, section: str):
        Gtk, Adw = self.Gtk, self.Adw
        groups: dict[str, Any] = {}
        page = Adw.PreferencesPage() if Adw else Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                                                         margin_start=18, margin_end=18, margin_top=12, margin_bottom=12)
        for setting in (s for s in SETTINGS if s.section == section):
            group_key = setting.key.rsplit(".", 1)[0]
            if group_key not in groups:
                title = GROUP_TITLES.get(group_key, group_key)
                if Adw:
                    group = Adw.PreferencesGroup(title=title)
                    page.add(group)
                else:
                    page.append(Gtk.Label(label=f"<b>{title}</b>", use_markup=True, xalign=0.0))
                    group = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
                    group.add_css_class("boxed-list")
                    page.append(group)
                groups[group_key] = group
            if Adw:
                groups[group_key].add(self._row(setting))
            else:
                groups[group_key].append(self._row(setting))
        if Adw:
            return page
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(page)
        return scroller

    def _row(self, setting):
        Gtk, Adw = self.Gtk, self.Adw
        if setting.kind in ("float", "int"):
            adjustment = Gtk.Adjustment(lower=setting.low, upper=setting.high, step_increment=setting.step,
                                        page_increment=setting.step * 10)
            scale = Gtk.Scale(adjustment=adjustment, draw_value=False, hexpand=True, width_request=260,
                              valign=Gtk.Align.CENTER)
            spin = Gtk.SpinButton(adjustment=adjustment, digits=setting.digits, climb_rate=1.0,
                                  numeric=True, valign=Gtk.Align.CENTER, width_chars=7)
            control = Gtk.Box(spacing=8)
            control.append(scale)
            control.append(spin)
            adjustment.connect("value-changed", lambda _a: self._changed())

            def get(adj=adjustment, kind=setting.kind):
                return int(round(adj.get_value())) if kind == "int" else round(adj.get_value(), 6)

            def put(value, adj=adjustment):
                # A value from the file may lie outside the slider's usual
                # span (config.py is the real limit); widen instead of clamping.
                adj.set_lower(min(adj.get_lower(), value))
                adj.set_upper(max(adj.get_upper(), value))
                adj.set_value(value)
        elif setting.kind == "bool":
            control = Gtk.Switch(valign=Gtk.Align.CENTER)
            control.connect("notify::active", lambda *_a: self._changed())

            def get(sw=control):
                return sw.get_active()

            def put(value, sw=control):
                sw.set_active(bool(value))
        else:
            control = Gtk.DropDown.new_from_strings(list(setting.choices))
            control.set_valign(Gtk.Align.CENTER)
            control.connect("notify::selected", lambda *_a: self._changed())

            def get(dd=control, choices=setting.choices):
                return choices[dd.get_selected()]

            def put(value, dd=control, choices=setting.choices):
                if value in choices:
                    dd.set_selected(choices.index(value))

        self.controls[setting.key] = (get, put)
        tooltip = f"{setting.key}" + (f": {setting.help}" if setting.help else "")
        if Adw:
            row = Adw.ActionRow(title=setting.label, subtitle=setting.help, tooltip_text=tooltip)
            row.add_suffix(control)
            return row
        row = Gtk.Box(spacing=12, margin_start=10, margin_end=10, margin_top=6, margin_bottom=6, tooltip_text=tooltip)
        row.append(Gtk.Label(label=setting.label, xalign=0.0, hexpand=True))
        row.append(control)
        return row

    def _status_page(self):
        Gtk = self.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=18, margin_end=18,
                      margin_top=18, margin_bottom=18)
        self.gear_label = Gtk.Label(label="gear –", xalign=0.0)
        self.gear_label.add_css_class("title-1")
        box.append(self.gear_label)
        self.status_line = Gtk.Label(label="", xalign=0.0, wrap=True, selectable=True)
        self.status_line.add_css_class("monospace")
        box.append(self.status_line)
        self.meters: dict[str, Any] = {}
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        for row, (key, label) in enumerate((
            ("lx", "Steering → LX"), ("rt", "Throttle → RT"), ("lt", "Brake → LT"),
            ("clutch", "Clutch"), ("ffb", "FFB force"),
        )):
            grid.attach(Gtk.Label(label=label, xalign=0.0), 0, row, 1, 1)
            bar = Gtk.LevelBar(min_value=0.0, max_value=1.0, hexpand=True, valign=Gtk.Align.CENTER)
            bar.set_mode(Gtk.LevelBarMode.CONTINUOUS)
            # No colour thresholds: these are positions, not warnings.
            for name in ("low", "high", "full"):
                bar.remove_offset_value(name)
            grid.attach(bar, 1, row, 1, 1)
            value = Gtk.Label(label="", xalign=1.0, width_chars=8)
            value.add_css_class("monospace")
            grid.attach(value, 2, row, 1, 1)
            self.meters[key] = (bar, value)
        box.append(grid)
        note = Gtk.Label(
            label="Steering and FFB bars: the middle is centre. The gear is simulated; "
                  "the game's own gearbox stays automatic.",
            wrap=True, xalign=0.0)
        note.add_css_class("dim-label")
        box.append(note)
        return box

    # -- values -------------------------------------------------------------------

    def current(self) -> dict[str, Any]:
        return {key: get() for key, (get, _put) in self.controls.items()}

    def _show_values(self, values: dict[str, Any]) -> None:
        self.loading = True
        try:
            for key, value in values.items():
                if key in self.controls:
                    self.controls[key][1](value)
        finally:
            self.loading = False
        self._changed()

    def _changed(self) -> None:
        if self.loading:
            return
        current = self.current()
        live = self.model.pending_live(current)
        save = self.model.pending_save(current)
        self.apply_button.set_sensitive(self.model.connected and bool(live))
        self.save_button.set_sensitive(bool(save))
        self.apply_button.set_label(f"Apply live ({len(live)})" if live else "Apply live")
        self.save_button.set_label(f"Save ({len(save)})" if save else "Save")

    def _update_connection(self) -> None:
        self.banner.set_text(CONNECTED_NOTE if self.model.connected else OFFLINE_NOTE)
        self._changed()

    def _say(self, text: str, error: bool = False) -> None:
        self.message.set_text(text)
        if error:
            self.message.remove_css_class("dim-label")
            self.message.add_css_class("error")
        else:
            self.message.remove_css_class("error")
            self.message.add_css_class("dim-label")

    # -- buttons ------------------------------------------------------------------

    def on_apply(self) -> None:
        try:
            self._say(self.model.apply_live(self.current()))
        except (ConfigError, BridgeUnavailable, ValueError) as exc:
            self._say(f"not applied: {exc}", error=True)
            self.model.refresh_live()
            self._update_connection()
        self._changed()

    def on_save(self) -> None:
        try:
            self._say(self.model.save(self.current()))
        except (ConfigError, OSError, ValueError) as exc:
            self._say(f"not saved: {exc}", error=True)
        self._changed()

    def on_reload(self) -> None:
        try:
            self.model.load()
        except (ConfigError, OSError) as exc:
            self._say(f"reload failed: {exc}", error=True)
            return
        self._show_values(self.model.baseline())
        self._update_connection()
        self._say("reloaded " + ("wheel.toml and the bridge's live values" if self.model.connected else "wheel.toml"))

    def on_revert(self) -> None:
        try:
            values, message = self.model.revert()
        except (ConfigError, BridgeUnavailable, OSError) as exc:
            self._say(f"revert failed: {exc}", error=True)
            return
        self._show_values(values)
        self._update_connection()
        self._say(message)

    # -- live status --------------------------------------------------------------

    def _schedule_status(self, delay_ms: int) -> None:
        self.status_timer = self.GLib.timeout_add(delay_ms, self._poll_status)

    def _poll_status(self) -> bool:
        was_connected = self.model.connected
        if not was_connected:
            if self.model.refresh_live():
                # The bridge came up: show what it runs, unless the user has
                # edits that are not saved anywhere yet.
                if not self.model.pending_save(self.current()):
                    self._show_values(self.model.baseline())
                self._update_connection()
                self._say("bridge started: live apply is available")
        status = self.model.status() if self.model.connected else None
        if was_connected and not self.model.connected:
            self._update_connection()
            self._say("bridge stopped: changes now go to wheel.toml only")
        self._show_status(status)
        self._schedule_status(STATUS_POLL_MS if self.model.connected else RECONNECT_POLL_MS)
        return False  # one-shot; rescheduled with the right interval

    def _show_status(self, status: dict[str, Any] | None) -> None:
        if not status:
            self.gear_label.set_text("bridge not running")
            self.status_line.set_text("")
            for bar, value in self.meters.values():
                bar.set_value(0.0)
                value.set_text("")
            return
        self.status_line.set_text(status.get("line", ""))
        telemetry = status.get("telemetry") or {}
        pad = status.get("pad") or {}
        gear = telemetry.get("gear", "–") if telemetry.get("shifter_active") else "–"
        self.gear_label.set_text(f"gear {gear} (sim)" if telemetry else status.get("line", ""))
        ffb = status.get("ffb") or {}
        readings = {
            "lx": ((pad.get("lx", 0) + 32768) / 65535, f"{pad.get('lx', 0):+6d}"),
            "rt": (pad.get("rt", 0) / 255, f"{pad.get('rt', 0):3d}"),
            "lt": (pad.get("lt", 0) / 255, f"{pad.get('lt', 0):3d}"),
            "clutch": (telemetry.get("clutch", 0.0), "IN" if telemetry.get("clutch_engaged") else "out"),
            "ffb": ((ffb.get("total", 0.0) + 1) / 2, f"{ffb.get('total', 0.0):+.2f}" if ffb else "off"),
        }
        for key, (fraction, text) in readings.items():
            bar, value = self.meters[key]
            bar.set_value(max(0.0, min(1.0, fraction)))
            value.set_text(text)

    def _on_close(self, _window) -> bool:
        if self.status_timer is not None:
            self.GLib.source_remove(self.status_timer)
            self.status_timer = None
        return False
