"""Finds HomePods on the network. The two halves of a stereo pair share a "tsid" and count as one target."""
import threading
from dataclasses import dataclass

from zeroconf import IPVersion, ServiceBrowser, Zeroconf

SERVICE = "_airplay._tcp.local."


@dataclass(frozen=True)
class Target:
    name: str
    members: tuple  # (address, speaker name, device id), the pair's leader first
    group: str | None = None  # tsid of a stereo pair

    @property
    def short(self):
        return self.name.removesuffix(" (stereo pair)")

    def __contains__(self, device_id):
        return any(m[2] == device_id for m in self.members)


def group(records):
    """records: {service name: (address, TXT dict)} -> targets."""
    sets = {}
    for service, (address, txt) in records.items():
        if not txt.get("model", "").startswith("AudioAccessory"):
            continue
        name = service.removesuffix("." + SERVICE)
        device = txt.get("deviceid", address)
        tsid = txt.get("tsid") or None
        sets.setdefault(tsid or device, []).append((txt.get("igl") != "1", device, address, name, tsid, txt.get("gpn")))
    targets = []
    for units in sets.values():
        units.sort()
        pair = len(units) == 2 and units[0][4]
        label = units[0][5] or units[0][3]
        targets.append(Target(f"{label} (stereo pair)" if pair else units[0][3],
                              tuple((u[2], u[3], u[1]) for u in (units if pair else units[:1])), units[0][4] if pair else None))
    return sorted(targets, key=lambda t: t.name)


class Finder:
    """Keeps watching, so a pair made or split in the Home app is noticed."""

    def __init__(self):
        self.records, self.lock = {}, threading.Lock()
        self.zc = Zeroconf(ip_version=IPVersion.V4Only)
        self.browser = ServiceBrowser(self.zc, SERVICE, self)

    def add_service(self, zc, kind, name):
        info = zc.get_service_info(kind, name, 3000)
        addresses = info and info.parsed_addresses(IPVersion.V4Only)
        if addresses:
            txt = {k.decode("utf-8", "replace"): (v or b"").decode("utf-8", "replace") for k, v in info.properties.items()}
            with self.lock:
                self.records[name] = (addresses[0], txt)

    update_service = add_service

    def remove_service(self, _zc, _kind, name):
        with self.lock:
            self.records.pop(name, None)

    def targets(self):
        with self.lock:
            return group(self.records)

    def close(self):
        self.zc.close()
