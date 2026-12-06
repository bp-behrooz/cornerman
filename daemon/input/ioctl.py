"""Linux evdev and hidraw ioctl constants and wrappers."""

import fcntl
import struct

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
ABS_X, ABS_Y, ABS_RX, ABS_RY = 0, 1, 3, 4
BTN_SOUTH, BTN_THUMBL, BTN_THUMBR = 0x130, 0x13D, 0x13E
INPUT_EVENT = struct.Struct("llHHi")   # struct input_event on 64-bit Linux
ABSINFO = struct.Struct("iiiiii")
EVIOCGRAB = 0x40044590                 # _IOW('E', 0x90, int)
HIDINFO = struct.Struct("IHH")


class LinuxInputIoctl:
    """Thin ioctl wrappers for Linux evdev and hidraw device nodes."""

    @staticmethod
    def eviocgname(fd):
        n = 256
        buf = fcntl.ioctl(fd, 0x80000000 | (n << 16) | 0x4506, b"\0" * n)
        return buf.split(b"\0", 1)[0].decode("utf-8", "replace")

    @staticmethod
    def eviocgbits(fd, ev, nbits):
        n = (nbits + 7) // 8
        buf = fcntl.ioctl(
            fd, 0x80000000 | (n << 16) | (0x45 << 8) | (0x20 + ev), b"\0" * n)
        return int.from_bytes(buf, "little")

    @staticmethod
    def eviocgabs(fd, code):
        n = ABSINFO.size
        buf = fcntl.ioctl(
            fd, 0x80000000 | (n << 16) | (0x45 << 8) | (0x40 + code), b"\0" * n)
        fields = ABSINFO.unpack(buf)
        return fields[1], fields[2]   # min, max

    @staticmethod
    def hidraw_name(fd):
        n = 256
        buf = fcntl.ioctl(fd, 0x80000000 | (n << 16) | 0x4804, b"\0" * n)
        return buf.split(b"\0", 1)[0].decode("utf-8", "replace")

    @staticmethod
    def hidraw_info(fd):
        buf = fcntl.ioctl(fd, 0x80084803, b"\0" * HIDINFO.size)
        return HIDINFO.unpack(buf)   # bustype, vendor, product
