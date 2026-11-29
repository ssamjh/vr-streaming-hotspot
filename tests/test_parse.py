from vr_hotspot import parse_netsh

CONNECTED = """
    Name                   : Wi-Fi
    State                  : connected
    SSID                   : HomeNet
    BSSID                  : aa:bb:cc:dd:ee:ff
    Band                   : 5 GHz
    Channel                : 36
"""

assert parse_netsh(CONNECTED) == {"ssid": "HomeNet", "band": "5 GHz", "channel": "36"}
assert parse_netsh("    State                  : disconnected\n") is None
print("ok")
