"""
A small DHCP server for the star hub.

DHCP is how a device that joins the Wi-Fi gets its IP address automatically. It is a
4-step conversation (called DORA):
    DISCOVER  device -> everyone : "I need an address, is there a DHCP server?"
    OFFER     hub    -> device   : "You can have 10.42.0.21"
    REQUEST   device -> hub      : "Yes please, I will take 10.42.0.21"
    ACK       hub    -> device   : "Done, it is yours for 1 hour (the lease)"

Two address pools are used:
    nodes   (the Picos, they send the hostname "star-n1" ...)   10.42.0.20 - 10.42.0.59
    devices (your phone or laptop)                              10.42.0.100 - 10.42.0.199
The "DHCP for nodes" switch decides whether the Picos are served. Your own phone or laptop is
ALWAYS served, so you can reach the web portal before the hub is turned on.
When the nodes are not served, they fall back to a fixed (static) address: N1 = 10.42.0.11 ...

It needs to run as root (port 67). hub.py starts it for you.
"""
import socket
import threading
import time

MAGIC = b"\x63\x82\x53\x63"
DISCOVER, OFFER, REQUEST, DECLINE, ACK, NAK, RELEASE, INFORM = 1, 2, 3, 4, 5, 6, 7, 8
NAMES = {1: "DISCOVER", 2: "OFFER", 3: "REQUEST", 4: "DECLINE", 5: "ACK", 6: "NAK", 7: "RELEASE", 8: "INFORM"}


def mac_str(raw):
    return ":".join(f"{b:02x}" for b in raw)


def parse(data):
    """Turn a received DHCP packet into a dict (or None if it is not a DHCP request)."""
    if len(data) < 240 or data[236:240] != MAGIC or data[0] != 1:
        return None
    hlen = min(data[2], 16)
    pkt = {"xid": data[4:8], "flags": data[10:12], "ciaddr": data[12:16], "giaddr": data[24:28],
           "chaddr": data[28:28 + hlen], "opts": {}}
    i = 240
    while i < len(data):
        code = data[i]
        if code == 255:
            break
        if code == 0:
            i += 1
            continue
        if i + 1 >= len(data):
            break
        length = data[i + 1]
        pkt["opts"][code] = data[i + 2:i + 2 + length]
        i += 2 + length
    return pkt


def _opt(code, value):
    return bytes([code, len(value)]) + value


