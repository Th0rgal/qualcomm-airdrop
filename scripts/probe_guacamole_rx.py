#!/usr/bin/env python3
"""ROC RX probe — Gate 0 RX-path test for OnePlus 7 Pro (WCN3998 / qcacld-3.0, kernel 4.14).

The 4.14 qcacld-3.0 driver has no per-vdev monitor mode (only the global
con_mode=4, which drops the STA connection). Upstream qualcomm-airdrop uses a
concurrent monitor vdev for AWDL RX — that does not exist in this driver
generation. This probe tests the alternative hypothesis:

    Remain-on-channel (ROC) — the mechanism Wi-Fi Direct uses for discovery —
    delivers broadcast AWDL action frames (Apple OUI 00:17:f2, category 127)
    from a nearby AirDrop-active Apple device to userspace as
    NL80211_CMD_FRAME events.

If AWDL frames arrive during ROC on the STOCK kernel, we have an RX path with
zero kernel modifications.

Constants verified against the guacamole kernel's include/uapi/linux/nl80211.h
(LineageOS sm8150, 4.14).

Usage (as root, python3 from Termux):
    python3 roc_rx_probe.py --list
    python3 roc_rx_probe.py --channels 5220,5745,2437 --dwell 45
    python3 roc_rx_probe.py --mode idle --duration 30        # control: listen, no ROC

During the run: keep an Apple device nearby with AirDrop receiving ON
("Everyone for 10 minutes") and the share sheet open, so it actively
transmits AWDL PSF (sync) frames on the social channels.
"""

import argparse
import errno
import select
import socket
import struct
import sys
import time

NETLINK_GENERIC = 16
SOL_NETLINK = 270
NETLINK_ADD_MEMBERSHIP = 1

NLM_F_REQUEST = 0x01
NLM_F_ACK = 0x04
NLM_F_DUMP = 0x300
NLMSG_ERROR = 2
NLMSG_DONE = 3

GENL_ID_CTRL = 0x10
CTRL_CMD_GETFAMILY = 3
CTRL_ATTR_FAMILY_ID = 1
CTRL_ATTR_FAMILY_NAME = 2
CTRL_ATTR_MCAST_GROUPS = 7
CTRL_ATTR_MCAST_GRP_NAME = 1
CTRL_ATTR_MCAST_GRP_ID = 2

# nl80211 commands (kernel 4.14 numbering)
NL80211_CMD_GET_INTERFACE = 5
NL80211_CMD_SET_INTERFACE = 6
NL80211_CMD_NEW_INTERFACE = 7
NL80211_CMD_REMAIN_ON_CHANNEL = 55
NL80211_CMD_CANCEL_REMAIN_ON_CHANNEL = 56
NL80211_CMD_REGISTER_FRAME = 58
NL80211_CMD_FRAME = 59
NL80211_CMD_START_P2P_DEVICE = 89

# nl80211 attributes (kernel 4.14 numbering)
NL80211_ATTR_WIPHY = 1
NL80211_ATTR_IFINDEX = 3
NL80211_ATTR_IFNAME = 4
NL80211_ATTR_IFTYPE = 5
NL80211_ATTR_MAC = 6
NL80211_ATTR_WIPHY_FREQ = 38
NL80211_ATTR_FRAME = 51
NL80211_ATTR_DURATION = 87
NL80211_ATTR_COOKIE = 88
NL80211_ATTR_FRAME_MATCH = 91
NL80211_ATTR_FRAME_TYPE = 101
NL80211_ATTR_WDEV = 153

IFTYPE_STATION = 2
IFTYPE_P2P_DEVICE = 10

FC_ACTION = 0x00D0  # mgmt / action
AWDL_OUI = bytes([0x00, 0x17, 0xF2])


def nla_align(n):
    return (n + 3) & ~3


def nla(attr_type, payload):
    length = 4 + len(payload)
    pad = nla_align(length) - length
    return struct.pack("HH", length, attr_type) + payload + b"\x00" * pad


