"""Run locally, optionally through a preconfigured localhost BatchMode SSH login."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

from ros_environment import read_environment
from ssh_launch import target

assert target("agx=robot@boat:123") == ("agx", "robot@boat", "123")
assert target("mini=mini-pc") == ("mini", "mini-pc", None)
for bad in ("x=-oProxyCommand=bad", "a=user@host:0", "x=host;echo"):
    try:
        target(bad)
    except ValueError:
        continue
    raise AssertionError(bad)

env = dict(os.environ, ROSNET_KEY="", ROS_DOMAIN_ID="96", ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST",
           RMW_IMPLEMENTATION="rmw_cyclonedds_cpp")
for key in ("ROS_LOCALHOST_ONLY", "ROS_STATIC_PEERS", "CYCLONEDDS_URI"):
    env.pop(key, None)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]


def wait_for(check):
    deadline = time.monotonic() + 18
    state = None
    while time.monotonic() < deadline:
        time.sleep(0.25)
        try:
            with urlopen(f"http://127.0.0.1:{port}/state", timeout=2) as response:
                raw = response.read()
        except OSError:
            continue
        assert b"private-test-value" not in raw
        state = json.loads(raw)
        if check(state):
            return state
    raise AssertionError([(s["name"], s.get("launch_error")) for s in state["shells"]] if state else "no server")


source = subprocess.Popen([sys.executable, "-c",
    'import rclpy,sys; rclpy.init(); node=rclpy.create_node("source_test"); print("ready",flush=True); sys.stdin.read()'],
    env=dict(env, PRIVATE_TEST="private-test-value"), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
dashboard = None
try:
    assert source.stdout.readline().strip() == b"ready"
    assert read_environment(Path(f"/proc/{source.pid}"), {"ROS_DOMAIN_ID"}) == {"ROS_DOMAIN_ID": "96"}
    launch = ["--local", f"source:{source.pid}"]
    if "--localhost-ssh" in sys.argv:
        launch += ["--ssh", f"remote=127.0.0.1:{source.pid}"]
    dashboard = subprocess.Popen([sys.executable, "-B", "monitor.py", "dashboard", *launch,
                                  "--port", str(port)], env=dict(env, ROS_DOMAIN_ID="97"))
    state = wait_for(lambda s: all(d["online"] and not d["error"] for d in s["shells"]) and
                     all(x[2] == "OK" and x[3][3] == "RX" for x in s["links"]))
    for d in state["shells"]:
        assert d["domain"] == "96" and d["source_pid"] == str(source.pid)
        assert d["rmw"] == "rmw_cyclonedds_cpp"
        assert d["transport"] == ("SSH" if d["name"] == "remote" else "local")
    source.stdin.close()
    source.wait(timeout=5)
    wait_for(lambda s: all(not d["online"] for d in s["shells"]))
    print("PASS environment selection, reporting and source exit", launch)
finally:
    if dashboard and dashboard.poll() is None:
        dashboard.send_signal(signal.SIGINT)
        dashboard.wait(timeout=8)
    if source.poll() is None:
        source.kill()
        source.wait()