def build(req, mtype, yiaddr, server_ip, mask, lease):
    """Build an OFFER / ACK / NAK packet that answers the request `req`."""
    p = bytearray(240)
    p[0], p[1], p[2] = 2, 1, len(req["chaddr"])             # reply, ethernet, hardware address length
    p[4:8] = req["xid"]
    p[10:12] = req["flags"]
    p[16:20] = socket.inet_aton(yiaddr)                     # "your address"
    p[20:24] = socket.inet_aton(server_ip)                  # next server
    p[24:28] = req["giaddr"]
    p[28:28 + len(req["chaddr"])] = req["chaddr"]
    p[236:240] = MAGIC
    sid = socket.inet_aton(server_ip)
    opts = _opt(53, bytes([mtype])) + _opt(54, sid)
    if mtype != NAK:
        prefix = ".".join(server_ip.split(".")[:3])
        opts += (_opt(51, lease.to_bytes(4, "big")) + _opt(58, (lease // 2).to_bytes(4, "big")) +
                 _opt(59, (lease * 7 // 8).to_bytes(4, "big")) + _opt(1, socket.inet_aton(mask)) +
                 _opt(3, sid) + _opt(6, sid) + _opt(28, socket.inet_aton(prefix + ".255")))
    out = bytes(p) + opts + b"\xff"
    return out + b"\x00" * max(0, 300 - len(out))


class DhcpServer:
    def __init__(self, server_ip="10.42.0.1", mask="255.255.255.0", iface="wlan0",
                 node_pool=(20, 59), guest_pool=(100, 199), lease_secs=3600,
                 allow_nodes=lambda: True, log=lambda level, text: None,
                 server_port=67, client_port=68, bind_ip="0.0.0.0", reply_ip="255.255.255.255"):
        self.server_ip, self.mask, self.iface = server_ip, mask, iface
        self.node_pool, self.guest_pool, self.lease_secs = node_pool, guest_pool, lease_secs
        self.allow_nodes, self.log = allow_nodes, log
        self.server_port, self.client_port = server_port, client_port
        self.bind_ip, self.reply_ip = bind_ip, reply_ip
        self.prefix = ".".join(server_ip.split(".")[:3])
        self.leases = {}          # mac -> {ip, host, node, expires}
        self.offers = {}          # mac -> (ip, time offered)
        self.running = False
        self.error = ""
        self._stop = threading.Event()
        self._sock = None
        self._thread = None

    # ---------------------------------------------------------- start / stop
    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        self.running = False

    def _open(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        if self.iface:
            try:                                            # only talk on the hotspot's Wi-Fi interface
                s.setsockopt(socket.SOL_SOCKET, 25, self.iface.encode() + b"\0")   # 25 = SO_BINDTODEVICE
            except OSError:
                pass
        s.bind((self.bind_ip, self.server_port))
        s.settimeout(1.0)
        return s

    def _run(self):
        told = False
        while not self._stop.is_set():                      # keep trying: the Wi-Fi may come up late
            try:
                self._sock = self._open()
                break
            except OSError as e:
                self.error = str(e)
                if not told:
                    self.log("bad", f"DHCP server waiting to start: {e}")
                    told = True
                self._stop.wait(3)
        else:
            return
        self.running, self.error = True, ""
        self.log("ok", f"DHCP server running on {self.iface or self.bind_ip}:{self.server_port} "
                       f"(nodes .{self.node_pool[0]}-.{self.node_pool[1]}, devices .{self.guest_pool[0]}-.{self.guest_pool[1]})")
        while not self._stop.is_set():
            try:
                data, _ = self._sock.recvfrom(1500)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                pkt = parse(data)
                if pkt:
                    self._handle(pkt)
            except Exception as e:                          # never let one bad packet stop the server
                self.log("bad", f"DHCP packet error: {e!r}")
        self.running = False

    # ---------------------------------------------------------- the conversation
    def _in_use(self, skip_mac):
        now = time.time()
        used = {l["ip"] for m, l in self.leases.items() if m != skip_mac and l["expires"] > now}
        used |= {ip for m, (ip, t) in self.offers.items() if m != skip_mac and now - t < 30}
        return used

    def _pick(self, mac, is_node, wanted):
        now = time.time()
        lo, hi = self.node_pool if is_node else self.guest_pool
        old = self.leases.get(mac)
        if old and old["expires"] > now and lo <= int(old["ip"].split(".")[-1]) <= hi:
            return old["ip"]
        used = self._in_use(mac)
        if wanted and wanted not in used and wanted.startswith(self.prefix + ".") and lo <= int(wanted.split(".")[-1]) <= hi:
            return wanted
        for host in range(lo, hi + 1):
            ip = f"{self.prefix}.{host}"
            if ip not in used:
                return ip
        return None

    def _send(self, req, mtype, yiaddr):
        pkt = build(req, mtype, yiaddr, self.server_ip, self.mask, self.lease_secs)
        try:
            self._sock.sendto(pkt, (self.reply_ip, self.client_port))
        except OSError:
            self._sock.sendto(pkt, (self.prefix + ".255", self.client_port))

    def _handle(self, pkt):
        opts = pkt["opts"]
        mtype = opts.get(53, b"\x00")[0]
        mac = mac_str(pkt["chaddr"])
        host = opts.get(12, b"").decode("ascii", "replace")
        is_node = host.lower().startswith("star-")
        who = f"{mac} ({host or 'device'})"
        wanted = socket.inet_ntoa(opts[50]) if 50 in opts and len(opts[50]) == 4 else ""
        if not wanted and pkt["ciaddr"] != b"\x00\x00\x00\x00":
            wanted = socket.inet_ntoa(pkt["ciaddr"])

        if mtype in (DISCOVER, REQUEST) and is_node and not self.allow_nodes():
            self.log("info", f"DHCP {NAMES[mtype]} from {who} ignored: DHCP for nodes is OFF")
            return
        if mtype == DISCOVER:
            ip = self._pick(mac, is_node, wanted)
            if ip is None:
                self.log("bad", f"DHCP DISCOVER from {who}: no free address left")
                return
            self.offers[mac] = (ip, time.time())
            self.log("info", f"DHCP DISCOVER from {who}  ->  OFFER {ip}")
            self._send(pkt, OFFER, ip)
        elif mtype == REQUEST:
            sid = opts.get(54)
            if sid is not None and sid != socket.inet_aton(self.server_ip):
                return                                      # the device chose another DHCP server
            lease = self.leases.get(mac)
            offered = self.offers.get(mac, ("", 0))[0]
            expected = offered or (lease["ip"] if lease and lease["expires"] > time.time() else "")
            lo, hi = self.node_pool if is_node else self.guest_pool
            ok = bool(wanted) and (wanted == expected or
                                   (not expected and wanted.startswith(self.prefix + ".") and
                                    lo <= int(wanted.split(".")[-1]) <= hi and wanted not in self._in_use(mac)))
            if ok:
                self.leases[mac] = {"ip": wanted, "host": host, "node": is_node,
                                    "expires": time.time() + self.lease_secs}
                self.offers.pop(mac, None)
                self.log("ok", f"DHCP REQUEST from {who}  ->  ACK {wanted}  (lease {self.lease_secs} s)")
                self._send(pkt, ACK, wanted)
            else:
                self.log("bad", f"DHCP REQUEST from {who} for {wanted or '?'}  ->  NAK")
                self._send(pkt, NAK, "0.0.0.0")
        elif mtype == RELEASE:
            if self.leases.pop(mac, None):
                self.log("info", f"DHCP RELEASE from {who}")

    def leases_list(self):
        now = time.time()
        rows = [{"ip": l["ip"], "mac": m, "host": l["host"] or "device", "node": l["node"],
                 "left": int(l["expires"] - now)} for m, l in self.leases.items() if l["expires"] > now]
        return sorted(rows, key=lambda r: [int(x) for x in r["ip"].split(".")])