def nla_u16(t, v):
    return nla(t, struct.pack("H", v))


def nla_u32(t, v):
    return nla(t, struct.pack("I", v))


def nla_u64(t, v):
    return nla(t, struct.pack("Q", v))


def nla_str(t, s):
    return nla(t, s.encode("ascii") + b"\x00")


def nla_flag(t):
    return nla(t, b"")


def parse_attrs(data, nested=False):
    """Parse a netlink attribute stream. If nested, values are sub-attr dicts."""
    attrs = {}
    off = 0
    while off + 4 <= len(data):
        length, attr_type = struct.unpack_from("HH", data, off)
        if length < 4 or off + length > len(data):
            break
        payload = data[off + 4 : off + length]
        if nested:
            attrs[attr_type & 0x3FFF] = parse_attrs(payload)
        else:
            attrs[attr_type & 0x3FFF] = payload
        off += nla_align(length)
    return attrs


class NL80211:
    def __init__(self):
        self.sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_GENERIC)
        self.sock.bind((0, 0))
        self.sock.settimeout(3.0)
        self.seq = 1
        self.family_id, self.mcast_groups = self._resolve_family("nl80211")

    def _next_seq(self):
        s = self.seq
        self.seq += 1
        return s

    def join_frames_group(self):
        # Kernel 4.14 multicasts NL80211_CMD_FRAME on the "mlme" group
        # (NL80211_MCGRP_MLME); "frames" is a newer-kernel alias. Join both if
        # present so the probe works either way.
        joined = []
        for name in ("mlme", "frames"):
            gid = self.mcast_groups.get(name)
            if gid is not None:
                self.sock.setsockopt(SOL_NETLINK, NETLINK_ADD_MEMBERSHIP, gid)
                joined.append(f"{name}={gid}")
        if joined:
            print("joined nl80211 multicast group(s): " + ", ".join(joined))
            return True
        print("WARNING: no mlme/frames multicast group found", file=sys.stderr)
        return False

    def request(self, family, cmd, attrs=b"", dump=False, timeout=3.0):
        """Send a request; return (err, replies). Replies = [(cmd, attrs)]."""
        seq = self._next_seq()
        payload = struct.pack("BBH", cmd, 1, 0) + attrs
        flags = NLM_F_REQUEST | (NLM_F_DUMP if dump else NLM_F_ACK)
        nl_hdr = struct.pack("IHHII", 16 + len(payload), family, flags, seq, 0)
        self.sock.settimeout(timeout)
        self.sock.send(nl_hdr + payload)

        replies = []
        while True:
            buf = self.sock.recv(65536)
            off = 0
            done = False
            while off + 16 <= len(buf):
                mlen, mtype, mflags, mseq, mpid = struct.unpack_from("IHHII", buf, off)
                body = buf[off + 16 : off + mlen]
                off += nla_align(mlen)
                if mtype == NLMSG_ERROR:
                    err = struct.unpack_from("i", body, 0)[0]
                    return (-err if err < 0 else 0), replies
                if mtype == NLMSG_DONE:
                    return 0, replies
                if len(body) >= 4:
                    rcmd, _ = struct.unpack_from("BB", body, 0)
                    if rcmd == cmd and not (mflags & 2):
                        replies.append((rcmd, parse_attrs(body[4:])))
                    else:
                        # unsolicited event during a request window — keep it
                        replies.append((rcmd, parse_attrs(body[4:])))
            if done:
                return 0, replies

    def recv_events(self, timeout=0.5):
        """Receive pending (cmd, attrs) events without sending anything."""
        events = []
        self.sock.settimeout(timeout)
        while True:
            try:
                buf = self.sock.recv(65536)
            except socket.timeout:
                return events
            off = 0
            while off + 16 <= len(buf):
                mlen, mtype, mflags, mseq, mpid = struct.unpack_from("IHHII", buf, off)
                body = buf[off + 16 : off + mlen]
                off += nla_align(mlen)
                if mtype == NLMSG_ERROR:
                    continue
                if mtype == NLMSG_DONE:
                    continue
                if len(body) >= 4:
                    rcmd, _ = struct.unpack_from("BB", body, 0)
                    events.append((rcmd, parse_attrs(body[4:])))

    def _resolve_family(self, name):
        err, replies = self.request(
            GENL_ID_CTRL, CTRL_CMD_GETFAMILY, nla_str(CTRL_ATTR_FAMILY_NAME, name)
        )
        if err != 0 or not replies:
            raise RuntimeError(f"cannot resolve genl family {name}: {err}")
        attrs = replies[0][1]
        fid = struct.unpack("H", attrs[CTRL_ATTR_FAMILY_ID])[0]
        groups = {}
        mcast = parse_attrs(attrs.get(CTRL_ATTR_MCAST_GROUPS, b""), nested=True)
        for gattrs in mcast.values():
            if not isinstance(gattrs, dict):
                continue
            gname = gattrs.get(CTRL_ATTR_MCAST_GRP_NAME, b"").split(b"\x00")[0].decode()
            gid = struct.unpack("I", gattrs[CTRL_ATTR_MCAST_GRP_ID])[0]
            groups[gname] = gid
        return fid, groups

    def list_interfaces(self):
        err, replies = self.request(
            self.family_id, NL80211_CMD_GET_INTERFACE, dump=True
        )
        if err != 0:
            raise RuntimeError(f"GET_INTERFACE failed: {errno.errorcode.get(err, err)}")
        ifaces = []
        for _, a in replies:
            ifaces.append(
                {
                    "ifindex": struct.unpack("I", a[NL80211_ATTR_IFINDEX])[0]
                    if NL80211_ATTR_IFINDEX in a
                    else None,
                    "ifname": a[NL80211_ATTR_IFNAME].split(b"\x00")[0].decode("ascii", "replace")
                    if NL80211_ATTR_IFNAME in a
                    else "",
                    "iftype": struct.unpack("I", a[NL80211_ATTR_IFTYPE])[0]
                    if NL80211_ATTR_IFTYPE in a
                    else None,
                    "mac": a.get(NL80211_ATTR_MAC),
                    "wdev": struct.unpack("Q", a[NL80211_ATTR_WDEV])[0]
                    if NL80211_ATTR_WDEV in a
                    else None,
                }
            )
        return ifaces

    def register_frame(self, ifindex=None, wdev=None, frame_type=FC_ACTION, match=b""):
        attrs = b""
        if wdev is not None:
            attrs += nla_u64(NL80211_ATTR_WDEV, wdev)
        elif ifindex is not None:
            attrs += nla_u32(NL80211_ATTR_IFINDEX, ifindex)
        attrs += nla_u16(NL80211_ATTR_FRAME_TYPE, frame_type)
        attrs += nla(NL80211_ATTR_FRAME_MATCH, match)
        return self.request(self.family_id, NL80211_CMD_REGISTER_FRAME, attrs)

    def start_p2p_device(self, wdev=None, ifindex=None):
        attrs = b""
        if wdev is not None:
            attrs += nla_u64(NL80211_ATTR_WDEV, wdev)
        elif ifindex is not None:
            attrs += nla_u32(NL80211_ATTR_IFINDEX, ifindex)
        return self.request(self.family_id, NL80211_CMD_START_P2P_DEVICE, attrs, timeout=5.0)

    def remain_on_channel(self, ifindex=None, wdev=None, freq=5220, duration_ms=4000):
        attrs = b""
        if wdev is not None:
            attrs += nla_u64(NL80211_ATTR_WDEV, wdev)
        elif ifindex is not None:
            attrs += nla_u32(NL80211_ATTR_IFINDEX, ifindex)
        attrs += nla_u32(NL80211_ATTR_WIPHY_FREQ, freq)
        attrs += nla_u32(NL80211_ATTR_DURATION, duration_ms)
        return self.request(self.family_id, NL80211_CMD_REMAIN_ON_CHANNEL, attrs, timeout=1.5)


