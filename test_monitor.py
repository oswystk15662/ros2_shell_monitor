"""Integration test on localhost using real ROS participants."""
import json
import os
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

from monitor import diagnose

a = dict(name="a", online=True, domain="81", error="", publishers=[], rx=["b"])
b = dict(name="b", online=True, domain="81", error="", publishers=["a"], rx=[])
assert diagnose(a, b) == "NO RX"
assert diagnose(b, a) == "OK"
assert diagnose(a, dict(b, publishers=[])) == "NO DISCOVERY"

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = str(sock.getsockname()[1])
processes = []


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
            print("PASS", status, flush=True)
            return data["shells"]
    raise AssertionError(data["links"])


try:
    start("dashboard", "ground", "agx")
    start("probe", "ground", "--peer", "127.0.0.1")
    agx = start("probe", "agx")
    ground, _ = expect("OK")
    assert ground["routes"]["127.0.0.1"]["dev"] == "lo"
    assert any("255.0.0.0" in line for line in ground["addresses"])
    agx.terminate()
    agx.wait(timeout=5)
    assert not expect("UNKNOWN")[1]["online"]
    agx = start("probe", "agx", domain="82")
    expect("DOMAIN")
    agx.terminate()
    agx.wait(timeout=5)
    start("probe", "agx")
    expect("OK")
finally:
    for proc in processes:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
