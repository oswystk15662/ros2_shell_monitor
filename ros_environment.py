"""Linux probe bootstrap. Runs on the target before importing ROS."""
import os
from pathlib import Path
import sys

RUNTIME = {"AMENT_PREFIX_PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "ROS_VERSION",
           "ROS_PYTHON_VERSION", "ROS_NAMESPACE", "ROS_SECURITY_ENABLE",
           "ROS_SECURITY_STRATEGY", "ROS_SECURITY_KEYSTORE", "ROS_SECURITY_ENCLAVE_OVERRIDE",
           "ZENOH_SESSION_CONFIG_URI", "ZENOH_CONFIG_OVERRIDE", "RMW_ZENOH_CONFIG_URI"}


def read_environment(process, allowed):
    if process.stat().st_uid != os.geteuid():
        raise PermissionError("different uid")
    with (process / "maps").open("rb") as maps:
        if not any(b"/librcl.so" in line for line in maps):
            return None
    selected = {}
    for item in (process / "environ").read_bytes().split(b"\0"):
        key, _, value = item.partition(b"=")
        if key == b"ROSNET_MANAGED":
            return None
        if os.fsdecode(key) in allowed:
            selected[os.fsdecode(key)] = os.fsdecode(value)
    return selected


def choose(pid, allowed):
    candidates = {}
    for process in ([Path("/proc") / pid] if pid else Path("/proc").glob("[0-9]*")):
        try:
            env = read_environment(process, allowed)
            if env is not None:
                candidates[int(process.name)] = env
        except OSError:
            continue
    if not candidates:
        raise ValueError("no readable same-user ROS 2 process (librcl.so)")
    if len({tuple(sorted(env.items())) for env in candidates.values()}) > 1:
        raise ValueError("specify :PID from " + ", ".join(map(str, sorted(candidates)[:30])))
    return min(candidates)


def launch():
    name, pid, keys = sys.argv[1:]
    allowed = set(keys.split(",")) | RUNTIME
    env = os.environ.copy()
    if pid != "shell":
        selected = choose(pid, allowed)
        fd = os.pidfd_open(selected)
        process = Path("/proc") / str(selected)
        values = read_environment(process, allowed)
        if values is None:
            raise ValueError("target exited")
        for key in allowed:
            env.pop(key, None)
        env.update(values)
        os.chdir(process / "cwd")
        os.set_inheritable(fd, True)
        env.update(ROSNET_PID=str(selected), ROSNET_PIDFD=str(fd))
    env["ROSNET_MANAGED"] = "1"
    env.pop("ROSNET_KEY", None)
    # Start a new interpreter so its loader sees the selected ROS library paths.
    loader = "import sys,json;print('ROSNET_READY');exec(json.loads(sys.stdin.readline()))"
    os.execve(sys.executable, [sys.executable, "-Bu", "-c", loader, "probe", name, "--stdio"], env)


if __name__ == "__main__":
    try:
        launch()
    except (OSError, ValueError) as exc:
        print("ROSNET_ERROR " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
        sys.exit(1)
