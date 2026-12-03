#!/usr/bin/env python3
"""
STAR NETWORK - HUB (Raspberry Pi 3B+)

Starts the Flask web portal and DHCP server immediately on boot so you can
connect to StarNet Wi-Fi from your phone/laptop and manually turn the hub ON/OFF.

Run with:  sudo python3 hub.py          (starts portal + DHCP; hub TCP starts OFF)
           sudo python3 hub.py --on     (also turns the hub TCP server ON immediately)
"""
import argparse
import asyncio
import collections
import json
import math
import random
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

from dhcp import DhcpServer

TCP_PORT = 9000
WEB_PORT = 80
HUB_IP = "10.42.0.1"
MAX_TEXT = 36                 # longest message text (fits on all screens)
NOTICE_SECS = 4.0             # how long the "message for hub" pop-up stays on screen

# ---- settings changeable from web portal or terminal ----
settings = {
    "screen_logs": False,     # show 5 log lines on the Pi's 2" screen
    "verbose_logs": False,    # show extra technical info in the IP message log
    "dhcp_nodes": True,       # assign Pico node IPs via DHCP (else static .11-.14)
}

hub_state = {
    "online": False,          # hub TCP server starts OFF until turned ON manually
    "started_at": 0.0,
}

# ---- 2" ILI9225 screen is 176 x 220 ----
W, H = 176, 220
COLORS = {
    "N1": (0, 200, 255),
    "N2": (255, 80, 200),
    "N3": (255, 190, 0),
    "N4": (110, 255, 120),
    "HUB": (150, 90, 255),
}
POS_D = {"N1": (32, 58), "N2": (144, 58), "N3": (32, 148), "N4": (144, 148)}
HUB_D = (88, 103)
POS_L = {"N1": (30, 44), "N2": (146, 44), "N3": (30, 116), "N4": (146, 116)}
HUB_L = (88, 80)

nodes = {
    k: {"online": False, "writer": None, "ip": "", "port": 0, "last": 0, "tx": 0, "rx": 0}
    for k in POS_D
}
moving = []                   # active message animations only
count = {"messages": 0}
last_msg = {"who": "", "line": ""}                         # newest message TO THE HUB
notice = {"who": "", "ip": "", "text": "", "start": 0.0}   # pop-up for messages TO THE HUB
BOOT_TIME = time.time()

LOG = collections.deque(maxlen=400)
HB = collections.deque(maxlen=300)
LOG_LOCK = threading.Lock()
LOG_ID = [0]
HB_ID = [0]
SEQ_ID = [0]
LOOP = None
TCP_SERVER = None
ONLINE_TASK = None
DHCP = None


def clean_text(s):
    return " ".join(str(s or "").split())


def ip_of(name):
    if name == "HUB":
        return HUB_IP
    return nodes.get(name, {}).get("ip") or "?"


def port_of(name):
    if name == "HUB":
        return TCP_PORT
    return nodes.get(name, {}).get("port") or 0


def add_log(kind, text, src=None, dst=None, level="info", event=None, node=None,
            to=None, hop="", nbytes=0):
    text = clean_text(text)
    with LOG_LOCK:
        LOG_ID[0] += 1
        lid = LOG_ID[0]
        if kind == "msg":
            SEQ_ID[0] += 1
            seq = SEQ_ID[0]
        else:
            seq = 0
    src_ip = ip_of(src) if src else ""
    dst_ip = ip_of(dst) if dst else ""
    src_port = port_of(src) if src else 0
    dst_port = port_of(dst) if dst else 0
    detail = ""
    if kind == "msg":
        detail = (
            f"TCP:{TCP_PORT} · Hop {hop or '1/1'} · {nbytes}B · seq=#{seq} · "
            f":{src_port or '?'}→:{dst_port or '?'}"
        )
    entry = {
        "id": lid,
        "ts": time.strftime("%H:%M:%S"),
        "kind": kind,
        "level": level,
        "text": text,
        "src": src or "",
        "dst": dst or "",
        "src_ip": src_ip,
        "dst_ip": dst_ip,
        "src_port": src_port,
        "dst_port": dst_port,
        "event": event or "",
        "node": node or "",
        "to": to or "",
        "hop": hop,
        "bytes": nbytes,
        "seq": seq,
        "detail": detail,
    }
    with LOG_LOCK:
        LOG.append(entry)
    if kind == "msg":
        extra = f" [{detail}]" if settings["verbose_logs"] and detail else ""
        print(f"[{entry['ts']}] {src} {src_ip} -> {dst} {dst_ip} | {text}{extra}")
    else:
        print(f"[{entry['ts']}] {text}")


