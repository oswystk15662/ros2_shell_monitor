"""ROS 2 shell monitor. Only the probe requires ROS."""
import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

PORT = 8765
TOPIC = "/ros2_shell_monitor/probe"
TIMEOUT = 4
NAME = re.compile("[A-Za-z0-9_]{1,24}")
KEY = os.getenv("ROSNET_KEY", "")
ENV = """ROS_DISTRO ROS_DOMAIN_ID RMW_IMPLEMENTATION ROS_AUTOMATIC_DISCOVERY_RANGE
ROS_STATIC_PEERS ROS_LOCALHOST_ONLY CYCLONEDDS_URI FASTDDS_DEFAULT_PROFILES_FILE
FASTRTPS_DEFAULT_PROFILES_FILE ROS_DISCOVERY_SERVER RMW_FASTRTPS_USE_QOS_FROM_XML""".split()


def carrier(dev):
    if not Path("/sys/class/net", dev, "device").exists():
        return "N/A"
    try:
        output = subprocess.check_output(["ethtool", dev], text=True, timeout=0.5,
                                         env=dict(os.environ, LC_ALL="C"), stderr=subprocess.DEVNULL)
        match = re.search(r"Link detected: (yes|no)", output)
        if match:
            return "UP" if match[1] == "yes" else "DOWN"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return {"0": "DOWN", "1": "UP"}.get(Path("/sys/class/net", dev, "carrier").read_text().strip(), "?")
    except OSError:
        return "?"


def network(peers):
    def ip(*args):
        try:
            return json.loads(subprocess.check_output(
                ["ip", "-j", "-4", *args], timeout=1, stderr=subprocess.DEVNULL))
        except (OSError, subprocess.SubprocessError, ValueError):
            return []

    addresses = []
    ips = []
    noarp = set()
    for link in ip("addr"):
        if "NOARP" in link["flags"]:
            noarp.add(link["ifname"])
        for addr in link["addr_info"]:
            ips.append(addr["local"])
            interface = ipaddress.IPv4Interface(f"{addr['local']}/{addr['prefixlen']}")
            addresses.append(f"{link['ifname']} {link['operstate']}  {interface}  {interface.netmask}")
    routes = {}
    paths = {}
    neighbours = {(n["dev"], n["dst"]): n.get("state", ["?"])[0] for n in ip("neigh")}
    for peer in peers:
        result = ip("route", "get", str(peer))
        routes[str(peer)] = result[0] if result else None
        if result and "dev" in result[0]:
            route = result[0]
            dev = route["dev"]
            hop = route.get("gateway", str(peer))
            neighbour = "N/A" if dev == "lo" or dev in noarp else neighbours.get((dev, hop), "?")
            paths[str(peer)] = [carrier(dev), neighbour, dev]
    return dict(ips=ips, paths=paths, addresses=addresses, routes=routes, table=ip("route", "show", "table", "main"),
                rules=ip("rule"))


