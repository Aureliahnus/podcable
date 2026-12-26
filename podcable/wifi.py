"""Wi-Fi manners for live audio: hold back scans, and mark the audio so the PC and the router send it first."""
import ctypes
import logging
import socket
import struct
from ctypes import wintypes

log = logging.getLogger("homepod")

BACKGROUND_SCAN, STREAMING_MODE = 2, 3  # WLAN_INTF_OPCODE


class QuietWifi:
    """Each scan silences the link for 100 ms or more. Windows drops the request by itself when this closes or the app ends."""

    def __init__(self):
        self.handle = None
        try:
            self.api = ctypes.WinDLL("wlanapi")
        except OSError:
            return  # no Wi-Fi support on this PC
        handle, version, interfaces = wintypes.HANDLE(), wintypes.DWORD(), ctypes.c_void_p()
        if self.api.WlanOpenHandle(2, None, ctypes.byref(version), ctypes.byref(handle)):
            return
        self.handle = handle
        if self.api.WlanEnumInterfaces(handle, None, ctypes.byref(interfaces)):
            return
        count = ctypes.cast(interfaces, ctypes.POINTER(wintypes.DWORD))[0]
        for i in range(count):
            guid = ctypes.c_void_p(interfaces.value + 8 + i * 532)  # WLAN_INTERFACE_INFO starts with the GUID
            codes = [self.api.WlanSetInterface(handle, guid, op, 4, ctypes.byref(wintypes.BOOL(on)), None)
                     for op, on in ((STREAMING_MODE, True), (BACKGROUND_SCAN, False))]
            log.info("Wi-Fi streaming mode: %s, scans held back: %s", *("yes" if c == 0 else f"no ({c})" for c in codes))
        self.api.WlanFreeMemory(interfaces)

    def close(self):
        if self.handle:
            self.api.WlanCloseHandle(self.handle, None)
            self.handle = None


class VoicePriority:
    """Puts a UDP socket's packets to one speaker in the Wi-Fi voice queue."""

    VOICE, NON_ADAPTIVE = 4, 2

    def __init__(self, sock, host, port):
        self.handle = None
        try:
            self.api = ctypes.WinDLL("qwave", use_last_error=True)
        except OSError:
            return
        handle, flow = wintypes.HANDLE(), wintypes.ULONG(0)
        version = (wintypes.USHORT * 2)(1, 0)
        if not self.api.QOSCreateHandle(version, ctypes.byref(handle)):
            log.info("no audio priority: error %d", ctypes.get_last_error())
            return
        self.handle = handle
        to = ctypes.create_string_buffer(struct.pack("<H", socket.AF_INET) + struct.pack(">H", port) + socket.inet_aton(host), 16)
        ok = self.api.QOSAddSocketToFlow(handle, ctypes.c_size_t(sock.fileno()), to, self.VOICE, self.NON_ADAPTIVE, ctypes.byref(flow))
        log.info("audio priority for %s: %s", host, "yes" if ok else f"no ({ctypes.get_last_error()})")

    def close(self):
        if self.handle:
            self.api.QOSCloseHandle(self.handle)
            self.handle = None
