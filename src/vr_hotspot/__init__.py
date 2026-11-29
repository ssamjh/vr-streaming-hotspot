"""VR hotspot: share the current internet connection over a Windows Mobile Hotspot locked to 5 or 6 GHz.

Usage:
  vr-hotspot status
  vr-hotspot start [--band 5|6] [--ssid NAME] [--password PASS]   runs until Ctrl+C (run as admin)
  vr-hotspot stop
  vr-hotspot tune [--dry-run] / untune                              one-time driver + power tweaks (admin)
"""

import argparse
import asyncio
import ctypes
import re
import subprocess
import sys

from winrt.windows.networking.connectivity import NetworkInformation
from winrt.windows.networking.networkoperators import (
    NetworkOperatorTetheringManager,
    TetheringOperationalState,
    TetheringOperationStatus,
    TetheringWiFiBand,
)

from vr_hotspot import wlan

try:  # Windows 11 24H2+ only: per-session config that can push the upstream Wi-Fi off our band
    from winrt.windows.networking.networkoperators import (
        NetworkOperatorTetheringSessionAccessPointConfiguration,
        TetheringWiFiPerformancePriority,
    )
except ImportError:
    NetworkOperatorTetheringSessionAccessPointConfiguration = None

BANDS = {"5": TetheringWiFiBand.FIVE_GIGAHERTZ, "6": TetheringWiFiBand.SIX_GIGAHERTZ}
OFF = TetheringOperationalState.OFF
RESTORE_HINT = 'If this app crashed, re-enable Wi-Fi auto-connect with: netsh wlan set autoconfig enabled=yes interface="Wi-Fi"'


def upstream_wifi():
    """Band/channel of the PC's own Wi-Fi link from netsh, or None if not on Wi-Fi."""
    out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True).stdout
    return parse_netsh(out)


def parse_netsh(out):
    # shortcut: English-locale netsh only, switch to WlanQueryInterface if non-English Windows matters
    if not re.search(r"^\s*State\s*:\s*connected", out, re.M):
        return None
    get = lambda key: (m := re.search(rf"^\s*{key}\s*:\s*(.+)$", out, re.M)) and m.group(1).strip()
    return {"ssid": get("SSID"), "band": get("Band"), "channel": get("Channel")}


def manager():
    profile = NetworkInformation.get_internet_connection_profile()
    if profile is None:
        sys.exit("No internet connection to share. Connect Ethernet or Wi-Fi first.")
    return profile, NetworkOperatorTetheringManager.create_from_connection_profile(profile)


def check(result, what):
    if result.status != TetheringOperationStatus.SUCCESS:
        sys.exit(f"{what} failed: {TetheringOperationStatus(result.status).name} {result.additional_error_message or ''}")


async def bring_up(mgr, cfg, band):
    if NetworkOperatorTetheringSessionAccessPointConfiguration:
        s = NetworkOperatorTetheringSessionAccessPointConfiguration()
        s.ssid, s.passphrase, s.band = cfg.ssid, cfg.passphrase, band
        s.authentication_kind = cfg.authentication_kind
        s.performance_priority = TetheringWiFiPerformancePriority.TETHERING_OVER_STATION
        check(await mgr.start_tethering_async(s), "Start")
    else:
        check(await mgr.start_tethering_async(), "Start")
    await mgr.disable_no_connections_timeout_async()  # stop Windows killing it 5 min after headset sleeps


async def quiet_station(mgr, cfg, band, w):
    """Stop the PC's Wi-Fi client scanning. Returns True if auto-config was turned off (and must be restored)."""
    try:
        if w.connected:  # upstream on Wi-Fi: keep the link, but no scans and low-latency mode while we hold the handle
            w.set(wlan.BACKGROUND_SCAN_ENABLED, False)
            w.set(wlan.MEDIA_STREAMING_MODE, True)
            print("Wi-Fi client: background scanning off, media streaming mode on.")
            return False
        # Disconnected client (Ethernet upstream) scans nonstop hunting for networks to join: switch that off.
        w.set(wlan.AUTOCONF_ENABLED, False)
    except OSError as e:
        print(f"Could not quiet Wi-Fi scanning ({e}). Run from an admin terminal for this.")
        return False
    await asyncio.sleep(5)
    if mgr.tethering_operational_state == OFF:  # some drivers need auto-config for the hotspot; give it back
        print("Hotspot needs Wi-Fi auto-config on this driver; leaving it enabled.")
        w.set(wlan.AUTOCONF_ENABLED, True)
        await bring_up(mgr, cfg, band)
        return False
    print("Wi-Fi client: auto-config off (no scanning/auto-join). Restored when you press Ctrl+C.")
    print(RESTORE_HINT)
    return True


