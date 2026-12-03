# StarTopologySimulation
Star Topology Network simulation using **Raspberry Pi (Pico 2WH and 3B+)**

> Our **TMI-102** Project (in 1st Semester at **IIT Roorkee**)

![Hub's Web Portal](webportal.png)

### About the Project: 
- It uses **4 Raspberry Pi Picos 2WH** for nodes and a **Raspberry Pi 3B+** for the hub.
- The hub starts its own local WiFi hotspot, through which all the nodes connect. We also control the hub on our computer by connecting to the Pi's WiFi.
- Each node as well as the hub is connected to **colour displays**.
- To control, each node has two buttons (**Red** — Send message & **Black** — Plug/Unplug & Wi-Fi reset ).
- It includes a **Web Portal** for the hub (There is also a **CLI**).

---

## Hardware

### Components Required

| Component | Qty | Role |
|---|---:|---|
| Raspberry Pi 3B+ | 1 | Central Hub|
| Raspberry Pi Pico 2 W with Headers| 4 | Nodes |
| 2.0" SPI TFT (`ILI9225`, 176×220) | 1 | Display for the Hub |
| 1.8" SPI TFT (`ST7735`, 160×128) | 4 | Display for each Node |
| Push Buttons | 8 | 2 per Pico: **Black** & **Red** |
| Breadboards | 5 | One for each node and one for Hub Display |
| Jumper Wires | | Connections|

---

### Wiring

#### Raspberry Pi 3B+ &rarr; 2.0" ILI9225 TFT
| Display Pin | Pi 3B+ GPIO / Pin |
|---|---|
| `VCC` | `3V3` (Pin 1) |
| `GND` | `GND` (Pin 6) |
| `SDI / MOSI` | `GPIO10` (Pin 19) |
| `SCK / CLK` | `GPIO11` (Pin 23) |
| `CS` | `GPIO8 / CE0` (Pin 24) |
| `RS / DC` | `GPIO25` (Pin 22) |
| `RST` | `GPIO24` (Pin 18) |
| `LED / BL` | `3V3` (Pin 17) |

#### Raspberry Pi Pico 2 W &rarr; 1.8" ST7735 TFT & Buttons
| Component | Pico 2 W Pin |
|---|---|
| Screen `SCK` | `GP18` (SPI0) |
| Screen `MOSI / SDA` | `GP19` (SPI0) |
| Screen `DC / A0` | `GP16` |
| Screen `CS` | `GP17` |
| Screen `RST` | `GP20` |
| **Black Button** | `GP14` + `GND` (`PULL_UP`) |
| **Red Button** | `GP21` + `GND` (`PULL_UP`) |

---

## Software/Tech Stack Used
- Python (on 3B+) and Micropython (on the Picos)
- Flask (for WebPortal)
- Raspberry Pi OS (on the 3B+)
- Linux `systemd` (for auto start at boot) and `nmcli` (for creating local WiFi Hotspot).
- SSH (to connect to the Pi)

---

## Setup
### Raspberry Pi Pico 2WH
1. Flash all the 4 picos with [Micropython firmware.](https://micropython.org/download/RPI_PICO2_W/)
2. Upload the pico files (`pico/main.py` and `pico/st7735.py`) to each of the Pico.
    > For each node change NODE_ID to appropriate value (`N1`,`N2`,`N3`,`N4`) in `main.py`.
3. Make the screen and button connections.

---

### Raspberry Pi 3B+
1. Flash Raspberry Pi OS (Lite) on the SD card, with SSH Enabled. Put the credentials of your home WiFi (If ethernet is not available). Choose an appropriate hostname (`star`), username (`star`) & password.
2. Start and Boot the Pi. Connect your computer (same home wifi) to the Raspberry Pi 3B+ through SSH  `ssh star@star.local` and then enter password. 
3. Enable SPI
    ```bash
    sudo raspi-config nonint do_spi 0
    ```
    or (`sudo raspi-config` → Interface Options → SPI → Enable).
4. Install all dependencies. (while connected to the internet, as there will be no internet after Pi's Hotspot is turned on)
    ```bash
    sudo apt update
    sudo apt install -y python3-pil python3-numpy python3-spidev python3-rpi.gpio dnsmasq-base python3-flask
    ```
    Restart the Pi so that SPI turns on:
    ```bash
    sudo reboot
    ```
5. On your computer, copy the hub files to the Pi\
   Open the hub folder in terminal:
    ```bash
    scp * star@star.local:~/
    ```
    Next, Reconnect over SSH (`ssh star@star.local`)
6. On the Pi, create the Hotspot (do this last)
    ```bash
    sudo nmcli connection add type wifi ifname wlan0 con-name StarNet autoconnect yes ssid StarNet mode ap ipv4.method manual ipv4.addresses 10.42.0.1/24 802-11-wireless.band bg 802-11-wireless.channel 1 wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.pmf disable wifi-sec.psk "starnet123"
    sudo nmcli connection up StarNet
    ```
    Your SSH session will drop which is expected.
7. On your computer, join the hotspot and reconnect to SSH\
   Connect the computer's Wifi to `StarNet` (password `starnet123`), then:
   ```bash
   ssh star@star.local
   ```
8. Make the screen connections
9. Setup the `systemd` service (for Auto-Start on boot)
    ```bash
    sudo cp /home/pi/star-v4/hub/star-hub.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now star-hub.service
    ```
    Verify Python owns UDP port `67`:
    ```bash
    sudo ss -ulpn | grep :67
    ```
    Restart the Pi
    ```bash
    sudo reboot
    ```

---

## Usage

### Steps
1. Connect all Picos and Pi to power. All the Picos start unplugged (i.e. disabled).
2. Wait for the Hub to boot and its screen to start. After screen has started, Connect your computer to the Hub's Hotspot. You may now enable the picos (Red Button).
3. On the Computer, Open browser and go the hub's Web Portal: [`http://star.local`](http://star.local).
4. Turn on the hub from the Web Portal.
5. **Play!**

### Button Controls
- **Red Button (`GP21`)**:
  - *Single click*: Plug in / remove the node's network cable (starts unplugged).
  - *Double click* (within `350 ms`): Disconnects Wi-Fi and clears the cached DHCP lease so the next single click negotiates a fresh DHCP or static IP.
- **Black Button (`GP14`)**:
  - Sends `MESSAGE` (`"Hello!"`), cycling targets: `HUB` → each online node → `ALL` → `HUB`.

#### Reading Logs and using CLI
- View Live Logs:
    ```bash
    journalctl -u star-hub -f
    ```
- Run interactively in terminal\
    We cannot pass commands in the `journalctl` logs (background `systemd` service). Thus stop the service and run the hub directly
    ```bash
    sudo systemctl stop star-hub
    sudo python3 hub.py
    ```

---

### Credits
- For coding, we used Claude and Antigravity.
- A lot of troubleshooting was done with Gemini and Google search as well.