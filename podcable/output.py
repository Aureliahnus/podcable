"""The HomePod entry in the Windows output list: the VB-CABLE driver, renamed, and shown only while a HomePod is in use."""
import ctypes
import logging
import sys
import uuid
import winreg
from pathlib import Path

log = logging.getLogger("homepod")

# Written by the installer: this VB-CABLE is Podcable's to name and hide, not one the user routes something else through.
OURS = Path(sys.prefix).parent / "homepod-output"
DEVICES = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
DRIVER = "VB-Audio Virtual Cable"
NAME = "{a45c254e-df1c-4efd-8020-67d146a850e0}", 2  # PKEY_Device_DeviceDesc
DRIVER_NAME = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"
SHOWN, HIDDEN = 1, 0x10000001  # device states; anything else is a leftover of a removed driver
# The driver's three devices: registry folder, id prefix, and the name the driver gives it.
OUTPUT, SURROUND, MICROPHONE = PARTS = (("Render", "{0.0.0.00000000}.", "CABLE Input"),
                                        ("Render", "{0.0.0.00000000}.", "CABLE In 16ch"),
                                        ("Capture", "{0.0.1.00000000}.", "CABLE Output"))


def find(part):
    """(id, name, whether Windows shows it) of one of the driver's devices, or None."""
    folder, prefix, _ = part
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{DEVICES}\{folder}") as devices:
        for i in range(winreg.QueryInfoKey(devices)[0]):
            guid = winreg.EnumKey(devices, i)
            try:
                with winreg.OpenKey(devices, guid) as device, winreg.OpenKey(device, "Properties") as properties:
                    state, name = winreg.QueryValueEx(device, "DeviceState")[0], winreg.QueryValueEx(properties, "%s,%d" % NAME)[0]
                    if (winreg.QueryValueEx(properties, DRIVER_NAME)[0] == DRIVER and state in (SHOWN, HIDDEN)
                            and ("16" in name) == (part is SURROUND)):
                        return prefix + guid, name, state == SHOWN
            except OSError:
                continue
    return None


def policy(method, *args):
    """Call the interface behind the Windows sound settings. It is undocumented, unchanged since Windows 7, and needs no administrator."""
    ole = ctypes.OleDLL("ole32")
    clsid, iid = (uuid.UUID(x).bytes_le for x in ("870af99c-171d-4f9e-af0d-e63df40c2bc9", "f8679f50-850a-41cf-9c72-430f290290c8"))
    ctypes.windll.ole32.CoInitializeEx(None, 0)
    try:
        this = ctypes.c_void_p()
        ole.CoCreateInstance(clsid, None, 23, iid, ctypes.byref(this))
        table = ctypes.cast(ctypes.cast(this, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        try:
            ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *(type(a) for a in args))(table[method])(this, *args)
        finally:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(this)
    finally:
        ctypes.windll.ole32.CoUninitialize()


def show(part, on):
    device = find(part)
    if device and device[2] != on:
        policy(14, ctypes.c_wchar_p(device[0]), ctypes.c_int(on))


def rename(part, name):
    device = find(part)
    if device and device[1] != name:
        text = ctypes.create_unicode_buffer(name)
        key = ctypes.create_string_buffer(uuid.UUID(NAME[0]).bytes_le + NAME[1].to_bytes(4, "little"), 20)
        value = (ctypes.c_uint64 * 3)(31, ctypes.addressof(text), 0)  # PROPVARIANT with a VT_LPWSTR
        policy(12, ctypes.c_wchar_p(device[0]), ctypes.c_int(0), ctypes.cast(key, ctypes.c_void_p), ctypes.cast(value, ctypes.c_void_p))


def offer(on):
    """Show or hide "HomePod" in the Windows output list. Hiding sends the sound back to the output used before."""
    if not OURS.exists():
        return
    try:
        rename(OUTPUT, "HomePod")
        show(SURROUND, False)
        show(MICROPHONE, False)
        show(OUTPUT, on)
    except OSError as e:
        log.warning("the HomePod output was not %s: %s", "shown" if on else "hidden", e)


def release():
    """Leave the driver as its own installer did."""
    for part in PARTS:
        rename(part, part[2])
        show(part, True)