async def start(band_key, ssid, password):
    profile, mgr = manager()
    band = BANDS[band_key]
    cfg = mgr.get_current_access_point_configuration()
    if not cfg.is_band_supported(band):
        sys.exit(f"This Wi-Fi adapter cannot host on {band_key} GHz.")

    wifi = upstream_wifi()
    if wifi:
        print(f"WARNING: upstream is Wi-Fi ({wifi['ssid']}, {wifi['band']}, ch {wifi['channel']}). "
              "A single-radio card must time-share with it; this is the #1 cause of VR stutter. Use Ethernet.")

    if mgr.tethering_operational_state != OFF:
        check(await mgr.stop_tethering_async(), "Stop")  # Microsoft's docs: stop before reconfiguring

    # Persist SSID/password/band so the Settings app shows the same thing.
    if ssid:
        cfg.ssid = ssid
    if password:
        cfg.passphrase = password
    cfg.band = band
    await mgr.configure_access_point_async(cfg)
    await bring_up(mgr, cfg, band)
    print(f"Hotspot '{cfg.ssid}' up on {band_key} GHz, sharing '{profile.profile_name}'. Password: {cfg.passphrase}")

    w = wlan.Wlan()
    restore_autoconf = False
    try:
        restore_autoconf = await quiet_station(mgr, cfg, band, w)
        print("Running. Press Ctrl+C to stop the hotspot.")
        while True:  # watchdog: Windows drops the hotspot on sleep/adapter resets; bring it straight back
            await asyncio.sleep(5)
            if mgr.tethering_operational_state == OFF:
                print("Hotspot dropped, restarting...")
                await bring_up(mgr, cfg, band)
    finally:
        if restore_autoconf:
            w.set(wlan.AUTOCONF_ENABLED, True)
            print("Wi-Fi auto-config restored.")
        w.close()
        await mgr.stop_tethering_async()
        print("Hotspot stopped.")


async def stop():
    _, mgr = manager()
    check(await mgr.stop_tethering_async(), "Stop")
    print("Hotspot stopped.")


def status():
    profile, mgr = manager()
    cfg = mgr.get_current_access_point_configuration()
    print(f"Sharing:   {profile.profile_name}")
    print(f"State:     {TetheringOperationalState(mgr.tethering_operational_state).name}")
    print(f"SSID:      {cfg.ssid}   band setting: {TetheringWiFiBand(cfg.band).name}")
    print("Supports:  " + (", ".join(f"{k} GHz" for k, b in BANDS.items() if cfg.is_band_supported(b)) or "none"))
    print(f"Clients:   {mgr.client_count}/{mgr.max_client_count}")
    for c in mgr.get_tethering_clients():
        print(f"  {c.mac_address}  {', '.join(h.display_name for h in c.host_names)}")
    print(f"Upstream Wi-Fi: {upstream_wifi() or 'no (good)'}")
    print(f"24H2 session API (TetheringOverStation): {'yes' if NetworkOperatorTetheringSessionAccessPointConfiguration else 'no'}")
    w = wlan.Wlan()
    print(f"Wi-Fi card: {w.name}, auto-config {'on' if w.get(wlan.AUTOCONF_ENABLED) else 'OFF'}")
    w.close()