def add_hb(text, src, dst):
    """Record heartbeats for the portal's HEARTBEAT tab (not printed to CLI by default)."""
    text = clean_text(text)
    src_ip = ip_of(src)
    dst_ip = ip_of(dst)
    with LOG_LOCK:
        HB_ID[0] += 1
        hid = HB_ID[0]
        entry = {
            "id": hid,
            "ts": time.strftime("%H:%M:%S"),
            "kind": "hb",
            "level": "info",
            "text": text,
            "src": src,
            "dst": dst,
            "src_ip": src_ip,
            "dst_ip": dst_ip,
            "src_port": port_of(src),
            "dst_port": port_of(dst),
            "event": "",
            "node": "",
            "detail": f"TCP:{TCP_PORT} · keepalive",
        }
        HB.append(entry)


def log_hop(src, dst, text, to=None, hop="1/1"):
    count["messages"] += 1
    nbytes = len(text.encode("utf-8"))
    add_log("msg", text, src, dst, to=to or dst, hop=hop, nbytes=nbytes)


# ---------------------------------------------------------------- networking
def write_line(writer, data):
    writer.write((json.dumps(data) + "\n").encode())


async def pass_on(source, message):
    """Hop 1: node -> HUB. If addressed to another node, Hop 2: HUB -> target."""
    text = clean_text(message.get("text", ""))[:MAX_TEXT]
    to = message.get("to", "HUB")
    nodes[source]["tx"] += 1

    if to == "HUB":
        log_hop(source, "HUB", text, to="HUB", hop="1/1")
        moving.append({"src": source, "dst": "HUB", "start": time.time()})
        last_msg.update(who=source, line=f"{source} > HUB: {text}")
        notice.update(who=source, ip=ip_of(source), text=text, start=time.time())
        return

    log_hop(source, "HUB", text, to="ALL" if to == "*" else to, hop="1/2")
    if to == "*":
        targets = [k for k, v in nodes.items() if v["online"] and k != source]
        if not targets:
            add_log("sys", "no other node is online", level="bad")
    else:
        targets = [to]

    last_msg.update(who=source, line=f"{source} > {'ALL' if to == '*' else to}: {text}")
    for dest in targets:
        node = nodes.get(dest)
        if node is None or not node["online"]:
            add_log("sys", f"{dest} is offline - not delivered", level="bad")
            continue
        try:
            write_line(node["writer"], {"t": "msg", "from": source, "text": text})
            await node["writer"].drain()
            node["rx"] += 1
            log_hop("HUB", dest, text, to=dest, hop="2/2")
            moving.append({"src": source, "dst": dest, "start": time.time()})
        except Exception:
            node["online"] = False


