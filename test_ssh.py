"""Run locally, optionally through a preconfigured localhost BatchMode SSH login."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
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

# Exercise the real bootstrap without requiring an SSH server or an AGX.
with tempfile.TemporaryDirectory() as tmp:
    ssh = Path(tmp) / 'ssh'
    ssh.write_text('#!/bin/bash\nexport SSH_CONNECTION="192.0.2.1 1234 127.0.0.1 22"\nexec bash -c "${!#}"\n')
    ssh.chmod(0o700)
    launch = ["--local", "ground", "--ssh", "agx=boat", "--port", str(port),
              "--ssh-init", "export ROS_DOMAIN_ID='96'",
              "--probe-ip", "ground=127.0.0.1", "--probe-ip", "agx=127.0.0.1"]
    dashboard = subprocess.Popen([sys.executable, "-B", "monitor.py", "dashboard", *launch],
                                 env=dict(env, PATH=tmp + os.pathsep + env["PATH"]))
    try:
        def ready(state):
            return len(state["links"]) == 2 and all(
                link[2] == "OK" and link[3][3] == "RX" and link[4] == "127.0.0.1"
                for link in state["links"])

        state = wait_for(ready)
        remote = next(s for s in state["shells"] if s["name"] == "agx")
        assert remote["source_pid"] is None and remote["domain"] == "96"
        assert remote["shell"] == dashboard.pid
        os.kill(remote["pid"], signal.SIGTERM)
        wait_for(lambda s: ready(s) and any(d["name"] == "agx" and d["pid"] != remote["pid"]
                                            for d in s["shells"]))
        print("PASS SSH setup, explicit LAN targets and recovery without a source PID")
    finally:
        dashboard.send_signal(signal.SIGINT)
        dashboard.wait(timeout=8)
