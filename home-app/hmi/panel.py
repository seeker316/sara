"""The Pi's panel and touch sensor, used directly through the kernel.

The picture goes into the plain framebuffer that the text login uses. Drawing
through the graphics chip (SDL "kmsdrm") left this DSI panel blank.
"""
import fcntl
import glob
import mmap
import os
import struct
import threading
import time

KDSETMODE, KD_TEXT, KD_GRAPHICS = 0x4B3A, 0, 1
EVENT = struct.Struct("llHHi")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
BTN_TOUCH, ABS_X, ABS_Y = 0x14A, 0, 1
ABS_MT_X, ABS_MT_Y = 0x35, 0x36


class Framebuffer:
    def __init__(self, device="/dev/fb0", info="/sys/class/graphics/fb0", console="/dev/tty0"):
        def read(name):
            with open(os.path.join(info, name)) as f:
                return f.read().strip()
        self.width, self.height = map(int, read("virtual_size").split(","))
        self.bits, self.stride = int(read("bits_per_pixel")), int(read("stride"))
        with open(device, "r+b") as f:
            self.memory = mmap.mmap(f.fileno(), self.stride * self.height)
        self.last = None
        # Graphics mode stops the login prompt from drawing over the app.
        self.console = os.open(console, os.O_RDWR | os.O_NOCTTY) if console else None
        self.console_mode(KD_GRAPHICS)

    def console_mode(self, mode):
        if self.console is not None:
            fcntl.ioctl(self.console, KDSETMODE, mode)

    def show(self, pixels, pitch):
        if pixels == self.last:
            return
        self.last = pixels
        if pitch == self.stride:
            self.memory[:len(pixels)] = pixels
            return
        row = min(pitch, self.stride)
        for y in range(self.height):
            self.memory[y * self.stride:y * self.stride + row] = pixels[y * pitch:y * pitch + row]

    def show_part(self, surface, places):
        """Only these places of the picture changed. surface has the panel's own colours and size."""
        self.last, wide, pitch = None, self.bits // 8, surface.get_pitch()
        pixels = memoryview(surface.get_buffer())
        for x, y, w, h in places:
            for row in range(y, y + h):
                a, b = row * self.stride + x * wide, row * pitch + x * wide
                self.memory[a:a + w * wide] = pixels[b:b + w * wide]

    def close(self):
        self.console_mode(KD_TEXT)


def axis_max(fd, axis):
    """Largest value of a touch axis, or 0 if the device has no such axis."""
    data = bytearray(24)
    try:
        fcntl.ioctl(fd, 0x80184540 + axis, data)  # EVIOCGABS
    except OSError:
        return 0
    return struct.unpack("6i", data)[2]


def find_touch():
    for path in sorted(glob.glob("/dev/input/event*")):
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        size = axis_max(fd, ABS_MT_X), axis_max(fd, ABS_MT_Y)
        if all(size):
            return fd, size
        os.close(fd)
    return None, None


class TouchReader:
    """Turns raw kernel events into ("down", "move" or "up", (x, y)) for one finger."""

    def __init__(self, size, screen):
        self.size, self.screen = size, screen
        self.x = self.y = 0
        self.touching = self.told = False
        self.last = None

    def feed(self, kind, code, value):
        if kind == EV_ABS and code == ABS_X:
            self.x = value
        elif kind == EV_ABS and code == ABS_Y:
            self.y = value
        elif kind == EV_KEY and code == BTN_TOUCH:
            self.touching = value == 1
        elif kind == EV_SYN and code == 0 and (self.touching or self.told):
            pos = tuple(min(s - 1, v * s // (m + 1))
                        for v, m, s in zip((self.x, self.y), self.size, self.screen))
            what = "up" if not self.touching else "move" if self.told else "down"
            if what == "move" and pos == self.last:
                return None
            self.told, self.last = self.touching, pos
            return what, pos
        return None


def watch_touch(screen, on_touch):
    def loop():
        while True:
            fd, size = find_touch()
            if fd is None:
                time.sleep(3)
                continue
            print("Touch sensor found, range", size, flush=True)
            reader = TouchReader(size, screen)
            try:
                while True:
                    data = os.read(fd, EVENT.size * 64)
                    for _, _, kind, code, value in EVENT.iter_unpack(data):
                        touch = reader.feed(kind, code, value)
                        if touch:
                            on_touch(*touch)
            except OSError:
                os.close(fd)
                time.sleep(1)
    threading.Thread(target=loop, daemon=True).start()