async def hub_send(targets=None, text="Hello from HUB", origin="terminal"):
    """Hub sends a message to chosen nodes (or all online nodes)."""
    if not hub_state["online"]:
        add_log("sys", "Hub is offline - turn it ON first", level="bad")
        return []
    text = clean_text(text or "Hello from HUB")[:MAX_TEXT]
    add_log("sys", f"{origin}: HUB sends to {','.join(targets) if targets else 'ALL'}", level="info")
    last_msg.update(who="HUB", line=f"HUB > {targets[0] if targets else 'ALL'}: {text}")
    delivered = []
    for dest in (targets or list(nodes)):
        node = nodes.get(dest)
        if node is None or not node["online"]:
            if targets:
                add_log("sys", f"{dest} is offline - not delivered", level="bad")
            continue
        try:
            write_line(node["writer"], {"t": "msg", "from": "HUB", "text": text})
            await node["writer"].drain()
            node["rx"] += 1
            log_hop("HUB", dest, text, to=dest, hop="1/1")
            moving.append({"src": "HUB", "dst": dest, "start": time.time()})
            delivered.append(dest)
        except Exception:
            node["online"] = False
    if not delivered and not targets:
        add_log("sys", "nobody is online to receive it", level="bad")
    return delivered


async def handle_node(reader, writer):
    node_id = None
    peer = writer.get_extra_info("peername")
    ip = peer[0] if peer else "?"
    pport = peer[1] if peer else 0
    reason = "closed"
    add_log("sys", f"TCP connection from {ip}:{pport}")
    try:
        first_line = await asyncio.wait_for(reader.readline(), 10)
        if not first_line:
            add_log("sys", f"{ip} connected and left")
            return
        node_id = json.loads(first_line)["id"]
        if node_id not in nodes:
            nodes[node_id] = {"online": False, "writer": None, "ip": "", "port": 0, "last": 0, "tx": 0, "rx": 0}
        node = nodes[node_id]
        old = node["writer"]
        if old is not None and old is not writer:
            try:
                old.close()
            except Exception:
                pass
        node.update(online=True, writer=writer, ip=ip, port=pport, last=time.time())
        add_log("sys", f"{node_id} joined the network ({ip}:{pport})", level="ok", event="join", node=node_id)
        while hub_state["online"]:
            line = await asyncio.wait_for(reader.readline(), 8)
            if not line:
                break
            node["last"] = time.time()
            data = json.loads(line)
            kind = data.get("t")
            if kind == "msg":
                await pass_on(node_id, data)
            elif kind == "alive":
                add_hb("alive", node_id, "HUB")
    except asyncio.TimeoutError:
        reason = "no signal for 8 s"
    except Exception as e:
        reason = repr(e)
    finally:
        if node_id and nodes[node_id]["writer"] is writer:
            nodes[node_id]["online"] = False
            nodes[node_id]["writer"] = None
            add_log("sys", f"{node_id} left the network ({ip}): {reason}", level="bad", event="leave", node=node_id)
        elif node_id is None and reason != "closed":
            add_log("sys", f"{ip} disconnected: {reason}")
        try:
            writer.close()
        except Exception:
            pass


async def send_online_list():
    """Every second tell all nodes who is online."""
    while hub_state["online"]:
        await asyncio.sleep(1)
        if not hub_state["online"]:
            break
        online = [k for k, v in nodes.items() if v["online"]]
        info = {"t": "list", "nodes": {k: v["online"] for k, v in nodes.items()}}
        for name in online:
            try:
                write_line(nodes[name]["writer"], info)
                add_hb("online list: " + (" ".join(online) or "-"), "HUB", name)
            except Exception:
                nodes[name]["online"] = False


async def start_hub():
    global TCP_SERVER, ONLINE_TASK
    if hub_state["online"]:
        return True, "Hub is already online"
    TCP_SERVER = await asyncio.start_server(handle_node, "0.0.0.0", TCP_PORT)
    hub_state["online"] = True
    hub_state["started_at"] = time.time()
    ONLINE_TASK = asyncio.create_task(send_online_list())
    mode = "DHCP" if settings["dhcp_nodes"] else "Static"
    add_log("sys", f"Hub turned ON ({HUB_IP}:{TCP_PORT}, node IP mode: {mode})", level="ok")
    return True, "Hub is now ONLINE"


