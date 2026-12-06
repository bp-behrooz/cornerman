#!/usr/bin/env bash
# Capture a real Game Mode screenshot with the native overlay visible.
#
#   scripts/screenshot.sh [out.png]
#
# `gamescopectl screenshot` captures the game and Steam UI but omits
# GAMESCOPE_EXTERNAL_OVERLAY windows. This script captures the Cornerman X11
# window directly with its 32-bit ARGB alpha channel (via libX11 XGetImage in
# Python stdlib, so no ImageMagick is needed) and composites it over the
# gamescope screenshot.
set -euo pipefail

out="${1:-$HOME/cornerman-shot.png}"
keep_tmp="${KEEP_TMP:-0}"
tmp="$(mktemp -d)"
chmod 755 "$tmp"
cleanup() {
    if [[ "$keep_tmp" = "1" ]]; then
        echo "kept temp files in $tmp" >&2
    else
        rm -rf "$tmp"
    fi
}
trap cleanup EXIT

if ! command -v gamescopectl >/dev/null 2>&1; then
    echo "gamescopectl not found (run this in Game Mode)" >&2
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 not found" >&2
    exit 1
fi

gamescopectl screenshot "$tmp/game.png"

python3 - "$tmp/game.png" "$tmp/overlay.png" "$out" <<'PY'
import ctypes
import ctypes.util
import json
import os
import struct
import sys
import time
import zlib
from collections import deque
from pathlib import Path

game_path, overlay_path, out_path = sys.argv[1:4]


# --- minimal stdlib PNG codec (8-bit non-interlaced RGB/RGBA/Gray/Indexed) ----

def paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def read_png_rgba(path: str) -> tuple[int, int, bytearray]:
    raw = Path(path).read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit(f"not a PNG file: {path}")
    pos = 8
    w = h = bit_depth = color_type = interlace = 0
    plte = b""
    trns = b""
    idat = bytearray()
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos:pos + 8])
        chunk = raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"PLTE":
            plte = chunk
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0:
        raise SystemExit(f"unsupported PNG format in {path}: depth={bit_depth} interlace={interlace}")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if bpp is None:
        raise SystemExit(f"unsupported PNG color_type={color_type} in {path}")

    decomp = zlib.decompress(bytes(idat))
    stride = w * bpp
    recon = bytearray(h * stride)
    prev = bytearray(stride)
    idx = 0
    for y in range(h):
        ftype = decomp[idx]
        idx += 1
        row = bytearray(decomp[idx:idx + stride])
        idx += stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + paeth(a, b, c)) & 0xFF
        elif ftype != 0:
            raise SystemExit(f"unknown PNG filter type {ftype}")
        recon[y * stride:(y + 1) * stride] = row
        prev = row

    out = bytearray(w * h * 4)
    if color_type == 6:
        return w, h, recon
    if color_type == 2:
        for i in range(w * h):
            s = i * 3
            d = i * 4
            out[d] = recon[s]
            out[d + 1] = recon[s + 1]
            out[d + 2] = recon[s + 2]
            out[d + 3] = 255
    elif color_type == 0:
        for i in range(w * h):
            v = recon[i]
            d = i * 4
            out[d] = v
            out[d + 1] = v
            out[d + 2] = v
            out[d + 3] = 255
    elif color_type == 4:
        for i in range(w * h):
            s = i * 2
            v = recon[s]
            d = i * 4
            out[d] = v
            out[d + 1] = v
            out[d + 2] = v
            out[d + 3] = recon[s + 1]
    elif color_type == 3:
        for i in range(w * h):
            pi = recon[i]
            d = i * 4
            out[d] = plte[pi * 3]
            out[d + 1] = plte[pi * 3 + 1]
            out[d + 2] = plte[pi * 3 + 2]
            out[d + 3] = trns[pi] if pi < len(trns) else 255
    return w, h, out


def write_png_rgba(path: str, w: int, h: int, rgba: bytes | bytearray) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    stride = w * 4
    raw = bytearray((stride + 1) * h)
    for y in range(h):
        src = y * stride
        dst = y * (stride + 1)
        raw[dst] = 0
        raw[dst + 1:dst + 1 + stride] = rgba[src:src + stride]
    compressed = zlib.compress(bytes(raw), level=6)
    png = bytearray(b"\x89PNG\r\n\x1a\n")
    png.extend(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)))
    png.extend(chunk(b"IDAT", compressed))
    png.extend(chunk(b"IEND", b""))
    Path(path).write_bytes(bytes(png))


# --- X11 window capture preserving 32-bit ARGB alpha -------------------------

class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.POINTER(ctypes.c_ubyte)),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
    ]


class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("_pad", ctypes.c_ubyte * 256),
    ]


