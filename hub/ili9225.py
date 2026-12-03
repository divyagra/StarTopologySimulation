"""
ILI9225 (2.0" 176x220) driver for Raspberry Pi (spidev + RPi.GPIO).
Push a Pillow image with  lcd.show(img)  (img must be 176x220, RGB).

Wiring (Pi 3B+ -> display):
  VCC -> 3V3 (pin 1)     GND -> GND (pin 6)
  SDI/MOSI -> GPIO10 (pin 19)    SCK/CLK -> GPIO11 (pin 23)
  CS  -> GPIO8/CE0 (pin 24)      RS/DC -> GPIO25 (pin 22)
  RST -> GPIO24 (pin 18)         LED/BL -> 3V3 (pin 17)

If the picture is mirrored/rotated: change ENTRY below (0x1030 / 0x1038 / 0x1020 / 0x1018).
If red<->blue are swapped: use bgr=False.
"""
import time
import numpy as np
import spidev
import RPi.GPIO as GPIO


class ILI9225:
    W, H = 176, 220

    def __init__(self, dc=25, rst=24, bus=0, dev=0, speed=16_000_000, bgr=True, entry=None):
        GPIO.setmode(GPIO.BCM)
        GPIO.setwarnings(False)
        GPIO.setup(dc, GPIO.OUT)
        GPIO.setup(rst, GPIO.OUT)
        self.dc, self.rst = dc, rst
        self.spi = spidev.SpiDev()
        self.spi.open(bus, dev)
        self.spi.max_speed_hz = speed
        self.spi.mode = 0
        self.entry = entry if entry is not None else (0x1030 if bgr else 0x0030)
        self._init()

    # 16-bit register protocol: [0x00, reg] with DC low, then [hi, lo] with DC high
    def _cmd(self, reg):
        GPIO.output(self.dc, 0)
        self.spi.writebytes([0x00, reg])

    def _reg(self, reg, val):
        self._cmd(reg)
        GPIO.output(self.dc, 1)
        self.spi.writebytes([val >> 8, val & 0xFF])

    def _init(self):
        GPIO.output(self.rst, 1); time.sleep(0.05)
        GPIO.output(self.rst, 0); time.sleep(0.05)
        GPIO.output(self.rst, 1); time.sleep(0.15)
        r = self._reg
        r(0x10, 0x0000); r(0x11, 0x0000); r(0x12, 0x0000)
        r(0x13, 0x0000); r(0x14, 0x0000)
        time.sleep(0.04)
        r(0x11, 0x0018); r(0x12, 0x6121); r(0x13, 0x006F); r(0x14, 0x495F)
        r(0x10, 0x0800); time.sleep(0.01)
        r(0x11, 0x103B); time.sleep(0.05)
        r(0x01, 0x011C)          # driver output control
        r(0x02, 0x0100)          # LCD AC driving
        r(0x03, self.entry)      # entry mode
        r(0x07, 0x0000)
        r(0x08, 0x0808)
        r(0x0B, 0x1100)
        r(0x0C, 0x0000)
        r(0x0F, 0x0D01)
        r(0x15, 0x0020)
        r(0x20, 0x0000); r(0x21, 0x0000)
        r(0x30, 0x0000); r(0x31, 0x00DB); r(0x32, 0x0000); r(0x33, 0x0000)
        r(0x34, 0x00DB); r(0x35, 0x0000)
        r(0x36, 0x00AF); r(0x37, 0x0000)      # horizontal window 0..175
        r(0x38, 0x00DB); r(0x39, 0x0000)      # vertical window 0..219
        for reg, v in ((0x50, 0x0000), (0x51, 0x0808), (0x52, 0x080A), (0x53, 0x000A),
                       (0x54, 0x0A08), (0x55, 0x0808), (0x56, 0x0000), (0x57, 0x0A00),
                       (0x58, 0x0710), (0x59, 0x0710)):
            r(reg, v)
        r(0x07, 0x0012); time.sleep(0.05)
        r(0x07, 0x1017)

    def show(self, img):
        a = np.asarray(img.convert("RGB"), dtype=np.uint16)
        v = ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)
        buf = v.astype(">u2").tobytes()
        self._reg(0x20, 0x0000)
        self._reg(0x21, 0x0000)
        self._cmd(0x22)
        GPIO.output(self.dc, 1)
        for i in range(0, len(buf), 4096):
            self.spi.writebytes2(buf[i:i + 4096])


if __name__ == "__main__":          # quick test: colour bars
    from PIL import Image, ImageDraw
    lcd = ILI9225()
    img = Image.new("RGB", (176, 220))
    d = ImageDraw.Draw(img)
    cols = ["red", "orange", "yellow", "lime", "cyan", "blue", "magenta", "white"]
    h = 220 // len(cols)
    for i, c in enumerate(cols):
        d.rectangle([0, i * h, 175, (i + 1) * h], fill=c)
    d.text((50, 100), "ILI9225 OK", fill="black")
    lcd.show(img)
