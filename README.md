# wheelbridge: steering wheel → virtual Xbox 360 pad for the game under larp

Your wheel's steering turns the left stick, the throttle pedal pulls RT and
the brake pulls LT. Buttons on the rim fire the handbrake, horn and
look-behind. An optional shifter tracks a **simulated** gear (see
[Transmission](#transmission-read-this)). The game itself only ever sees an
ordinary Xbox controller.

```
 wheel / pedals / shifter               wheelbridge (user space)                      game
 ─────────────────────────   evdev   ───────────────────────────────   uinput   ─────────────────────
 /dev/input/eventN  ───────────────▶  steering curve · pedal windows  ────────▶  "Microsoft X-Box 360
 (grabbed: nobody else reads it)       simulated shifter · button map             pad" 045e:028e
                                       ◀──── rumble (FF_RUMBLE) ◀───────────────  SDL → Wine XInput →
 wheel FF (rumble / sine)  ◀─────────  RumbleMixer                                larp host pads → title
```

## Why a Linux bridge and not a Windows mod

These conclusions come from reading larp's input code (`larp/crates/larp-hle/src/...`):

* **The game reads only gamepads.** larp's `gameinput.dll` fills pads from
  XInput (`XInputGetState`, module `host`) or from `SDL3.dll` if present. The
  GameInput racing-wheel entry point (`0xb8 racing wheel`) is a stub that
  returns nothing. A wheel therefore has to *be* an Xbox pad by the time Wine's
  XInput looks at it.
* **Values pass straight through.** `host::convert` divides the thumbsticks by
  32767 and the triggers by 255, with "no dead zone: titles apply their own".
  The game's own stick dead zone is 0.24 (`gameinput/mouse.rs`,
  `DRAG_DEAD_ZONE`), which is what `steering.anti_deadzone` compensates for.
* **What each button does at the wheel** comes from larp's Classic PC profile,
  which uses the game's Default controller scheme (`mouse.rs` `CONTROLS` and
  `eval_buttons`; `docs/controls-and-input.md`): gas RT, brake/reverse LT,
  steer left stick X, lean left stick Y, handbrake **A**, horn/NOS **L3**,
  look behind **R3**, headlights **X**, radio/indicator menu **D-pad Left**,
  enter/exit **Y**, fire from vehicle **RB**. The `[buttons]` aliases
  (`HANDBRAKE`, `HORN`, ...) are exactly this table.
* **Rumble** reaches the host as two motor levels: larp's `set_rumble` keeps
  the low and high motors, drops the trigger motors, and calls `XInputSetState`.

So the bridge creates a uinput device with xpad's identity (vendor `045e`,
product `028e`, name `Microsoft X-Box 360 pad`, xpad's axes, button order and
FF_RUMBLE). SDL inside Proton maps that to its built-in Xbox 360 layout, and
Wine exposes it as an XInput pad. No `xboxdrv`, no Windows-side code.

## Setup (Arch Linux)

### 1. python-evdev

Already present here (`/usr/bin/python3`, evdev 2.0). On a fresh system:
`sudo pacman -S python-evdev`. **Always use `/usr/bin/python3`.** A virtualenv
`python3` earlier on `PATH` won't see the system package.
`./wheelbridge.sh` does this for you.

### 2. uinput access (one-time, needs an administrator)

`/dev/uinput` is `root:root 0660` on a stock system, so the bridge cannot
create its pad yet. The shipped rule grants the active desktop user access
through systemd's `uaccess` ACL:

```sh
sudo install -m 0644 udev/70-wheelbridge-uinput.rules /etc/udev/rules.d/
echo uinput | sudo tee /etc/modules-load.d/uinput.conf     # load the module at boot
sudo udevadm control --reload-rules && sudo udevadm trigger --name-match=uinput
```

No group membership or re-login is needed with `TAG+="uaccess"`; check:

```sh
ls -l /dev/uinput        # crw-rw----+ 1 root wheel 10, 223 ...
getfacl /dev/uinput      # user:<you>:rw-   (from TAG+="uaccess")
```

