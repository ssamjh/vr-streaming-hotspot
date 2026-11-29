"""VR hotspot: share the current internet connection over a Windows Mobile Hotspot locked to 5 or 6 GHz.

Usage:
  vr-hotspot status
  vr-hotspot start [--band 5|6] [--ssid NAME] [--password PASS]   runs until Ctrl+C (run as admin)
  vr-hotspot stop
  vr-hotspot tune [--dry-run]       one-time driver + power tweaks; backs up your originals first (admin)
  vr-hotspot restore [--dry-run]    put the backed-up originals back (admin)
"""

import argparse
import asyncio
import ctypes
import re
import subprocess
import sys
import winreg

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


# When the app runs without a console (double-clicked, or reopened as admin), its stdin handle can be invalid and
# subprocess crashes reading it (WinError 6). Give the child every handle explicitly, and no console window of its own.
QUIET = dict(capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def upstream_wifi():
    """Band/channel of the PC's own Wi-Fi link from netsh, or None if not on Wi-Fi."""
    out = subprocess.run(["netsh", "wlan", "show", "interfaces"], **QUIET).stdout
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


HINTS = {
    "WI_FI_DEVICE_OFF": "Wi-Fi is switched off. Turn it on in Quick Settings (Win+A).",
    "BAND_INTERFERENCE": "The card can't host this band while the PC's own Wi-Fi uses another. Use Ethernet or pick 5 GHz.",
    "RADIO_RESTRICTION": "The card's radio can't host this band (6 GHz needs 2x2 / dual radio).",
}


def check(result, what):
    if result.status != TetheringOperationStatus.SUCCESS:
        name = TetheringOperationStatus(result.status).name
        sys.exit(f"{what} failed: {name}. {HINTS.get(name, '')} {result.additional_error_message or ''}".strip())


async def bring_up(mgr, cfg, band):
    if NetworkOperatorTetheringSessionAccessPointConfiguration:
        s = NetworkOperatorTetheringSessionAccessPointConfiguration()
        s.ssid, s.passphrase, s.band = cfg.ssid, cfg.passphrase, band
        s.authentication_kind = cfg.authentication_kind
        s.performance_priority = TetheringWiFiPerformancePriority.TETHERING_OVER_STATION
        check(await mgr.start_tethering_async(s), "Start")
    else:
        check(await mgr.start_tethering_async(), "Start")
    # stop Windows killing it 5 min after the headset sleeps (a static method: on the class, not the manager)
    await NetworkOperatorTetheringManager.disable_no_connections_timeout_async()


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
    print("Wi-Fi client: auto-config off (no scanning/auto-join). Restored when the hotspot stops.")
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

    w = wlan.Wlan()
    restore_autoconf = False
    try:  # starts here so a failure anywhere after the hotspot comes up still turns it off
        await bring_up(mgr, cfg, band)
        print(f"Hotspot '{cfg.ssid}' up on {band_key} GHz, sharing '{profile.profile_name}'. Password: {cfg.passphrase}")
        restore_autoconf = await quiet_station(mgr, cfg, band, w)
        print("Running. Stop with Ctrl+C or the Stop button.")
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
        if mgr.tethering_operational_state != OFF:  # skip when the start itself failed
            await stop_hotspot(mgr)


async def stop_hotspot(mgr):
    for attempt in (1, 2):  # Windows sometimes times out stopping (seen after a failed start); one retry
        try:
            r = await mgr.stop_tethering_async()
            if r.status == TetheringOperationStatus.SUCCESS:
                return print("Hotspot stopped.")
            err = TetheringOperationStatus(r.status).name
        except OSError as e:
            err = e.strerror or e
        if attempt == 1:
            await asyncio.sleep(3)
    print(f"Could not stop the hotspot ({err}). Turn it off in Settings > Network & internet > Mobile hotspot.")


async def stop():
    _, mgr = manager()
    await stop_hotspot(mgr)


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
    created = backup_info()
    print(f"Driver backup: {f'saved {created} (undo tune with restore)' if created else 'none'}")


BACKUP_KEY = r"SOFTWARE\vr-streaming-hotspot\backup"  # HKLM, so it outlives the exe's folder

# tune: back up the original values (once, never overwritten), then apply. restore: put the backup back, then delete it.
# Driver "Advanced" properties that cause scans, power naps or latency. Names vary by vendor; missing ones are skipped.
TUNE = r"""
$ErrorActionPreference = 'Stop'  # any failure aborts before the backup is deleted
$mode = '__MODE__'; $dry = [bool]::Parse('__DRY__')  # CIM cmdlets ignore -WhatIf, so every write checks $dry
$bk = 'HKLM:\__BACKUP_KEY__'
$sub = '19cbb8fa-5279-450e-9fac-8a3d5fedd0c1'; $set = '12bbebe6-58d6-4636-95bb-3217ef867c1a'  # Wireless Adapter Settings > Power Saving Mode
$a = Get-NetAdapter -Physical | Where-Object NdisPhysicalMedium -eq 9 | Select-Object -First 1  # 9 = Native 802.11
if (-not $a) { throw 'No Wi-Fi adapter found' }
# Device Manager > Power Management > "Allow the computer to turn off this device" lives in the adapter's class key
$key = (Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}' -ErrorAction SilentlyContinue |
  Where-Object { (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).NetCfgInstanceId -eq $a.InterfaceGuid }).PSPath
$want = [ordered]@{   # display name -> regexes tried in order against the driver's allowed values
  'Roaming Aggressiveness' = 'Disabled','Lowest'   # roaming = scanning for a better AP
  'Miracast prefer band'   = '5G'                   # Wi-Fi Direct side off 2.4
  'MIMO Power Save Mode'   = 'No SMPS'
  'U-APSD Support'         = 'Disabled'
  'Packet Coalescing'      = 'Disabled'             # batches packets = added latency
  'Throughput Booster'     = 'Enabled'
}
function Set-Adv($name, $value) {  # skip unchanged values: every set restarts the adapter
  $p = Get-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $name
  if (-not $dry -and $p.DisplayValue -ne $value) { Set-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $name -DisplayValue $value }
  "  $name : $($p.DisplayValue) -> $value"
}
function Set-Power($scheme, $ac, $dc) {
  if (-not $dry) { powercfg /setacvalueindex $scheme $sub $set $ac; powercfg /setdcvalueindex $scheme $sub $set $dc; powercfg /setactive SCHEME_CURRENT }
  "  Wireless power saving (0 = max performance): AC $ac, DC $dc"
}
function Set-Pnp($value) {
  if (-not $dry -and $key) { if ($null -eq $value) { Remove-ItemProperty $key PnPCapabilities -ErrorAction SilentlyContinue } else { Set-ItemProperty $key PnPCapabilities $value -Type DWord } }
  "  Device power-off (PnPCapabilities): $(if ($null -eq $value) { 'Windows default' } else { $value }) (reboot to apply)"
}

if ($mode -eq 'tune') {
  $props = @($want.Keys | ForEach-Object { Get-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $_ -ErrorAction SilentlyContinue })
  if (Test-Path $bk) { "Backup from $((Get-ItemProperty $bk).Created) already exists: keeping it, so 'restore' still returns your original settings." }
  else {
    $scheme = [regex]::Match((powercfg /getactivescheme), '[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}').Value
    $ix = @([regex]::Matches(((powercfg /query $scheme $sub $set) -join ' '), '0x[0-9a-fA-F]+') | Select-Object -Last 2 | ForEach-Object { [Convert]::ToInt32($_.Value, 16) })  # last two = current AC, DC
    $pnp = if ($key) { (Get-ItemProperty $key -ErrorAction SilentlyContinue).PnPCapabilities }
    "Backing up current settings to $bk$(if ($dry) { ' (dry run: not written)' }):"
    $props | ForEach-Object { "  $($_.DisplayName) = $($_.DisplayValue)" }
    "  Wireless power saving: AC $($ix[0]), DC $($ix[1]) (scheme $scheme)"
    "  PnPCapabilities = $(if ($null -eq $pnp) { 'not set' } else { $pnp })"
    if (-not $dry) {
      New-Item $bk -Force | Out-Null
      Set-ItemProperty $bk AdapterGuid $a.InterfaceGuid; Set-ItemProperty $bk AdapterName $a.InterfaceDescription
      Set-ItemProperty $bk PowerScheme $scheme; Set-ItemProperty $bk PowerAC $ix[0] -Type DWord; Set-ItemProperty $bk PowerDC $ix[1] -Type DWord
      if ($null -ne $pnp) { Set-ItemProperty $bk PnPCapabilities $pnp -Type DWord }
      $props | ForEach-Object { Set-ItemProperty $bk "adv:$($_.DisplayName)" $_.DisplayValue }
      Set-ItemProperty $bk Created (Get-Date -Format 'yyyy-MM-dd HH:mm')  # written last: marks the backup complete
    }
  }
  "Applying streaming settings:"
  foreach ($p in $props) {
    $v = foreach ($pat in $want[$p.DisplayName]) { $p.ValidDisplayValues | Where-Object { $_ -match $pat } | Select-Object -First 1 }
    if ($v) { Set-Adv $p.DisplayName @($v)[0] }
  }
  Set-Power SCHEME_CURRENT 0 0
  Set-Pnp 24
}
elseif (Test-Path $bk) {
  $b = Get-ItemProperty $bk
  if (-not $b.Created) { throw "Backup at $bk is incomplete (tune was interrupted). Not restoring from it." }
  if ($b.AdapterGuid -ne $a.InterfaceGuid) { throw "Backup is for a different Wi-Fi adapter ($($b.AdapterName)). Not restoring." }
  "Restoring settings backed up $($b.Created):"
  foreach ($n in @($b.PSObject.Properties.Name -like 'adv:*')) { Set-Adv $n.Substring(4) $b.$n }
  Set-Power $b.PowerScheme $b.PowerAC $b.PowerDC
  Set-Pnp $b.PnPCapabilities
  if (-not $dry) { Remove-Item (Split-Path $bk) -Recurse; "Backup used and removed." }
}
else {
  "No backup found (settings were tuned by v0.1.0, or never tuned). Resetting to driver defaults instead:"
  foreach ($k in $want.Keys) {
    if (Get-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $k -ErrorAction SilentlyContinue) {
      if (-not $dry) { Reset-NetAdapterAdvancedProperty -Name $a.Name -DisplayName $k }; "  $k -> driver default"
    }
  }
  Set-Power SCHEME_CURRENT 0 2  # Windows defaults
  Set-Pnp $null
}
"Note: changing driver properties briefly restarts the Wi-Fi adapter. Do this before 'start', not during."
"""


def backup_info():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, BACKUP_KEY) as k:
            return winreg.QueryValueEx(k, "Created")[0]
    except OSError:
        return None


