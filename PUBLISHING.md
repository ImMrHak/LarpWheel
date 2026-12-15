# Publishing LarpWheel on GitHub

Everything in the repo is ready for `ImMrHak/LarpWheel`. Use these values so
the repo is discoverable and matches the README.

## Repository fields

- **Name:** `LarpWheel`
- **Description** (GitHub repo "About", keep under 300 chars):

  > Steering wheel -> virtual Xbox 360 pad bridge for GTA 6 under larp/VODKA on
  > Linux. Synthesized G29 force feedback, clutch-gated H-pattern manual, live
  > GTK 4 settings menu. evdev + uinput, no xboxdrv.

- **Website:** `https://larpcity.xyz` (or leave empty)
- **Topics** (GitHub tags):

  `linux` `steering-wheel` `racing-wheel` `logitech-g29` `g29` `force-feedback`
  `ffb` `xinput` `uinput` `evdev` `gamepad-emulation` `wine` `proton` `larp`
  `vodka` `gta6` `python` `gtk4` `wayland` `game-input`

## One-time publish

```sh
cd ~/Games/XBOX_S/GTA6/wheel-mod
gh repo create ImMrHak/LarpWheel --public \
  --description "Steering wheel -> virtual Xbox 360 pad bridge for GTA 6 under larp/VODKA on Linux. Synthesized G29 force feedback, clutch-gated H-pattern manual, live GTK 4 settings menu. evdev + uinput, no xboxdrv." \
  --source . --remote origin --push

# topics (after the repo exists)
gh repo edit ImMrHak/LarpWheel \
  --add-topic linux,steering-wheel,racing-wheel,logitech-g29,g29,force-feedback,ffb,xinput,uinput,evdev,gamepad-emulation,wine,proton,larp,vodka,gta6,python,gtk4,wayland,game-input

# first release
git tag -a v1.1.0 -m "LarpWheel 1.1.0" && git push origin v1.1.0
gh release create v1.1.0 --title "LarpWheel 1.1.0" \
  --notes "G29 force feedback, clutch-gated H-pattern manual, GTK 4 live settings menu, shift counter."
```

## Funding / support

1. Put your Ko-fi / Sponsors / Buy Me a Coffee name in `.github/FUNDING.yml`
   (the entries are commented; uncomment one and fill it in).
2. Replace `[ADD YOUR KO-FI LINK HERE]` in the README `## Support` section
   with the real link.
3. Commit and push. GitHub shows the Sponsor button from FUNDING.yml.

## License note

MIT (`LICENSE`); the wheelbridge->larpwheel rename keeps the same license.
No binaries or game assets are committed.
