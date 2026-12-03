"""
STAR NETWORK - NODE (Raspberry Pi Pico 2 W)
Save this as main.py on the Pico (with st7735.py).
Change NODE_ID on each Pico: N1, N2, N3, N4.

The node starts with its cable REMOVED. Press the Red button to plug it in.

Black button (GP14): send MESSAGE (cycles HUB -> other nodes -> ALL -> HUB)
Red button   (GP21): single click = plug in / remove cable
                     double click = unplug & clear Wi-Fi / DHCP lease
"""
import network
import uasyncio as asyncio
import json
import time
from machine import Pin
from st7735 import make_display, rgb

# ---------------- settings ----------------
NODE_ID = "N1"                      # <-- CHANGE FOR EACH PICO (N1, N2, N3, N4)
WIFI_NAME, WIFI_PASSWORD = "StarNet", "starnet123"
HUB_IP, HUB_PORT = "10.42.0.1", 9000
MESSAGE = "Hello!"                  # text sent by Black button (max 30 chars)
STATIC_IPS = {"N1": "10.42.0.11", "N2": "10.42.0.12",
              "N3": "10.42.0.13", "N4": "10.42.0.14"}

COLORS = {"N1": (0, 200, 255), "N2": (255, 80, 200),
          "N3": (255, 190, 0), "N4": (110, 255, 120)}
MY = COLORS.get(NODE_ID, (255, 255, 255))