async def stop_hub():
    global TCP_SERVER, ONLINE_TASK
    if not hub_state["online"]:
        return True, "Hub is already offline"
    hub_state["online"] = False
    if ONLINE_TASK:
        ONLINE_TASK.cancel()
        ONLINE_TASK = None
    for v in nodes.values():
        w = v["writer"]
        if w is not None:
            try:
                w.close()
            except Exception:
                pass
        v["online"] = False
        v["writer"] = None
    moving.clear()
    if TCP_SERVER:
        TCP_SERVER.close()
        try:
            await TCP_SERVER.wait_closed()
        except Exception:
            pass
        TCP_SERVER = None
    add_log("sys", "Hub turned OFF (all nodes disconnected)", level="bad")
    return True, "Hub is now OFFLINE"


# ---------------------------------------------------------------- commands + web hooks
HELP = """Commands:
  hub on|off           turn the hub TCP server on or off
  dhcp on|off          toggle DHCP IP assignment for Pico nodes (best set before hub on)
  all <message>        hub sends a message to every node  (ENTER = "Hello from HUB")
  send N2 <message>    hub sends a message to one node
  list                 show nodes, IP addresses and status
  screenlog on|off     show 5 log lines on the Pi's 2" screen
  info on|off          toggle extra technical info in the IP message log
  leases               show active DHCP leases
  status               show current hub & settings status
  help                 show this list"""


def set_setting(key, value):
    value = bool(value)
    if key == "dhcp_nodes" and hub_state["online"]:
        add_log("sys", "DHCP for Pico nodes is locked while hub is ON", level="bad")
        return
    if key not in settings or settings[key] == value:
        return
    settings[key] = value
    labels = {
        "screen_logs": "Logs on the Pi screen",
        "verbose_logs": "Technical log details",
        "dhcp_nodes": "DHCP for Pico nodes",
    }
    add_log("sys", f"{labels[key]} turned {'on' if value else 'off'}", level="info")


def run_command(line):
    line = line.strip()
    parts = line.split(None, 2)
    cmd = parts[0].lower() if parts else "all"
    if cmd == "hub":
        if len(parts) < 2 or parts[1].lower() not in ("on", "off"):
            return "usage: hub on|off"
        fut = asyncio.run_coroutine_threadsafe(
            start_hub() if parts[1].lower() == "on" else stop_hub(), LOOP
        )
        ok, msg = fut.result(timeout=5)
        return msg
    if cmd == "dhcp":
        if len(parts) < 2 or parts[1].lower() not in ("on", "off"):
            return "usage: dhcp on|off"
        set_setting("dhcp_nodes", parts[1].lower() == "on")
        return ""
    if cmd == "all":
        text = line.split(None, 1)[1] if len(parts) > 1 else "Hello from HUB"
        asyncio.run_coroutine_threadsafe(hub_send(None, text, "terminal"), LOOP)
        return ""
    if cmd == "send" and len(parts) >= 2:
        text = parts[2] if len(parts) > 2 else "Hello from HUB"
        asyncio.run_coroutine_threadsafe(hub_send([parts[1].upper()], text, "terminal"), LOOP)
        return ""
    if cmd == "list":
        return "\n".join(
            f"{name}  {v['ip'] or '-':<14} {'ONLINE' if v['online'] else 'OFFLINE'}"
            for name, v in nodes.items()
        )
    if cmd in ("screenlog", "info"):
        if len(parts) < 2 or parts[1].lower() not in ("on", "off"):
            return f"usage: {cmd} on|off"
        key = "screen_logs" if cmd == "screenlog" else "verbose_logs"
        set_setting(key, parts[1].lower() == "on")
        return ""
    if cmd == "leases":
        rows = DHCP.leases_list() if DHCP else []
        if not rows:
            return "no active DHCP leases"
        return "\n".join(
            f"{r['ip']:<14} {r['mac']}  {r['host']:<12} {'NODE' if r['node'] else 'DEV'}  {r['left']}s"
            for r in rows
        )
    if cmd == "status":
        return (
            f"hub power    : {'ON' if hub_state['online'] else 'OFF'}\n"
            f"dhcp nodes   : {'on' if settings['dhcp_nodes'] else 'off'}\n"
            f"screen logs  : {'on' if settings['screen_logs'] else 'off'}\n"
            f"more info    : {'on' if settings['verbose_logs'] else 'off'}"
        )
    return HELP


