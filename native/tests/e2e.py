#!/usr/bin/env python3
"""End-to-end test for the native overlay.

    python3 native/tests/e2e.py

Starts a private daemon, two ptys, Xvfb/openbox if there is no display, then
drives the real binary through: headless renders at three sizes, window
geometry, an actual window resize (terminal grid must not change), hide/show,
hover preview, and the gamescope atom. Screenshots land in native/tests/.out/.

The window/terminal screenshots are review artifacts; the pixel/metric
assertions are the test.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
BIN = Path(os.environ.get(
    "CORNERMAN_OVERLAY_BIN",
    ROOT / "native" / "target" / "debug" / "cornerman-overlay"))
DAEMON = ROOT / "daemon" / "cornerman.py"
DOCS = ROOT / "native" / "tests" / ".out"
TOKEN = "native-e2e"
SCREEN = (1280, 800)

failures = []


def check(condition, message):
    if condition:
        return
    failures.append(message)
    print(f"FAIL: {message}")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api(url, payload=None, timeout=4):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data,
                                 method="POST" if data is not None else "GET")
    req.add_header("Authorization", f"Bearer {TOKEN}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def wait_for(predicate, timeout=8, interval=0.05, label="condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception as exc:  # daemon/window not up yet
            last = exc
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {label}: {last}")


def env_for(display):
    env = dict(os.environ)
    env["DISPLAY"] = display
    return env


def start_display():
    if os.environ.get("DISPLAY"):
        try:
            subprocess.run(["xdpyinfo"], check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3)
            return os.environ["DISPLAY"], []
        except Exception:
            pass
    display = ":99"
    procs = []
    xvfb = subprocess.Popen(
        ["Xvfb", display, "-screen", "0", f"{SCREEN[0]}x{SCREEN[1]}x24",
         "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(xvfb)
    wait_for(lambda: subprocess.run(
        ["xdpyinfo"], env=env_for(display), stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=2).returncode == 0,
        8, label="Xvfb")
    for tool in ("openbox",):
        if shutil.which(tool):
            procs.append(subprocess.Popen([tool], env=env_for(display),
                                          stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL))
    time.sleep(0.5)
    return display, procs


def window_id(display, visible_only=False):
    args = ["xdotool", "search"]
    if visible_only:
        args.append("--onlyvisible")
    args += ["--name", "^cornerman$"]
    result = subprocess.run(args, env=env_for(display), capture_output=True,
                            text=True)
    ids = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return ids[-1] if ids else None


def geometry(display, wid):
    out = subprocess.run(["xdotool", "getwindowgeometry", "--shell", wid],
                         env=env_for(display), capture_output=True, text=True,
                         check=True).stdout
    values = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            values[k] = int(v)
    return values


def state(path):
    # The overlay rewrites the state file on every frame; a read can land in
    # the middle of a truncate+write. Treat that as "not ready yet".
    for _ in range(50):
        try:
            return json.loads(Path(path).read_text())
        except (json.JSONDecodeError, FileNotFoundError):
            time.sleep(0.01)
    raise AssertionError(f"state file never became valid: {path}")


def capture(display, wid, path):
    subprocess.run(["import", "-window", wid, str(path)],
                   env=env_for(display), check=True)


def capture_panel(display, wid, panel, path):
    """The surface is monitor-sized; docs want just the terminal panel."""
    tmp = Path(tempfile.mktemp(prefix="cornerman-capture-", suffix=".png"))
    try:
        capture(display, wid, tmp)
        image = Image.open(tmp)
        image.crop((
            panel["x"], panel["y"],
            panel["x"] + panel["width"], panel["y"] + panel["height"],
        )).save(path)
    finally:
        tmp.unlink(missing_ok=True)


def png_stats(path):
    image = Image.open(path).convert("RGBA")
    pixels = image.load()
    bright = 0
    green = 0
    amber = 0
    alpha = 0
    for y in range(0, image.height, 2):
        for x in range(0, image.width, 2):
            r, g, b, a = pixels[x, y]
            alpha = max(alpha, a)
            if abs(r - 17) + abs(g - 21) + abs(b - 27) > 90:
                bright += 1
            if g > r + 30 and g > b + 30:
                green += 1
            if r > 200 and 120 < g < 225 and b < 140:
                amber += 1
    return {"size": image.size, "bright": bright, "green": green,
            "amber": amber, "max_alpha": alpha}


def accent_counts(path):
    """Count pixels close to the blocked blue and error red accent colors."""
    image = Image.open(path).convert("RGBA")
    pixels = image.load()
    blue = red = 0
    for y in range(image.height):
        for x in range(image.width):
            r, g, b, a = pixels[x, y]
            if a < 200:
                continue
            if abs(r - 0x61) < 12 and abs(g - 0xaf) < 12 and abs(b - 0xef) < 12:
                blue += 1
            if abs(r - 0xe0) < 12 and abs(g - 0x6c) < 12 and abs(b - 0x75) < 12:
                red += 1
    return {"blue": blue, "red": red}


def composite(background, overlay_path, x, y, out):
    bg = background.copy().convert("RGBA")
    layer = Image.open(overlay_path).convert("RGBA")
    # The renderer writes premultiplied alpha into an sRGB target; PNG expects
    # straight alpha, so undo the multiply before compositing for review.
    px = layer.load()
    for yy in range(layer.height):
        for xx in range(layer.width):
            r, g, b, a = px[xx, yy]
            if 0 < a < 255:
                px[xx, yy] = (min(255, round(r * 255 / a)),
                              min(255, round(g * 255 / a)),
                              min(255, round(b * 255 / a)), a)
    bg.alpha_composite(layer, (x, y))
    bg.convert("RGB").save(out)


def game_background():
    bg = Image.new("RGB", SCREEN)
    draw = ImageDraw.Draw(bg)
    for y in range(SCREEN[1]):
        t = y / SCREEN[1]
        draw.line([(0, y), (SCREEN[0], y)],
                  fill=(int(20 + 35 * t), int(35 + 55 * t), int(70 + 70 * t)))
    for x in range(0, SCREEN[0], 80):
        draw.line([(x, 0), (x, SCREEN[1])], fill=(42, 70, 110))
    for y in range(0, SCREEN[1], 80):
        draw.line([(0, y), (SCREEN[0], y)], fill=(42, 70, 110))
    draw.ellipse((880, 90, 1130, 340), fill=(230, 140, 60))
    draw.polygon([(0, 700), (380, 430), (700, 700)], fill=(25, 95, 80))
    draw.polygon([(420, 700), (780, 470), (1120, 700)], fill=(20, 70, 60))
    draw.text((24, 24), "test game background (alpha check)", fill=(230, 235, 245))
    return bg


def start_daemon(port):
    env = dict(os.environ)
    env["CORNEMAN_TOKEN"] = TOKEN
    log = tempfile.NamedTemporaryFile(prefix="cornerman-e2e-", suffix=".log",
                                      delete=False)
    proc = subprocess.Popen([sys.executable, str(DAEMON), str(port)],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    log.close()
    base = f"http://127.0.0.1:{port}"
    try:
        wait_for(lambda: api(f"{base}/health")["ok"], 8, label="daemon")
    except Exception:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        Path(log.name).unlink(missing_ok=True)
        raise
    return proc, base, log.name


def spawn(base, session, cmd, cols, rows):
    return api(f"{base}/spawn", {"session": session, "cmd": cmd,
                                 "cols": cols, "rows": rows})


def run_headless(base, session, width, height, out, mode="preview",
                 scale=1.0, render_w=0, render_h=0):
    args = [str(BIN), "--screenshot", str(out), "--url", base, "--token", TOKEN,
            "--session", session, "--width", str(width), "--height", str(height),
            "--mode", mode, "--scale", str(scale), "--wait", "700"]
    if render_w > 0 and render_h > 0:
        args += ["--render-width", str(render_w), "--render-height", str(render_h)]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise AssertionError(result.stderr[-2000:])
    return json.loads(result.stdout.strip().splitlines()[-1])


def main():
    if not BIN.exists():
        raise SystemExit(f"missing {BIN}; run `(cd native && cargo build)` first")
    DOCS.mkdir(parents=True, exist_ok=True)
    display_procs = []
    try:
        display, display_procs = start_display()
        port = free_port()
        daemon = None
        daemon_log = None
        native = None
        state_file = Path(tempfile.mkdtemp(prefix="cornerman-native-")) / "state.json"
        try:
            daemon, base, daemon_log = start_daemon(port)
            demo_cmd = ["bash", "-lc",
                        "printf '\\033[1;32mCornerman native renderer\\033[0m\\n';"
                        "printf '\\033[38;5;208mANSI 256 colors\\033[0m\\n';"
                        "echo '┌──────────────────────────────┐';"
                        "echo '│  resizing scales this grid   │';"
                        "echo '└──────────────────────────────┘';"
                        "printf '\\033[1;34mblue bold\\033[0m \\033[4munderlined\\033[0m "
                        "\\033[7minverse\\033[0m\\n';"
                        "printf 'unicode: héllo · 日本語 · 🚀\\n';"
                        "printf '\\033[33mblocked-style prompt? [y/n]\\033[0m\\n';"
                        "printf '$ '; sleep 600"]
            spawn(base, "demo", demo_cmd, 100, 30)
            spawn(base, "review", ["bash", "-lc",
                                   "printf '\\033[1;35mREVIEW SESSION\\033[0m\\n';"
                                   "echo 'second pty · hover preview';"
                                   "printf '\\033[33mapprove deploy? [y/n]\\033[0m\\n';"
                                   "sleep 600"], 80, 20)
            # A TUI that paints every cell background (opencode does this). The
            # renderer must treat the dominant color as the panel background, not
            # as an opaque per-cell rectangle.
            spawn(base, "paint", [sys.executable, "-u", "-c",
                                  "import sys, time;"
                                  "sys.stdout.write('\\x1b[48;5;236m' + (' ' * 60 + '\\n') * 10 + '\\x1b[0m');"
                                  "sys.stdout.flush(); time.sleep(600)"], 60, 12)
            time.sleep(0.8)

            # --- headless: same renderer, deterministic pixels -----------------
            shots = {}
            for width, height in ((794, 400), (500, 300), (1000, 300)):
                path = DOCS / f"overlay-{width}x{height}.png"
                meta = run_headless(base, "demo", width, height, path)
                shots[(width, height)] = (path, meta)
                check(meta["cols"] == 100 and meta["rows"] == 30,
                      f"{width}x{height}: grid must stay 100x30 (got "
                      f"{meta['cols']}x{meta['rows']})")
                stats = png_stats(path)
                check(stats["size"] == (width, height),
                      f"{width}x{height}: PNG size {stats['size']}")
                check(stats["bright"] > 300,
                      f"{width}x{height}: expected visible terminal text")
                check(stats["green"] > 10,
                      f"{width}x{height}: expected ANSI green text")
                check(stats["max_alpha"] > 200,
                      f"{width}x{height}: panel opacity missing")
                print(f"headless {width}x{height}: cols={meta['cols']} "
                      f"rows={meta['rows']} cell={meta['cell_w']:.2f}x"
                      f"{meta['cell_h']:.2f} font={meta['font_px']:.2f} "
                      f"bright={stats['bright']}")

            base_meta = shots[(794, 400)][1]
            small_meta = shots[(500, 300)][1]
            wide_meta = shots[(1000, 300)][1]
            check(abs(base_meta["cell_w"] - 7.94) < 0.2,
                  f"794 width cell_w {base_meta['cell_w']}")
            check(abs(small_meta["cell_w"] - 5.0) < 0.2,
                  f"500 width cell_w {small_meta['cell_w']}")
            check(abs(wide_meta["cell_w"] - 10.0) < 0.2,
                  f"1000 width cell_w {wide_meta['cell_w']}")
            check(base_meta["cell_w"] < wide_meta["cell_w"],
                  "cell width must grow with the window")
            check(abs(wide_meta["cell_h"] - small_meta["cell_h"]) < 0.01,
                  "same height must keep the same row height")

            # Working/idle pill: the compact HUD keeps the same grid too.
            pill_path = DOCS / "overlay-pill-380x40.png"
            pill_meta = run_headless(base, "demo", 380, 40, pill_path, mode="pill")
            check(pill_meta["cols"] == 100 and pill_meta["rows"] == 30,
                  "pill must not reflow the pty")
            check(png_stats(pill_path)["bright"] > 10,
                  "pill HUD should have visible status text")

            # A real blocked record exercises the HUD state color.
            spawn(base, "agent", [sys.executable, "-u",
                                  str(ROOT / "fixtures" / "fake_agent.py")], 100, 30)
            wait_for(lambda: api(f"{base}/status?session=agent")["records"]
                     and api(f"{base}/status?session=agent")["records"][0]["state"]
                     == "blocked", 8, label="blocked record")
            blocked_path = DOCS / "overlay-blocked-794x400.png"
            blocked = run_headless(base, "agent", 794, 400, blocked_path)
            check(blocked["status"] == "blocked",
                  f"blocked screenshot status {blocked['status']}")
            check(png_stats(blocked_path)["bright"] > 100,
                  "blocked preview should still render terminal text")

            # A full-screen TUI background must stay translucent: the dominant cell
            # color is folded into the panel background instead of painted opaque.
            paint_path = DOCS / "overlay-transparent-bg.png"
            run_headless(base, "paint", 400, 200, paint_path)
            paint = Image.open(paint_path).convert("RGBA")
            bg_alpha = paint.getpixel((390, 190))[3]
            check(80 < bg_alpha < 245,
                  f"painted TUI background must be translucent (alpha {bg_alpha})")

            # --- window: geometry, atom, resize, hide, preview ----------------
            api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                               "bounds": {"x": 100, "y": 50, "width": 794,
                                          "height": 400},
                               "scale": 1.0, "qam": False, "dpr": 1})
            env = env_for(display)
            native_log = Path(tempfile.mkdtemp(prefix="cornerman-native-log-")) / "native.log"
            existing = set((window_id(display) or "").split())
            with open(native_log, "wb") as log:
                native = subprocess.Popen(
                    [str(BIN), "--url", base, "--token", TOKEN, "--session", "demo",
                     "--state-file", str(state_file), "--hide-grace-ms", "250",
                     "--verbose"],
                    env=env, stdout=log, stderr=subprocess.STDOUT)
            wait_for(lambda: state_file.exists() and state(state_file)["visible"],
                     10, label="native window")

            def new_window():
                result = subprocess.run(
                    ["xdotool", "search", "--name", "^cornerman$"],
                    env=env, capture_output=True, text=True)
                ids = {line.strip() for line in result.stdout.splitlines()
                       if line.strip()}
                fresh = sorted(ids - existing)
                return fresh[-1] if fresh else None

            wid = wait_for(new_window, 10, label="X11 window")
            wait_for(lambda: geometry(display, wid)["WIDTH"] == SCREEN[0], 5,
                     label="monitor-sized surface")
            geom = geometry(display, wid)
            check((geom["X"], geom["Y"]) == (0, 0),
                  f"surface position {geom['X']},{geom['Y']} != 0,0")
            check((geom["WIDTH"], geom["HEIGHT"]) == SCREEN,
                  f"surface size {geom['WIDTH']}x{geom['HEIGHT']} != {SCREEN}")
            info = subprocess.run(["xwininfo", "-id", wid], env=env,
                                  capture_output=True, text=True, check=True).stdout
            check(bool(re.search(r"Depth:\s+32\b", info)),
                  f"X11 window must use a 32-bit visual ({info.splitlines()[:6]})")
            atom = subprocess.run(["xprop", "-id", wid,
                                   "GAMESCOPE_EXTERNAL_OVERLAY"], env=env,
                                  capture_output=True, text=True, check=True).stdout
            check("= 1" in atom, f"gamescope atom missing ({atom.strip()})")
            st = state(state_file)
            check(st["bounds"] == {"x": 100, "y": 50, "width": 794, "height": 400},
                  f"panel bounds {st['bounds']}")
            check(st["window"] == {"width": SCREEN[0], "height": SCREEN[1]},
                  f"surface state {st['window']}")
            check(st["grid"] == {"cols": 100, "rows": 30},
                  f"window grid {st['grid']}")
            check(st["mode"] == "preview" and st["session"] == "demo",
                  f"window state {st['mode']}/{st['session']}")
            time.sleep(0.6)  # first frame after map, before the window capture
            capture_panel(display, wid, st["bounds"], DOCS / "window-794x400.png")
            log_text = native_log.read_text(errors="replace")
            check("overlay surface 1280x800 at 0,0 · panel 794x400 at 100,50"
                  in log_text,
                  "native log should record surface and panel rects")

            # The /ui heartbeat must not re-apply identical geometry.
            time.sleep(2)
            again = geometry(display, wid)
            check((again["WIDTH"], again["HEIGHT"]) == SCREEN,
                  f"heartbeat resized the surface to {again['WIDTH']}x{again['HEIGHT']}")
            check(native.poll() is None, "renderer died on a /ui heartbeat")

            # Internal resolution: render 800x600, upscale to a 640x480 4:3 panel.
            api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                               "bounds": {"x": 320, "y": 8, "width": 640,
                                          "height": 480},
                               "render_w": 800, "render_h": 600, "dpr": 1})
            wait_for(lambda: (state(state_file)["render"] == {"width": 800,
                                                              "height": 600}
                              and state(state_file)["bounds"]["width"] == 640),
                     5, label="internal render 800x600")
            st = state(state_file)
            check(st["window"] == {"width": SCREEN[0], "height": SCREEN[1]},
                  "internal resolution must not resize the surface")
            check(abs(st["cell"]["width"] - 6.4) < 0.2,
                  f"800x600-to-640x480 cell width {st['cell']['width']}")
            check(st["grid"] == {"cols": 100, "rows": 30},
                  "internal resolution must not reflow the pty")
            capture_panel(display, wid, st["bounds"],
                          DOCS / "window-render-800x600.png")
            render_path = DOCS / "overlay-render-800x600.png"
            render_meta = run_headless(base, "demo", 640, 480, render_path,
                                       render_w=800, render_h=600)
            check(render_meta["render"] == {"width": 800, "height": 600},
                  f"headless render resolution {render_meta['render']}")
            check((render_meta["width"], render_meta["height"]) == (640, 480),
                  "headless panel size")
            # Bounds are CSS pixels; the renderer must use the surface/screen
            # ratio (1280/800 = 1.6), not the browser dpr (1.28).
            api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                               "bounds": {"x": 100, "y": 50, "width": 500,
                                          "height": 300},
                               "render_w": 1920, "render_h": 1080, "dpr": 1.28,
                               "screen_w": 800, "screen_h": 500})
            wait_for(lambda: state(state_file)["bounds"] == {
                "x": 160, "y": 80, "width": 800, "height": 480}, 5,
                label="surface/screen scale")
            check(state(state_file)["window"] == {"width": SCREEN[0],
                                                  "height": SCREEN[1]},
                  "CSS bounds must not resize the surface")

            # Restore the 1:1 panel for the remaining geometry checks.
            api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                               "bounds": {"x": 100, "y": 50, "width": 794,
                                          "height": 400},
                               "render_w": 0, "render_h": 0, "dpr": 1,
                               "screen_w": SCREEN[0], "screen_h": SCREEN[1]})
            wait_for(lambda: state(state_file)["render"] == {"width": 794,
                                                             "height": 400},
                     5, label="render reset to panel")

            # Changing the panel bounds scales the terminal; the pty never reflows.
            before = api(f"{base}/status?session=demo")
            for width, height in ((700, 350), (450, 260), (820, 420), (500, 300)):
                api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                                   "bounds": {"x": 100, "y": 50, "width": width,
                                              "height": height}, "dpr": 1})
                wait_for(lambda: (state(state_file)["bounds"]["width"] == width
                                  and state(state_file)["bounds"]["height"] == height),
                         5, label=f"panel {width}x{height}")
                check(native.poll() is None,
                      f"renderer died changing panel to {width}x{height}")
            st = state(state_file)
            check(st["window"] == {"width": SCREEN[0], "height": SCREEN[1]},
                  "panel changes must not resize the surface")
            check(st["grid"] == {"cols": 100, "rows": 30},
                  f"panel resize reflowed the grid: {st['grid']}")
            check(abs(st["cell"]["width"] - 5.0) < 0.2,
                  f"resized cell width {st['cell']['width']}")
            check(abs(st["cell"]["height"] - 10.0) < 0.2,
                  f"resized cell height {st['cell']['height']}")
            after = api(f"{base}/status?session=demo")
            check((before["cols"], before["rows"]) == (after["cols"], after["rows"]),
                  "panel resize must not change the daemon pty size")
            capture_panel(display, wid, st["bounds"], DOCS / "window-500x300.png")

            # Hide/show through /ui. The window stays mapped for a short grace so
            # gamescope can composite the transparent frame, then unmaps.
            api(f"{base}/ui", {"mode": "hidden", "preview": None, "qam": False})
            wait_for(lambda: not state(state_file)["visible"], 5,
                     label="hidden state")
            check(window_id(display, visible_only=True) is not None,
                  "window must stay mapped during the hide grace")
            hidden_png = DOCS / "window-hidden-grace.png"
            capture(display, wid, hidden_png)
            hidden = Image.open(hidden_png).convert("RGBA")
            check(hidden.getpixel((SCREEN[0] // 2, SCREEN[1] // 2))[:3] == (0, 0, 0),
                  "hidden surface must be cleared to transparent")
            wait_for(lambda: not window_id(display, visible_only=True), 5,
                     label="window unmaps after the grace")
            api(f"{base}/ui", {"mode": "preview", "session": "demo", "preview": "demo",
                               "bounds": {"x": 243, "y": 8, "width": 794,
                                          "height": 400}, "dpr": 1})
            wait_for(lambda: state(state_file)["visible"]
                     and state(state_file)["bounds"]["x"] == 243, 5,
                     label="window shown with new bounds")
            geom = geometry(display, wid)
            check((geom["WIDTH"], geom["HEIGHT"]) == SCREEN,
                  f"shown surface {geom['WIDTH']}x{geom['HEIGHT']}")
            check(state(state_file)["bounds"]["x"] == 243,
                  "shown panel should be at x=243")

            # Hover preview: a second pty, shown beside the QAM (qam=true).
            api(f"{base}/ui", {"mode": "preview", "session": "demo",
                               "preview": "review", "qam": True,
                               "bounds": {"x": 40, "y": 220, "width": 420,
                                          "height": 250}})
            wait_for(lambda: state(state_file)["mode"] == "preview", 5,
                     label="preview mode")
            wait_for(lambda: state(state_file)["grid"] == {"cols": 80, "rows": 20},
                     5, label="review grid")
            st = state(state_file)
            check(st["session"] == "review" and st["visible"] and st["qam"],
                  f"preview state {st}")
            capture_panel(display, wid, st["bounds"], DOCS / "window-preview.png")

            # Scrollback: POST /scroll is relayed to the renderer's own model.
            spawn(base, "scroll", ["bash", "-lc",
                                   "for i in $(seq 1 80); do echo \"line $i\"; done; "
                                   "sleep 600"], 80, 20)
            api(f"{base}/ui", {"mode": "preview", "session": "demo",
                               "preview": "scroll", "qam": True,
                               "bounds": {"x": 40, "y": 220, "width": 420,
                                          "height": 250}})
            wait_for(lambda: state(state_file)["session"] == "scroll"
                     and state(state_file)["grid"] == {"cols": 80, "rows": 20},
                     5, label="scroll session")
            wait_for(lambda: state(state_file)["scroll_offset"] == 0, 5,
                     label="scroll starts at the bottom")
            api(f"{base}/scroll", {"session": "scroll", "delta": 5})
            wait_for(lambda: state(state_file)["scroll_offset"] == 5, 3,
                     label="scroll up five lines")
            check(state(state_file)["scroll_offset"] == 5,
                  "positive delta must move up into history")
            api(f"{base}/scroll", {"session": "scroll", "delta": -20})
            wait_for(lambda: state(state_file)["scroll_offset"] == 0, 3,
                     label="scroll back to the bottom")
            check(state(state_file)["scroll_offset"] == 0,
                  "negative delta must return to the live prompt")

            # Alternate-screen TUI (opencode and friends): there is no scrollback
            # there, so the wheel has to be relayed to the pty as an SGR mouse
            # report instead of moving a display offset. The app enables mouse
            # tracking, then writes more than the ring buffer holds, so a renderer
            # that joins now never sees `?1000h`: the daemon must tell it.
            wheel_out = (Path(tempfile.mkdtemp(prefix="cornerman-wheel-"))
                         / "wheel.bin")
            spawn(base, "tui", ["bash", "-lc",
                                "stty raw -echo; "
                                "printf '\\033[?1049h\\033[?1000h\\033[?1006h'; "
                                "dd if=/dev/zero bs=1024 count=70 2>/dev/null "
                                "| tr '\\0' x; "
                                f"cat > {wheel_out}"], 80, 20)
            api(f"{base}/ui", {"mode": "preview", "session": "demo",
                               "preview": "tui", "qam": True,
                               "bounds": {"x": 40, "y": 220, "width": 420,
                                          "height": 250}})
            wait_for(lambda: state(state_file)["session"] == "tui", 5,
                     label="tui session")
            wait_for(lambda: state(state_file)["grid"] == {"cols": 80, "rows": 20},
                     5, label="tui grid")
            scroll_reply = api(f"{base}/scroll", {"session": "tui", "delta": 3})
            check(scroll_reply.get("mouse") is True,
                  f"daemon must report mouse mode after late join: {scroll_reply}")
            wait_for(lambda: wheel_out.exists()
                     and wheel_out.stat().st_size >= 30, 3,
                     label="wheel reports reach the pty")
            wheel = wheel_out.read_bytes()
            check(wheel.count(b"\x1b[<64;40;10M") == 3,
                  f"three wheel-up reports at the grid centre, got {wheel!r}")
            check(state(state_file)["scroll_offset"] == 0,
                  "an alt-screen app must not move the display offset")

            # Alert cards: text only, no terminal panel, blue + red accents. The
            # preview and cards can be visible together (mixed).
            prev_frames = state(state_file).get("frames", 0)
            api(f"{base}/ui", {"mode": "alert", "preview": None, "qam": False,
                               "alerts": [
                                   {"session": "review", "label": "Review",
                                    "state": "error", "message": "tests failed",
                                    "bounds": {"x": 20, "y": 20, "width": 380,
                                               "height": 52}},
                                   {"session": "agent", "label": "Agent",
                                    "state": "blocked", "message": "approve deploy?",
                                    "bounds": {"x": 20, "y": 80, "width": 380,
                                               "height": 52}},
                               ]})
            wait_for(lambda: state(state_file)["mode"] == "alert"
                     and len(state(state_file)["alerts"]) == 2, 5,
                     label="alert cards")
            wait_for(lambda: window_id(display, visible_only=True), 5,
                     label="alert window")
            wait_for(lambda: state(state_file).get("frames", 0) > prev_frames, 5,
                     label="alert frame")
            alert_png = DOCS / "window-alerts.png"
            capture(display, wid, alert_png)
            colors = accent_counts(alert_png)
            check(colors["red"] > 80, f"error card red accent ({colors})")
            check(colors["blue"] > 80, f"blocked card blue accent ({colors})")
            image = Image.open(alert_png).convert("RGBA")
            # The surface is transparent; X11 `import` composites it onto black, so
            # "no panel" is a black center pixel (the panel background is 17,21,27).
            check(image.getpixel((640, 400))[:3] == (0, 0, 0),
                  "alert-only mode must not draw a terminal panel")
            st = state(state_file)
            check(st["mode"] == "alert" and len(st["alerts"]) == 2,
                  f"alert state {st['mode']}/{st['alerts']}")
            check(st["alerts"][0]["label"] == "Review",
                  f"alert label {st['alerts'][0]}")
            api(f"{base}/ui", {"mode": "mixed", "session": "demo",
                               "preview": "demo", "qam": True,
                               "bounds": {"x": 40, "y": 220, "width": 420,
                                          "height": 250},
                               "alerts": [
                                   {"session": "review", "label": "Review",
                                    "state": "blocked", "message": "may I?",
                                    "bounds": {"x": 20, "y": 20, "width": 380,
                                               "height": 52}},
                               ]})
            wait_for(lambda: state(state_file)["mode"] == "mixed"
                     and state(state_file)["visible"]
                     and state(state_file)["alerts"][0]["message"] == "may I?", 5,
                     label="mixed mode")
            time.sleep(0.4)  # let the next frame present before capturing
            mixed_png = DOCS / "window-mixed.png"
            capture(display, wid, mixed_png)
            colors = accent_counts(mixed_png)
            check(colors["blue"] > 80, f"mixed card blue accent ({colors})")
            check(png_stats(mixed_png)["bright"] > 100,
                  "mixed mode should still draw the preview terminal")
            api(f"{base}/ui", {"mode": "hidden", "preview": None, "qam": False,
                               "alerts": []})

            # --- review artifacts: overlay composited over a game-like screen --
            bg = game_background()
            composite(bg, shots[(794, 400)][0], 243, 8,
                      DOCS / "desktop-preview-panel.png")
            composite(bg, shots[(500, 300)][0], 243, 8,
                      DOCS / "desktop-resized-500x300.png")
            composite(bg, blocked_path, 243, 8, DOCS / "desktop-blocked.png")
            preview_path = DOCS / "overlay-preview-420x250.png"
            run_headless(base, "review", 420, 250, preview_path, mode="preview")
            qam = bg.copy().convert("RGBA")
            panel = Image.new("RGBA", (460, 720), (22, 26, 34, 235))
            qam.alpha_composite(panel, (SCREEN[0] - 480, 40))
            ImageDraw.Draw(qam).text((SCREEN[0] - 450, 60), "QAM (simulated)",
                                     fill=(230, 235, 245))
            qam.convert("RGB").save(DOCS / "desktop-preview-qam.png")
            composite(Image.open(DOCS / "desktop-preview-qam.png"), preview_path,
                      40, 220, DOCS / "desktop-preview.png")

            print(f"screenshots: {DOCS}")
        finally:
            if native is not None:
                native.terminate()
                try:
                    native.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    native.kill()
            if daemon is not None:
                daemon.terminate()
                try:
                    daemon.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    daemon.kill()
            if daemon_log is not None:
                Path(daemon_log).unlink(missing_ok=True)

        test_empty_session(display)
    finally:
        for proc in display_procs:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    if failures:
        print("\n".join(f"- {f}" for f in failures))
        raise SystemExit(f"{len(failures)} native e2e failure(s)")
    print("native e2e: PASS")


def test_empty_session(display):
    """No pty yet is normal: stay hidden, do not crash/spam, then attach."""
    port = free_port()
    daemon, base, daemon_log = start_daemon(port)
    state_file = Path(tempfile.mkdtemp(prefix="cornerman-empty-")) / "state.json"
    log_path = Path(tempfile.mkdtemp(prefix="cornerman-empty-log-")) / "native.log"
    native = None
    try:
        api(f"{base}/ui", {"mode": "preview", "session": "later", "preview": "later",
                           "bounds": {"x": 100, "y": 50, "width": 600,
                                      "height": 300},
                           "scale": 1.0, "qam": False, "dpr": 1})
        with open(log_path, "wb") as log:
            native = subprocess.Popen(
                [str(BIN), "--verbose", "--url", base, "--token", TOKEN,
                 "--session", "main", "--state-file", str(state_file)],
                env=env_for(display), stdout=log, stderr=subprocess.STDOUT)
        wait_for(state_file.exists, 8, label="empty-daemon state")
        time.sleep(2.5)
        st = state(state_file)
        check(st["session"] == "later", f"mailbox session not adopted: {st}")
        check(st["visible"] is False, "overlay must stay hidden without a pty")
        check(native.poll() is None, "renderer crashed with no session")
        text = log_path.read_text(errors="replace")
        check("panicked" not in text, "renderer panicked with no session")
        check(text.count("is not started yet") <= 2,
              f"409 retry spam: {text.count('is not started yet')} lines")

        spawn(base, "later", ["bash", "-lc", "echo ARRIVED; sleep 300"], 90, 24)
        wait_for(lambda: state(state_file)["visible"], 8, label="pty attach")
        st = state(state_file)
        check(st["grid"] == {"cols": 90, "rows": 24},
              f"late pty grid {st['grid']}")
        check(st["session"] == "later" and st["status"] is not None,
              f"late pty state {st}")
        check(st["bounds"] == {"x": 100, "y": 50, "width": 600, "height": 300},
              f"late pty panel {st['bounds']}")
        wid = wait_for(lambda: window_id(display), 5, label="empty-daemon window")
        geom = geometry(display, wid)
        check((geom["WIDTH"], geom["HEIGHT"]) == SCREEN,
              f"late pty surface {geom['WIDTH']}x{geom['HEIGHT']}")
        print("empty daemon: hidden -> attached without restart")
    finally:
        if native is not None:
            native.terminate()
            try:
                native.wait(timeout=3)
            except subprocess.TimeoutExpired:
                native.kill()
        daemon.terminate()
        try:
            daemon.wait(timeout=3)
        except subprocess.TimeoutExpired:
            daemon.kill()
        Path(daemon_log).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