def tune(mode, dry):
    if not dry and not ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit(f"{mode} changes driver settings: run from an admin terminal (or add --dry-run).")
    script = TUNE.replace("__MODE__", mode).replace("__DRY__", str(dry)).replace("__BACKUP_KEY__", BACKUP_KEY)
    # no -ExecutionPolicy flag: execution policy only applies to .ps1 files, not -Command
    r = subprocess.run(["powershell", "-NoProfile", "-Command", script], **QUIET)
    print((r.stdout + r.stderr).rstrip())  # through print() so the GUI log sees it too
    if r.returncode:
        sys.exit(f"{mode} stopped on the error above. Your backup (if any) was not removed.")


def main():
    if sys.argv[1:]:
        return run(sys.argv[1:])
    from vr_hotspot import gui  # no arguments (e.g. double-clicked exe): open the window

    gui.App().root.mainloop()


def run(argv):
    p = argparse.ArgumentParser(prog="vr-hotspot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("stop")
    for name, aliases in (("tune", []), ("restore", ["untune"])):
        sub.add_parser(name, aliases=aliases).add_argument("--dry-run", action="store_true", help="show what would change")
    s = sub.add_parser("start")
    s.add_argument("--band", choices=BANDS, default="5")
    s.add_argument("--ssid")
    s.add_argument("--password")
    a = p.parse_args(argv)
    if a.cmd == "status":
        status()
    elif a.cmd == "stop":
        asyncio.run(stop())
    elif a.cmd in ("tune", "restore", "untune"):
        tune("tune" if a.cmd == "tune" else "restore", a.dry_run)
    else:
        try:
            asyncio.run(start(a.band, a.ssid, a.password))
        except KeyboardInterrupt:
            pass
