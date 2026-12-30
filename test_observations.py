"""Run with python3 -B test_observations.py. No network or privileges required."""
from pathlib import Path
import socket
import struct
import tempfile
import threading
from types import SimpleNamespace as Obj

from observations import deco_snapshot, rtps


class FakeDeco:
    def get_device_list(self):
        return [Obj(custom_nickname="Base", nickname="", device_ip="192.0.2.1",
                    mac="00:ab:22:33:44:55", role="gateway", device_model="BE25", software_ver="1",
                    group_status="online", signal_level=Obj(band2_4="1", band5="2", band6="0"))]

    def get_client_list(self):
        return [Obj(ip="192.0.2.2", access_host="00-AB-22-33-44-55", connection_type="wired", online=True)]

    def get_performance(self):
        return Obj(cpu_usage=0.2, mem_usage=0.5)


deco = deco_snapshot(FakeDeco())
assert deco["cpu"] == 20 and deco["memory"] == 50
assert deco["devices"][0]["mac"] == deco["clients"][0]["via"]

with tempfile.TemporaryDirectory() as root:
    path = Path(root) / "example.pcap"
    with path.open("wb") as f:
        f.write(struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 101))
        for magic in (b"RTPS", b"skip", b"RTPS"):
            ip = socket.inet_aton("127.0.0.1")
            packet = struct.pack("!BBHHHBBH4s4sHHHH", 69, 0, 48, 1, 0, 64, 17, 0,
                                 ip, ip, 7401, 7412, 28, 0) + magic + bytes(16)
            f.write(struct.pack("<IIII", 1, 0, len(packet), len(packet)) + packet)
    state = {}
    stop = threading.Event()
    rtps(path, True, state, stop)
    stop.set()
    assert state["rtps"]["packets"] == 2 and state["rtps"]["bytes"] == 40
    assert state["rtps"]["flows"] == [("127.0.0.1:7401 → 127.0.0.1:7412", 2)]
print("PASS Deco snapshot / RTPS filter")
