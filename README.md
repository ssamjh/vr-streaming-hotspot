# vr-streaming-hotspot

> **Disclaimer:** This project was written by [Claude Code](https://claude.com/claude-code), Anthropic's AI coding agent. It changes Wi-Fi driver, power and network settings on your PC. Review the code before running it, and use it at your own risk. Issues and pull requests are turned off, so this repo isn't accepting contributions or support requests.

Turns a Windows 11 PC into a Wi-Fi hotspot for wireless VR streaming (Virtual Desktop, Steam Link, Air Link). The hotspot is locked to the 5 or 6 GHz band, never 2.4 GHz, and the app switches off the things that cause stutters and dropouts.

It uses Windows' built-in Mobile Hotspot through Microsoft's [`pywinrt`](https://pypi.org/project/winrt-Windows.Networking) bindings, plus `wlanapi.dll` for Wi-Fi client control. There are no drivers or services to install.

## Requirements

- Windows 11. Version 24H2 or later is recommended for the hotspot-priority setting.
- A Wi-Fi card that can host on 5 GHz. 6 GHz needs a Wi-Fi 6E/7 card.
- [uv](https://docs.astral.sh/uv/)
- **Recommended: the PC connected by Ethernet.** If the PC is on Wi-Fi as well, the card has to time-share one radio between your router and the headset, which is the biggest single cause of stutter.

## Download (no Python needed)

Download `vr-streaming-hotspot-<version>-windows-x64.zip` from the [latest release](https://github.com/ssamjh/vr-streaming-hotspot/releases/latest). Extract the whole folder and run `vr-hotspot.exe` from inside it. The exe needs the other files in that folder.

- **Double-click `vr-hotspot.exe`** to open the window. Pick the band, set the name and password, then press **Start**. **Stop** or closing the window turns the hotspot off and puts the Wi-Fi settings back. **Tune Wi-Fi driver…** and **Restore original settings…** do the same as the `tune` and `restore` commands below. The log box shows what the app is doing.
- **Admin rights:** the app doesn't ask for admin when it opens. The first time you press Start, Tune or Restore, it offers to reopen itself as admin, which it needs to quiet Wi-Fi scanning and change driver settings.
- **From a terminal** it takes the same commands as below, for example `vr-hotspot.exe status` or `vr-hotspot.exe start --band 6`, and prints to that terminal. Use an admin terminal for `start`, `tune` and `restore`.
- The app isn't code-signed, so Windows SmartScreen may warn you. Click *More info* → *Run anyway*.

The release is built with [Nuitka](https://nuitka.net/), which compiles the Python to C, by `build.ps1` in this repo. It's a normal folder app, not a self-extracting exe.

## Usage (from source)

```powershell
uv sync
uv run vr-hotspot                         # open the window
uv run vr-hotspot status                  # what your card supports, current state, clients
uv run vr-hotspot tune --dry-run          # preview one-time driver/power tweaks
uv run vr-hotspot tune                    # apply them (admin), then reboot
uv run vr-hotspot start --band 5          # admin terminal; runs until Ctrl+C
uv run vr-hotspot start --band 6 --ssid MyVR --password "longpassword"
uv run vr-hotspot stop
uv run vr-hotspot restore                 # put your original settings back (admin)
```

## What it does

### `start`

- **Locks the band.** It sets 5 or 6 GHz and refuses to start if the card can't host on that band.
- **Gives the hotspot priority** over the PC's own Wi-Fi link, so Windows can move that link off the hotspot's band. This needs Windows 11 24H2 or later.
- **Keeps the hotspot on.** It turns off Windows' "switch off after 5 minutes with no devices" timer.
- **Watchdog.** If Windows drops the hotspot, for example after sleep or an adapter reset, the app restarts it within about 5 seconds.
- **Quiets the PC's Wi-Fi client:**
  - *PC on Ethernet:* Wi-Fi auto-config is switched off, because a disconnected client scans constantly for networks to join. If the driver needs auto-config for the hotspot, the app detects that and leaves it on.
  - *PC on Wi-Fi:* background scanning is switched off and media streaming mode on. These only last while the app is running.
- **Ctrl+C** restores Wi-Fi auto-config and stops the hotspot. If the app crashes, run this to restore auto-config:
  `netsh wlan set autoconfig enabled=yes interface="Wi-Fi"`

### `tune` (one time, reboot after)

These settings persist until you run `restore`.

- Roaming aggressiveness → Disabled or Lowest. Roaming means scanning for a better access point.
- Miracast/Wi-Fi Direct preferred band → 5 GHz.
- Packet coalescing off and MIMO power save off, on Intel cards that have them.
- Wireless adapter power saving → Maximum Performance, on AC and battery.
- "Allow the computer to turn off this device" → off.

Driver settings your card doesn't have are skipped. Applying these settings briefly restarts the Wi-Fi adapter, so run `tune` before `start`, not during.

### Backup and `restore`

Before `tune` changes anything, it saves your current values to the registry at `HKEY_LOCAL_MACHINE\SOFTWARE\vr-streaming-hotspot\backup`. The backup isn't stored next to the exe, so deleting or moving the app's folder doesn't lose it.

- **Only the first `tune` saves a backup.** Running `tune` again never overwrites it, so the backup always holds your settings from before the app touched them.
- **`restore`** puts those exact values back, then deletes the backup. Reboot afterwards. `untune` still works as another name for it.
- `status` shows whether a backup exists and when it was made, and `restore --dry-run` previews what it would do.
- `restore` won't run if the backup was made for a different Wi-Fi card, or if `tune` was interrupted while saving it. If anything fails part-way, the backup is kept.
- With no backup, for example if you tuned with v0.1.0, `restore` falls back to the driver's and Windows' default values.

## Turn these off yourself while streaming

The app doesn't change these because they affect other things:

- **Bluetooth.** Most Wi-Fi cards share their antenna with Bluetooth. Use a USB Bluetooth dongle or turn Bluetooth off.
- **Location services.** Windows scans Wi-Fi to work out where you are.
- **Nearby sharing, Phone Link and "Projecting to this PC".** These run Wi-Fi Direct discovery.
- **In the headset:** stay close to the PC with a clear line of sight. The Quest uses 80 MHz channels at most.

## Limits

- You can pick the band but not a specific channel. Windows doesn't expose channel selection for Mobile Hotspot.
- The upstream Wi-Fi warning reads `netsh` output, so it only works on English-language Windows.
- If the PC has more than one Wi-Fi card, the app uses the first one.

## Tests

```powershell
uv run python tests/test_parse.py
```