def probe(args):
    if args.stdio:
        channel = os.fdopen(os.dup(1), "w", buffering=1)
        os.dup2(2, 1)
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.qos import qos_profile_sensor_data
    from rclpy.utilities import get_rmw_implementation_identifier
    from std_msgs.msg import String

    env = {k: os.getenv(k, "") for k in ENV}
    if "<" in env["CYCLONEDDS_URI"] or "data:" in env["CYCLONEDDS_URI"]:
        env["CYCLONEDDS_URI"] = "(inline XML hidden)"
    info = dict(name=args.name, host=socket.gethostname(), pid=os.getpid(),
                shell=os.getppid(), pane=os.getenv("ZELLIJ_PANE_ID"), env=env,
                domain=env["ROS_DOMAIN_ID"] or "0", rmw=env["RMW_IMPLEMENTATION"] or "default",
                rx=[], publishers=[], error="ROS starting")
    if args.stdio:
        info["source_pid"] = os.getenv("ROSNET_PID")
        connection = os.getenv("SSH_CONNECTION", "").split()
        if len(connection) == 4:
            info["ssh_client"], info["ssh_server"] = connection[0], connection[2]
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1" if args.server.is_loopback and not args.stdio else "0.0.0.0", 0))
    udp.setblocking(False)
    info.update(port=udp.getsockname()[1], token=secrets.token_hex(16))
    stop = threading.Event()
    url = f"http://{args.server}:{args.port}/report"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send():
        online = None
        received = {}
        while not stop.is_set():
            if args.stdio and "ROSNET_PIDFD" in os.environ:
                if select.select([int(os.environ["ROSNET_PIDFD"])], [], [], 0)[0]:
                    os._exit(0)
            info.update(network(args.peer))
            now = time.monotonic()
            received = {k: t for k, t in received.items() if now - t < 3}
            for _ in range(256):
                try:
                    packet = udp.recv(64)
                except BlockingIOError:
                    break
                if re.fullmatch(rb"rosnet:[0-9a-f]{32}", packet):
                    received[packet[7:].decode()] = now
            snapshot = dict(info, udp=list(received))
            if not snapshot["error"] and time.monotonic() - snapshot.pop("tick", 0) > TIMEOUT:
                snapshot["error"] = "ROS timer stalled"
            try:
                if args.stdio:
                    channel.write("ROSNET " + json.dumps(snapshot) + "\n")
                    if not select.select([sys.stdin], [], [], 15)[0]:
                        os._exit(0)
                    line = sys.stdin.readline()
                    if not line:
                        os._exit(0)
                    targets, args.peer = json.loads(line)
                else:
                    request = urllib.request.Request(url, json.dumps(snapshot).encode(),
                                                     {"Content-Type": "application/json", "X-Key": KEY})
                    with opener.open(request, timeout=1) as response:
                        targets = json.load(response)
                for ip, port in targets:
                    if ip in snapshot["routes"] and type(port) is int and 1024 <= port <= 65535:
                        try:
                            udp.sendto(("rosnet:" + info["token"]).encode(), (ip, port))
                        except OSError:
                            pass
                if not online and not args.stdio:
                    print(f"{args.name} reporting to {url}", flush=True)
                online = True
            except (OSError, ValueError, TypeError) as exc:
                if args.stdio:
                    os._exit(1)
                if online is not False:
                    print(exc, file=sys.stderr)
                online = False
            stop.wait(1)

    threading.Thread(target=send, daemon=True).start()
    seen = {}
    sent = {}
    samples = {}
    echoes = {}
    seq = 0
    try:
        rclpy.init(args=[])
        identity = args.name + "_" + info["token"]
        node = rclpy.create_node("shell_probe_" + identity)
        pub = node.create_publisher(String, TOPIC, qos_profile_sensor_data)
        info.update(domain=str(node.context.get_domain_id()), rmw=get_rmw_implementation_identifier(),
                    tick=time.monotonic(), error="")

        def receive(msg):
            parts = msg.data.split(":")
            if len(parts) not in (2, 3) or not re.fullmatch(r"[0-9]{1,15}", parts[1]):
                return
            peer, number = parts[0], int(parts[1])
            if peer == identity or not re.fullmatch(r"[A-Za-z0-9_]{1,24}_[0-9a-f]{32}", peer):
                return
            now = time.monotonic()
            if len(parts) == 3:
                if parts[2] == identity and number in sent:
                    echoes[peer] = (now, round(1000 * (now - sent[number]), 2))
                return
            pub.publish(String(data=f"{identity}:{number}:{peer}"))
            seen[peer] = now
            samples.setdefault(peer, deque(maxlen=60)).append(number)

        node.create_subscription(String, TOPIC, receive, qos_profile_sensor_data)

        def tick():
            nonlocal seq
            now = time.monotonic()
            seq += 1
            sent[seq] = now
            sent.pop(seq - 5, None)
            pub.publish(String(data=f"{identity}:{seq}"))
            for peer in list(seen):
                if now - seen[peer] >= 2.5:
                    del seen[peer], samples[peer]
            for peer in list(echoes):
                if now - echoes[peer][0] >= 2.5:
                    del echoes[peer]
            info.update(rtt={k: v[1] for k, v in echoes.items()},
                        loss={k: gap_percent(v) for k, v in samples.items() if len(v) >= 2})
            info.update(tick=now, rx=list(seen), publishers=[
                p.node_name.removeprefix("shell_probe_")
                for p in node.get_publishers_info_by_topic(TOPIC)
                if p.node_name.startswith("shell_probe_")],
                nodes=sorted(node.get_node_names())[:100],
                topics=sorted(t for t, _ in node.get_topic_names_and_types())[:100])

        node.create_timer(0.5, tick)
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    except Exception as exc:
        info["error"] = type(exc).__name__ if args.stdio else str(exc)[:500] or type(exc).__name__
        print(info["error"], file=sys.stderr)
        stop.wait()
    finally:
        stop.set()
        rclpy.try_shutdown()


