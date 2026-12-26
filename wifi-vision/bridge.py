#!/usr/bin/env python3
"""Local WiFi bridge for wifi-vision.

Reads what this computer's own WiFi card reports (signal strength of the
connected network, the list of networks in range, devices in the ARP table)
and serves it, together with the 3D page, on http://localhost:8765.

    python3 bridge.py            # real data from this machine
    python3 bridge.py --lan      # also let other devices on this WiFi open the page
    python3 bridge.py --demo     # synthetic data, to try the page without WiFi

Standard library only. It listens on 127.0.0.1 unless you pass --lan, and
sends nothing to any other host. It runs read-only OS commands: iw / nmcli on
Linux, netsh on Windows, CoreWLAN or system_profiler on macOS, the Termux:API
WiFi commands on Android, and arp / ip neigh.
"""
import argparse
import base64
import json
import math
import os
import platform
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MAC_RE = r"(?:[0-9A-Fa-f]{1,2}[:-]){5}[0-9A-Fa-f]{1,2}"


def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def chan_to_freq(ch):
    ch = int(ch)
    if ch == 14:
        return 2484
    if ch <= 13:
        return 2407 + 5 * ch
    return 5000 + 5 * ch


def freq_to_chan(f):
    f = int(float(f))
    if f == 2484:
        return 14
    if f < 3000:
        return (f - 2407) // 5
    if f > 5925:
        return (f - 5950) // 5
    return (f - 5000) // 5


def norm_mac(m):
    return ":".join(p.zfill(2) for p in re.split("[:-]", m.lower()))


# ───────────── parsers: plain text in, dicts out (unit-testable) ─────────────

def parse_iw_link(text):
    m = re.search(r"Connected to (" + MAC_RE + ")", text)
    if not m:
        return None
    out = {"bssid": norm_mac(m.group(1))}
    for key, pat, conv in (("ssid", r"SSID: (.*)", str), ("freq", r"freq: ([\d.]+)", lambda v: int(float(v))),
                           ("rssi", r"signal: (-?[\d.]+)", float), ("rate", r"tx bitrate: ([\d.]+)", float)):
        m = re.search(pat, text)
        if m:
            out[key] = conv(m.group(1).strip())
    return out


def parse_iw_scan(text):
    aps = []
    for block in re.split(r"(?m)^BSS ", text)[1:]:
        mac = re.match(MAC_RE, block)
        sig = re.search(r"signal: (-?[\d.]+)", block)
        freq = re.search(r"freq: ([\d.]+)", block)
        if not (mac and sig and freq):
            continue
        ssid = re.search(r"(?m)^\s*SSID: (.*)$", block)
        aps.append({"bssid": norm_mac(mac.group(0)), "ssid": ssid.group(1).strip() if ssid else "",
                    "rssi": float(sig.group(1)), "freq": int(float(freq.group(1)))})
    return aps


def parse_nmcli(text):
    """nmcli -t -f BSSID,SSID,CHAN,FREQ,SIGNAL dev wifi list"""
    aps = []
    for line in text.splitlines():
        f = [p.replace("\\:", ":") for p in re.split(r"(?<!\\):", line)]
        if len(f) < 5 or not re.fullmatch(MAC_RE, f[0]):
            continue
        try:
            aps.append({"bssid": norm_mac(f[0]), "ssid": f[1], "freq": int(f[3].split()[0]),
                        "rssi": int(f[4]) / 2 - 100})          # NetworkManager reports quality 0-100
        except ValueError:
            pass
    return aps


def parse_proc_wireless(text):
    for line in text.splitlines()[2:]:
        f = line.split()
        if len(f) >= 4:
            return {"iface": f[0].rstrip(":"), "rssi": float(f[3].rstrip("."))}
    return None