def load_x11():
    lib_name = ctypes.util.find_library("X11") or "libX11.so.6"
    x11 = ctypes.CDLL(lib_name)
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XQueryTree.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)), ctypes.POINTER(ctypes.c_uint),
    ]
    x11.XQueryTree.restype = ctypes.c_int
    x11.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
    x11.XFetchName.restype = ctypes.c_int
    x11.XGetWindowProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_long, ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
    ]
    x11.XGetWindowProperty.restype = ctypes.c_int
    x11.XFree.argtypes = [ctypes.c_void_p]
    x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XWindowAttributes)]
    x11.XGetWindowAttributes.restype = ctypes.c_int
    x11.XGetImage.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
        ctypes.c_ulong, ctypes.c_int,
    ]
    x11.XGetImage.restype = ctypes.POINTER(XImage)
    x11.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]
    return x11


def window_title(x11, dpy, wid: int, net_wm_name: int, utf8_type: int) -> str:
    actual_type = ctypes.c_ulong()
    actual_fmt = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    prop = ctypes.POINTER(ctypes.c_ubyte)()
    rc = x11.XGetWindowProperty(
        dpy, wid, net_wm_name, 0, 64, 0, utf8_type,
        ctypes.byref(actual_type), ctypes.byref(actual_fmt),
        ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop),
    )
    if rc == 0 and prop and nitems.value > 0:
        try:
            return bytes(prop[:nitems.value]).decode("utf-8", errors="ignore")
        finally:
            x11.XFree(prop)
    name_ptr = ctypes.c_char_p()
    if x11.XFetchName(dpy, wid, ctypes.byref(name_ptr)) and name_ptr.value:
        try:
            return name_ptr.value.decode("utf-8", errors="ignore")
        finally:
            x11.XFree(name_ptr)
    return ""


def find_cornerman_window(x11, dpy, root: int) -> int:
    override = os.environ.get("WID", "").strip()
    if override:
        return int(override, 0)
    net_wm_name = x11.XInternAtom(dpy, b"_NET_WM_NAME", 0)
    utf8_type = x11.XInternAtom(dpy, b"UTF8_STRING", 0)
    matches = []
    queue = deque([root])
    while queue:
        w = queue.popleft()
        if window_title(x11, dpy, w, net_wm_name, utf8_type) == "cornerman":
            matches.append(w)
        r_ret = ctypes.c_ulong()
        p_ret = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        nchildren = ctypes.c_uint()
        if x11.XQueryTree(
            dpy, w, ctypes.byref(r_ret), ctypes.byref(p_ret),
            ctypes.byref(children), ctypes.byref(nchildren),
        ):
            for i in range(nchildren.value):
                queue.append(children[i])
            if children:
                x11.XFree(children)
    if not matches:
        raise SystemExit("cornerman X11 window not found; is the native overlay visible?")
    return matches[-1]


