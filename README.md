<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/svg/larpwheel-logo-on-dark.svg">
  <img src="brand/svg/larpwheel-logo-on-light.svg" alt="LarpWheel" width="300">
</picture>

### Your steering wheel, H-shifter and clutch — as an Xbox controller, with force feedback.

Free and open source. Runs on your own Linux PC.

[![Latest release](https://img.shields.io/github/v/release/ImMrHak/LarpWheel?label=release&color=2563eb)](https://github.com/ImMrHak/LarpWheel/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-2563eb)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Linux](https://img.shields.io/badge/Linux-evdev%20%7C%20uinput-111827?logo=linux&logoColor=white)](#requirements)
[![Windows](https://img.shields.io/badge/Windows-in%20progress-0078D6?logo=windows&logoColor=white)](#compatibility)

**[Download](https://github.com/ImMrHak/LarpWheel/releases/latest)** · **[Quick start](#quick-start)** · **[Feel & tuning](#feel-weighted-not-loose)** · **[Transmission](#transmission-read-this)** · **[Force feedback](#force-feedback)** · **[Changelog](CHANGELOG.md)** · **[Support](#support)**

</div>

## What is LarpWheel?

LarpWheel lets you drive **games running under [larp](https://larpcity.xyz)/VODKA on Linux — such as GTA VI —**
with a real steering wheel: a Logitech G29 with its pedals and H-pattern shifter. The game only understands gamepads,
so LarpWheel turns your wheel into a virtual Xbox 360 controller, runs a clutch-gated manual gearbox on
top and drives a weighted force-feedback model on the rim.

The game never sees anything other than an ordinary Xbox controller.

```
gear  3 (sim) | steer  +42.5° -> +0.24 | thr 0.61 | brk 0.00 | clutch 0.00 out | shifts 12 | ffb -0.18
```

## Features

|  |  |
|---|---|
| 🎡 **Any evdev wheel** | Logitech G29/G920/G923/G27, Thrustmaster, Fanatec, Moza or a generic wheel: steering, throttle, brake and clutch pedals. |
| 🕹️ **Virtual Xbox 360 pad** | Creates a real uinput pad (xpad's identity, `045e:028e`) that SDL, Wine and XInput pick up as an ordinary controller — no xboxdrv, no Windows-side code. |
| 🔧 **Force feedback on a G29** | The Linux driver only exposes `FF_CONSTANT`, so LarpWheel synthesizes the feel: self-centring weight scaled by throttle/brake, damping, friction, engine braking, the game's rumble as rim vibration, and clunk / grind pulses on shifts. |
| 🧠 **Clutch-gated manual** | H-pattern (the Driving Force Shifter lives on the wheel's own event device) and wheel paddles; shifting without the clutch grinds and stays in N; slip range for smooth launches; per-gear throttle caps; high gears stall from a standstill; reverse only through the clutch; neutral/clutch-in revs on the handbrake. |
| 🎛️ **Live settings menu** | `larpwheel menu` (GTK 4): every feel, pedal, clutch, shifter and FFB slider applied live over a Unix socket while you drive, saved back into `wheel.toml` with its comments intact. |
| 📝 **One documented config file** | Every key in `wheel.toml` is commented inline; unknown keys and out-of-range values are errors naming the exact key. |
| 🪶 **Light and local** | Pure Python + `python-evdev`; no root after the one-time uinput udev rule; everything stays on your PC. |

## How it works

```mermaid
flowchart LR
    W["Wheel / pedals / H-shifter<br/>/dev/input/eventN"] --> B["LarpWheel<br/>smoothing · shifter · feel model"]
    B --> P["Virtual Xbox 360 pad<br/>uinput 045e:028e"]
    P --> G["Game<br/>SDL → Wine XInput → larp"]
    G -- "rumble" --> B
    B --> F["Wheel force<br/>FF_CONSTANT"]
    M["larpwheel menu<br/>GTK 4"] -- "live settings<br/>Unix socket" --> B
```

```
 wheel / pedals / shifter               larpwheel (user space)                      game
 ─────────────────────────   evdev   ───────────────────────────────   uinput   ─────────────────────
 /dev/input/eventN  ───────────────▶  smoothing · curve · pedal windows ───────▶  "Microsoft X-Box 360
 (grabbed: nobody else reads it)       simulated shifter · button map             pad" 045e:028e
                                       ◀──── rumble (FF_RUMBLE) ◀───────────────  SDL → Wine XInput →
 wheel FF  ◀───────────────────────  RumbleMixer + feel model                     larp host pads → title
 (G29: one FF_CONSTANT force:          (spring · damping · vibration · clunks)
  spring + damping + shake)                     ▲
                                                │ Unix socket (JSON lines)
                                        larpwheel menu (GTK 4)
```

## Requirements

- **Linux** (Arch Linux tested: kernel 7.x, GNOME/Wayland) with `evdev` and `uinput`.
- **Python 3.11+** with `python-evdev`; PyGObject **GTK 4** for the settings menu.
- **Wine/Proton + larp/VODKA** running the game (tested with GE-Proton 11-17 via umu).
- A supported wheel — **Logitech G29 + pedals (+ Driving Force Shifter)** is what it was built and tested
  on; other wheels work through `larpwheel calibrate`.

## Compatibility

| Platform | Status | Notes |
|---|---|---|
| Linux | ✅ Supported | Primary target: evdev input, uinput virtual pad, evdev force feedback, GTK 4 menu. |
| Windows | 🚧 In progress | Tracked on the [`windows-support`](https://github.com/ImMrHak/LarpWheel/tree/windows-support) branch: DirectInput wheel input, ViGEmBus virtual pad, DirectInput force feedback, Tk menu. |

## Quick start

1. **Install the Python packages** — `sudo pacman -S python-evdev` (or `apt install python3-evdev`);
   for the menu also PyGObject GTK 4 (`python3-gi`, `gir1.2-gtk-4.0`).
2. **Give uinput access once** (needs an administrator):

   ```sh
   git clone https://github.com/ImMrHak/LarpWheel.git && cd LarpWheel
   sudo install -m 0644 udev/70-larpwheel-uinput.rules /etc/udev/rules.d/
   echo uinput | sudo tee /etc/modules-load.d/uinput.conf
   sudo udevadm control --reload-rules && sudo udevadm trigger --name-match=uinput
   ```

3. **Check the wheel is seen** — `./larpwheel.sh list` should pick your wheel (e.g. `/dev/input/event24
   'Logitech G29 Driving Force Racing Wheel'`).
4. **Calibrate once** (optional but recommended) — `./larpwheel.sh calibrate` captures steering range,
   pedals, shifter gates and paddles into `calibration.json`.
5. **Start the bridge before the game** — `./larpwheel.sh run`, then launch the game.
6. **Tune while you drive** — `./larpwheel.sh menu` opens the live settings window.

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

## Setup (Linux)

### 1. python-evdev

Already present here (`/usr/bin/python3`, evdev 2.0). On a fresh system:
`sudo pacman -S python-evdev`. **Always use `/usr/bin/python3`.** A virtualenv
`python3` earlier on `PATH` won't see the system package.
`./larpwheel.sh` does this for you.

### 2. uinput access (one-time, needs an administrator)

`/dev/uinput` is `root:root 0660` on a stock system, so the bridge cannot
create its pad yet. The shipped rule grants the active desktop user access
through systemd's `uaccess` ACL:

```sh
sudo install -m 0644 udev/70-larpwheel-uinput.rules /etc/udev/rules.d/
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
readable by the logged-in user. Check with `./larpwheel.sh list`. If the
wheel shows up as "permission denied", add yourself to the `input` group.

### 4. Wheel range and driver

* Logitech: the in-tree `hid-logitech` (lg4ff) / `hid-logitech-hidpp`
  drivers work. Set the rotation with Oversteer if you want something other
  than 900°, and put the same number in `steering.rotation_deg`.
* Thrustmaster T300/T248/...: [`hid-tmff2`](https://github.com/Kimplul/hid-tmff2) (AUR `hid-tmff2-dkms-git`).
* Fanatec: [`hid-fanatecff`](https://github.com/gotzl/hid-fanatecff). Moza: in-tree `hid-universal-pidff` (kernel ≥ 6.15).

## Use

```sh
./larpwheel.sh list         # enumerate devices; shows which one would be used
./larpwheel.sh calibrate    # interactive: wheel range, pedals, optional shifter/paddles
./larpwheel.sh test         # hardware-free self-test (add --unit for the unit tests)
./larpwheel.sh              # = run: start the bridge; Ctrl+C to stop
./larpwheel.sh menu         # settings window (alias: settings); live while the bridge runs
./larpwheel.sh -c other.toml run --no-wait   # alternative config; exit if no wheel
```

Start the bridge **before** the game (or at least before larp's input
starts), so the pad is present when XInput enumerates. The bridge waits for
the wheel, survives unplugging it (the pad is centred and stays, keeping its
XInput slot), and on Ctrl+C / SIGTERM centres the pad, stops rumble, ungrabs
the wheel and destroys the pad.

While it runs, a status line shows what the game is getting:

```
gear  3 (sim) | steer   +42.5° -> +0.38 | thr 0.61 | brk 0.00 | clutch 0.00 out | ffb -0.19
```

(`ffb` is the synthesized force on the rim, -1..1, shown when that mode runs.)

Shifts are logged on their own line. Set `status.file` (e.g.
`/run/user/1000/larpwheel.status`) to have the same line written to a file,
for a waybar `custom` module that you can see while the game is fullscreen.

### Settings menu

`./larpwheel.sh menu` (or `settings`) opens a GTK 4 window (libadwaita
look if `libadwaita` is installed, plain GTK otherwise) with four pages:
**Steering**, **Pedals**, **Shifter & clutch**, **Force feedback**, plus a
**Live status** page that shows the simulated gear and bars for what the pad
and the rim are getting (LX, RT, LT, clutch, FFB force).

* **Apply live** sends only the values you changed to the running bridge.
  They take effect on the next frame without restarting it. The pad stays
  in its XInput slot, the gear and held buttons are kept, and the steering
  filter continues from where it was. Live values last until the bridge
  stops.
* **Save** writes the changed values into `wheel.toml`. It edits the
  values in place, so every comment survives, and it validates the result
  exactly as start-up does before replacing the file. If the file was edited
  by hand meanwhile, those edits are kept.
* **Reload** re-reads `wheel.toml` and the bridge's live values and drops
  unapplied edits. **Revert** goes back to `wheel.toml` and also puts the
  running bridge back to it.

Without a running bridge the window says so. Edits then go to `wheel.toml`
only, and the window picks the bridge up by itself when it starts. Values
the bridge refuses come back with the same error text a bad `wheel.toml`
would give (for example `shifter.gears = 5, but shifter.hpattern maps a gate
to gear 6`).

Live changes go over a Unix socket the bridge serves from its own select
loop, so it stays single-threaded and a stuck client can't stall a frame. The
socket is `$XDG_RUNTIME_DIR/larpwheel.sock`, mode 0600. Override it with
`control.socket` or `$LARPWHEEL_SOCKET`; `control.socket = "off"` disables
it. The protocol is one JSON object per line, so it can be scripted:

```sh
printf '%s\n' '{"cmd":"set","values":{"ffb.feel.damping":0.4}}' | socat - UNIX-CONNECT:$XDG_RUNTIME_DIR/larpwheel.sock
# {"ok":true}                         or {"ok":false,"error":"ffb.feel.damping = 4 is outside 0.0..1.0"}
# {"cmd":"get"}    -> {"ok":true,"values":{"steering.lock_deg":900.0,...}}
# {"cmd":"status"} -> {"ok":true,"status":{"line":"gear 3 (sim) | ...","pad":{...},"ffb":{...}}}
```

Only the keys the menu shows can change live. Device selection, axis and
button codes and the pad identity need a restart, because changing them
means reopening devices.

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
| `steering.lock_deg` | lock-to-lock degrees that reach full stick (900 = the wheel's full turn each way, like a real car; 360 is a quarter turn) |
| `steering.deadzone_deg`, `invert`, `curve` + `gamma` | centre dead zone in degrees, direction, linear/gamma response |
| `steering.anti_deadzone` | lifts small inputs past the game's own 0.24 stick dead zone (default 0.22) |
| `steering.smoothing_ms` | low-pass on the steering angle, ms (default 12, 0 = off) |
| `throttle/brake.deadzone`, `saturation`, `curve` | ignore first x of travel, treat ≥ y as full, response |
| `clutch.mode` | `gate` (gates the simulated shifter), `button` (holds `clutch.button` past `threshold`), `none` |
| `shifter.mode` | `none` / `hpattern` / `sequential` / `both`; `require_clutch`, `sequential_needs_clutch` (both on) |
| `shifter.behaviour.engage_clunk`, `grind_clunk`, `clunk_ms`, `grind_ms` | rim pulses on shifts (synthesized FFB) |
| `[shifter.actions]` | per shift kind: `none`, `brake_tap`, `tap:<TARGET>` |
| `[buttons]` | wheel code → pad target(s), incl. the at-the-wheel aliases above |
| `[[device.extra]]` | separate pedals / shifter boxes, addressed as `role:CODE` |
| `ffb.*` | mode, gain, autocenter spring, native rumble forwarding |
| `ffb.feel.*` | synthesized feel: `self_center`, `damping`, `friction`, `vibration_from_rumble`, `vibration_hz`, `weight_from_load`, `constant_invert`, `update_ms`, `deadband` |
| `control.socket` | the menu's socket path (`""` = runtime dir, `"off"`) |

Unknown keys, wrong types and out-of-range numbers are errors that name the
exact key.

## Feel: weighted, not loose

Out of the box a G29 under this bridge used to feel loose. There was no
force on the rim. The game's 0.24 stick dead zone swallowed the first ~40°
of wheel, so the car did nothing and then suddenly turned. Raw 1-count
jitter reached the stick. The defaults now address all three:

| what | default | loose / dead → | ← twitchy / heavy |
|---|---|---|---|
| `ffb.feel.self_center` | 0.40 | raise (0.5–0.6) | lower (0.25) |
| `ffb.feel.damping` | 0.30 | raise | lower; chatter at centre = too high |
| `ffb.feel.friction` | 0.06 | raise a little | lower |
| `steering.anti_deadzone` | 0.22 | raise towards 0.24 | lower towards 0.14 |
| `steering.smoothing_ms` | 12 | — | raise to 20 for calmer, lower for sharper |
| `steering.lock_deg` | 900 | lower = quicker car | raise = calmer car |
| `steering.curve = "gamma"`, `gamma` | linear | — | 1.3–1.5 = gentler near centre |
| `ffb.feel.weight_from_load` | 0.5 | lighter when parked | heavier under throttle/brake; 0 = one weight always |

Tune it live: start the bridge, open `./larpwheel.sh menu`, drive, change
one slider, **Apply live**, drive again, then **Save** what you like.

Why these values. 0.18 anti-dead-zone sits just under the game's 0.24, so
the first degrees turn the car while dead-ahead stays calm. 12 ms smoothing
is less than one 60 fps frame of lag. It rounds off jitter and the staircase
of a fast turn. The filter sits *before* the dead zone/curve shaping, so the
anti-dead-zone edge stays crisp. Self-centre 0.40 is about 0.8 Nm at full
lock on a G29 (2.1 Nm peak). That is clearly weighted without wearing your
arms out. Damping 0.30 removes the free-spinning feel without making the rim
sluggish.

## Transmission (read this)

The game drives every car through **its own automatic gearbox**. It
exposes no gear state and no manual-shift input: XInput has no gear field,
larp's racing-wheel slot is a stub, and the controls table has no "shift up".
**Nothing outside the game engine can change the car's real gear** without
reverse-engineering the vehicle code. This bridge doesn't attempt that.

The shifter layer is a *simulation* that makes the hardware feel connected:

* The Driving Force Shifter plugs into the G29 base. Its gates are buttons
  on the **wheel's own event device** (`BTN_JOY12`... `BTN_TRIGGER_HAPPY3`
  in `[shifter.hpattern]`), so there is no separate shifter device to set up.
  The paddles (`BTN_TOP2` up, `BTN_PINKIE` down) live there too.
* It tracks a simulated gear from H-pattern gates (lever out of a gate = N)
  and/or sequential paddles (`sequential_reverse` lets a downshift from N reach R).
* **The clutch is required by default** (`require_clutch = true`,
  `sequential_needs_clutch = true`). "Clutch in" means the pedal is past
  `clutch.threshold` (0.6, the bite point, also on the menu). An H-pattern
  shift without it **grinds**: the box drops to N, the log says
  `shift: grind`, and if you then press the clutch while the lever is still
  in the gate, it slots in. A paddle shift without the clutch grinds and
  does not happen. Turn either off for an easier sequential-style drive.
* On a G29 each shift is also felt: a short **clunk** (a jolt and a smaller
  rebound, `engage_clunk` 0.35 for `clunk_ms` 60 ms) when a gear goes in, and
  a rough **buzz** (`grind_clunk` 0.25 for `grind_ms` 250 ms) when it grinds.
  Shifting to neutral is silent. Set a strength to 0 to turn it off.
* An H-pattern 3 → 2 passes through N, but it's still reported as a
  *downshift* (judged against the last engaged gear). Going back into the
  gear you just left is `engage`.
* Each shift kind can fire a control the game *does* have:
  `downshift = "brake_tap"` sends a short LT pulse (the closest available
  thing to engine braking), and `tap:HANDBRAKE`, `tap:HORN` and similar press
  a button briefly. A brake tap never lowers a brake you are already applying.
* `reverse_swaps_pedals` (default on): in simulated R, the throttle pedal
  drives LT, because the game reverses on the brake trigger.
* **The box actually drives the car** (all on in the shipped `wheel.toml`):
  `neutral_handbrake` (true) makes neutral and the held-in clutch feel real:
  after `neutral_handbrake_delay_ms` (400) in N or with the clutch held in,
  the throttle passes through so the engine revs while the handbrake button
  is held, so the car stays put like standing with the clutch down and
  blipping the gas. The delay is what keeps a quick shift (clutch dip, lever
  through N) from grabbing the handbrake and braking the car mid-gear-change
  (set it 0 to hold at once, or turn neutral_handbrake off and
  `neutral_cuts_throttle = true` to cut the throttle instead); `clutch.slip`
  (0.2) makes the pedal below the bite point a slip range, so easing it out
  launches progressively; `engine_brake` (0.08) drags like engine braking
  coasting in gear (1st most, top gear a sixth); `overgear_from = 3` stalls
  a high gear engaged from a standstill (no pull until the car is rolling in
  a lower gear; the bridge estimates speed from what it sends the game);
  and `gear_throttle` lists the most throttle each forward gear may get
  (`[0.35, 0.50, 0.65, 0.80, 0.90, 1.00]`: a low gear only unlocks part of
  the engine, shifting up unlocks the rest). `downshift` is `none`: the old
  `brake_tap` braked the car on every downshift. Without these the shifter
  is only a status display and the game's automatic box pulls the car in
  every gear. Reverse needs the clutch to engage (otherwise it grinds and
  stays in N, where the handbrake holds the revving car); once in R the
  throttle drives the brake trigger and reverses the car.

The simulated gear appears in the status line and the log, always marked
"(sim)" / "simulated". The status line also counts the shifts: `shifts N`
(gears engaged so far, any direction) and `(M grind)` when shifts were
refused for want of the clutch; each shift log line is numbered `shift #N`.
The car's RPM and real gear are whatever the game's automatic box decides.

## Force feedback

**What arrives from the game:** only its pad rumble, as two motor levels
(larp drops the trigger motors). There is no tyre load, no self-aligning
torque and no kerb detail. Real road-feel FFB would need the game's physics
state, which isn't exposed. The bridge answers the FF uploads Wine makes on
the virtual pad (with its own `UI_BEGIN/END_FF_UPLOAD` ioctls; python-evdev's
helper doesn't pass the request id). It mixes the playing effects into one
level: the stronger motor wins, and the high-frequency motor is weighted by
`weak_weight`. Then it renders on the wheel:

| wheel driver exposes | rendered as (`ffb.mode = "auto"`) |
|---|---|
| `FF_RUMBLE` | native rumble |
| `FF_PERIODIC` + `FF_SINE` (hid-logitech-hidpp G920/G923-Xbox, hid-tmff2, hid-fanatecff, PIDFF/Moza) | a sine at `periodic_period_ms`, magnitude × `rumble_scale` |
| only `FF_CONSTANT` (+`FF_GAIN`, `FF_AUTOCENTER`): **lg4ff: G29, G27, DFGT** | the **synthesized feel** below |

`ffb.mode = "constant"` forces the synthesized feel on any wheel with
`FF_CONSTANT`. `ffb.autocenter` sets the wheel's hardware centring spring
independently. FF errors are logged once and never interrupt driving.

### The synthesized feel (`[ffb.feel]`, `larpwheel/ffb_model.py`)

A G29 under Linux can play one thing that matters here: a constant force. The
model builds one every `update_ms` (10 ms) from what the bridge *does* know,
namely the wheel's angle, its speed and the game's rumble. It is the sum of:

* **self-centring**: `-self_center × angle`, where angle is the wheel
  position as a fraction of half the lock (±1 at ±450° with lock 900). This
  is the weight you lean against in a corner. It uses the raw angle, not the
  shaped stick value: the anti-dead-zone jumps to 0.18 one count off centre,
  and a spring following that would kick the rim around centre.
* **damping**: `-damping × speed / 4 lock-widths per second` (saturating),
  from a 15 ms low-passed velocity so one-count jitter doesn't turn into
  buzz. It kills twitch and the free-spinning feel.
* **friction**: `-friction`, against the direction of motion, faded in
  smoothly near standstill so a still wheel doesn't chatter.
* **vibration**: the game's rumble level × `vibration_from_rumble`, as a
  square wave at `vibration_hz`. Skids, crashes and rough ground become a
  shake. The frequency snaps to what the tick can draw: at 10 ms, 45 Hz plays
  as an even 50 Hz instead of aliasing into a 10 Hz wobble.
* **weight from load**: the self-centring is scaled by `1 + weight_from_load ×
  max(throttle, brake)`. Standing still with the pedals up the rim is light;
  driving on the pedals it is up to 1.5× heavier at the shipped 0.5.
* **shift pulses**: the clunk / grind from [Transmission](#transmission-read-this).

The sum is clipped to ±1 and uploaded as one `FF_CONSTANT` effect that is
updated in place (same effect id, played once). Updates smaller than
`deadband` (0.01) are skipped, and with the wheel still and no rumble the loop
stops ticking altogether, so the USB link is quiet when nothing changes.
`ffb.gain` scales everything; the hardware `autocenter` adds to the spring.

**Sign convention.** Positive force pushes the rim towards *increasing raw
steering* (clockwise / right on a G29). It is sent as a signed level with
`direction = 0x4000`. `linux/input.h` calls 0x4000 "left", and like DirectInput
that names the side the force comes *from*. ff-memless computes
`x = sin(direction) × level = +level`, and lg4ff sends `0x80 + x`. **This has not
been confirmed on a real G29.** Check it once: turn the rim a quarter turn and
let go. It should swing back to centre. If it runs to the lock instead (or
the wheel oscillates harder the more damping you add), set
`ffb.feel.constant_invert = true`. The menu can toggle it live.

**Limits.** The force does not know the car's speed, grip or load. It weighs
the same parked as at 200 km/h, it doesn't go light when the fronts slide,
and kerbs are only felt when the game rumbles for them. That would need the
game's physics, which nothing outside the engine exposes.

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
  0.20–0.24 and/or lower `lock_deg`. **Too twitchy**: lower `anti_deadzone`,
  raise `ffb.feel.damping`, `curve = "gamma"` + `gamma = 1.5`, or raise
  `lock_deg`. See [Feel](#feel-weighted-not-loose).
* **The wheel pushes away from centre / sits at the lock**: the force sign
  is reversed for your wheel; set `ffb.feel.constant_invert = true`.
* **The rim chatters or oscillates around centre**: lower `ffb.feel.damping`
  (a high damping force acting on a 10 ms-old speed can overshoot).
* **Shifts always grind**: the clutch pedal must be past `clutch.threshold`
  (0.6). Watch `clutch` in the status line, lower the threshold, or set
  `shifter.require_clutch` / `sequential_needs_clutch = false`.
* **`menu` says "Bridge not running" while it runs**: both must use the same
  socket. Check `control.socket` / `$LARPWHEEL_SOCKET` and the bridge's log
  line `control socket: ...`.
* **Pedal never reaches 100%**: lower its `saturation`. **Brake reads
  pressed at rest**: re-run `calibrate`, or set `range = [rest, full]`.
* **Buttons do the wrong thing**: `calibrate` prints the code of each button
  you press in its last step. Put those names in `[buttons]`.
* **Check the mapping without hardware**: `./larpwheel.sh test`.

### Run at login (optional)

`~/.config/systemd/user/larpwheel.service`:

```ini
[Unit]
Description=Steering wheel to Xbox pad bridge

[Service]
ExecStart=/path/to/wheel-mod/larpwheel.sh run
Restart=on-failure

[Install]
WantedBy=default.target
```

`systemctl --user enable --now larpwheel`. With no TTY the status line is
off; use `status.file` instead.

## Support

LarpWheel is free and MIT-licensed. If it makes your driving nights better,
you can help keep it going — a coffee, a bug report, or a PR all count.

- **Ko-fi / GitHub Sponsors:** the Sponsor button in the repo header (and the
  links in `.github/FUNDING.yml`) — support links will be listed here as soon
  as they're set up.
- **Reports and ideas:** open an [issue](../../issues) — wheel model, game
  log lines and the relevant `wheel.toml` section help a lot.

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests -t .     # 256 tests, no hardware, ~0.3 s
/usr/bin/python3 -m pytest                               # same tests, if pytest is installed
./larpwheel.sh test --unit                             # self-test + unit tests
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
FF handshake against a fake kernel, and the uinput ioctl numbers. Newer tests
cover the synthesized feel: spring sign, damping and friction against
motion, vibration square wave and frequency snapping, clunk/grind pulse shape
and timing, clipping, and the FF_CONSTANT upload, update in place, dead band,
invert and strategy switch on a fake G29. They also cover steering smoothing
(pass-through at 0, exponential monotonic step response, settles exactly),
the clutch-required H-pattern and paddles (grind, late engage, 3 → N → 2
downshift), live reconfiguration (state kept, invalid changes rejected
atomically), every new config key and its error message, the control socket
(protocol, a real loopback socket, stale socket, size limit, a second bridge
not stealing it), comment-preserving TOML saves, the menu model offline and
against a stand-in bridge, the menu importing without `gi`, and (with a
display) every menu control built and round-tripped without opening a
window. Tests that need python-evdev's structures or a display are skipped
where those are missing.

**Not tested here:** anything that needs real hardware or root setup:
creating the uinput pad, Wine/SDL/larp actually picking it up, real wheel
axis codes, and FF on a real wheel. In particular the sign of the constant
force on a G29 and whether the default feel values feel right have to be
checked by driving. The G29 codes in `wheel.toml` are the
best-known layout; `calibrate` replaces them with measured values.

## Layout

```
larpwheel/
  codes.py       evdev constants without needing evdev
  mapping.py     pure math: ranges, curves, dead zones, wire units, pad targets
  shifter.py     simulated H-pattern / sequential gearbox, shift actions
  config.py      wheel.toml + calibration.json → typed, validated config
  translator.py  events in, pad frames out (the core the tests drive)
  devices.py     known wheels, detection, `list`
  pad.py         virtual Xbox 360 pad (uinput), change-only emitter
  ffb.py         rumble mixer, uinput FF server, wheel FF output (rumble / sine / constant)
  ffb_model.py   pure synthesized feel: spring, damping, friction, vibration, shift pulses
  control.py     live-settings schema, JSON line protocol, control socket server + client
  tomledit.py    comment-preserving value edits of wheel.toml
  menu.py        `menu` command: GTK 4 settings window (+ its headless model)
  bridge.py      the run loop (select, signals, hot-unplug, live apply)
  calibrate.py   interactive calibration (pure analysis + prompts)
  selftest.py    `test` command
  cli.py         argument parsing
wheel.toml       config template (G29: weighted feel, manual with clutch; every key commented)
udev/70-larpwheel-uinput.rules
larpwheel.sh   runs /usr/bin/python3 -m larpwheel
tests/           unittest suite
```

## Disclaimer

LarpWheel is an independent, unofficial project. It is **not affiliated with, endorsed by or sponsored by**
Rockstar Games or Take-Two Interactive. Grand Theft Auto and its logos are trademarks of their respective
owners; names are used only to say what the tool works with. LarpWheel includes no game files, assets or
engine code — it only reads standard Linux input devices and creates a standard virtual gamepad. You still
need your own legally obtained copy of the game to play it.

## License

MIT — see [LICENSE](LICENSE).