def classify(frame):
    """Return a human-readable classification of an 802.11 frame."""
    if len(frame) < 24:
        return "short", None
    fc = struct.unpack_from("<H", frame, 0)[0]
    ftype = fc & 0x0C
    subtype = (fc >> 4) & 0x0F
    dst = frame[4:10]
    src = frame[10:16]
    bssid = frame[16:22]
    kind = {0: "mgmt", 1: "ctrl", 2: "data"}.get(ftype, "?")

    if ftype == 0 and subtype == 13:  # action
        category = frame[24] if len(frame) > 24 else -1
        if category == 127 and len(frame) > 28 and frame[25:28] == AWDL_OUI:
            return "AWDL", {"src": src, "dst": dst, "bssid": bssid,
                            "awdl_type": frame[28], "len": len(frame)}
        return f"action(cat={category})", {"src": src, "dst": dst}
    if ftype == 0:
        return f"mgmt(sub={subtype})", {"src": src, "dst": dst}
    if ftype == 2:
        return "data", {"src": src, "dst": dst}
    return kind, {"src": src, "dst": dst}


def mac(b):
    return ":".join(f"{x:02x}" for x in b) if b else "??"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="list interfaces and exit")
    ap.add_argument("--iface", default=None, help="prefer this interface (e.g. p2p0)")
    ap.add_argument("--mode", choices=["roc", "idle"], default="roc")
    ap.add_argument("--channels", default="5220,5745,2437",
                    help="AWDL social channels: 5220=ch44, 5745=ch149, 2437=ch6")
    ap.add_argument("--dwell", type=float, default=45, help="seconds per channel")
    ap.add_argument("--duration", type=float, default=60, help="total for --mode idle")
    ap.add_argument("--roc-ms", type=int, default=4000)
    ap.add_argument("--frame-type", type=lambda s: int(s, 0), default=FC_ACTION,
                    help="mgmt frame type to register (default 0xd0 action; "
                         "0x80 beacon, 0x50 probe-resp, 0x40 probe-req)")
    ap.add_argument("--match-hex", default="",
                    help="hex prefix matched at start of the frame body (default all)")
    args = ap.parse_args()

    nl = NL80211()
    ifaces = nl.list_interfaces()
    print("=== nl80211 interfaces ===")
    for i in ifaces:
        print(f"  ifindex={i['ifindex']} wdev={i['wdev']} name={i['ifname']!r} "
              f"type={i['iftype']} mac={mac(i['mac'])}")
    if args.list:
        return

    # pick target: prefer explicit --iface, then any p2p_device, then wlan0
    target = None
    for i in ifaces:
        if args.iface and i["ifname"] == args.iface:
            target = i
            break
    if target is None:
        for i in ifaces:
            if i["iftype"] == IFTYPE_P2P_DEVICE:
                target = i
                break
    if target is None:
        for i in ifaces:
            if i["ifname"] == "wlan0":
                target = i
                break
    if target is None:
        print("ERROR: no usable interface (need wlan0 or a p2p device)", file=sys.stderr)
        sys.exit(1)

    print(f"\n=== target: {target['ifname']} ifindex={target['ifindex']} "
          f"wdev={target['wdev']} type={target['iftype']} ===")
    if target["iftype"] != IFTYPE_P2P_DEVICE and args.mode == "roc":
        print("NOTE: using a non-P2P-DEVICE interface for ROC; the driver may "
              "reject it. If so, open Settings > Wi-Fi > Wi-Fi Direct once so "
              "Android creates the p2p device, then rerun.")

    if target["iftype"] == IFTYPE_P2P_DEVICE:
        try:
            serr, _ = nl.start_p2p_device(wdev=target["wdev"])
            print(f"start_p2p_device({target['ifname']}): "
                  f"{'OK' if serr == 0 else 'ERR %d (%s)' % (serr, errno.errorcode.get(serr, '?'))}")
        except Exception as e:
            print(f"start_p2p_device exception: {e}")

    # register for frames on the target wdev
    match = bytes.fromhex(args.match_hex) if args.match_hex else b""
    err, _ = nl.register_frame(wdev=target["wdev"], frame_type=args.frame_type,
                               match=match)
    print(f"register_frame(type=0x{args.frame_type:04x}, match={match.hex() or 'all'}) "
          f"on {target['ifname']}: "
          f"{'OK' if err == 0 else 'ERR %d (%s)' % (err, errno.errorcode.get(err, '?'))}")
    if err != 0:
        print("frame registration failed — RX events are unlikely without it", file=sys.stderr)
    nl.join_frames_group()

    awdl_frames = []
    other_frames = 0
    t_start = time.monotonic()

    def handle_frame(frame):
        nonlocal other_frames
        kind, info = classify(frame)
        if kind == "AWDL":
            awdl_frames.append((time.time(), frame))
            print(f"  >>> AWDL frame! awdl_type=0x{info['awdl_type']:02x} "
                  f"src={mac(info['src'])} len={info['len']}")
            print("      " + frame[:80].hex())
        else:
            other_frames += 1

    def pump(timeout=0.5):
        for cmd, attrs in nl.recv_events(timeout):
            if cmd == NL80211_CMD_FRAME and NL80211_ATTR_FRAME in attrs:
                handle_frame(attrs[NL80211_ATTR_FRAME])

    if args.mode == "idle":
        print(f"\n=== idle listening (no ROC) for {args.duration:.0f}s — control run ===")
        while time.monotonic() - t_start < args.duration:
            pump(1.0)
            el = time.monotonic() - t_start
            print(f"  [{el:5.0f}s] frames={other_frames} awdl={len(awdl_frames)}")
    else:
        channels = [int(c) for c in args.channels.split(",") if c.strip()]
        for freq in channels:
            print(f"\n=== ROC on {freq} MHz for {args.dwell:.0f}s "
                  f"(Apple device: open AirDrop share sheet now) ===")
            t_ch = time.monotonic()
            last_roc = 0.0
            while time.monotonic() - t_ch < args.dwell:
                now = time.monotonic()
                if now - last_roc > args.roc_ms / 1000.0 - 0.5:
                    try:
                        err, _ = nl.remain_on_channel(
                            wdev=target["wdev"], freq=freq, duration_ms=args.roc_ms
                        )
                        if err != 0:
                            print(f"  ROC failed: {err} "
                                  f"({errno.errorcode.get(err, '?')}) — retrying")
                    except socket.timeout:
                        print("  ROC request timed out (no kernel reply)")
                    last_roc = now
                pump(0.5)
                el = time.monotonic() - t_ch
                print(f"  [{el:5.0f}s @ {freq}] frames={other_frames} "
                      f"awdl={len(awdl_frames)}")

    print("\n=== SUMMARY ===")
    print(f"AWDL frames received : {len(awdl_frames)}")
    print(f"other frames         : {other_frames}")
    if awdl_frames:
        print("VERDICT: PASS — stock firmware delivers AWDL frames via ROC; "
              "kernel-less RX path exists (build the owly radio backend on this).")
    elif other_frames:
        print("VERDICT: PARTIAL — ROC RX path works (frames arrive) but no AWDL "
              "seen. Ensure an Apple device is actively AirDropping nearby and "
              "retry; try longer dwell.")
    else:
        print("VERDICT: FAIL — no frames delivered during ROC. RX likely needs "
              "the monitor/global-monitor or patched-driver path.")


if __name__ == "__main__":
    main()