def terminal():
    if not sys.stdin or not sys.stdin.isatty():
        return
    print(HELP)
    while True:
        try:
            line = input("hub> ")
        except EOFError:
            return
        out = run_command(line)
        if out:
            print(out)


def web_send(to, text):
    if not hub_state["online"]:
        return False, "hub is offline — turn it ON first"
    to = to.upper()
    if to != "ALL" and to not in nodes:
        return False, "unknown node"
    future = asyncio.run_coroutine_threadsafe(
        hub_send(None if to == "ALL" else [to], text, "web"), LOOP
    )
    try:
        delivered = future.result(timeout=5)
    except Exception as e:
        return False, str(e)
    if not delivered:
        return False, "nobody online received it"
    return True, "delivered to " + ", ".join(delivered)


def web_settings(data):
    for key in ("screen_logs", "verbose_logs", "dhcp_nodes"):
        if key in data:
            set_setting(key, data[key])
    return dict(settings)


def web_power(online):
    coro = start_hub() if online else stop_hub()
    future = asyncio.run_coroutine_threadsafe(coro, LOOP)
    try:
        return future.result(timeout=5)
    except Exception as e:
        return False, str(e)


def get_state(since=0, hb_since=0):
    with LOG_LOCK:
        logs = [e for e in LOG if e["id"] > since][-150:]
        last_id = LOG_ID[0]
        hb_logs = [e for e in HB if e["id"] > hb_since][-200:]
        hb_last = HB_ID[0]
    snapshot = list(nodes.items())
    uptime = int(time.time() - hub_state["started_at"]) if hub_state["online"] else 0
    return {
        "hub": {
            "ip": HUB_IP,
            "ssid": "StarNet",
            "tcp_port": TCP_PORT,
            "online": hub_state["online"],
            "uptime": uptime,
            "boot_uptime": int(time.time() - BOOT_TIME),
        },
        "dhcp": {
            "running": bool(DHCP and DHCP.running),
            "error": DHCP.error if DHCP else "",
            "leases": DHCP.leases_list() if DHCP else [],
        },
        "nodes": {
            k: {"online": v["online"], "ip": v["ip"], "port": v["port"], "tx": v["tx"], "rx": v["rx"]}
            for k, v in snapshot
        },
        "messages": count["messages"],
        "online": sum(1 for _, v in snapshot if v["online"]),
        "total": len(snapshot),
        "max_text": MAX_TEXT,
        "settings": dict(settings),
        "logs": logs,
        "last_id": last_id,
        "hb_logs": hb_logs,
        "hb_last_id": hb_last,
    }


# ---------------------------------------------------------------- 2" screen
def get_font(size, bold=False):
    name = "DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf"
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/" + name, size)
    except Exception:
        return ImageFont.load_default()


BIG, SMALL, TINY, TINYB = get_font(12, True), get_font(9, True), get_font(8), get_font(8, True)
_rng = random.Random(7)
BG_STARS = [(_rng.randrange(2, W - 2), _rng.randrange(18, 180), _rng.random() * 6.28)
            for _ in range(46)]


def fade(color, k):
    return tuple(max(0, min(255, int(c * k))) for c in color)


def mix(a, b, k):
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))


def star_points(cx, cy, outer, inner):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = outer if i % 2 == 0 else inner
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return pts


def wrap(d, text, font, max_w, max_lines):
    lines, cur = [], ""
    for word in text.split(" "):
        while d.textlength(word, font=font) > max_w:
            cut = len(word)
            while cut > 1 and d.textlength(word[:cut], font=font) > max_w:
                cut -= 1
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:cut])
            word = word[cut:]
        test = (cur + " " + word).strip()
        if d.textlength(test, font=font) <= max_w:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines[:max_lines]