def gap_percent(numbers):
    return round(100 * (1 - len(set(numbers)) / (max(numbers) - min(numbers) + 1)), 1)


def observed(a, b, field):
    identity = a["name"] + "_" + a["token"] if a.get("token") else a["name"]
    return identity in b[field]


def diagnose(a, b):
    if not a["online"] or not b["online"]:
        return "UNKNOWN"
    if a["error"] or b["error"]:
        return "ROS ERROR"
    if observed(a, b, "rx"):
        return "OK"
    if a["domain"] != b["domain"]:
        return "DOMAIN"
    if not observed(a, b, "publishers"):
        return "NO DISCOVERY"
    return "NO RX"


def destination(a, b):
    # Match only explicitly configured addresses owned by the receiving probe.
    for ip in a.get("routes", {}):
        if ip not in b.get("ips", []):
            continue
        if ip.startswith("127.") and (a.get("ip") != b.get("ip") or a.get("host") != b.get("host")):
            continue
        return ip


def layers(a, b):
    values = ["?"] * 6
    if not a["online"] or not b["online"]:
        return values
    ip = destination(a, b)
    if ip:
        values[:3] = a.get("paths", {}).get(ip, ["?", "?", "NO ROUTE"])
        if a.get("token") and b.get("port"):
            values[3] = "RX" if a["token"] in b.get("udp", []) else "NO RX"
    if not a["error"] and not b["error"]:
        values[4] = "FOUND" if observed(a, b, "publishers") else "NOT FOUND"
        values[5] = "RX" if observed(a, b, "rx") else "NO RX"
    return values


def advice(a, b, status, path):
    if status == "UNKNOWN":
        return "状態報告なし " + ", ".join(d["name"] for d in (a, b) if not d["online"])
    hints = []
    if path[0] == "DOWN":
        hints.append("送信 NIC のリンクを確認")
    if path[1] == "FAILED":
        hints.append("次ホップの ARP 解決失敗")
    if path[2] == "NO ROUTE":
        hints.append("宛先への OS 経路を確認")
    if path[3] == "NO RX":
        hints.append("専用 UDP の宛先と受信ポートを確認")
    if status == "DOMAIN":
        hints.append(f"Domain {a['domain']} → {b['domain']} を揃える")
    elif status == "ROS ERROR":
        hints.append("probe の ROS 初期化とタイマーを確認")
    elif status == "NO RX":
        hints.append("探索済み。送信停止、DDS のデータ経路と QoS を確認")
    elif status == "NO DISCOVERY":
        for d in (a, b):
            env = d["env"]
            if env.get("ROS_AUTOMATIC_DISCOVERY_RANGE") == "OFF":
                hints.append(d["name"] + " で自動探索 OFF")
            elif a["host"] != b["host"] and (env.get("ROS_LOCALHOST_ONLY") == "1" or
                    env.get("ROS_AUTOMATIC_DISCOVERY_RANGE") == "LOCALHOST"):
                hints.append(d["name"] + " の LOCALHOST 設定と静的 peer を確認")
        if path[3] == "RX":
            hints.append("UDP 受信あり。DDS の NIC、探索範囲、マルチキャストを確認")
        else:
            hints.append("探索用の NIC と静的 peer を確認")
    return " ／ ".join(hints)


