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


def network(peers):
    def ip(*args):
        try:
            return json.loads(subprocess.check_output(
                ["ip", "-j", "-4", *args], timeout=1, stderr=subprocess.DEVNULL))
        except (OSError, subprocess.SubprocessError, ValueError):
            return []

    addresses = []
    for link in ip("addr"):
        for addr in link["addr_info"]:
            interface = ipaddress.IPv4Interface(f"{addr['local']}/{addr['prefixlen']}")
            addresses.append(f"{link['ifname']} {link['operstate']}  {interface}  {interface.netmask}")
    routes = {}
    for peer in peers:
        result = ip("route", "get", str(peer))
        routes[str(peer)] = result[0] if result else None
    return dict(addresses=addresses, routes=routes, table=ip("route", "show", "table", "main"),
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
    stop = threading.Event()
    url = f"http://{args.server}:{args.port}/report"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send():
        online = None
        while not stop.is_set():
            info.update(network(args.peer))
            snapshot = info.copy()
            if not snapshot["error"] and time.monotonic() - snapshot.pop("tick", 0) > TIMEOUT:
                snapshot["error"] = "ROS timer stalled"
            request = urllib.request.Request(url, json.dumps(snapshot).encode(),
                                             {"Content-Type": "application/json", "X-Key": KEY})
            try:
                with opener.open(request, timeout=1) as response:
                    response.read()
                if not online:
                    print(f"{args.name} reporting to {url}", flush=True)
                online = True
            except OSError as exc:
                if online is not False:
                    print(exc, file=sys.stderr)
                online = False
            stop.wait(1)

    threading.Thread(target=send, daemon=True).start()
    seen = {}
    try:
        rclpy.init(args=[])
        node = rclpy.create_node("shell_probe_" + args.name)
        pub = node.create_publisher(String, TOPIC, qos_profile_sensor_data)
        info.update(domain=str(node.context.get_domain_id()), rmw=get_rmw_implementation_identifier(),
                    tick=time.monotonic(), error="")

        def receive(msg):
            if msg.data != args.name and NAME.fullmatch(msg.data):
                seen[msg.data] = time.monotonic()

        node.create_subscription(String, TOPIC, receive, qos_profile_sensor_data)

        def tick():
            pub.publish(String(data=args.name))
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


def diagnose(a, b):
    if not a["online"] or not b["online"]:
        return "UNKNOWN"
    if a["error"] or b["error"]:
        return "ROS ERROR"
    if a["name"] in b["rx"]:
        return "OK"
    if a["domain"] != b["domain"]:
        return "DOMAIN"
    if a["name"] not in b["publishers"]:
        return "NO DISCOVERY"
    return "NO RX"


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
                    links.append([*pair, status])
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
        except (ValueError, TypeError, RecursionError):
            return self.send_error(400)
        with lock:
            reports[d["name"]] = dict(d, stamp=time.monotonic(), ip=self.client_address[0])
        self.reply(b"ok", "text/plain")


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