def screen_log_lines(n):
    with LOG_LOCK:
        items = list(LOG)[-n:]
    lines = []
    for e in items:
        if e["kind"] == "msg":
            lines.append((f"{e['src_ip']}>{e['dst_ip']} {e['text']}",
                          COLORS.get(e["src"], (200, 200, 200))))
        else:
            colour = {"ok": (0, 255, 140), "bad": (255, 90, 110)}.get(e["level"], (150, 160, 200))
            lines.append((e["text"], colour))
    return lines


def new_canvas(t, y0, y1):
    img = Image.new("RGB", (W, H), (7, 9, 24))
    d = ImageDraw.Draw(img)
    for x, y, ph in BG_STARS:
        if y0 <= y <= y1:
            b = 0.30 + 0.70 * (0.5 + 0.5 * math.sin(t * 1.6 + ph))
            d.point((x, y), fill=fade((190, 205, 255), b))
    return img, d


def title_bar(d):
    base = COLORS["HUB"] if hub_state["online"] else (95, 60, 95)
    for i in range(36):
        d.rectangle([i * 5, 0, i * 5 + 5, 15], fill=fade(base, 0.18 + 0.82 * i / 35))
    #d.text((6, 3), f"STAR HUB  {HUB_IP}", font=SMALL, fill=(8, 6, 24))
    d.text((6, 3), f"STAR HUB", font=SMALL, fill=(8, 6, 24))
    '''if hub_state["online"]:
        up = sum(1 for v in nodes.values() if v["online"])
        label = f"{up}/{len(nodes)}"
    else:
        label = "OFF"'''
    if hub_state["online"]:
        label = f"{HUB_IP}"
    else:
        label = "OFF"
    d.text((W - 7 - d.textlength(label, font=SMALL), 3), label, font=SMALL, fill=(8, 6, 24))


def glow(d, xy, r, colour, strength=0.22):
    for i, extra in enumerate((9, 6, 3)):
        d.ellipse([xy[0] - r - extra, xy[1] - r - extra, xy[0] + r + extra, xy[1] + r + extra],
                  fill=mix((7, 9, 24), colour, strength * (i + 1) / 2.2))


def draw_star(d, t, pos, hub_xy, nr, hr, ip_dy):
    """Hub in the middle, four nodes around it. Dots animate ONLY when messages move."""
    hx, hy = hub_xy
    for name, (x, y) in pos.items():
        on = nodes[name]["online"]
        if on:
            d.line([(hx, hy), (x, y)], fill=fade(COLORS[name], 0.45), width=3)
            d.line([(hx, hy), (x, y)], fill=COLORS[name], width=1)
        else:
            for s in range(0, 10, 2):
                a, b = s / 10, (s + 1) / 10
                d.line([(hx + (x - hx) * a, hy + (y - hy) * a),
                        (hx + (x - hx) * b, hy + (y - hy) * b)], fill=(95, 42, 55))

    live = []
    for m in moving:
        p = (time.time() - m["start"]) / 0.8
        if p >= 1:
            continue
        live.append(m)
        sx, sy = pos.get(m["src"], hub_xy)
        ex, ey = pos.get(m["dst"], hub_xy)
        if m["src"] == "HUB":
            x, y = hx + (ex - hx) * p, hy + (ey - hy) * p
        elif m["dst"] == "HUB":
            x, y = sx + (hx - sx) * p, sy + (hy - sy) * p
        elif p < 0.5:
            x, y = sx + (hx - sx) * p * 2, sy + (hy - sy) * p * 2
        else:
            q = (p - 0.5) * 2
            x, y = hx + (ex - hx) * q, hy + (ey - hy) * q
        c = COLORS.get(m["src"], (255, 255, 255))
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=fade(c, 0.38))
        d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(255, 255, 255))
    moving[:] = live

    r = hr + 4 + 2 * math.sin(t * 3)
    d.ellipse([hx - hr * 2.1, hy - hr * 2.1, hx + hr * 2.1, hy + hr * 2.1], outline=(28, 34, 72))
    glow(d, hub_xy, hr, COLORS["HUB"], 0.28)
    d.ellipse([hx - r, hy - r, hx + r, hy + r], outline=(105, 70, 200))
    d.ellipse([hx - hr, hy - hr, hx + hr, hy + hr], fill=(120, 74, 230), outline=(210, 185, 255))
    d.polygon(star_points(hx, hy + 1, hr * 0.78, hr * 0.32), fill=(255, 244, 205))

    for name, (x, y) in pos.items():
        node = nodes[name]
        on = node["online"]
        c = COLORS[name]
        if on:
            glow(d, (x, y), nr, c, 0.24)
        d.ellipse([x - nr, y - nr, x + nr, y + nr], fill=c if on else (58, 62, 82),
                  outline=(235, 242, 255) if on else (96, 98, 116))
        if on:
            d.ellipse([x - nr + 2, y - nr + 2, x + nr - 2, y + nr - 2], outline=fade((255, 255, 255), 0.35))
        d.text((x - d.textlength(name, font=BIG) / 2, y - 7), name, font=BIG, fill=(8, 6, 24))
        text = node["ip"] if (on and node["ip"]) else "OFFLINE"
        colour = c if on else (255, 70, 90)
        width = d.textlength(text, font=TINY)
        tx = max(2, min(W - 2 - width, x - width / 2))
        d.text((tx, y + ip_dy), text, font=TINY, fill=colour)


