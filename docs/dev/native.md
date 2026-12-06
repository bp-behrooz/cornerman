# Native overlay renderer

The Game Mode overlay is a small Rust binary instead of a CEF `BrowserView`, so
it can be genuinely transparent and sit over gamescope without the Decky
compositor painting an opaque page. It is display-only: no typing, no mouse, no
focus. Voice and the QAM remain the input path.

## How it works

One Rust binary. `plugin/bin/cornerman-overlay-<arch>` is the shipped artifact; the
installer/plugin copies the host binary to `~/homebrew/settings/cornerman/bin/cornerman-overlay`,
which is the runtime copy the plugin launches (so updates never hit a running
executable with `ETXTBSY`).

- **net** — Tokio + `tokio-tungstenite`; connects to the daemon `/term` WS with
  `replay=1`, reconnects with backoff, never writes input. A separate control
  task polls `/ui` even while the pty socket is absent, so the QAM can switch to
  an agent before that agent is started.
- **term** — `alacritty_terminal` parser/grid, including alt screen, colors,
  cursor, underline/strikeout, wide characters. The pty's `cols`/`rows` come
  from the WS status frame.
- **render** — `wgpu` + `glyphon` on an sRGB surface with premultiplied alpha.
  Cell backgrounds, cursor, and underlines are wgpu quads; glyphs are cached
  per (char, style, pixel size) and drawn at exact cell positions, so column
  alignment survives arbitrary window sizes. The preview has no title bar; the
  QAM row and notification cards carry the agent/state. The dominant
  cell background becomes the panel background at the configured opacity, so a
  TUI (opencode) that paints every cell does not turn the panel opaque. Opacity
  0 leaves text/cursor only.
- **window** — `winit` (X11) + `x11rb`. The window is a **monitor-sized
  transparent surface**, undecorated, always-on-top, input hit-testing
  disabled, with the `GAMESCOPE_EXTERNAL_OVERLAY=1` property.

### Resizing is a scale, not a reflow

The daemon owns the pty grid. The renderer never sends `/resize` because of a
preview size change. Instead, **Render resolution** chooses the internal image
size (800×600, 1200×900, 1280×720, …); the whole image is then upscaled/stretched
to the preview, whose aspect is locked to that resolution. Choose a smaller
internal resolution for larger text/icons, or a larger one for sharper/smaller
text. A 100×30 pty stays 100×30 at every preview size. The **window surface
stays monitor-sized**; only the preview rect inside it changes.

## Hiding, transparency, and gamescope

Gamescope treats a `GAMESCOPE_EXTERNAL_OVERLAY=1` window as a **full-screen
layer**. It ignores the window's position and size; a smaller window is
stretched to the display (upstream:
[gamescope#2537](https://github.com/ValveSoftware/gamescope/issues/2537)).
Cornerman therefore creates one **monitor-sized transparent surface** and draws
the preview panel and alert cards inside it at explicit bounds.

### The hide problem

Calling `window.set_visible(false)` (X11 unmap) is not reliable with gamescope
external overlays: gamescope can keep the last composited frame on screen even
after the window is unmapped.

Cornerman clears and gives gamescope a short grace period before unmapping:

1. **Clear before hide.** The renderer acquires and presents a fully
   transparent frame.
2. **Grace-unmap.** The plugin passes `--hide-grace-ms 250`. The window stays
   mapped with the transparent frame for 250 ms, then unmaps so gamescope can
   composite the clear frame. Input hit-testing is disabled
   (`set_cursor_hittest(false)`), so the window never intercepts input.
3. **Escape hatch.** If a gamescope build still retains the last frame, set
   `CORNERMAN_KEEP_MAPPED=1` in `~/.config/cornerman/env` (or pass
   `--keep-mapped`). The window then stays mapped transparent indefinitely
   (using ~16–24 MB VRAM for the swapchain).

While hidden with grace-unmap, the renderer is idle and unmapped after 250 ms,
leaving no permanent full-screen layer during gameplay.

### 4K TV scaling & QAM width calibration

CSS bounds from Decky are not always scaled by `dpr` (on a 4K TV the browser
can report `dpr=2.56` while gamescope renders a 1920×1080 surface). The plugin
sends `screen_w` / `screen_h` (the CSS viewport) in `/ui`, and the renderer maps
bounds with:

```text
scale = actual surface width / screen_w
```

falling back to `dpr` if `screen_w` is absent.

Appearance has a **QAM width (this screen)** slider that shows a live preview
beside the QAM so the edge can be aligned visually and stored per viewport+dpr in
`qam_widths`. **Auto QAM width** clears the manual override and uses Decky's
Steam class map (`QuickAccessMenuEmbeddedContainer` / `QuickAccessMenuEmbedded`
/ `QuickAccessMenu`) with a 22.5% floor.

## The QAM policy (`/ui`)

The plugin owns visibility and bounds:

- `mode` is `hidden`, `preview` (focused agent beside the QAM), `alert` (sticky
  cards), or `mixed` (both).
- The plugin heartbeats `/ui` so a daemon restart cannot leave the overlay
  hidden.
- Working agents appear as colored QAM rows, `done` as a toast, and
  `blocked`/`error` as sticky text cards (max 3, one per agent). Focusing an
  agent marks its current `seq` seen and removes its card. Cards are gated by
  `NotificationStore.BIsUserInGame()`; preview is not.
- Because the native window is a separate X11 surface, the plugin polls the
  `QuickAccess-NA` window's focus every 200 ms and only keeps a focus preview
  alive while the QAM is open.

### No session yet & surface lifecycle

Starting the renderer before any agent/session exists is normal. The daemon
answers WS with `409`; the renderer logs one quiet `session … is not started
yet`, keeps polling `/ui`, and stays **hidden** until a session appears.

`Suboptimal` surface frames are rendered as-is (`configure()` while one is alive
would panic wgpu); `Outdated`/`Lost` reconfigure after the frame is gone. If the
process crashes, the plugin backs off 5→60 s.

## Building and packaging

```sh
scripts/build-native.sh              # zigbuild x86_64 + aarch64, glibc 2.31 floor
scripts/build-native.sh --host-only  # host arch only (plain cargo build)
python3 scripts/package.py           # includes both arch binaries
scripts/install.sh                   # selects by uname -m for the runtime copy
```

### Why Rust and Zig

The renderer is **Rust**; Zig is used via `cargo-zigbuild` purely as a cross
C compiler/linker and libc sysroot:

- **aarch64 from x86_64:** Zig ships a self-contained cross toolchain, avoiding
  a full aarch64 GCC/sysroot install.
- **Old glibc floor (2.31):** Linking against `…-gnu.2.31` keeps the binary
  runnable on SteamOS/Bazzite even when built on a newer distro. Runtime X11,
  Vulkan/GL, and font libraries are dlopened from the host.

## Testing & diagnostics

```sh
( cd native && cargo test )
python3 native/tests/e2e.py
```

`native/tests/e2e.py` requires Xvfb + openbox (or a real display), `xdotool`,
ImageMagick `import`, Pillow, and Noto CJK/emoji fonts. Test output images go to
`native/tests/.out/` (gitignored).

For real Game Mode captures, run `scripts/screenshot.sh ~/cornerman.png`.

Diagnostics on the Deck:
- `~/homebrew/settings/cornerman/native-state.json` — current `mode`, `visible`, `bounds`, `render`, `grid`.
- `~/homebrew/settings/cornerman/native.log` — `/ui` transitions, applied surface/panel rects, and embedded `build=<sha>`.
- **QAM → Advanced** shows recent log lines, a Restart button, and **Force hide overlay (10s)**.
