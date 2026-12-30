"""Integration test on localhost using real ROS participants."""
import json
import os
import socket
import sqlite3
import tempfile
import subprocess
import sys
import time
from urllib.request import urlopen

from monitor import advice, diagnose, layers, gap_percent

a = dict(name="a", online=True, domain="81", error="", publishers=[], rx=["b"])
b = dict(name="b", online=True, domain="81", error="", publishers=["a"], rx=[])
assert diagnose(a, b) == "NO RX"
assert diagnose(b, a) == "OK"
assert diagnose(a, dict(b, publishers=[])) == "NO DISCOVERY"

assert layers(a, b) == ["?"] * 4 + ["FOUND", "NO RX"]
assert layers(b, a)[4:] == ["NOT FOUND", "RX"]
assert layers(a, dict(b, online=False)) == ["?"] * 6
remote = dict(b, ips=["192.0.2.1"], port=45000, udp=[])
local = dict(a, routes={"192.0.2.1": None}, token="test")
assert diagnose(local, remote) == "NO DISCOVERY"  # Same name, different instance.
assert layers(local, remote)[:4] == ["?", "?", "NO ROUTE", "NO RX"]
local["paths"] = {"192.0.2.1": ["UP", "STALE", "eth0"]}
assert layers(local, remote)[:3] == ["UP", "STALE", "eth0"]

assert gap_percent([1, 3, 4]) == 25
assert gap_percent([1, 3, 2, 3]) == 0
assert "LOCALHOST" in advice(dict(a,host="a",env={"ROS_LOCALHOST_ONLY":"1"}),
                             dict(b,host="b",env={}), "NO DISCOVERY", ["?"]*6)

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = str(sock.getsockname()[1])
processes = []
tmp = tempfile.TemporaryDirectory()
history = tmp.name + "/events.sqlite"


def start(*args, domain="81"):
    env = dict(os.environ, ROS_DOMAIN_ID=domain, ROSNET_KEY="",
               RMW_IMPLEMENTATION="rmw_cyclonedds_cpp", ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST")
    for name in ("ROS_LOCALHOST_ONLY", "ROS_STATIC_PEERS", "CYCLONEDDS_URI"):
        env.pop(name, None)
    p = subprocess.Popen([sys.executable, "monitor.py", *args, "--port", port], env=env)
    processes.append(p)
    return p


def expect(status):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        time.sleep(0.3)
        with urlopen(f"http://127.0.0.1:{port}/state", timeout=2) as response:
            data = json.load(response)
        if [link[2] for link in data["links"]] == [status, status]:
            if status == "UNKNOWN":
                assert all(link[3] == ["?"] * 6 for link in data["links"])
            else:
                if any(link[3][3] != "RX" for link in data["links"]):
                    continue
                for link in data["links"]:
                    assert link[3][:3] == ["N/A", "N/A", "lo"]
                    assert link[3][5] == ("RX" if status == "OK" else "NO RX")
            if status == "OK" and any(x[6].get("rtt") is None or x[6].get("loss") is None for x in data["links"]):
                continue
            if status == "DOMAIN":
                assert all("Domain" in x[5] for x in data["links"])
            assert data["deco"]["demo"]
            print("PASS", status, flush=True)
            return data["shells"]
    raise AssertionError(data["links"])


try:
    start("dashboard", "ground", "agx", "--history", history, "--deco-demo")
    start("probe", "ground", "--peer", "127.0.0.1")
    agx = start("probe", "agx", "--peer", "127.0.0.1")
    ground, _ = expect("OK")
    assert ground["routes"]["127.0.0.1"]["dev"] == "lo"
    assert any("255.0.0.0" in line for line in ground["addresses"])
    agx.terminate()
    agx.wait(timeout=5)
    assert not expect("UNKNOWN")[1]["online"]
    agx = start("probe", "agx", "--peer", "127.0.0.1", domain="82")
    expect("DOMAIN")
    agx.terminate()
    agx.wait(timeout=5)
    start("probe", "agx", "--peer", "127.0.0.1")
    expect("OK")
    with sqlite3.connect(history) as db:
        assert db.execute("SELECT count(*) FROM rosnet_events WHERE message LIKE '%DOMAIN%'").fetchone()[0] >= 2
    db.close()
finally:
    for proc in reversed(processes):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
    tmp.cleanup()