def parse_netsh_interfaces(text):
    def get(label):
        m = re.search(r"(?mi)^\s*" + label + r"\s*:\s*(.+?)\s*$", text)
        return m.group(1) if m else None
    sig = get("Signal")
    if not sig:
        return None
    out = {"ssid": get("SSID") or "", "rssi": int(sig.rstrip("%")) / 2 - 100}
    rssi = get("Rssi")
    if rssi:
        out["rssi"] = float(rssi)
    b = get("(?:AP )?BSSID")
    if b and re.fullmatch(MAC_RE, b):
        out["bssid"] = norm_mac(b)
    ch = get("Channel")
    if ch and ch.isdigit():
        out["freq"] = chan_to_freq(ch)
    rate = get(r"Transmit rate \(Mbps\)")
    if rate:
        out["rate"] = float(rate)
    return out


def parse_netsh_networks(text):
    """netsh wlan show networks mode=bssid"""
    aps, ssid, cur = [], "", None
    for line in text.splitlines():
        m = re.match(r"\s*SSID \d+\s*:\s*(.*)", line)
        if m:
            ssid = m.group(1).strip()
            continue
        m = re.match(r"\s*BSSID \d+\s*:\s*(" + MAC_RE + ")", line)
        if m:
            cur = {"bssid": norm_mac(m.group(1)), "ssid": ssid}
            aps.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r"\s*Signal\s*:\s*(\d+)%", line)
        if m:
            cur["rssi"] = int(m.group(1)) / 2 - 100
        m = re.match(r"\s*Channel\s*:\s*(\d+)", line)
        if m:
            cur["freq"] = chan_to_freq(m.group(1))
    return [a for a in aps if "rssi" in a and "freq" in a]