def snapshot():
    now = time.monotonic()
    shells = [dict(d, online=now - d.get("stamp", -TIMEOUT) < TIMEOUT) for d in reports.values()]
    links = []
    for a in shells:
        for b in shells:
            if a is b:
                continue
            status = diagnose(a, b)
            path = layers(a, b)
            quality = {}
            if status == "OK":
                src = a["name"] + "_" + a.get("token", "")
                dst = b["name"] + "_" + b.get("token", "")
                quality = dict(rtt=a.get("rtt", {}).get(dst), loss=b.get("loss", {}).get(src))
            links.append([a["name"], b["name"], status, path, destination(a, b),
                          advice(a, b, status, path), quality])
    return shells, links


def collect_events(db):
    _, links = snapshot()
    changed = []
    for src, dst, status, path, *_ in links:
        pair = (src, dst)
        if last.get(pair) != (status, path):
            msg = f"{time.strftime('%Y-%m-%d %T')}  {src} → {dst}  {status}  {' / '.join(path)}"
            events.appendleft(msg)
            changed.append((msg,))
            last[pair] = (status, path)
    if changed and db:
        with db:
            db.executemany("INSERT INTO rosnet_events(message) VALUES (?)", changed)
            db.execute("DELETE FROM rosnet_events WHERE rowid <= (SELECT max(rowid) - 10000 FROM rosnet_events)")


class Dashboard(ThreadingHTTPServer):
    def service_actions(self):
        with lock:
            try:
                collect_events(self.history)
            except sqlite3.Error as exc:
                observations["history_error"] = str(exc)
                self.history.close()
                self.history = None


def record(d, address):
    if not isinstance(d, dict) or d.get("name") not in reports:
        raise ValueError
    if not all(isinstance(d.get(k), str) for k in ("error", "domain", "rmw", "host")):
        raise ValueError
    if not all(isinstance(d.get(k), list) for k in ("rx", "publishers", "addresses")):
        raise ValueError
    if not isinstance(d.get("env"), dict) or not isinstance(d.get("routes"), dict):
        raise ValueError
    if not all(isinstance(d.get(k, []), list) for k in ("ips", "udp", "nodes", "topics")):
        raise ValueError
    if not all(isinstance(v, str) for v in d["addresses"]):
        raise ValueError
    for field in ("loss", "rtt"):
        if not isinstance(d.get(field, {}), dict) or not all(
                type(v) in (int, float) and 0 <= v <= 10000 for v in d.get(field, {}).values()):
            raise ValueError
    if "token" in d and not re.fullmatch("[0-9a-f]{32}", d["token"]):
        raise ValueError
    if "port" in d and (type(d["port"]) is not int or not 1024 <= d["port"] <= 65535):
        raise ValueError
    if not isinstance(d.get("paths", {}), dict) or not all(
            isinstance(path, list) and len(path) == 3 and all(isinstance(v, str) for v in path)
            for path in d.get("paths", {}).values()):
        raise ValueError
    with lock:
        reports[d["name"]] = dict(d, stamp=time.monotonic(), ip=address)
        targets = []
        for peer in reports.values():
            if peer["name"] == d["name"] or not peer.get("port"):
                continue
            ip = destination(reports[d["name"]], peer)
            if ip and time.monotonic() - peer["stamp"] < TIMEOUT:
                targets.append((ip, peer["port"]))
    return targets


def managed_report(name, d):
    if not isinstance(d, dict) or d.get("name") != name:
        raise ValueError
    remote = managed[name] is not None
    d["transport"] = "SSH" if remote else "local"
    if not remote:
        d.pop("ssh_client", None)
        d.pop("ssh_server", None)
    address = d.get("ssh_server") if remote else "127.0.0.1"
    targets = record(d, address)
    peers = set()
    with lock:
        for other, host in managed.items():
            if other == name:
                continue
            if other in probe_ips:
                peer = probe_ips[other]
                if peer not in reports[other].get("ips", []):
                    continue
            else:
                peer = reports[other].get("ssh_server") if host else d.get("ssh_client", "127.0.0.1")
            try:
                ip = ipaddress.IPv4Address(str(peer))
            except ValueError:
                continue
            if not ip.is_multicast and not ip.is_unspecified and int(ip) != 0xffffffff:
                peers.add(str(ip))
    return targets, sorted(peers)