tft = make_display()
f = tft.fb
BG = rgb(7, 9, 24)
CARD = rgb(13, 16, 40)
WHITE = rgb(255, 255, 255)
GREY = rgb(120, 132, 175)
GREEN = rgb(0, 255, 145)
RED = rgb(255, 65, 85)
YELLOW = rgb(255, 195, 40)
BLACK = rgb(0, 0, 0)
HUB_COLOR = rgb(150, 90, 255)
HUB_DIM = rgb(58, 36, 110)
MY_COLOR = rgb(*MY)
MY_DIM = rgb(MY[0] // 3, MY[1] // 3, MY[2] // 3)
STAR_DIM = rgb(55, 65, 115)
STAR_BRIGHT = rgb(210, 225, 255)
STARS = ((12, 20), (66, 18), (92, 22), (148, 20), (74, 42), (96, 44), (18, 56), (144, 57))

# Tiny 3x5 bitmap font so IP addresses (e.g. 10.42.0.101) fit on ONE line
MINI_FONT = {
    "0": (0b111, 0b101, 0b101, 0b101, 0b111),
    "1": (0b010, 0b110, 0b010, 0b010, 0b111),
    "2": (0b111, 0b001, 0b111, 0b100, 0b111),
    "3": (0b111, 0b001, 0b111, 0b001, 0b111),
    "4": (0b101, 0b101, 0b111, 0b001, 0b001),
    "5": (0b111, 0b100, 0b111, 0b001, 0b111),
    "6": (0b111, 0b100, 0b111, 0b101, 0b111),
    "7": (0b111, 0b001, 0b001, 0b010, 0b010),
    "8": (0b111, 0b101, 0b111, 0b101, 0b111),
    "9": (0b111, 0b101, 0b111, 0b001, 0b111),
    ".": (0b000, 0b000, 0b000, 0b000, 0b010),
    ":": (0b000, 0b010, 0b000, 0b010, 0b000),
}


def draw_mini_centered(text, cx, y, color):
    w = len(text) * 4 - 1
    x0 = max(2, min(158 - w, cx - w // 2))
    for i, ch in enumerate(text):
        rows = MINI_FONT.get(ch)
        if not rows:
            continue
        gx = x0 + i * 4
        for ry, bits in enumerate(rows):
            for rx in range(3):
                if bits & (1 << (2 - rx)):
                    f.pixel(gx + rx, y + ry, color)


def draw_star_icon(cx, cy, color):
    """Small 5-point star inside the HUB circle."""
    pts = [
        (0, -6), (2, -2), (6, -2), (3, 1), (4, 5),
        (0, 3), (-4, 5), (-3, 1), (-6, -2), (-2, -2),
    ]
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        f.line(cx + x1, cy + y1, cx + x2, cy + y2, color)
    f.fill_rect(cx - 1, cy - 1, 3, 3, color)


S = {
    "status": "OFFLINE",
    "plugged": False,
    "others": [],
    "sent": 0,
    "got": 0,
    "log": ["Press Red to plug in"],
    "dots": [],
    "next": 0,
    "writer": None,
    "last_who": "",
    "last_text": "",
    "my_ip": "",
    "reset_wifi": False,
}


def log(text):
    S["log"].append(text[:20])
    S["log"] = S["log"][-3:]


# ---------------- talking to the hub ----------------
async def send(data):
    w = S["writer"]
    if w is None:
        return
    try:
        w.write((json.dumps(data) + "\n").encode())
        await w.drain()
    except Exception:
        pass


def on_message(m):
    kind = m.get("t")
    if kind == "list":
        S["others"] = [k for k, v in m["nodes"].items() if v and k != NODE_ID]
    elif kind == "msg":
        S["got"] += 1
        S["dots"].append((time.ticks_ms(), -1))
        S["last_who"] = m["from"]
        S["last_text"] = m["from"] + ": " + str(m.get("text", ""))
        log("Got msg from " + m["from"])


async def keep_alive():
    while True:
        await asyncio.sleep(2)
        await send({"t": "alive"})


async def wait_for_hotspot(wlan):
    for _ in range(4):
        if not S["plugged"]:
            return False
        try:
            names = [ap[0].decode() for ap in wlan.scan()]
        except Exception:
            names = []
        if WIFI_NAME in names:
            return True
        await asyncio.sleep(1)
    return False


async def join_wifi(wlan, tries=4):
    """Join StarNet via DHCP; if hub DHCP for nodes is OFF, fall back to static IP."""
    host = "star-" + NODE_ID.lower()
    try:
        network.hostname(host)
    except Exception:
        try:
            wlan.config(dhcp_hostname=host)
        except Exception:
            pass

    for attempt in range(1, tries + 1):
        if not S["plugged"]:
            return False
        S["status"] = "JOINING"
        try:
            wlan.ifconfig("dhcp")
        except Exception:
            pass
        wlan.connect(WIFI_NAME, WIFI_PASSWORD)
        start = time.ticks_ms()
        static_applied = False
        while time.ticks_diff(time.ticks_ms(), start) < 12000:
            if wlan.isconnected():
                return True
            if not S["plugged"]:
                return False
            st = wlan.status()
            if st < 0:
                break
            # After 5.5s associated without a DHCP lease, apply static fallback IP
            if not static_applied and time.ticks_diff(time.ticks_ms(), start) > 5500:
                ip = STATIC_IPS.get(NODE_ID, "10.42.0.19")
                try:
                    wlan.ifconfig((ip, "255.255.255.0", HUB_IP, HUB_IP))
                    static_applied = True
                except Exception:
                    pass
            await asyncio.sleep_ms(250)
        print("wifi attempt", attempt, "status", wlan.status())
        await asyncio.sleep(2)
    return False


async def network_task():
    try:
        network.country("IN")
    except Exception:
        pass
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    try:
        wlan.config(pm=wlan.PM_NONE)
    except Exception:
        pass
    scanned = False
    while True:
        if S["reset_wifi"]:
            S["reset_wifi"] = False
            S["plugged"] = False
            S["my_ip"] = ""
            S["status"] = "OFFLINE"
            try:
                wlan.disconnect()
            except Exception:
                pass
            wlan.active(False)
            await asyncio.sleep_ms(200)
            wlan.active(True)
            scanned = False
            log("WiFi disconnected")
            continue
        if not S["plugged"]:
            S["status"] = "OFFLINE"
            await asyncio.sleep_ms(200)
            continue
        if not wlan.isconnected():
            S["my_ip"] = ""
            S["status"] = "JOINING"
            log("Connecting...")
            if not scanned:
                await wait_for_hotspot(wlan)
                scanned = True
            await join_wifi(wlan)
            if not S["plugged"]:
                continue
            if not wlan.isconnected():
                reasons = {-3: "Wrong password", -2: "StarNet not found", -1: "Wifi unstable"}
                S["status"] = "NO WIFI"
                log(reasons.get(wlan.status(), "Wifi timeout"))
                wlan.active(False)
                await asyncio.sleep(1)
                wlan.active(True)
                await asyncio.sleep(3)
                scanned = False
                continue
        S["my_ip"] = wlan.ifconfig()[0]
        writer = None
        alive_task = None
        joined = False
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(HUB_IP, HUB_PORT), 5
            )
            S["writer"] = writer
            await send({"t": "hello", "id": NODE_ID})
            S["status"] = "ONLINE"
            joined = True
            log("Joined the network")
            alive_task = asyncio.create_task(keep_alive())
            while S["plugged"]:
                line = await asyncio.wait_for(reader.readline(), 6)
                if not line:
                    raise OSError("hub closed link")
                try:
                    on_message(json.loads(line))
                except ValueError:
                    pass
        except Exception as e:
            print("network:", repr(e))
            log("Lost link" if joined else "Hub is offline")
        finally:
            if alive_task:
                alive_task.cancel()
            S["writer"] = None
            S["others"] = []
            if writer:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
        if not S["plugged"]:
            S["status"] = "OFFLINE"
        else:
            S["status"] = "JOINING" if joined else "NO HUB"
        await asyncio.sleep(2)


# ---------------- buttons ----------------
async def send_message():
    if S["status"] != "ONLINE":
        log("Not connected")
        return
    choices = ["HUB"] + S["others"] + (["ALL"] if len(S["others"]) > 1 else [])
    target = choices[S["next"] % len(choices)]
    S["next"] += 1
    S["sent"] += 1
    S["dots"].append((time.ticks_ms(), 1))
    S["last_who"] = NODE_ID
    S["last_text"] = "You > " + target + ": " + MESSAGE
    log("Sent msg to " + target)
    await send({"t": "msg", "to": "*" if target == "ALL" else target, "text": MESSAGE})


async def button_task():
    a = Pin(14, Pin.IN, Pin.PULL_UP)
    b = Pin(21, Pin.IN, Pin.PULL_UP)
    was_a = was_b = 1
    pending_b = False
    last_b = 0
    while True:
        now = time.ticks_ms()
        now_a, now_b = a.value(), b.value()
        if was_a and not now_a:
            await send_message()
        if was_b and not now_b:
            if pending_b and time.ticks_diff(now, last_b) < 350:
                pending_b = False
                S["plugged"] = False
                S["reset_wifi"] = True
                log("Disconnecting WiFi")
            else:
                pending_b = True
                last_b = now
        if pending_b and time.ticks_diff(now, last_b) >= 350:
            pending_b = False
            S["plugged"] = not S["plugged"]
            if S["plugged"]:
                log("Connecting..." if not S["my_ip"] else "Cable plugged in")
            else:
                log("Cable removed")
        was_a, was_b = now_a, now_b
        await asyncio.sleep_ms(30)


# ---------------- drawing on the screen ----------------
def draw():
    now = time.ticks_ms()
    f.fill(BG)

    # twinkling night-sky stars
    for i, (sx, sy) in enumerate(STARS):
        f.pixel(sx, sy, STAR_BRIGHT if (now // 480 + i) % 4 == 0 else STAR_DIM)

    # gradient header bar + accent line + status pill
    for i in range(20):
        k = 0.22 + 0.78 * i / 19
        f.fill_rect(i * 8, 0, 8, 14, rgb(int(MY[0] * k), int(MY[1] * k), int(MY[2] * k)))
    f.hline(0, 14, 160, MY_COLOR)
    f.text("NODE " + NODE_ID, 4, 3, BLACK)
    st = S["status"]
    pill_w = 8 * len(st) + 6
    pill_x = 158 - pill_w
    pill_c = GREEN if st == "ONLINE" else (YELLOW if st == "JOINING" else RED)
    f.fill_rect(pill_x, 2, pill_w, 10, pill_c)
    f.text(st, pill_x + 3, 3, BLACK)

    # [NODE] ------ [HUB]
    nx, hx, y = 40, 120, 31
    online = S["status"] == "ONLINE"
    if online:
        f.line(nx + 14, y - 1, hx - 15, y - 1, rgb(0, 90, 60))
        f.line(nx + 14, y, hx - 15, y, GREEN)
        f.line(nx + 14, y + 1, hx - 15, y + 1, rgb(0, 90, 60))
        ring = 14 + (now // 140) % 3
        f.ellipse(hx, y, ring, ring, HUB_DIM)
    else:
        for x in range(nx + 14, hx - 15, 7):
            f.hline(x, y, 3, rgb(120, 48, 60))
        f.text("x", (nx + hx) // 2 - 4, y - 11, RED)

    f.ellipse(nx, y, 14, 14, MY_DIM)
    f.ellipse(nx, y, 12, 12, MY_COLOR, True)
    f.text(NODE_ID, nx - 8, y - 3, BLACK)

    f.ellipse(hx, y, 14, 14, HUB_DIM)
    f.ellipse(hx, y, 12, 12, HUB_COLOR, True)
    draw_star_icon(hx, y, rgb(255, 244, 205))

    # moving dot ONLY when a message is actually travelling
    keep = []
    for start, direction in S["dots"]:
        p = time.ticks_diff(now, start) / 680
        if p >= 1:
            continue
        keep.append((start, direction))
        if direction < 0:
            p = 1 - p
        x = int((nx + 14) + ((hx - 15) - (nx + 14)) * p)
        f.ellipse(x, y, 5, 5, rgb(255, 255, 160))
        f.ellipse(x, y, 3, 3, WHITE, True)
    S["dots"] = keep

    # Compact 3x5 IP addresses on ONE line below each circle (only after Wi-Fi joins)
    if S["my_ip"]:
        draw_mini_centered(S["my_ip"], nx, 49, MY_COLOR)
        draw_mini_centered(HUB_IP, hx, 49, HUB_COLOR)

    # stats & peer list
    f.text("Sent:%d" % S["sent"], 4, 60, MY_COLOR)
    f.text("Received:%d" % S["got"], 62, 60, GREEN)
    f.text("Peers:" + (",".join(S["others"]) or "none")[:13], 4, 70, GREY)

    # beautified message card with colored top accent bar
    who = S["last_who"]
    box = MY_COLOR if who in ("", NODE_ID) else rgb(*COLORS.get(who, (150, 90, 255)))
    f.fill_rect(3, 81, 154, 34, CARD)
    f.fill_rect(3, 81, 154, 3, box)
    f.rect(2, 80, 156, 36, box)
    for cx, cy in ((2, 80), (157, 80), (2, 115), (157, 115)):
        f.pixel(cx, cy, BG)
    text = S["last_text"] or "no messages yet"
    for i in range(3):
        f.text(text[i * 18:(i + 1) * 18], 6, 87 + i * 9, WHITE if S["last_text"] else GREY)

    # bottom event bar
    if S["log"]:
        f.text(S["log"][-1][:20], 4, 118, YELLOW)


async def screen_task():
    while True:
        draw()
        tft.show()
        await asyncio.sleep_ms(30)


async def main():
    asyncio.create_task(network_task())
    asyncio.create_task(button_task())
    await screen_task()


asyncio.run(main())
