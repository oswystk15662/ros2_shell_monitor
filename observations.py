"""Optional dashboard-side observations, independent of the ROS probes."""
from collections import Counter
import os
import re
import subprocess
import threading
import time


def deco_snapshot(client):
    devices = client.get_device_list()
    clients = client.get_client_list()
    result = dict(
        devices=[dict(name=d.custom_nickname or d.nickname or d.device_model,
                      model=d.device_model, ip=d.device_ip, mac=d.mac.replace("-", ":").upper(), role=d.role,
                      firmware=d.software_ver, status=d.group_status,
                      signal=[d.signal_level.band2_4, d.signal_level.band5, d.signal_level.band6])
                 for d in devices],
        clients=[dict(ip=c.ip, via=c.access_host.replace("-", ":").upper(), type=c.connection_type, online=c.online)
                 for c in clients if c.ip],
    )
    try:
        perf = client.get_performance()
        result.update(cpu=round(100 * perf.cpu_usage), memory=round(100 * perf.mem_usage))
    except Exception:
        # Some firmware exposes the mesh inventory without performance data.
        result["performance"] = "unavailable"
    return result


def poll_deco(host, password, state, stop):
    from tplink_deco_api import DecoClient

    try:
        with DecoClient(str(host), "admin", password, timeout=5) as client:
            while not stop.is_set():
                state["deco"] = dict(deco_snapshot(client), at=time.strftime("%T"))
                stop.wait(60)
    except Exception as exc:
        # Never forward SDK exception text or automatically retry a failed login.
        state["deco"] = {"error": type(exc).__name__}


def rtps(source, offline, state, stop):
    mode = ["-r", str(source)] if offline else ["-i", str(source), "-p"]
    cmd = ["tcpdump", "-nn", "-l", "-tt", "-q", *mode, "ip and udp[8:4]=0x52545053"]
    meta = dict(source=str(source) if not offline else source.name, offline=offline)
    counts = Counter()
    total = size = 0
    state["rtps"] = dict(meta, packets=0)
    try:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, LC_ALL="C")) as proc:
            def close():
                stop.wait()
                if proc.poll() is None:
                    proc.terminate()

            threading.Thread(target=close, daemon=True).start()
            for line in proc.stdout:
                m = re.match(r"([0-9.]+) (?:\S+\s+(?:In|Out|B|M|P)\s+)?IP ([0-9.]+) > ([0-9.]+): UDP, length ([0-9]+)", line)
                if not m:
                    continue
                stamp, src, dst, length = m.groups()
                total += 1
                size += int(length)
                flow = src.rsplit(".", 1)
                key = ":".join(flow) + " → " + ":".join(dst.rsplit(".", 1))
                counts[key if key in counts or len(counts) < 512 else "その他"] += 1
                if not offline:
                    state["rtps"] = dict(meta, packets=total, bytes=size, flows=counts.most_common(8),
                                         last=time.strftime("%T", time.localtime(float(stamp))))
            if proc.wait() or not offline:
                state["rtps"] = dict(meta, error="tcpdump の権限・入力・ログを確認")
            else:
                state["rtps"] = dict(meta, packets=total, bytes=size, flows=counts.most_common(8),
                                     last=time.strftime("%T", time.localtime(float(stamp))) if total else "—")
    except (OSError, ValueError) as exc:
        state["rtps"] = dict(meta, error=type(exc).__name__)