def parse_system_profiler(text):
    """system_profiler SPAirPortDataType -json  ->  (link, aps)"""
    try:
        ifaces = json.loads(text)["SPAirPortDataType"][0]["spairport_airport_interfaces"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None, []

    def net(d):
        sig = re.match(r"\s*(-?\d+)", str(d.get("spairport_signal_noise", "")))
        ch = re.match(r"\s*(\d+)", str(d.get("spairport_network_channel", "")))
        if not (sig and ch):
            return None
        name = d.get("_name", "")
        return {"ssid": name, "bssid": d.get("spairport_network_bssid") or "name:" + name,
                "rssi": float(sig.group(1)), "freq": chan_to_freq(ch.group(1))}
    for i in ifaces:
        cur = net(i.get("spairport_current_network_information") or {})
        others = [n for n in map(net, i.get("spairport_airport_other_local_wireless_networks") or []) if n]
        if cur or others:
            return cur, ([cur] if cur else []) + others
    return None, []


def parse_termux(conn_text, scan_text):
    """termux-wifi-connectioninfo and termux-wifi-scaninfo (Android, Termux:API)  ->  (link, aps)"""
    def pick(d, *keys):
        for k in keys:
            if d.get(k) not in (None, ""):
                return d[k]
        raise KeyError(keys[0])

    def net(d):                                          # key names differ between Termux:API versions, so accept the variants
        try:
            ssid = str(d.get("ssid") or "").replace("<unknown ssid>", "").strip('"')
            bssid = d.get("bssid")
            out = {"ssid": ssid, "bssid": norm_mac(bssid) if bssid and re.fullmatch(MAC_RE, bssid) else "name:" + ssid,
                   "rssi": float(pick(d, "rssi", "level", "signal", "signal_strength"))}
            if not -127 < out["rssi"] < 0:               # Android reports -127 when it has no reading
                return None
            try:
                out["freq"] = int(float(pick(d, "frequency_mhz", "frequency", "center_frequency_mhz", "freq")))
            except (KeyError, TypeError, ValueError):
                out["freq"] = 2437                       # frequency missing: assume 2.4 GHz channel 6 so the rest still works
            return out
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
    try:
        c = json.loads(conn_text)
        link = net(c)
        if link and c.get("link_speed_mbps"):
            link["rate"] = float(c["link_speed_mbps"])
    except (ValueError, AttributeError):
        link = None
    try:
        aps = [n for n in map(net, json.loads(scan_text)) if n]
    except (ValueError, TypeError):
        aps = []
    return link, aps


def parse_arp(text):
    """Works on `ip neigh`, `arp -a` (macOS, Linux) and `arp -a` (Windows)."""
    seen = {}
    for line in text.splitlines():
        ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", line)
        mac = re.search(MAC_RE, line)
        if not (ip and mac) or "FAILED" in line or "incomplete" in line:
            continue
        m = norm_mac(mac.group(0))
        first = int(ip.group(1).split(".")[0])
        if m in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00") or m.startswith("01:00:5e") or first >= 224:
            continue
        seen[ip.group(1)] = m
    return [{"ip": ip, "mac": mac} for ip, mac in seen.items()]


# ───────────── samplers ─────────────

class Linux:
    name, rate = "Linux (iw / nmcli)", 5.0

    def __init__(self):
        m = re.search(r"Interface (\S+)", run(["iw", "dev"])) if shutil.which("iw") else None
        self.iface = m.group(1) if m else None

    def link(self):
        if self.iface:
            got = parse_iw_link(run(["iw", "dev", self.iface, "link"]))
            if got:
                return got
        try:
            with open("/proc/net/wireless") as f:
                return parse_proc_wireless(f.read())
        except OSError:
            return None

    def scan(self):
        aps = parse_nmcli(run(["nmcli", "-t", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL", "dev", "wifi", "list"])) if shutil.which("nmcli") else []
        if not aps and self.iface:
            aps = parse_iw_scan(run(["iw", "dev", self.iface, "scan", "dump"]))
        return aps

    def gateway(self):
        m = re.search(r"default via (\S+)", run(["ip", "route", "show", "default"]))
        return m.group(1) if m else None

    def neighbours(self):
        return parse_arp(run(["ip", "neigh"]) or run(["arp", "-a"]))


class Termux:
    """Android phone or tablet: install Termux and Termux:API, then `pkg install python termux-api`."""
    name, rate = "Android (Termux:API)", 1.0

    def __init__(self):
        self.raw = ""
        t = time.time()                                  # each reading goes through the Termux:API app; time it to learn the real rate
        for _ in range(3):
            self.link()
        self.rate = round(min(4.0, max(0.2, 3 / max(0.01, time.time() - t))), 2)
        run(["termux-wake-lock"], timeout=5)             # keep reading while the browser is in front

    def link(self):
        t = time.time()
        self.raw = run(["termux-wifi-connectioninfo"])
        self.took = time.time() - t
        return parse_termux(self.raw, "[]")[0]

    def hint(self):
        """Why the last reading failed, in plain words."""
        raw = self.raw.strip()
        if not raw:
            if self.took > 8:
                return ("The Termux:API app did not answer. Install the Termux:API app (a separate app from Termux, from the same store "
                        "you got Termux from: F-Droid or GitHub), open it once, then run the bridge again.")
            return "termux-wifi-connectioninfo returned nothing. Run: pkg install termux-api"
        if "API_ERROR" in raw or "error" in raw.lower():
            return "Termux:API reported an error: " + raw[:300]
        if "-127" in raw or '"supplicant_state": "DISCONNECTED"' in raw:
            return "Android says WiFi is not connected (or is hiding it). Connect to WiFi, switch Location on, and allow Location for Termux:API."
        return "Termux:API answered, but not in a form the bridge understands yet. It returned: " + raw[:400]

    def scan(self):
        return parse_termux("{}", run(["termux-wifi-scaninfo"], timeout=20))[1]

    def gateway(self):
        return None                                      # Android 11+ blocks the routing and ARP tables for ordinary apps

    def neighbours(self):
        return []


class Windows:
    name, rate = "Windows (netsh)", 2.0

    def link(self):
        return parse_netsh_interfaces(run(["netsh", "wlan", "show", "interfaces"]))

    def scan(self):
        return parse_netsh_networks(run(["netsh", "wlan", "show", "networks", "mode=bssid"]))

    def gateway(self):
        m = re.search(r"(?m)^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)", run(["route", "print", "-4"]))
        return m.group(1) if m else None

    def neighbours(self):
        return parse_arp(run(["arp", "-a"]))


class Mac:
    """Fast path: CoreWLAN through PyObjC (pip install pyobjc-framework-CoreWLAN).
    Fallback: system_profiler, which takes seconds per reading, too slow to see movement."""

    def __init__(self):
        self.cw = None
        try:
            import CoreWLAN  # type: ignore
            self.cw = CoreWLAN.CWWiFiClient.sharedWiFiClient().interface()
        except Exception:
            pass
        self.name = "macOS (CoreWLAN)" if self.cw else "macOS (system_profiler, slow)"
        self.rate = 5.0 if self.cw else 0.3
        self._aps = []

    def link(self):
        if self.cw:
            rssi = self.cw.rssiValue()
            if not rssi:
                return None
            ch = self.cw.wlanChannel()
            return {"ssid": self.cw.ssid() or "", "bssid": self.cw.bssid() or "name:" + (self.cw.ssid() or ""), "rssi": float(rssi),
                    "freq": chan_to_freq(ch.channelNumber()) if ch else 2437, "rate": float(self.cw.transmitRate() or 0)}
        link, self._aps = parse_system_profiler(run(["system_profiler", "SPAirPortDataType", "-json"], timeout=30))
        return link

    def scan(self):
        if self.cw:
            try:
                nets = self.cw.cachedScanResults() or []
                return [{"ssid": n.ssid() or "", "bssid": n.bssid() or "name:" + (n.ssid() or ""), "rssi": float(n.rssiValue()),
                         "freq": chan_to_freq(n.wlanChannel().channelNumber())} for n in nets]
            except Exception:
                return []
        return self._aps

    def gateway(self):
        m = re.search(r"gateway: (\S+)", run(["route", "-n", "get", "default"]))
        return m.group(1) if m else None

    def neighbours(self):
        return parse_arp(run(["arp", "-an"]))


class Demo:
    name, rate = "demo (synthetic, not your network)", 5.0
    APS = [("home-2g", "02:00:00:00:00:01", 2437, -48), ("home-5g", "02:00:00:00:00:02", 5180, -55), ("neighbour", "02:00:00:00:00:03", 2412, -71),
           ("cafe", "02:00:00:00:00:04", 2462, -80), ("", "02:00:00:00:00:05", 5500, -84), ("printer", "02:00:00:00:00:06", 2437, -66)]

    def __init__(self):
        self.t0 = time.time()

    def link(self):
        t = time.time() - self.t0
        moving = 12 < t % 40 < 22                        # someone walks through the link every 40 s
        shifted = 22 <= t % 40 < 32                      # then stands in it
        rssi = -48 + (random.gauss(0, 3.5) if moving else random.gauss(0, 0.4)) - (5 if shifted else 0)
        return {"ssid": "home-2g", "bssid": self.APS[0][1], "freq": 2437, "rssi": float(round(rssi)), "rate": 144.4}

    def scan(self):
        return [{"ssid": s, "bssid": b, "freq": f, "rssi": r + random.randint(-2, 2)} for s, b, f, r in self.APS]

    def gateway(self):
        return "192.168.1.1"

    def neighbours(self):
        return [{"ip": "192.168.1.1", "mac": "02:00:00:00:00:01"}, {"ip": "192.168.1.23", "mac": "02:00:00:aa:bb:01"}, {"ip": "192.168.1.40", "mac": "02:00:00:aa:bb:02"}]


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))                      # documentation address; UDP connect sends no packet
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


# ───────────── shared state + polling threads ─────────────

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {}                                   # kind -> (seq, payload)

    def put(self, kind, payload):
        with self.lock:
            self.data[kind] = (self.data.get(kind, (0, None))[0] + 1, payload)

    def snapshot(self):
        with self.lock:
            return dict(self.data)


NODE_RX_PORT = 3333                                  # the port each ESP32 node listens on for keepalives


class CsiHub:
    """Receives CSI frames from ESP32 nodes over UDP, and keeps them transmitting.

    Node -> bridge packets:
        0xC5, node_id, seq_lo, seq_hi, rssi(int8), channel, len_lo, len_hi, <len int8 CSI bytes>
        0xBE, node_id                                   (a liveness beat, so we learn the node's IP)
    Bridge -> node: a one-byte keepalive; the node receiving it is what makes the next CSI reading happen.
    """

    def __init__(self, port):
        self.port = port
        self.lock = threading.Lock()
        self.nodes = {}                                  # id -> dict(ip, last, rssi, channel, nsub, rate, pending[list[bytes]])
        self.sock = None

    def start(self, state):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", self.port))
        except OSError as e:
            print("Could not open CSI port %d (%s). ESP32 nodes will not be received." % (self.port, e.strerror))
            return
        self.sock = s
        for fn in (self._recv, self._keepalive, lambda: self._emit(state)):
            threading.Thread(target=fn, daemon=True).start()

    def _node(self, nid, ip):
        nd = self.nodes.get(nid)
        if nd is None:
            nd = self.nodes[nid] = {"ip": ip, "last": time.time(), "rssi": None, "channel": 0, "nsub": 0, "rate": 0.0, "pending": []}
            print("CSI node %d joined from %s" % (nid, ip))
        nd["ip"] = ip
        nd["last"] = time.time()
        return nd

    def _recv(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:
                return
            if len(data) < 2:
                continue
            tag, nid = data[0], data[1]
            with self.lock:
                if tag == 0xBE:                          # liveness beat
                    self._node(nid, addr[0])
                    continue
                if tag != 0xC5 or len(data) < 8:
                    continue
                ln = data[6] | (data[7] << 8)
                buf = data[8:8 + ln]
                if len(buf) < ln or ln < 8 or ln % 2:
                    continue
                nd = self._node(nid, addr[0])
                nd["rssi"] = data[4] - 256 if data[4] > 127 else data[4]
                nd["channel"] = data[5]
                nd["nsub"] = ln // 2
                nd["pending"].append(bytes(buf))

    def _keepalive(self):
        while True:
            with self.lock:
                ips = [nd["ip"] for nd in self.nodes.values()]
            for ip in ips:
                try:
                    self.sock.sendto(b"K", (ip, NODE_RX_PORT))
                except OSError:
                    pass
            time.sleep(1 / 30.0)

    def _emit(self, state):
        while True:
            time.sleep(0.1)
            reg, payload = [], {"nsub": 0, "fs": 0.0, "order": [], "nodes": {}}
            with self.lock:
                now = time.time()
                for nid in [k for k, v in self.nodes.items() if now - v["last"] > 5]:
                    del self.nodes[nid]
                    print("CSI node %d went quiet" % nid)
                for nid in sorted(self.nodes):
                    nd = self.nodes[nid]
                    frames, nd["pending"] = nd["pending"], []
                    nd["rate"] = 0.7 * nd["rate"] + 0.3 * (len(frames) * 10)
                    reg.append({"id": nid, "rssi": nd["rssi"], "channel": nd["channel"], "rate": round(nd["rate"], 1), "ip": nd["ip"].rsplit(".", 1)[-1]})
                    payload["order"].append(nid)
                    if frames and nd["nsub"]:
                        payload["nsub"] = nd["nsub"]
                        payload["nodes"][str(nid)] = {"rssi": nd["rssi"], "frames": len(frames), "b64": base64.b64encode(b"".join(frames)).decode()}
                payload["fs"] = round(max((nd["rate"] for nd in self.nodes.values()), default=0.0), 1)
            state.put("nodes", {"nodes": reg})
            if payload["nodes"]:
                state.put("csi", payload)


def poll(state, sampler, demo):
    def link_loop():
        period = 1 / sampler.rate
        while True:
            t = time.time()
            got = sampler.link()
            state.put("link", {"t": t, **(got or {"rssi": None, "hint": sampler.hint() if hasattr(sampler, "hint") else ""})})
            time.sleep(max(0.0, period - (time.time() - t)))

    def slow_loop():
        me = "192.168.1.7" if demo else local_ip()
        while True:
            aps = sorted(sampler.scan(), key=lambda a: -a["rssi"])[:24]
            state.put("scan", {"aps": aps})
            gw = sampler.gateway()
            devs = sampler.neighbours()
            for d in devs:
                d["role"] = "router" if d["ip"] == gw else ""
                d["mac"] = d["mac"][:8]                    # maker prefix only; the page never needs the full address
            if me:
                devs.insert(0, {"ip": me, "mac": "", "role": "bridge device"})
            state.put("lan", {"devices": devs, "gateway": gw})
            time.sleep(10)

    for fn in (link_loop, slow_loop):
        threading.Thread(target=fn, daemon=True).start()


def make_handler(state, sampler, port, lan_hosts=(), csi_port=0):
    allowed = {"%s:%d" % (h, port) for h in ("localhost", "127.0.0.1", *lan_hosts)}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.headers.get("Host") not in allowed:  # refuse DNS-rebinding and cross-site callers
                self.send_error(403)
                return
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                sent = {}
                try:
                    self.emit("hello", {"os": sampler.name, "rate": sampler.rate, "host": platform.node(), "csi_port": csi_port})
                    while True:
                        for kind, (seq, payload) in state.snapshot().items():
                            if sent.get(kind) != seq:
                                sent[kind] = seq
                                self.emit(kind, payload)
                        time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
            else:
                self.send_error(404)

        def emit(self, kind, payload):
            self.wfile.write(("event: %s\ndata: %s\n\n" % (kind, json.dumps(payload))).encode())
            self.wfile.flush()

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Serve this computer's WiFi readings to the wifi-vision page.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--lan", action="store_true", help="let other devices on this network open the page (default: this computer only)")
    ap.add_argument("--diagnose", action="store_true", help="print what the WiFi commands return, then exit")
    ap.add_argument("--demo", action="store_true", help="synthetic data instead of the real WiFi card")
    ap.add_argument("--csi-port", type=int, default=9999, help="UDP port the ESP32 CSI nodes send to")
    args = ap.parse_args()
    system = platform.system()
    sampler = Demo() if args.demo else Termux() if shutil.which("termux-wifi-connectioninfo") else Linux() if system == "Linux" else Windows() if system == "Windows" else Mac() if system == "Darwin" else None
    if sampler is None:
        raise SystemExit("Unsupported system: " + system)
    first = sampler.link()
    print("Source: " + sampler.name)
    if args.diagnose:
        aps = sampler.scan()
        print("Reading rate: %s per second" % sampler.rate)
        print("Connected network parsed as:", first)
        print("Networks in range parsed: %d" % len(aps), aps[:3])
        if isinstance(sampler, Termux):
            print("Raw termux-wifi-connectioninfo output (contains your network name and IP):")
            print(sampler.raw.strip() or "(nothing came back)")
            print("Raw termux-wifi-scaninfo output, first 600 characters:")
            print(run(["termux-wifi-scaninfo"], timeout=20).strip()[:600] or "(nothing came back)")
        return
    if isinstance(sampler, Termux) and not (first and first.get("rssi") is not None):
        print("Termux gave no WiFi reading (each try took %.1f s)." % sampler.took)
        print(sampler.hint())
        print("The bridge keeps trying, so you can fix it while this runs.")
    if first and first.get("rssi") is not None:
        print("Connected: %s at %s dBm" % (first.get("ssid") or "(name hidden)", first["rssi"]))
    elif isinstance(sampler, Termux):
        pass
    else:
        print("No WiFi signal reading yet. Is this computer on WiFi (not a cable)? The page will wait.")
    if isinstance(sampler, Mac) and not sampler.cw:
        print("Tip: `pip3 install pyobjc-framework-CoreWLAN` gives 5 readings a second instead of one every few seconds.")
    state = State()
    poll(state, sampler, args.demo)
    hub = CsiHub(args.csi_port)
    hub.start(state)
    ip = local_ip() if args.lan else None
    names = [h for h in (ip, socket.gethostname(), socket.gethostname() + ".local") if h] if args.lan else []
    try:
        server = ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", args.port), make_handler(state, sampler, args.port, names, args.csi_port))
    except OSError as e:
        raise SystemExit("Could not open port %d (%s). Is the bridge already running? Try --port 8766." % (args.port, e.strerror))
    server.daemon_threads = True
    print("Open http://localhost:%d  (Ctrl+C to stop)" % args.port)
    print("Listening for ESP32 CSI nodes on UDP %d. Flash wifi-vision/firmware/csi_node.ino and point it here." % args.csi_port)
    if args.lan:
        print("Other devices on this network: http://%s:%d" % (ip or socket.gethostname(), args.port))
        print("Anyone on this network can open that address and see the readings. Stop the bridge to end it.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if isinstance(sampler, Termux):
            run(["termux-wake-unlock"], timeout=5)


if __name__ == "__main__":
    main()