The rule is a single line:
`KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="wheel", MODE="0660", TAG+="uaccess", OPTIONS+="static_node=uinput"`.
`TAG+="uaccess"` is what actually grants the logged-in seat user; the
`GROUP="wheel"`/`MODE="0660"` part is a fallback. Anyone who can open
`/dev/uinput` can inject keyboard and mouse input into the session, so only
trusted users should have it. If your machine has no `wheel` group, either
change it to `GROUP="input"` or drop `GROUP=`/`MODE=` and rely on
`TAG+="uaccess"` alone (or create a dedicated `uinput` group and add yourself).

Until this is done, `run` exits with code 3 and prints these exact steps.

### 3. Wheel permissions

systemd's `uaccess` already makes joystick-class devices (wheels included)
readable by the logged-in user. Check with `./wheelbridge.sh list`. If the
wheel shows up as "permission denied", add yourself to the `input` group.

### 4. Wheel range and driver

* Logitech: the in-tree `hid-logitech` (lg4ff) / `hid-logitech-hidpp`
  drivers work. Set the rotation with Oversteer if you want something other
  than 900°, and put the same number in `steering.rotation_deg`.
* Thrustmaster T300/T248/...: [`hid-tmff2`](https://github.com/Kimplul/hid-tmff2) (AUR `hid-tmff2-dkms-git`).
* Fanatec: [`hid-fanatecff`](https://github.com/gotzl/hid-fanatecff). Moza: in-tree `hid-universal-pidff` (kernel ≥ 6.15).

## Use

```sh
./wheelbridge.sh list         # enumerate devices; shows which one would be used
./wheelbridge.sh calibrate    # interactive: wheel range, pedals, optional shifter/paddles
./wheelbridge.sh test         # hardware-free self-test (add --unit for the unit tests)
./wheelbridge.sh              # = run: start the bridge; Ctrl+C to stop
./wheelbridge.sh -c other.toml run --no-wait   # alternative config; exit if no wheel
```

Start the bridge **before** the game (or at least before larp's input
starts), so the pad is present when XInput enumerates. The bridge waits for
the wheel, survives unplugging it (the pad is centred and stays, keeping its
XInput slot), and on Ctrl+C / SIGTERM centres the pad, stops rumble, ungrabs
the wheel and destroys the pad.

While it runs, a status line shows what the game is getting:

```
gear  3 (sim) | steer   +42.5° -> +0.24 | thr 0.61 | brk 0.00 | clutch 0.00 out
```

Shifts are logged on their own line. Set `status.file` (e.g.
`/run/user/1000/wheelbridge.status`) to have the same line written to a file,
for a waybar `custom` module that you can see while the game is fullscreen.

### Calibration

`calibrate` asks for one action at a time: centre and let go, full left, full
right, centre, each pedal fully down and up, then optionally each H-pattern
gate and each paddle. It watches *every* axis and button and takes the one
that moved most, so you don't need to know whether your brake is `ABS_RZ`
or `ABS_Y`. The result goes to `calibration.json` (axis codes, raw
min/centre/max, pedal rest/full, gate and paddle codes). That file overrides
the same values in `wheel.toml` and leaves everything else (curves, dead
zones, lock, button map) alone. Delete it to go back to the driver's ranges.

Without a calibration file, steering uses the driver's axis range with the
arithmetic centre. Each pedal's "released" end is taken to be whichever end
it sits nearest at start-up. That handles inverted Logitech pedals without
configuration, but don't start the bridge with a pedal pressed.

### Config (`wheel.toml`)

Every option is documented inline in the shipped `wheel.toml`. The important ones:

| key | meaning |
|---|---|
| `steering.rotation_deg` | lock-to-lock range of the raw axis (0 = from the known-wheel table, else 900) |
| `steering.lock_deg` | lock-to-lock degrees that reach full stick (360 = a quarter turn each way) |
| `steering.deadzone_deg`, `invert`, `curve` + `gamma` | centre dead zone in degrees, direction, linear/gamma response |
| `steering.anti_deadzone` | lifts small inputs past the game's own 0.24 stick dead zone |
| `throttle/brake.deadzone`, `saturation`, `curve` | ignore first x of travel, treat ≥ y as full, response |
| `clutch.mode` | `gate` (gates the simulated shifter), `button` (holds `clutch.button` past `threshold`), `none` |
| `shifter.mode` | `none` / `hpattern` / `sequential` / `both`; `require_clutch` |
| `[shifter.actions]` | per shift kind: `none`, `brake_tap`, `tap:<TARGET>` |
| `[buttons]` | wheel code → pad target(s), incl. the at-the-wheel aliases above |
| `[[device.extra]]` | separate pedals / shifter boxes, addressed as `role:CODE` |
| `ffb.*` | rumble forwarding, scale, autocenter spring |

Unknown keys, wrong types and out-of-range numbers are errors that name the
exact key.

## Transmission (read this)

The game drives every car through **its own automatic gearbox**. It
exposes no gear state and no manual-shift input: XInput has no gear field,
larp's racing-wheel slot is a stub, and the controls table has no "shift up".
**Nothing outside the game engine can change the car's real gear** without
reverse-engineering the vehicle code. This bridge doesn't attempt that.

The shifter layer is a *simulation* that makes the hardware feel connected:

* It tracks a simulated gear from H-pattern gates (lever out of a gate = N)
  and/or sequential paddles (`sequential_reverse` lets a downshift from N reach R).
* With `require_clutch = true` an H-pattern shift without the clutch
  **grinds**: the box stays in N, and if you then press the clutch while the
  lever is still in the gate, it slots in. Paddles ignore the clutch unless
  `sequential_needs_clutch = true`.
* An H-pattern 3 → 2 passes through N, but it's still reported as a
  *downshift* (judged against the last engaged gear). Going back into the
  gear you just left is `engage`.
* Each shift kind can fire a control the game *does* have:
  `downshift = "brake_tap"` sends a short LT pulse (the closest available
  thing to engine braking), and `tap:HANDBRAKE`, `tap:HORN` and similar press
  a button briefly. A brake tap never lowers a brake you are already applying.
* `reverse_swaps_pedals` (default on): in simulated R, the throttle pedal
  drives LT, because the game reverses on the brake trigger. That's the one
  shifter effect with a real consequence.
* `neutral_cuts_throttle` (default off): the throttle does nothing in simulated N.

The simulated gear appears in the status line and the log, always marked
"(sim)" / "simulated". The car's RPM and real gear are whatever the game's
automatic box decides.

## Force feedback (best effort)

**What arrives:** only the game's pad rumble, as two motor levels (larp drops
the trigger motors). There is no tyre load, no self-aligning torque and no
kerb detail. Real wheel FFB would need the game's physics state, which isn't
exposed. **What the bridge does:** it answers the FF uploads Wine makes on
the virtual pad (with its own `UI_BEGIN/END_FF_UPLOAD` ioctls; python-evdev's
helper doesn't pass the request id), mixes the playing effects into one level
(the stronger motor wins and the high-frequency motor is weighted by
`weak_weight`), and renders that on the wheel:

| wheel driver exposes | rendered as |
|---|---|
| `FF_RUMBLE` | native rumble |
| `FF_PERIODIC` + `FF_SINE` (hid-logitech-hidpp G920/G923-Xbox, hid-tmff2, hid-fanatecff, PIDFF/Moza) | a sine at `periodic_period_ms`, magnitude × `rumble_scale` |
| only `FF_CONSTANT`/`FF_AUTOCENTER` (**lg4ff: G29, G27, DFGT**) | **nothing**. A buzzing constant force would be fake, so it isn't done |

Independently of rumble, `ffb.autocenter` sets the wheel's centring spring
(`FF_AUTOCENTER`), which most drivers support. FF errors are logged once and
never interrupt driving. All of this lives in `wheelbridge/ffb.py`. It has not
been verified on a real wheel, because none was connected while this was written.

## Troubleshooting

* **`run` exits with "/dev/uinput is not writable"**: do [step 2](#2-uinput-access-one-time-needs-an-administrator) (no re-login needed with `TAG+="uaccess"`).
* **"no wheel found"**: run `list`. Set `device.path` (prefer
  `/dev/input/by-id/...-event-joystick`), `device.name` or `device.vid_pid`.
* **The game ignores the pad**: check `Larp/logs/play.log` for
  `host pads: ...`. Make sure the bridge started before the game. Close Steam
  (Steam Input creates its own virtual pads) and other remappers.
* **Another Xbox pad takes slot 0**: the game may read the first XInput pad
  only. If another virtual pad already exists (for example a
  DualShock/DualSense-to-Xbox tool such as `ds4_to_xbox.py` running as root),
  it can take the lower slot. Stop that tool, or start the bridge first, so
  the wheel's pad gets slot 0.
* **The raw wheel also appears as a controller in the game**: keep
  `device.grab = true` (the default). If another program grabbed the wheel
  first, the log says so. As a last resort, hide the wheel from SDL inside
  Proton by adding `SDL_GAMECONTROLLER_IGNORE_DEVICES=0x046d/0xc24f` (your
  VID/PID) to the game's environment.
* **Steering feels dead near centre**: raise `steering.anti_deadzone` towards
  0.20–0.24 and/or lower `lock_deg`. **Too twitchy**: `curve = "gamma"`,
  `gamma = 1.5`, or raise `lock_deg`.
* **Pedal never reaches 100%**: lower its `saturation`. **Brake reads
  pressed at rest**: re-run `calibrate`, or set `range = [rest, full]`.
* **Buttons do the wrong thing**: `calibrate` prints the code of each button
  you press in its last step. Put those names in `[buttons]`.
* **Check the mapping without hardware**: `./wheelbridge.sh test`.

### Run at login (optional)

`~/.config/systemd/user/wheelbridge.service`:

```ini
[Unit]
Description=Steering wheel to Xbox pad bridge

[Service]
ExecStart=/path/to/wheel-mod/wheelbridge.sh run
Restart=on-failure

[Install]
WantedBy=default.target
```

`systemctl --user enable --now wheelbridge`. With no TTY the status line is
off; use `status.file` instead.

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests -t .     # 154 tests, no hardware, ~0.1 s
/usr/bin/python3 -m pytest                               # same tests, if pytest is installed
./wheelbridge.sh test --unit                             # self-test + unit tests
```

The unit tests cover the curve, dead-zone, anti-dead-zone and wire-unit math;
steering lock/rotation/invert/monotonicity; inverted pedals; the full
event→pad pipeline with synthetic evdev events (buttons, aliases, D-pad, lean,
clutch modes, resync after `SYN_DROPPED`, device loss); the shifter
(H-pattern through neutral, grind and late engage, overlapping gates,
sequential limits and reverse, clutch gating, pulse timing, pedal swap in R);
config validation and calibration overlay; wheel detection (known table,
generic heuristic, the bridge's own pad never picked); calibration analysis;
the pad diffing and xpad button order; FF mixing, strategy choice, the uinput
FF handshake against a fake kernel, and the uinput ioctl numbers. The six
tests that need python-evdev's structures are skipped on interpreters
without it.

**Not tested here:** anything that needs real hardware or root setup:
creating the uinput pad, Wine/SDL/larp actually picking it up, real wheel
axis codes, and FF on a real wheel. The G29 codes in `wheel.toml` are the
best-known layout; `calibrate` replaces them with measured values.

## Layout

```
wheelbridge/
  codes.py       evdev constants without needing evdev
  mapping.py     pure math: ranges, curves, dead zones, wire units, pad targets
  shifter.py     simulated H-pattern / sequential gearbox, shift actions
  config.py      wheel.toml + calibration.json → typed, validated config
  translator.py  events in, pad frames out (the core the tests drive)
  devices.py     known wheels, detection, `list`
  pad.py         virtual Xbox 360 pad (uinput), change-only emitter
  ffb.py         rumble mixer, uinput FF server, wheel FF output
  bridge.py      the run loop (select, signals, hot-unplug)
  calibrate.py   interactive calibration (pure analysis + prompts)
  selftest.py    `test` command
  cli.py         argument parsing
wheel.toml       config template (G29-flavoured, every key commented)
udev/70-wheelbridge-uinput.rules
wheelbridge.sh   runs /usr/bin/python3 -m wheelbridge
tests/           unittest suite
```
