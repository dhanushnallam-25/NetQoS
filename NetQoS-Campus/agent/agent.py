"""NetQoS-Campus Windows telemetry agent and connection protocol analyzer.

Reads interface byte counters and the connection table through psutil.
No administrator rights, packet capture or Npcap are required.
"""

import argparse
import random
import socket
import sys
import time

import psutil
import requests

DEPARTMENTS = {
    "CSE": (10, "192.168.10.0/24"),
    "AI": (20, "192.168.20.0/24"),
    "ECE": (30, "192.168.30.0/24"),
}
PORT_PROTOCOLS = {443: "HTTPS", 80: "HTTP", 53: "DNS", 22: "SSH"}
PROTOCOLS = ("HTTPS", "HTTP", "DNS", "SSH", "OTHER")
IGNORED_STATES = {psutil.CONN_TIME_WAIT, psutil.CONN_CLOSE_WAIT, psutil.CONN_LISTEN}
IGNORED_NIC_PREFIXES = ("loopback", "vethernet")  # loopback and Hyper-V/WSL virtual switches

# Simulated profiles: (download Kbps, upload Kbps, burst chance, burst multiplier, connections)
PROFILES = {
    "CSE": (2200, 500, 0.04, 2.8, {"HTTPS": 24, "HTTP": 8, "DNS": 4, "SSH": 6, "OTHER": 8}),
    "AI": (3200, 900, 0.05, 2.2, {"HTTPS": 34, "HTTP": 3, "DNS": 3, "SSH": 4, "OTHER": 10}),
    "ECE": (900, 300, 0.02, 6.0, {"HTTPS": 12, "HTTP": 6, "DNS": 8, "SSH": 1, "OTHER": 16}),
}


def read_counters() -> tuple[int, int, int]:
    """Return (bytes_sent, bytes_recv, packets) summed over real network interfaces."""
    sent = received = packets = 0
    for name, io in psutil.net_io_counters(pernic=True).items():
        lowered = name.lower()
        if lowered == "lo" or lowered.startswith(IGNORED_NIC_PREFIXES):
            continue
        sent += io.bytes_sent
        received += io.bytes_recv
        packets += io.packets_sent + io.packets_recv
    return sent, received, packets


def classify_connections() -> dict:
    """Count active connections by remote port."""
    counts = dict.fromkeys(PROTOCOLS, 0)
    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError) as error:
        print(f"[warn] cannot read the connection table: {error}", file=sys.stderr)
        return counts
    for conn in connections:
        if not conn.raddr or conn.status in IGNORED_STATES:
            continue
        if conn.raddr.ip.startswith("127.") or conn.raddr.ip == "::1":
            continue
        counts[PORT_PROTOCOLS.get(conn.raddr.port, "OTHER")] += 1
    return counts


def local_ip(server_host: str) -> str:
    """IP of the interface used to reach the server (a UDP connect sends no packets)."""
    targets = [server_host] if server_host not in ("127.0.0.1", "localhost") else []
    for target in targets + ["8.8.8.8", "10.255.255.255"]:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 80))
                return sock.getsockname()[0]
        except OSError:
            continue
    return "127.0.0.1"


class RealSource:
    """Traffic measured from this machine's interface counters."""

    def __init__(self):
        self.previous = read_counters()
        self.previous_time = time.monotonic()

    def sample(self) -> dict:
        current, now = read_counters(), time.monotonic()
        elapsed = max(now - self.previous_time, 0.001)
        # Counters can go backwards when an adapter is disabled or reconnects.
        sent, received, packets = (max(c - p, 0) for c, p in zip(current, self.previous))
        self.previous, self.previous_time = current, now
        return {
            "upload_kbps": sent * 8 / 1000 / elapsed,
            "download_kbps": received * 8 / 1000 / elapsed,
            "sent_bytes": sent,
            "recv_bytes": received,
            "packet_count": packets,
            "protocols": classify_connections(),
        }


