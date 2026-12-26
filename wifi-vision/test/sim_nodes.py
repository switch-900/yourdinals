#!/usr/bin/env python3
"""Pretend to be a set of ESP32 CSI nodes, for testing bridge.py without hardware.

Sends the same UDP packets csi_node.ino sends, for N nodes, with a person
walking a circle in the room so the page should light the heat map near them.

    python3 sim_nodes.py                 # 4 nodes -> 127.0.0.1:9999
    python3 sim_nodes.py --nodes 6 --host 192.168.1.50
"""
import argparse
import math
import random
import socket
import struct
import time

# These must match the page's default node/router placement (NODE_DEFAULTS in index.html).
NODE_XZ = [(-3.0, -2.0), (3.0, -2.0), (3.0, 2.0), (-3.0, 2.0), (0.0, 2.3), (-3.3, 0.0)]
ROUTER = (0.0, -2.6)
NSUB = 52
FC, DF, C = 2.437e9, 312500.0, 299792458.0
KS = [k for k in range(-26, 27) if k != 0]


def randn():
    return random.gauss(0, 1)


def static_channel(a, b):
    """A fixed per-link channel: direct path plus a couple of random reflections."""
    re = [0.0] * NSUB
    im = [0.0] * NSUB
    d = math.hypot(a[0] - b[0], a[1] - b[1])
    paths = [(d, 1.0 / max(0.5, d))]
    for _ in range(3):
        extra = random.uniform(0.5, 4.0)
        paths.append((d + extra, random.uniform(-0.4, 0.4) / (d + extra)))
    for (dist, amp) in paths:
        base = -6.2831853 * FC * dist / C
        step = -6.2831853 * DF * dist / C
        for i in range(NSUB):
            ph = base + step * KS[i]
            re[i] += amp * math.cos(ph)
            im[i] += amp * math.sin(ph)
    peak = max(math.hypot(re[i], im[i]) for i in range(NSUB)) or 1e-6
    g = 42.0 / peak
    return re, im, g, d


def frame_bytes(node_xz, stat, person, t):
    re0, im0, g, d = stat
    A, B = ROUTER, node_xz
    tre = [0.0] * NSUB
    tim = [0.0] * NSUB
    shadow = 1.0
    if person is not None:
        px, pz, moving = person
        breath = 0.004 * math.sin(6.2831853 * 0.25 * t) + 0.0006 * randn()
        pts = [(px, 1.25, pz, 0.30, breath), (px, 1.65, pz, 0.08, 0.0)]
        if moving:
            sw = 0.3 * math.sin(6.2831853 * 1.8 * t)
            pts.append((px, 0.5, pz, 0.12, 0.0))
        for (x, y, z, sc, ex) in pts:
            d1 = max(0.3, math.hypot(A[0] - x, A[1] - z))
            d2 = max(0.3, math.hypot(B[0] - x, B[1] - z))
            amp = sc / (d1 * d2)
            dist = d1 + d2 + ex
            base = -6.2831853 * FC * dist / C
            step = -6.2831853 * DF * dist / C
            for i in range(NSUB):
                ph = base + step * KS[i]
                tre[i] += amp * math.cos(ph)
                tim[i] += amp * math.sin(ph)
        overrun = (math.hypot(A[0] - px, A[1] - pz) + math.hypot(B[0] - px, B[1] - pz)) - d
        shadow = 1 - 0.55 * math.exp(-overrun / 0.06)
    phi0 = random.uniform(0, 6.2831853)
    slope = 0.05 * randn()
    out = bytearray()
    for i in range(NSUB):
        hr = re0[i] * shadow + tre[i]
        hi = im0[i] * shadow + tim[i]
        ph = phi0 + slope * KS[i]
        cr = g * (hr * math.cos(ph) - hi * math.sin(ph)) + 0.35 * randn()
        ci = g * (hr * math.sin(ph) + hi * math.cos(ph)) + 0.35 * randn()
        out.append(int(max(-127, min(127, round(ci)))) & 0xFF)   # imaginary
        out.append(int(max(-127, min(127, round(cr)))) & 0xFF)   # real
    return bytes(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--nodes", type=int, default=4)
    ap.add_argument("--rate", type=float, default=30.0)
    ap.add_argument("--scenario", default="auto", choices=["auto", "walk", "still", "empty"])
    args = ap.parse_args()
    n = min(args.nodes, len(NODE_XZ))
    stats = [static_channel(ROUTER, NODE_XZ[i]) for i in range(n)]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print("Sending %d synthetic CSI nodes to %s:%d at %.0f Hz. Ctrl+C to stop." % (n, args.host, args.port, args.rate))
    seq = [0] * n
    t0 = time.time()
    period = 1.0 / args.rate
    while True:
        t = time.time() - t0
        person = None
        if args.scenario != "empty":
            ph = t % 40
            moving = args.scenario == "walk" or (args.scenario == "auto" and ph < 18)
            ang = 0.35 * t
            px = 2.0 * math.cos(ang) * (1 if moving else 0) + (-1.2 if not moving else 0)
            pz = 1.3 * math.sin(ang) * (1 if moving else 0) + (0.6 if not moving else 0)
            person = (px, pz, moving)
        for i in range(n):
            buf = frame_bytes(NODE_XZ[i], stats[i], person, t)
            pkt = struct.pack("<BBHbBH", 0xC5, i + 1, seq[i] & 0xFFFF, -45, 6, len(buf)) + buf
            sock.sendto(pkt, (args.host, args.port))
            seq[i] += 1
        time.sleep(period)


if __name__ == "__main__":
    main()