def notice_overlay(img):
    """Compact pop-up at center-top when a node sends a message TO THE HUB."""
    age = time.time() - notice["start"]
    if not notice["start"] or age > NOTICE_SECS:
        return img
    alpha = int(235 * min(1.0, (NOTICE_SECS - age) / 0.6))
    colour = COLORS.get(notice["who"], (200, 200, 255))
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    x0, x1, y0, y1 = 12, W - 12, 18, 55
    od.rounded_rectangle([x0, y0, x1, y1], radius=7, fill=(9, 11, 30, alpha),
                         outline=colour + (alpha,), width=1)
    hdr = f"TO HUB · {notice['who']} ({notice['ip']})"
    od.text((x0 + 6, y0 + 4), hdr[:28], font=TINY, fill=colour + (alpha,))
    for i, line in enumerate(wrap(od, notice["text"], TINYB, x1 - x0 - 12, 2)):
        od.text((x0 + 6, y0 + 15 + i * 10), line, font=TINYB, fill=(255, 255, 255, alpha))
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def draw_offline(t):
    img, d = new_canvas(t, 18, 215)
    title_bar(d)
    hx, hy = 88, 90
    pulse = 28 + 3 * math.sin(t * 2.2)
    d.ellipse([hx - pulse, hy - pulse, hx + pulse, hy + pulse], outline=(62, 52, 108))
    d.ellipse([hx - 23, hy - 23, hx + 23, hy + 23], fill=(22, 24, 48), outline=(105, 85, 155))
    d.polygon(star_points(hx, hy + 1, 14, 5.8), fill=(125, 130, 170))
    msg = "HUB OFFLINE"
    d.text((W / 2 - d.textlength(msg, font=BIG) / 2, 128), msg, font=BIG, fill=(255, 100, 120))
    p1 = f"Portal: http://{HUB_IP}" + (f":{WEB_PORT}" if WEB_PORT != 80 else "")
    d.text((W / 2 - d.textlength(p1, font=TINY) / 2, 148), p1, font=TINY, fill=(160, 180, 230))
    dhcp_txt = f"Node DHCP: {'ON' if settings['dhcp_nodes'] else 'OFF (Static)'}"
    d.text((W / 2 - d.textlength(dhcp_txt, font=TINY) / 2, 162), dhcp_txt, font=TINY, fill=(0, 220, 180))
    hint = "Turn ON from Web Portal"
    d.text((W / 2 - d.textlength(hint, font=TINY) / 2, 184), hint, font=TINY, fill=(130, 140, 180))
    return img


