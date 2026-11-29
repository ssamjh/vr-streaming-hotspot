"""Minimal wlanapi.dll bindings: stop the PC's own Wi-Fi client from scanning while the hotspot runs."""

import ctypes
from ctypes import POINTER, Structure, byref, c_ubyte, c_ulong, c_ushort, c_wchar, sizeof
from ctypes.wintypes import BOOL, DWORD, HANDLE

# WLAN_INTF_OPCODE values from wlanapi.h
AUTOCONF_ENABLED = 1  # same switch as `netsh wlan set autoconfig`; persists until set back
BACKGROUND_SCAN_ENABLED = 2  # only settable while connected; held only while our handle is open
MEDIA_STREAMING_MODE = 3  # only settable while connected; held only while our handle is open
CONNECTED = 1  # wlan_interface_state_connected


class GUID(Structure):
    _fields_ = [("Data1", c_ulong), ("Data2", c_ushort), ("Data3", c_ushort), ("Data4", c_ubyte * 8)]


class INTERFACE_INFO(Structure):
    _fields_ = [("guid", GUID), ("description", c_wchar * 256), ("state", DWORD)]


class INTERFACE_INFO_LIST(Structure):
    _fields_ = [("count", DWORD), ("index", DWORD), ("items", INTERFACE_INFO * 1)]


class Wlan:
    def __init__(self):
        self.api = ctypes.WinDLL("wlanapi")
        self.handle, version = HANDLE(), DWORD()
        self._ok(self.api.WlanOpenHandle(2, None, byref(version), byref(self.handle)))
        lst = POINTER(INTERFACE_INFO_LIST)()
        self._ok(self.api.WlanEnumInterfaces(self.handle, None, byref(lst)))
        if lst.contents.count == 0:
            raise OSError("no Wi-Fi interface")
        # shortcut: uses the first Wi-Fi card, add a picker if anyone runs two
        info = lst.contents.items[0]
        self.guid, self.name, self.connected = GUID.from_buffer_copy(info.guid), info.description, info.state == CONNECTED
        self.api.WlanFreeMemory(lst)

    def _ok(self, rc):
        if rc:
            raise OSError(rc, ctypes.FormatError(rc))

    def set(self, opcode, value):
        v = BOOL(value)
        self._ok(self.api.WlanSetInterface(self.handle, byref(self.guid), opcode, sizeof(v), byref(v), None))

    def get(self, opcode):
        size, data, kind = DWORD(), ctypes.c_void_p(), DWORD()
        self._ok(self.api.WlanQueryInterface(self.handle, byref(self.guid), opcode, None, byref(size), byref(data), byref(kind)))
        value = bool(ctypes.cast(data, POINTER(BOOL)).contents.value)
        self.api.WlanFreeMemory(data)
        return value

    def close(self):  # releases background-scan / streaming-mode holds; autoconf must be restored explicitly
        self.api.WlanCloseHandle(self.handle, None)