def capture_x11_rgba() -> tuple[int, int, bytearray]:
    x11 = load_x11()
    dpy_env = os.environ.get("DISPLAY")
    dpy = x11.XOpenDisplay(dpy_env.encode() if dpy_env else None)
    if not dpy:
        raise SystemExit(f"cannot open X11 display {dpy_env or '(default)'}")
    try:
        root = x11.XDefaultRootWindow(dpy)
        wid = find_cornerman_window(x11, dpy, root)
        attrs = XWindowAttributes()
        if not x11.XGetWindowAttributes(dpy, wid, ctypes.byref(attrs)):
            raise SystemExit(f"XGetWindowAttributes failed for 0x{wid:x}")
        w, h = attrs.width, attrs.height
        if w <= 0 or h <= 0:
            raise SystemExit(f"cornerman window 0x{wid:x} has empty size {w}x{h}")
        # ZPixmap = 2, AllPlanes = 0xffffffff
        img_ptr = x11.XGetImage(dpy, wid, 0, 0, w, h, 0xFFFFFFFF, 2)
        if not img_ptr:
            raise SystemExit(f"XGetImage failed for 0x{wid:x}")
        try:
            img = img_ptr.contents
            if img.bits_per_pixel != 32:
                raise SystemExit(f"expected 32bpp XImage, got {img.bits_per_pixel}")
            bpl = img.bytes_per_line
            raw = bytes((ctypes.c_ubyte * (h * bpl)).from_address(
                ctypes.addressof(img.data.contents)
            ))
        finally:
            x11.XDestroyImage(img_ptr)
    finally:
        x11.XCloseDisplay(dpy)

    rgba = bytearray(w * h * 4)
    has_zero_alpha = False
    has_nonzero_alpha = False
    for y in range(h):
        row_off = y * bpl
        dst_off = y * w * 4
        for x in range(w):
            s = row_off + x * 4
            b = raw[s]
            g = raw[s + 1]
            r = raw[s + 2]
            a = raw[s + 3]
            if a == 0:
                has_zero_alpha = True
            else:
                has_nonzero_alpha = True
            d = dst_off + x * 4
            rgba[d] = r
            rgba[d + 1] = g
            rgba[d + 2] = b
            rgba[d + 3] = a

    if has_zero_alpha and has_nonzero_alpha:
        # wgpu configures PreMultiplied alpha; convert to straight RGBA.
        for i in range(0, len(rgba), 4):
            a = rgba[i + 3]
            if 0 < a < 255:
                rgba[i] = min(255, (rgba[i] * 255 + a // 2) // a)
                rgba[i + 1] = min(255, (rgba[i + 1] * 255 + a // 2) // a)
                rgba[i + 2] = min(255, (rgba[i + 2] * 255 + a // 2) // a)
        return w, h, rgba

    # Fallback if the X11 server/driver returned stripped opaque alpha (all 255 or all 0):
    # key out pure black connected to the screen border (or outside state-file panel).
    for i in range(0, len(rgba), 4):
        rgba[i + 3] = 255
    visited = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if rgba[idx * 4] == 0 and rgba[idx * 4 + 1] == 0 and rgba[idx * 4 + 2] == 0 and not visited[idx]:
                visited[idx] = 1
                q.append(idx)
    for y in range(1, h - 1):
        for x in (0, w - 1):
            idx = y * w + x
            if rgba[idx * 4] == 0 and rgba[idx * 4 + 1] == 0 and rgba[idx * 4 + 2] == 0 and not visited[idx]:
                visited[idx] = 1
                q.append(idx)
    while q:
        idx = q.popleft()
        rgba[idx * 4 + 3] = 0
        x = idx % w
        y = idx // w
        if x > 0:
            n = idx - 1
            if not visited[n] and rgba[n * 4] == 0 and rgba[n * 4 + 1] == 0 and rgba[n * 4 + 2] == 0:
                visited[n] = 1
                q.append(n)
        if x + 1 < w:
            n = idx + 1
            if not visited[n] and rgba[n * 4] == 0 and rgba[n * 4 + 1] == 0 and rgba[n * 4 + 2] == 0:
                visited[n] = 1
                q.append(n)
        if y > 0:
            n = idx - w
            if not visited[n] and rgba[n * 4] == 0 and rgba[n * 4 + 1] == 0 and rgba[n * 4 + 2] == 0:
                visited[n] = 1
                q.append(n)
        if y + 1 < h:
            n = idx + w
            if not visited[n] and rgba[n * 4] == 0 and rgba[n * 4 + 1] == 0 and rgba[n * 4 + 2] == 0:
                visited[n] = 1
                q.append(n)
    return w, h, rgba


def composite_over(
    bw: int, bh: int, base: bytearray, ow: int, oh: int, over: bytearray
) -> bytearray:
    cw = min(bw, ow)
    ch = min(bh, oh)
    for y in range(ch):
        b_row = y * bw * 4
        o_row = y * ow * 4
        for x in range(cw):
            oi = o_row + x * 4
            oa = over[oi + 3]
            if oa == 0:
                continue
            bi = b_row + x * 4
            if oa == 255:
                base[bi:bi + 4] = over[oi:oi + 4]
            else:
                inv = 255 - oa
                base[bi] = (over[oi] * oa + base[bi] * inv + 127) // 255
                base[bi + 1] = (over[oi + 1] * oa + base[bi + 1] * inv + 127) // 255
                base[bi + 2] = (over[oi + 2] * oa + base[bi + 2] * inv + 127) // 255
                base[bi + 3] = 255
    return base


def wait_for_png(path: str, timeout: float = 5.0) -> None:
    p = Path(path)
    iend = b"\x00\x00\x00\x00IEND\xaeB`\x82"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            data = p.read_bytes()
            if len(data) > 20 and data[:8] == b"\x89PNG\r\n\x1a\n" and data.endswith(iend):
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise SystemExit(
        f"gamescopectl screenshot did not write {path} within {timeout:.1f}s "
        "(check XDG_RUNTIME_DIR / WAYLAND_DISPLAY in Game Mode)"
    )


ow, oh, over_rgba = capture_x11_rgba()
write_png_rgba(overlay_path, ow, oh, over_rgba)

wait_for_png(game_path)
bw, bh, game_rgba = read_png_rgba(game_path)
if not any(game_rgba[i] or game_rgba[i + 1] or game_rgba[i + 2] for i in range(0, len(game_rgba), 4)):
    print("warning: gamescopectl screenshot produced an all-black image", file=sys.stderr)

comp = composite_over(bw, bh, game_rgba, ow, oh, over_rgba)
Path(out_path).parent.mkdir(parents=True, exist_ok=True)
write_png_rgba(out_path, bw, bh, comp)
PY

echo "wrote $out"