def draw_normal(t):
    img, d = new_canvas(t, 18, 182)
    title_bar(d)
    draw_star(d, t, POS_D, HUB_D, 17, 19, ip_dy=21)

    up = sum(1 for v in nodes.values() if v["online"])
    d.rounded_rectangle([4, 183, W - 5, 217], radius=8, fill=(13, 15, 38), outline=(105, 82, 210))
    up_txt = f"UP {up}/{len(nodes)}"
    uw = int(d.textlength(up_txt, font=TINYB))
    d.rounded_rectangle([9, 186, 9 + uw + 8, 197], radius=3, fill=(18, 52, 46) if up else (52, 22, 34))
    d.text((13, 186), up_txt, font=TINYB, fill=(0, 255, 140) if up else (255, 90, 110))
    d.text((9 + uw + 14, 186), f"Msgs {count['messages']}", font=TINYB, fill=(170, 185, 235))
    line = last_msg["line"] or "no messages yet"
    colour = COLORS.get(last_msg["who"], (255, 255, 255)) if last_msg["line"] else (110, 120, 160)
    for i, part in enumerate(wrap(d, line, TINY, W - 24, 2)):
        d.text((11, 199 + i * 10), part, font=TINY, fill=colour)
    return notice_overlay(img)


def draw_with_logs(t):
    img, d = new_canvas(t, 18, 146)
    title_bar(d)
    draw_star(d, t, POS_L, HUB_L, 14, 15, ip_dy=17)
    d.rounded_rectangle([3, 149, W - 4, H - 3], radius=7, fill=(12, 14, 33), outline=(66, 54, 140))
    y = 154
    for text, colour in screen_log_lines(5):
        d.text((8, y), text[:33], font=TINY, fill=colour)
        y += 12
    return notice_overlay(img)


def draw_frame(t):
    if not hub_state["online"]:
        return draw_offline(t)
    return draw_with_logs(t) if settings["screen_logs"] else draw_normal(t)


def screen_thread():
    try:
        from ili9225 import ILI9225
        lcd = ILI9225()
    except Exception as e:
        print("No screen found, running without it:", e)
        return
    while True:
        start = time.time()
        lcd.show(draw_frame(start))
        time.sleep(max(0, 0.05 - (time.time() - start)))


# ---------------------------------------------------------------- start
def start_portal():
    try:
        import portal
    except ImportError:
        add_log("sys", "Web portal off (install python3-flask)", level="bad")
        return
    threading.Thread(
        target=portal.run,
        args=(get_state, web_send, web_settings, web_power, WEB_PORT),
        daemon=True,
    ).start()
    url = f"http://{HUB_IP}" + (f":{WEB_PORT}" if WEB_PORT != 80 else "")
    add_log("sys", f"Web portal ready: {url}", level="ok")


async def main(autostart=False):
    global LOOP, DHCP
    LOOP = asyncio.get_running_loop()
    DHCP = DhcpServer(
        server_ip=HUB_IP,
        allow_nodes=lambda: settings["dhcp_nodes"],
        log=lambda lvl, txt: add_log("sys", txt, level=lvl),
    )
    DHCP.start()
    start_portal()
    if autostart:
        await start_hub()
    else:
        url = f"http://{HUB_IP}" + (f":{WEB_PORT}" if WEB_PORT != 80 else "")
        add_log("sys", f"Hub is OFF. Open {url} to turn it ON.", level="info")
    threading.Thread(target=terminal, daemon=True).start()
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Star Network Hub")
    parser.add_argument("--on", action="store_true", help="Turn the hub TCP server ON immediately at startup")
    args = parser.parse_args()
    threading.Thread(target=screen_thread, daemon=True).start()
    try:
        asyncio.run(main(autostart=args.on))
    except KeyboardInterrupt:
        if DHCP:
            DHCP.stop()
