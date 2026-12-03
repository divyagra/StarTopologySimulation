"""
Minimal ST7735 (1.8" 128x160) driver for MicroPython on Pico 2 W.
Uses a full RGB565 framebuffer (160x128x2 = 40 KB) -> flicker-free animation.

If your screen looks wrong:
  * upside-down / mirrored  -> try madctl=0x60 (instead of 0xA0)
  * red and blue swapped    -> use madctl=0xA8 (adds the BGR bit)
  * colours look inverted   -> uncomment the INVON line (0x21) in _init()
  * 1-2 px coloured border/garbage on an edge -> try xoff=1,yoff=2 (or 2,1)
"""
from machine import Pin, SPI
import framebuf
import time


def rgb(r, g, b):
    """RGB888 -> RGB565, byte-swapped so the framebuffer is in display order."""
    v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
    return ((v & 0xFF) << 8) | (v >> 8)


class ST7735:
    def __init__(self, spi, dc, cs, rst, w=160, h=128, madctl=0xA0, xoff=0, yoff=0):
        self.spi, self.dc, self.cs, self.rst = spi, dc, cs, rst
        self.w, self.h, self.xoff, self.yoff = w, h, xoff, yoff
        self.buf = bytearray(w * h * 2)
        self.fb = framebuf.FrameBuffer(self.buf, w, h, framebuf.RGB565)
        self.cs(1)
        self._init(madctl)

    def _cmd(self, c, data=None):
        self.cs(0)
        self.dc(0)
        self.spi.write(bytes([c]))
        if data:
            self.dc(1)
            self.spi.write(data)
        self.cs(1)

    def _init(self, madctl):
        self.rst(1); time.sleep_ms(50)
        self.rst(0); time.sleep_ms(50)
        self.rst(1); time.sleep_ms(150)
        self._cmd(0x01); time.sleep_ms(150)          # software reset
        self._cmd(0x11); time.sleep_ms(200)          # sleep out
        self._cmd(0xB1, b"\x01\x2C\x2D")             # frame rate
        self._cmd(0xB2, b"\x01\x2C\x2D")
        self._cmd(0xB3, b"\x01\x2C\x2D\x01\x2C\x2D")
        self._cmd(0xB4, b"\x07")
        self._cmd(0xC0, b"\xA2\x02\x84")             # power
        self._cmd(0xC1, b"\xC5")
        self._cmd(0xC2, b"\x0A\x00")
        self._cmd(0xC3, b"\x8A\x2A")
        self._cmd(0xC4, b"\x8A\xEE")
        self._cmd(0xC5, b"\x0E")
        # self._cmd(0x21)                            # INVON (if colours inverted)
        self._cmd(0x3A, b"\x05")                     # 16-bit colour
        self._cmd(0x36, bytes([madctl]))             # rotation / RGB order
        self._cmd(0x13); time.sleep_ms(10)           # normal mode
        self._cmd(0x29); time.sleep_ms(100)          # display on

    def show(self):
        x0, y0 = self.xoff, self.yoff
        x1, y1 = x0 + self.w - 1, y0 + self.h - 1
        self._cmd(0x2A, bytes([x0 >> 8, x0 & 255, x1 >> 8, x1 & 255]))
        self._cmd(0x2B, bytes([y0 >> 8, y0 & 255, y1 >> 8, y1 & 255]))
        self._cmd(0x2C)
        self.cs(0)
        self.dc(1)
        self.spi.write(self.buf)
        self.cs(1)


def make_display(**kw):
    """Pins used in the wiring table (SPI0)."""
    spi = SPI(0, baudrate=20_000_000, polarity=0, phase=0,
              sck=Pin(18), mosi=Pin(19))
    return ST7735(spi, dc=Pin(16, Pin.OUT), cs=Pin(17, Pin.OUT),
                  rst=Pin(20, Pin.OUT), **kw)


if __name__ == "__main__":      # run this file in Thonny to test the screen
    tft = make_display()
    f = tft.fb
    cols = [(255, 0, 0), (255, 140, 0), (255, 255, 0), (0, 255, 0),
            (0, 255, 255), (0, 0, 255), (200, 0, 255), (255, 255, 255)]
    bw = tft.w // len(cols)
    for i, c in enumerate(cols):
        f.fill_rect(i * bw, 0, bw, tft.h, rgb(*c))
    f.text("ST7735 OK", 40, 60, rgb(0, 0, 0))
    tft.show()