# Driver "Advanced" properties that cause scans, power naps or latency. Names vary by vendor; missing ones are skipped.
# Each entry: display name -> regexes tried in order against the driver's allowed values.
TUNE = r"""
$dry = [bool]::Parse('{dry}')  # CIM cmdlets ignore -WhatIf, so every write below checks $dry
$a = Get-NetAdapter -Physical | Where-Object NdisPhysicalMedium -eq 9 | Select-Object -First 1  # 9 = Native 802.11
if (-not $a) {{ throw 'No Wi-Fi adapter found' }}
$want = [ordered]@{{
  'Roaming Aggressiveness' = 'Disabled','Lowest'   # roaming = scanning for a better AP
  'Miracast prefer band'   = '5G'                   # Wi-Fi Direct side (hotspot shares it) off 2.4
  'MIMO Power Save Mode'   = 'No SMPS'
  'U-APSD Support'         = 'Disabled'
  'Packet Coalescing'      = 'Disabled'             # batches packets = added latency
  'Throughput Booster'     = 'Enabled'
}}
foreach ($k in $want.Keys) {{
  $p = Get-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $k -ErrorAction SilentlyContinue
  if (-not $p) {{ continue }}
  if ('{mode}' -eq 'untune') {{ if (-not $dry) {{ Reset-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $k }}; "$k -> driver default"; continue }}
  foreach ($pat in $want[$k]) {{
    $v = $p.ValidDisplayValues | Where-Object {{ $_ -match $pat }} | Select-Object -First 1
    if ($v) {{ if (-not $dry -and $v -ne $p.DisplayValue) {{ Set-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $k -DisplayValue $v }}; "$k : $($p.DisplayValue) -> $v"; break }}
  }}
}}
# Wireless Adapter Settings > Power Saving Mode (0 = Maximum Performance; Windows default on battery is 2)
$pm = if ('{mode}' -eq 'untune') {{ 2 }} else {{ 0 }}
if (-not $dry) {{ powercfg /setacvalueindex SCHEME_CURRENT 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a 0; powercfg /setdcvalueindex SCHEME_CURRENT 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a $pm; powercfg /setactive SCHEME_CURRENT }}
"Wireless power saving: AC 0, DC $pm"
# Device Manager > Power Management > "Allow the computer to turn off this device" (24 = never). Needs reboot.
$key = Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{{4d36e972-e325-11ce-bfc1-08002be10318}}' -ErrorAction SilentlyContinue |
  Where-Object {{ (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).NetCfgInstanceId -eq $a.InterfaceGuid }}
if ($dry) {{ }} elseif ('{mode}' -eq 'untune') {{ Remove-ItemProperty $key.PSPath PnPCapabilities -ErrorAction SilentlyContinue }}
else {{ Set-ItemProperty $key.PSPath PnPCapabilities 24 -Type DWord }}
"Device power-off: $(if ('{mode}' -eq 'untune') {{ 'default' }} else {{ 'disabled' }}) (reboot to apply)"
"Note: changing driver properties briefly restarts the Wi-Fi adapter. Run this before 'start', not during."
"""


def tune(mode, dry):
    if not dry and not ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit("tune/untune changes driver settings: run from an admin terminal (or add --dry-run).")
    script = TUNE.format(mode=mode, dry=dry)
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], check=True)


def main():
    if sys.argv[1:] or not getattr(sys, "frozen", False):
        return run(sys.argv[1:])
    # Double-clicked exe: start on 5 GHz, and keep the console open so errors stay readable.
    try:
        run(["start"])
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code)
    try:
        input("\nPress Enter to close...")
    except (KeyboardInterrupt, EOFError):
        pass


def run(argv):
    p = argparse.ArgumentParser(prog="vr-hotspot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("stop")
    sub.add_parser("untune")
    sub.add_parser("tune").add_argument("--dry-run", action="store_true", help="show what would change")
    s = sub.add_parser("start")
    s.add_argument("--band", choices=BANDS, default="5")
    s.add_argument("--ssid")
    s.add_argument("--password")
    a = p.parse_args(argv)
    if a.cmd == "status":
        status()
    elif a.cmd == "stop":
        asyncio.run(stop())
    elif a.cmd in ("tune", "untune"):
        tune(a.cmd, getattr(a, "dry_run", False))
    else:
        try:
            asyncio.run(start(a.band, a.ssid, a.password))
        except KeyboardInterrupt:
            pass
