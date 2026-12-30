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
import socket
import subprocess
import sys
import threading
import time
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
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1" if args.server.is_loopback else "0.0.0.0", 0))
    udp.setblocking(False)
    info.update(port=udp.getsockname()[1], token=secrets.token_hex(16))
    stop = threading.Event()
    url = f"http://{args.server}:{args.port}/report"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send():
        online = None
        received = {}
        while not stop.is_set():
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
            request = urllib.request.Request(url, json.dumps(snapshot).encode(),
                                             {"Content-Type": "application/json", "X-Key": KEY})
            try:
                with opener.open(request, timeout=1) as response:
                    targets = json.load(response)
                for ip, port in targets:
                    if ip in snapshot["routes"] and type(port) is int and 1024 <= port <= 65535:
                        try:
                            udp.sendto(("rosnet:" + info["token"]).encode(), (ip, port))
                        except OSError:
                            pass
                if not online:
                    print(f"{args.name} reporting to {url}", flush=True)
                online = True
            except (OSError, ValueError, TypeError) as exc:
                if online is not False:
                    print(exc, file=sys.stderr)
                online = False
            stop.wait(1)

    threading.Thread(target=send, daemon=True).start()
    seen = {}
    try:
        rclpy.init(args=[])
        identity = args.name + "_" + info["token"]
        node = rclpy.create_node("shell_probe_" + identity)
        pub = node.create_publisher(String, TOPIC, qos_profile_sensor_data)
        info.update(domain=str(node.context.get_domain_id()), rmw=get_rmw_implementation_identifier(),
                    tick=time.monotonic(), error="")

        def receive(msg):
            if msg.data != identity and re.fullmatch(r"[A-Za-z0-9_]{1,24}_[0-9a-f]{32}", msg.data):
                seen[msg.data] = time.monotonic()

        node.create_subscription(String, TOPIC, receive, qos_profile_sensor_data)

        def tick():
            pub.publish(String(data=identity))
            now = time.monotonic()
            for peer in list(seen):
                if now - seen[peer] >= 2.5:
                    del seen[peer]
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
        info["error"] = str(exc)[:500] or type(exc).__name__
        print(info["error"], file=sys.stderr)
        stop.wait()
    finally:
        stop.set()
        rclpy.try_shutdown()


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
            now = time.monotonic()
            shells = [dict(d, online=now - d.get("stamp", -TIMEOUT) < TIMEOUT)
                      for d in reports.values()]
            links = []
            for a in shells:
                for b in shells:
                    if a is b:
                        continue
                    pair = (a["name"], b["name"])
                    status = diagnose(a, b)
                    links.append([*pair, status, layers(a, b), destination(a, b)])
                    if last.get(pair) != status:
                        events.appendleft(f"{time.strftime('%T')}  {pair[0]} → {pair[1]}  {status}")
                        last[pair] = status
            data = json.dumps(dict(shells=shells, links=links, events=list(events))).encode()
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
            if not isinstance(d, dict) or d.get("name") not in reports:
                raise ValueError
            if not all(isinstance(d.get(k), str) for k in ("error", "domain", "rmw", "host")):
                raise ValueError
            if not all(isinstance(d.get(k), list) for k in ("rx", "publishers", "addresses")):
                raise ValueError
            if not isinstance(d.get("env"), dict) or not isinstance(d.get("routes"), dict):
                raise ValueError
            if not all(isinstance(d.get(k, []), list) for k in ("ips", "udp")):
                raise ValueError
            if "token" in d and not re.fullmatch("[0-9a-f]{32}", d["token"]):
                raise ValueError
            if "port" in d and (type(d["port"]) is not int or not 1024 <= d["port"] <= 65535):
                raise ValueError
            if not isinstance(d.get("paths", {}), dict) or not all(
                    isinstance(path, list) and len(path) == 3 and all(isinstance(v, str) for v in path)
                    for path in d.get("paths", {}).values()):
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            return self.send_error(400)
        with lock:
            reports[d["name"]] = dict(d, stamp=time.monotonic(), ip=self.client_address[0])
            targets = []
            for peer in reports.values():
                if peer["name"] == d["name"] or not peer.get("port"):
                    continue
                ip = destination(reports[d["name"]], peer)
                if ip and time.monotonic() - peer["stamp"] < TIMEOUT:
                    targets.append((ip, peer["port"]))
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
    agent.add_argument("--server", type=ipaddress.IPv4Address, default="127.0.0.1")
    agent.add_argument("--peer", type=ipaddress.IPv4Address, action="append", default=[])
    board = modes.add_parser("dashboard")
    board.add_argument("names", nargs="+", type=label)
    board.add_argument("--bind", type=ipaddress.IPv4Address, default="127.0.0.1")
    for mode in (agent, board):
        mode.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    try:
        if args.mode == "probe":
            probe(args)
        else:
            if not args.bind.is_loopback and not KEY:
                parser.error("set ROSNET_KEY before binding to LAN")
            reports = {name: dict(name=name) for name in args.names}
            lock = threading.Lock()
            last = {}
            events = deque(maxlen=40)
            with ThreadingHTTPServer((str(args.bind), args.port), Handler) as server:
                print(f"http://{args.bind}:{args.port}/", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        pass