class SimulatedSource:
    """Department-flavoured synthetic traffic, so three agents can share one laptop."""

    def __init__(self, dept: str):
        self.down, self.up, self.burst_chance, self.burst_factor, self.connections = PROFILES[dept]
        self.level = 1.0
        self.burst_ticks = 0
        self.previous_time = time.monotonic()

    def sample(self) -> dict:
        now = time.monotonic()
        # Cap the gap so a suspended laptop does not invent minutes of traffic.
        elapsed = min(now - self.previous_time, 10.0)
        self.previous_time = now
        # Mean-reverting random walk with occasional multi-tick bursts.
        self.level += 0.25 * (1.0 - self.level) + random.gauss(0, 0.12)
        self.level = min(max(self.level, 0.35), 1.6)
        if self.burst_ticks == 0 and random.random() < self.burst_chance:
            self.burst_ticks = random.randint(3, 7)
        factor = self.level
        if self.burst_ticks:
            factor *= self.burst_factor
            self.burst_ticks -= 1
        download = self.down * factor * random.uniform(0.9, 1.1)
        upload = self.up * factor * random.uniform(0.85, 1.15)
        sent = int(upload * 1000 / 8 * elapsed)
        received = int(download * 1000 / 8 * elapsed)
        return {
            "upload_kbps": upload,
            "download_kbps": download,
            "sent_bytes": sent,
            "recv_bytes": received,
            "packet_count": (sent + received) // random.randint(750, 1100),
            "protocols": {name: max(0, round(base * random.uniform(0.7, 1.3)))
                          for name, base in self.connections.items()},
        }


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="NetQoS-Campus telemetry agent")
    parser.add_argument("--host", default="127.0.0.1", help="collector IP address or hostname")
    parser.add_argument("--port", type=int, default=8000, help="collector API port")
    parser.add_argument("--device", help="device name, e.g. CSE-Laptop (default: <dept>-Laptop)")
    parser.add_argument("--dept", default="CSE", type=str.upper, choices=list(DEPARTMENTS))
    parser.add_argument("--vlan", type=int, choices=[10, 20, 30], help="default: by department")
    parser.add_argument("--subnet", help="default: by department")
    parser.add_argument("--simulate", action="store_true", help="send synthetic department traffic")
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between samples")
    args = parser.parse_args(argv)
    default_vlan, default_subnet = DEPARTMENTS[args.dept]
    args.vlan = args.vlan or default_vlan
    args.subnet = args.subnet or default_subnet
    args.device = args.device or f"{args.dept}-Laptop"
    if not 0.5 <= args.interval <= 8:
        parser.error("--interval must be between 0.5 and 8 seconds (offline after 10 s)")
    return args


def run(args: argparse.Namespace) -> None:
    url = f"http://{args.host}:{args.port}/api/telemetry"
    source = SimulatedSource(args.dept) if args.simulate else RealSource()
    session = requests.Session()
    session.trust_env = False  # LAN traffic must not be routed through a system proxy
    total_sent = total_recv = 0
    epoch = None
    connected = None

    mode = "SIMULATED" if args.simulate else "REAL"
    print(f"{args.device} [{args.dept} | VLAN {args.vlan} | {args.subnet}] "
          f"on {socket.gethostname()} -> {url} ({mode} traffic). Ctrl+C to stop.", flush=True)

    next_tick = time.monotonic() + args.interval
    while True:
        time.sleep(max(next_tick - time.monotonic(), 0))
        next_tick = max(next_tick + args.interval, time.monotonic())
        try:
            sample = source.sample()
            total_sent += sample.pop("sent_bytes")
            total_recv += sample.pop("recv_bytes")
            payload = {
                "device_name": args.device,
                "department": args.dept,
                "vlan_id": args.vlan,
                "subnet": args.subnet,
                "ip_address": local_ip(args.host),
                "total_sent_mb": round(total_sent / 1_000_000, 3),
                "total_recv_mb": round(total_recv / 1_000_000, 3),
                **sample,
                "upload_kbps": round(sample["upload_kbps"], 2),
                "download_kbps": round(sample["download_kbps"], 2),
            }
            response = session.post(url, json=payload, timeout=3)
            response.raise_for_status()
            reply = response.json()
        except (requests.RequestException, ValueError, psutil.Error, OSError) as error:
            if connected is not False:
                print(f"[warn] send failed, will keep retrying: {error}", file=sys.stderr, flush=True)
            connected = False
            continue

        if connected is not True:
            print("[ok] connected to collector", flush=True)
            connected = True
        if epoch is not None and reply.get("reset_epoch") != epoch:
            total_sent = total_recv = 0
            print("[info] dashboard reset detected, totals cleared", flush=True)
        epoch = reply.get("reset_epoch")
        flag = "  ** QoS ALERT **" if reply.get("alerts") else ""
        print(f"down {payload['download_kbps']:>9,.1f} Kbps | up {payload['upload_kbps']:>9,.1f} Kbps | "
              f"connections {sum(payload['protocols'].values()):>3}{flag}", flush=True)


if __name__ == "__main__":
    try:
        run(parse_args())
    except KeyboardInterrupt:
        print("\nAgent stopped.")
