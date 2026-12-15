# Changelog

## 1.1.0

- Steering wheel → virtual Xbox 360 pad bridge for GTA 6 on Linux (larp/VODKA).
- Synthesized G29 force feedback: self-centring weight scaled by throttle/brake effort, damping,
  friction, game rumble as vibration, shift clunk / grind pulses.
- Clutch-gated manual gearbox (H-pattern + paddles): grind without clutch, slip-range launches,
  per-gear throttle caps, high gears stall from rest, reverse through the clutch, neutral/clutch-in
  revs on the handbrake, shift counter.
- Live GTK 4 settings menu applying changes over a Unix socket while driving.
- 900° default steering lock, anti-dead-zone for the game's 0.24 stick dead zone, 12 ms smoothing.

## 1.0.0

- Initial release: evdev wheel → uinput virtual Xbox 360 pad bridge (`wheelbridge`), calibration,
  config template, synthetic self-test, unit tests.
