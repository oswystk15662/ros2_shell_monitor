"""Run a local or SSH probe with a private, line-oriented status channel."""
import json
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import time


def target(value):
    match = re.fullmatch(r"([A-Za-z0-9_]{1,24})=((?:[\w.][\w.-]*@)?[\w][\w.-]*)(?::([1-9][0-9]*))?", value, re.ASCII)
    if not match:
        raise ValueError("expected name=[user@]host[:PID]")
    return match.groups()


def manage(name, host, pid, keys, handle, failure, stop, ssh_init=None):
    root = Path(__file__).parent
    bootstrap = (root / "ros_environment.py").read_text()
    source = json.dumps((root / "monitor.py").read_text()).encode() + b"\n"
    if host and ssh_init:
        pid = "shell"
    args = ["-Bu", "-c", bootstrap, name, pid or "", ",".join(keys)]
    if host:
        remote = shlex.join(["/usr/bin/python3", *args])
        if ssh_init:
            remote = shlex.join(["bash", "-ec", ssh_init + '\nexec "$@"', "rosnet",
                                 "/usr/bin/python3", *args])
        command = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                   "-oConnectTimeout=6", "-oServerAliveInterval=5", "-oServerAliveCountMax=2",
                   "-oClearAllForwardings=yes", "-oForwardAgent=no", "-x", host, remote]
    else:
        command = [sys.executable, *args]
    while not stop.is_set():
        error = "SSH / ROS 起動失敗。Ground のログを確認" if host else "ローカル probe 停止"
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    deadline = time.monotonic() + 15
                    while not stop.is_set():
                        if not select.select([proc.stdout], [], [], 0.25)[0]:
                            if time.monotonic() > deadline:
                                error = "probe timeout"
                                break
                            continue
                        line = proc.stdout.readline(131073)
                        if not line or len(line) > 131072:
                            break
                        if line == b"ROSNET_READY\n":
                            proc.stdin.write(source)
                            proc.stdin.flush()
                            continue
                        if line.startswith(b"ROSNET_ERROR "):
                            error = line.decode(errors="replace").strip()[:400]
                            break
                        if not line.startswith(b"ROSNET "):
                            continue
                        response = handle(name, json.loads(line[7:]))
                        proc.stdin.write(json.dumps(response).encode() + b"\n")
                        proc.stdin.flush()
                        deadline = time.monotonic() + 15
                finally:
                    try:
                        proc.stdin.close()
                    except BrokenPipeError:
                        pass
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            error = type(exc).__name__
        if not stop.is_set():
            failure(name, error)
            stop.wait(5)