def managed_failure(name, message):
    with lock:
        reports[name] = dict(name=name, launch_error=message)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            return self.reply(Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path != "/state":
            return self.send_error(404)
        if not self.authorized():
            return self.send_error(403)
        with lock:
            shells, links = snapshot()
            data = json.dumps(dict(shells=shells, links=links, events=list(events), **observations)).encode()
        self.reply(data, "application/json")

    def authorized(self):
        return secrets.compare_digest(self.headers.get("X-Key", "").encode(), KEY.encode())

    def do_POST(self):
        if self.path != "/report" or not self.authorized():
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 131072:
                raise ValueError
            d = json.loads(self.rfile.read(size))
            if not isinstance(d, dict) or d.get("name") in managed:
                raise ValueError
            targets = record(d, self.client_address[0])
        except (ValueError, TypeError, RecursionError):
            return self.send_error(400)
        self.reply(json.dumps(targets).encode(), "application/json")


def label(value):
    if not NAME.fullmatch(value):
        raise ValueError
    return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    agent = modes.add_parser("probe")
    agent.add_argument("name", type=label)
    agent.add_argument("--stdio", action="store_true", help=argparse.SUPPRESS)
    agent.add_argument("--server", type=ipaddress.IPv4Address, default="127.0.0.1")
    agent.add_argument("--peer", type=ipaddress.IPv4Address, action="append", default=[])
    board = modes.add_parser("dashboard")
    board.add_argument("names", nargs="*", type=label)
    board.add_argument("--local", metavar="NAME[:PID]", help="launch locally with shell or PID settings")
    board.add_argument("--ssh", action="append", default=[], metavar="NAME=[USER@]HOST[:PID]",
                       help="launch over SSH using a running ROS process (repeatable)")
    board.add_argument("--ssh-init", metavar="BASH",
                       help="run Bash setup on each SSH connection instead of inheriting a ROS PID")
    board.add_argument("--probe-ip", action="append", default=[], metavar="NAME=IP",
                       help="test this managed shell's IPv4 instead of its SSH address")
    listen = board.add_mutually_exclusive_group()
    listen.add_argument("--bind", type=ipaddress.IPv4Address, default="127.0.0.1")
    listen.add_argument("--quest", type=ipaddress.IPv4Address, metavar="LAN_IP",
                        help="bind to a LAN address and print a Quest panel QR code with access key")
    board.add_argument("--history", type=Path)
    mesh = board.add_mutually_exclusive_group()
    mesh.add_argument("--deco", type=ipaddress.IPv4Address)
    mesh.add_argument("--deco-demo", action="store_true")
    capture = board.add_mutually_exclusive_group()
    capture.add_argument("--rtps-file", type=Path)
    capture.add_argument("--rtps-interface")
    for mode in (agent, board):
        mode.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    try:
        if args.mode == "probe":
            probe(args)
        else:
            if args.quest:
                args.bind = args.quest
                if not args.bind.is_private or args.bind.is_loopback or args.bind.is_reserved or args.bind.is_unspecified:
                    parser.error("--quest requires a private LAN IPv4 address")
                if KEY and not re.fullmatch(r"[!-~]{1,128}", KEY):
                    parser.error("--quest expects a printable ASCII ROSNET_KEY without spaces (max 128)")
                KEY = KEY or secrets.token_hex(16)
            if not args.bind.is_loopback and not KEY:
                parser.error("set ROSNET_KEY before binding to LAN")
            managed = {}
            reports = {name: dict(name=name) for name in args.names}
            lock = threading.Lock()
            last = {}
            events = deque(maxlen=40)
            observations = {}
            stop = threading.Event()
            tasks = []
            if args.ssh_init is not None and (not args.ssh or not args.ssh_init.strip()):
                parser.error("--ssh-init requires --ssh and a nonempty setup")
            if args.ssh or args.local:
                from ssh_launch import manage, target
                try:
                    launches = [target(value) for value in args.ssh]
                    if args.ssh_init and any(pid for _, _, pid in launches):
                        parser.error("--ssh-init cannot be combined with an SSH PID")
                    if args.local:
                        name, _, pid = args.local.partition(":")
                        if ":" in args.local and not re.fullmatch("[1-9][0-9]*", pid):
                            raise ValueError("expected NAME[:PID]")
                        launches.append((label(name), None, pid or "shell"))
                except ValueError:
                    parser.error("use --local NAME[:PID] or --ssh NAME=[USER@]HOST[:PID]")
                for name, host, pid in launches:
                    if name in managed:
                        parser.error(f"duplicate managed name {name}")
                    reports.setdefault(name, dict(name=name))
                    managed[name] = host
                    tasks.append(threading.Thread(target=manage, daemon=True,
                        args=(name, host, pid, ENV, managed_report, managed_failure, stop, args.ssh_init)))
            probe_ips = {}
            for entry in args.probe_ip:
                name, _, address = entry.partition("=")
                try:
                    ip = ipaddress.IPv4Address(address)
                except ValueError:
                    parser.error("--probe-ip expects NAME=IPv4")
                if name not in managed or name in probe_ips or ip.is_multicast or ip.is_unspecified or int(ip) == 0xffffffff:
                    parser.error("--probe-ip requires a unique managed name and a unicast address")
                probe_ips[name] = str(ip)
            if not reports:
                parser.error("specify a shell name, --local or --ssh")
            if args.deco_demo:
                observations["deco"] = json.loads(Path(__file__).with_name("deco_demo.json").read_text())
            if args.deco:
                from getpass import getpass
                from observations import poll_deco
                try:
                    import tplink_deco_api
                except ImportError:
                    parser.error("install tplink-deco-api==1.2.2 for --deco")
                if not args.deco.is_private or args.deco.is_loopback or args.deco.is_unspecified:
                    parser.error("use the local Deco LAN address")
                print("Deco SDK does not verify server certificates. Use only on an isolated trusted LAN.", file=sys.stderr)
                password = getpass("Deco password: ")
                if not password:
                    parser.error("empty password")
                observations["deco"] = dict(pending=True)
                tasks.append(threading.Thread(target=poll_deco, args=(args.deco, password, observations, stop), daemon=True))
            if args.rtps_interface or args.rtps_file:
                from observations import rtps
                tasks.append(threading.Thread(target=rtps, args=(args.rtps_interface or args.rtps_file,
                                              bool(args.rtps_file), observations, stop), daemon=True))
            with Dashboard((str(args.bind), args.port), Handler) as server:
                server.history = None
                if args.history:
                    args.history.touch(mode=0o600, exist_ok=True)
                    server.history = sqlite3.connect(args.history)
                    server.history.execute("CREATE TABLE IF NOT EXISTS rosnet_events(message TEXT NOT NULL)")
                    events.extend(row[0] for row in server.history.execute(
                        "SELECT message FROM rosnet_events ORDER BY rowid DESC LIMIT 40"))
                for task in tasks:
                    task.start()
                url = f"http://{args.bind}:{server.server_port}/"
                print(url, flush=True)
                if args.quest:
                    print(f"Quest  {url}#panel", flush=True)
                    if not os.getenv("ROSNET_KEY"):
                        print("ROSNET_KEY", KEY, flush=True)
                    try:
                        # Isolate system OpenCV from the ROS shell's Python packages.
                        subprocess.run(["/usr/bin/python3", "-I", Path(__file__).with_name("quest_qr.py")],
                                       input=url + "#panel?key=" + urllib.parse.quote(KEY, safe=""),
                                       text=True, check=True, timeout=8, stderr=subprocess.DEVNULL)
                    except (OSError, subprocess.SubprocessError):
                        print("QRコードを生成できません。Questで上記のURLを開き、ROSNET_KEYを入力してください。", file=sys.stderr)
                try:
                    server.serve_forever()
                finally:
                    stop.set()
                    for task in tasks:
                        task.join(timeout=3)
                    if server.history:
                        server.history.close()
    except KeyboardInterrupt:
        pass
