//! winit window + terminal lifecycle.
//!
//! The window is display-only: cursor hit-testing is disabled, and nothing is
//! sent back to the pty. Resizing the window only changes the renderer's cell
//! metrics (the pty grid is untouched).

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use anyhow::Context;
use log::{debug, info, warn};
use serde_json::json;
use winit::application::ApplicationHandler;
use winit::dpi::{PhysicalPosition, PhysicalSize};
use winit::event::WindowEvent;
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
use winit::window::{Window, WindowId, WindowLevel};

use crate::net::{self, AppEvent, NetConfig, NetEvent, NetHandle};
use crate::protocol::{Bounds, StatusFrame, UiState};
use crate::render::{self, RenderInput, Renderer};
use crate::term::TermModel;

const DEFAULT_W: u32 = 794;
const DEFAULT_H: u32 = 400;
const DEFAULT_COLS: usize = 120;
const DEFAULT_ROWS: usize = 30;
/// How often the state file is rewritten so the plugin can tell a live
/// renderer from a wedged one. A suspended process cannot update it.
const HEARTBEAT: Duration = Duration::from_secs(5);

pub struct Options {
    pub url: String,
    pub token: String,
    pub session: String,
    pub mode: String,
    pub opacity: f32,
    /// Keep the X11 window mapped when hidden and present a transparent frame.
    /// Gamescope may retain the last external-overlay frame across unmap.
    pub keep_mapped: bool,
    /// Keep the cleared frame mapped this long before the X11 unmap, so
    /// gamescope can composite the transparent frame.
    pub hide_grace: Duration,
    pub state_file: Option<PathBuf>,
}

struct Gpu {
    _instance: wgpu::Instance,
    surface: wgpu::Surface<'static>,
    device: wgpu::Device,
    queue: wgpu::Queue,
    config: wgpu::SurfaceConfiguration,
    renderer: Renderer,
}

pub struct App {
    opts: Options,
    rx: Receiver<NetEvent>,
    net: Option<NetHandle>,
    term: TermModel,
    status: Option<StatusFrame>,
    ui: UiState,
    ui_seen: bool,
    session: String,
    sizes: HashMap<String, (usize, usize)>,
    pending: Vec<u8>,
    awaiting_status: bool,
    connected: bool,
    seen_connected: Instant,
    window: Option<Arc<Window>>,
    gpu: Option<Gpu>,
    bounds: Bounds,
    applied_surface: Option<((i32, i32), (u32, u32))>,
    visible: bool,
    hide_at: Option<Instant>,
    dirty: bool,
    frames: u64,
    last_render: Instant,
    last_heartbeat: Instant,
    last_state: String,
    last_ui_log: String,
    error: Option<String>,
}

impl App {
    pub fn new(event_loop: &EventLoop<AppEvent>, opts: Options) -> Self {
        let (tx, rx) = channel();
        let proxy = Some(event_loop.create_proxy());
        let poll_ui = opts.mode != "screenshot";
        let net = net::spawn(
            NetConfig {
                url: opts.url.clone(),
                token: opts.token.clone(),
                session: opts.session.clone(),
                poll_ui,
            },
            tx,
            proxy,
        );
        let mut ui = UiState::default();
        ui.opacity = opts.opacity;
        Self {
            session: opts.session.clone(),
            opts,
            rx,
            net: Some(net),
            term: TermModel::new(DEFAULT_COLS, DEFAULT_ROWS),
            status: None,
            ui,
            ui_seen: false,
            sizes: HashMap::new(),
            pending: Vec::new(),
            awaiting_status: false,
            connected: false,
            seen_connected: Instant::now(),
            window: None,
            gpu: None,
            bounds: Bounds { x: 0, y: 8, width: DEFAULT_W, height: DEFAULT_H },
            applied_surface: None,
            visible: false,
            hide_at: None,
            dirty: true,
            frames: 0,
            last_render: Instant::now() - Duration::from_secs(1),
            last_heartbeat: Instant::now(),
            last_state: String::new(),
            last_ui_log: String::new(),
            error: None,
        }
    }

    fn drain(&mut self, event_loop: &ActiveEventLoop) {
        while let Ok(event) = self.rx.try_recv() {
            self.handle_net(event, event_loop);
        }
    }

    fn handle_net(&mut self, event: NetEvent, _event_loop: &ActiveEventLoop) {
        let refresh = !matches!(event, NetEvent::Bytes(_) | NetEvent::Warning(_));
        match event {
            NetEvent::Connected { session, .. } => {
                info!("pty connected: {session}");
                self.connected = true;
                self.seen_connected = Instant::now();
                self.awaiting_status = true;
                self.pending.clear();
                let (cols, rows) = self
                    .sizes
                    .get(&session)
                    .copied()
                    .unwrap_or((DEFAULT_COLS, DEFAULT_ROWS));
                self.term = TermModel::new(cols, rows);
                self.status = None;
                self.error = None;
                self.sync_window();
                self.dirty = true;
            }
            NetEvent::Bytes(bytes) => {
                if self.awaiting_status {
                    self.pending.extend_from_slice(&bytes);
                } else {
                    self.term.feed(&bytes);
                    self.dirty = true;
                }
            }
            NetEvent::Status(frame) => {
                if !frame.session.is_empty() && frame.session != self.session {
                    return;
                }
                if let Some(theme) = frame.theme.as_deref() {
                    self.term.set_theme(theme);
                }
                if let (Some(cols), Some(rows)) = (frame.cols, frame.rows) {
                    self.sizes.insert(frame.session.clone(), (cols, rows));
                    if cols != self.term.cols() || rows != self.term.rows() {
                        self.term.resize(cols, rows);
                    }
                }
                if self.awaiting_status {
                    if !self.pending.is_empty() {
                        let pending = std::mem::take(&mut self.pending);
                        self.term.feed(&pending);
                    }
                    self.awaiting_status = false;
                }
                self.status = Some(frame);
                self.sync_window();
                self.dirty = true;
            }
            NetEvent::Exit(code) => {
                if let Some(status) = &mut self.status {
                    status.exit = code;
                    status.alive = false;
                }
                self.dirty = true;
            }
            NetEvent::Scroll(delta, mouse_hint) => {
                // Trust the daemon: it sees the whole output stream, while a
                // renderer joining a long-running app only gets the recent
                // ring buffer and may have missed `?1000h`.
                let mouse = mouse_hint.unwrap_or_else(|| self.term.mouse_mode());
                debug!("scroll delta={delta} mouse_mode={mouse}");
                if mouse {
                    // The app owns its view (alternate screen + mouse
                    // tracking), so a display scroll would be a no-op.
                    // Relay SGR wheel reports instead, one per line. Send
                    // them from the middle of the grid: TUIs hit-test the
                    // wheel against the pane under the pointer, and (1,1)
                    // is usually a title/header that does not scroll.
                    let button = if delta > 0 { 64 } else { 65 };
                    let col = (self.term.cols() / 2).max(1);
                    let row = (self.term.rows() / 2).max(1);
                    let seq = format!("\x1b[<{button};{col};{row}M");
                    if let Some(net) = &self.net {
                        for _ in 0..delta.unsigned_abs() {
                            net.input(seq.clone());
                        }
                    }
                } else {
                    self.term.scroll_delta(delta);
                }
                self.dirty = true;
            }
            NetEvent::Disconnected(message) => {
                info!("pty disconnected: {message}");
                self.connected = false;
                self.awaiting_status = false;
                if !self.pending.is_empty() {
                    let pending = std::mem::take(&mut self.pending);
                    self.term.feed(&pending);
                }
                self.dirty = true;
            }
            NetEvent::Waiting(message) => {
                // No pty yet (the user has not started a session); stay hidden
                // and retry quietly instead of flashing an empty panel.
                info!("{message}");
                self.connected = false;
                self.error = Some(message);
            }
            NetEvent::Ui(ui) => {
                // seq 0 is the daemon's mailbox default, not a QAM decision.
                // Ignoring it lets `--session` standalone runs keep their pty
                // and stays hidden until the plugin publishes real state.
                if ui.seq == 0 {
                    return;
                }
                self.ui_seen = true;
                self.apply_ui(ui);
            }
            NetEvent::Warning(message) => {
                self.error = Some(message);
            }
        }
        if refresh {
            self.write_state();
        }
    }

    fn css_scale(&self) -> f32 {
        let dpr = self.ui.dpr.clamp(0.5, 4.0);
        // Browser dpr is not the surface scale when gamescope renders
        // at 1080p on a 4K TV. Use the actual surface width over the
        // CSS viewport width when the plugin provides it.
        let (_, (surface_w, _)) = self.surface_size();
        let scale = if self.ui.screen_w > 0 && surface_w > 0 {
            surface_w as f32 / self.ui.screen_w as f32
        } else {
            dpr
        };
        if scale.is_finite() && scale > 0.1 && scale < 8.0 {
            scale
        } else {
            dpr
        }
    }

    fn apply_ui(&mut self, ui: UiState) {
        let session = ui.shown_session();
        if !session.is_empty() && session != self.session {
            info!("requested session: {session}");
            self.session = session.clone();
            if let Some(net) = &self.net {
                net.switch(session);
            }
            self.status = None;
        }
        self.ui = ui;
        let desc = format!(
            "ui: mode={} session={} preview={:?} bounds={:?} alerts={} render={}x{} screen={}x{} dpr={:.2} qam={} qam_w={} qam_src={} qam_cand={} build={} opacity={:.2}",
            self.ui.mode, self.ui.session, self.ui.preview, self.ui.bounds,
            self.ui.alerts.len(),
            self.ui.render_w, self.ui.render_h,
            self.ui.screen_w, self.ui.screen_h,
            self.ui.dpr, self.ui.qam, self.ui.qam_w, self.ui.qam_source,
            self.ui.qam_candidates, self.ui.build, self.ui.opacity
        );
        if desc != self.last_ui_log {
            info!("{desc}");
            self.last_ui_log = desc;
        }
        if matches!(self.ui.mode.as_str(), "expanded" | "pill" | "preview" | "mixed") {
            if let Some(bounds) = self.ui.bounds {
                let scale = self.css_scale();
                self.bounds = Bounds {
                    x: (bounds.x as f32 * scale).round() as i32,
                    y: (bounds.y as f32 * scale).round() as i32,
                    width: (bounds.width as f32 * scale).round() as u32,
                    height: (bounds.height as f32 * scale).round() as u32,
                };
            }
        }
        self.sync_window();
        self.dirty = true;
    }

    /// The transparent surface must cover the TV, not just gamescope's game
    /// output. A 4K TV at a 1080p game output reports a 1920 monitor but
    /// dpr=2.56; use screen_w * dpr when it is larger than the monitor.
    fn surface_size(&self) -> ((i32, i32), (u32, u32)) {
        let Some(window) = self.window.as_ref() else {
            return ((0, 0),
                    (self.bounds.width.max(1), self.bounds.height.max(1)));
        };
        let monitor = window.current_monitor().or_else(|| window.primary_monitor());
        let (origin, mut size) = monitor
            .map(|m| {
                let p = m.position();
                let s = m.size();
                ((p.x, p.y), (s.width.max(1), s.height.max(1)))
            })
            .unwrap_or(((0, 0),
                         (self.bounds.width.max(1), self.bounds.height.max(1))));
        if self.ui.screen_w > 0 && self.ui.dpr > 0.0 {
            let px_w = (self.ui.screen_w as f32 * self.ui.dpr).round() as u32;
            let px_h = (self.ui.screen_h as f32 * self.ui.dpr).round() as u32;
            if px_w > size.0 {
                size.0 = px_w.min(7680);
            }
            if px_h > size.1 {
                size.1 = px_h.min(4320);
            }
        }
        (origin, size)
    }

    fn sync_window(&mut self) {
        let Some(window) = self.window.clone() else { return };
        // No status means the target pty does not exist yet. Showing a blank
        // header in that case is the "console opening/closing with no sessions"
        // bug; wait for the daemon's first status frame.
        let preview = matches!(self.ui.mode.as_str(), "preview" | "mixed")
            && self.status.is_some() && !self.bounds.is_empty();
        let alerts = !self.ui.alerts.is_empty();
        let should_show = self.ui_seen && (preview || alerts);
        if should_show {
            // Gamescope treats GAMESCOPE_EXTERNAL_OVERLAY as a full-screen
            // layer. Use the TV-sized transparent surface and draw the terminal
            // panel at self.bounds inside it.
            let (origin, size) = self.surface_size();
            if !self.visible || self.applied_surface != Some((origin, size)) {
                window.set_outer_position(PhysicalPosition::new(origin.0, origin.1));
                let _ = window.request_inner_size(PhysicalSize::new(size.0, size.1));
                self.applied_surface = Some((origin, size));
                info!(
                    "overlay surface {}x{} at {},{} · panel {}x{} at {},{}",
                    size.0, size.1, origin.0, origin.1,
                    self.bounds.width, self.bounds.height,
                    self.bounds.x, self.bounds.y
                );
            }
            self.hide_at = None;
            if !self.visible {
                window.set_visible(true);
                if let Err(e) = set_gamescope_atom(&window) {
                    warn!("gamescope atom: {e}");
                }
                self.visible = true;
            }
        } else if self.visible {
            // Gamescope does not always unmap an external-overlay window when
            // X11 asks it to; the last terminal frame can stay on screen. Clear
            // the surface to transparent before hiding so even a retained
            // window shows the game.
            self.clear_surface();
            self.visible = false;
            if self.opts.keep_mapped {
                self.hide_at = None;
            } else if self.opts.hide_grace.is_zero() {
                self.hide_at = None;
                window.set_visible(false);
            } else {
                self.hide_at = Some(Instant::now() + self.opts.hide_grace);
            }
        }
    }

    fn clear_surface(&mut self) {
        let Some(gpu) = &mut self.gpu else { return };
        let frame = match gpu.surface.get_current_texture() {
            wgpu::CurrentSurfaceTexture::Success(frame)
            | wgpu::CurrentSurfaceTexture::Suboptimal(frame) => frame,
            wgpu::CurrentSurfaceTexture::Outdated
            | wgpu::CurrentSurfaceTexture::Lost => {
                gpu.surface.configure(&gpu.device, &gpu.config);
                return;
            }
            wgpu::CurrentSurfaceTexture::Timeout
            | wgpu::CurrentSurfaceTexture::Occluded
            | wgpu::CurrentSurfaceTexture::Validation => return,
        };
        let view = frame.texture.create_view(&Default::default());
        let mut encoder = gpu.device.create_command_encoder(
            &wgpu::CommandEncoderDescriptor { label: Some("cornerman clear") });
        {
            let _pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("cornerman clear"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &view,
                    resolve_target: None,
                    depth_slice: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                ..Default::default()
            });
        }
        gpu.queue.submit(Some(encoder.finish()));
        gpu.queue.present(frame);
        info!("overlay surface cleared before hide");
    }

    fn write_state(&mut self) {
        let Some(path) = self.opts.state_file.as_ref() else { return };
        let (width, height) = self
            .window
            .as_ref()
            .map(|w| {
                let size = w.inner_size();
                (size.width.max(1), size.height.max(1))
            })
            .unwrap_or((self.bounds.width, self.bounds.height));
        let snapshot = self.term.snapshot();
        let panel = render::Rect {
            x: 0.0,
            y: 0.0,
            w: self.bounds.width as f32,
            h: self.bounds.height as f32,
        };
        let render_size = if self.ui.render_w > 0 && self.ui.render_h > 0 {
            (self.ui.render_w, self.ui.render_h)
        } else {
            (self.bounds.width, self.bounds.height)
        };
        let metrics = render::metrics(
            panel,
            render_size,
            &snapshot,
            &self.ui.mode,
            self.ui.scale,
        );
        let state = json!({
            "pid": std::process::id(),
            "mode": self.ui.mode,
            "session": self.session,
            "preview": self.ui.preview,
            "visible": self.visible,
            "qam": self.ui.qam,
            "scale": self.ui.scale,
            "opacity": self.ui.opacity,
            "dpr": self.ui.dpr,
            "bounds": self.bounds,
            "window": {"width": width, "height": height},
            "grid": {"cols": snapshot.cols, "rows": snapshot.rows},
            "scroll_offset": snapshot.display_offset,
            "cell": {"width": metrics.cell_w, "height": metrics.cell_h},
            "font_px": metrics.font_px,
            "header_px": metrics.header_h,
            "render": {
                "width": render_size.0,
                "height": render_size.1,
            },
            "alerts": self.ui.alerts.iter().map(|a| serde_json::json!({
                "session": a.session, "label": a.label,
                "state": a.state, "message": a.message,
            })).collect::<Vec<_>>(),
            "status": self.status.as_ref().map(|s| s.state().to_string()),
            "connected": self.connected,
            "frames": self.frames,
            "error": self.error,
            "updated": std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0),
        });
        let text = state.to_string();
        if text == self.last_state {
            return;
        }
        self.last_state = text.clone();
        let tmp_path = path.with_extension(format!("tmp.{}", std::process::id()));
        if let Err(e) = std::fs::write(&tmp_path, &text).and_then(|()| std::fs::rename(&tmp_path, path)) {
            let _ = std::fs::remove_file(&tmp_path);
            warn!("state file: {e}");
        }
    }

    fn init_window(&mut self, elwt: &ActiveEventLoop) -> anyhow::Result<()> {
        let attrs = Window::default_attributes()
            .with_title("cornerman")
            .with_decorations(false)
            .with_transparent(true)
            .with_resizable(true)
            .with_visible(false)
            .with_active(false)
            .with_window_level(WindowLevel::AlwaysOnTop)
            .with_inner_size(PhysicalSize::new(
                self.bounds.width.max(1),
                self.bounds.height.max(1),
            ))
            .with_position(PhysicalPosition::new(self.bounds.x, self.bounds.y));
        let window = Arc::new(elwt.create_window(attrs)?);
        let _ = window.set_cursor_hittest(false);
        if let Err(e) = set_gamescope_atom(&window) {
            warn!("gamescope atom: {e}");
        }

        let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
        let surface = instance.create_surface(window.clone())?;
        let adapter = pollster::block_on(instance.request_adapter(
            &wgpu::RequestAdapterOptions {
                power_preference: wgpu::PowerPreference::HighPerformance,
                compatible_surface: Some(&surface),
                force_fallback_adapter: false,
                ..Default::default()
            },
        ))
        .context("no wgpu adapter")?;
        let info = adapter.get_info();
        info!("adapter: {} ({:?})", info.name, info.backend);
        let caps = surface.get_capabilities(&adapter);
        let format = match caps.formats.iter().copied().find(|f| f.is_srgb()) {
            Some(f) => f,
            None => caps.formats.first().copied().context("surface offers no formats")?,
        };
        let alpha = if caps.alpha_modes.contains(&wgpu::CompositeAlphaMode::PreMultiplied) {
            wgpu::CompositeAlphaMode::PreMultiplied
        } else if caps.alpha_modes.contains(&wgpu::CompositeAlphaMode::PostMultiplied) {
            wgpu::CompositeAlphaMode::PostMultiplied
        } else if caps.alpha_modes.contains(&wgpu::CompositeAlphaMode::Inherit) {
            // X11 ARGB windows: let the compositor use the window's alpha.
            wgpu::CompositeAlphaMode::Inherit
        } else {
            warn!("surface offers no alpha mode; the overlay will be opaque");
            caps.alpha_modes.first().copied().context("surface offers no alpha modes")?
        };
        info!("surface format={format:?} alpha={alpha:?} modes={:?}", caps.alpha_modes);
        let (device, queue) = pollster::block_on(
            adapter.request_device(&wgpu::DeviceDescriptor::default()),
        )?;
        let size = window.inner_size();
        let config = wgpu::SurfaceConfiguration {
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
            format,
            width: size.width.max(1),
            height: size.height.max(1),
            present_mode: wgpu::PresentMode::Fifo,
            alpha_mode: alpha,
            view_formats: vec![],
            desired_maximum_frame_latency: 2,
            color_space: wgpu::SurfaceColorSpace::Auto,
        };
        surface.configure(&device, &config);
        let renderer = Renderer::new(&device, &queue, format);

        self.gpu = Some(Gpu {
            _instance: instance,
            surface,
            device,
            queue,
            config,
            renderer,
        });
        self.window = Some(window);
        self.sync_window();
        Ok(())
    }

    fn redraw(&mut self) {
        if !self.visible {
            self.dirty = false;
            return;
        }
        if self.window.is_none() {
            return;
        }
        let scale = self.css_scale();
        let Some(gpu) = &mut self.gpu else { return };
        let frame = match gpu.surface.get_current_texture() {
            wgpu::CurrentSurfaceTexture::Success(frame) => frame,
            // `Suboptimal` is only a hint; the acquired texture is valid. Do
            // NOT call configure here: wgpu 30 panics if the frame is still
            // alive, which crashed the renderer into a restart loop.
            wgpu::CurrentSurfaceTexture::Suboptimal(frame) => frame,
            wgpu::CurrentSurfaceTexture::Outdated | wgpu::CurrentSurfaceTexture::Lost => {
                gpu.surface.configure(&gpu.device, &gpu.config);
                return;
            }
            wgpu::CurrentSurfaceTexture::Timeout | wgpu::CurrentSurfaceTexture::Occluded => {
                return;
            }
            wgpu::CurrentSurfaceTexture::Validation => {
                warn!("surface validation error");
                return;
            }
        };
        let view = frame.texture.create_view(&Default::default());
        let snapshot = self.term.snapshot();
        // /ui bounds are screen-local CSS pixels; the surface is that monitor.
        // They are already panel-local once scaled, even if the monitor is not
        // at the virtual desktop origin.
        let preview = matches!(self.ui.mode.as_str(), "preview" | "mixed")
            && self.status.is_some() && !self.bounds.is_empty();
        let panel = render::Rect {
            x: self.bounds.x as f32,
            y: self.bounds.y as f32,
            w: self.bounds.width as f32,
            h: self.bounds.height as f32,
        };
        let alerts = self.ui.alerts.clone();
        let cards: Vec<render::AlertCard> = alerts
            .iter()
            .enumerate()
            .map(|(i, alert)| {
                let rect = alert.bounds.map(|b| render::Rect {
                    x: b.x as f32 * scale,
                    y: b.y as f32 * scale,
                    w: b.width as f32 * scale,
                    h: b.height as f32 * scale,
                }).unwrap_or_else(|| render::Rect {
                    x: 12.0 * scale,
                    y: (12.0 + i as f32 * 64.0) * scale,
                    w: 380.0 * scale,
                    h: 52.0 * scale,
                });
                render::AlertCard {
                    rect,
                    label: if alert.label.is_empty() { &alert.session } else { &alert.label },
                    state: &alert.state,
                    message: &alert.message,
                }
            })
            .collect();
        let input = RenderInput {
            snapshot: &snapshot,
            status: self.status.as_ref(),
            mode: &self.ui.mode,
            session: &self.session,
            scale: self.ui.scale,
            opacity: self.ui.opacity,
            preview,
            panel,
            render: if self.ui.render_w > 0 && self.ui.render_h > 0 {
                (self.ui.render_w, self.ui.render_h)
            } else {
                (self.bounds.width, self.bounds.height)
            },
            alerts: &cards,
        };
        match gpu.renderer.render(
            &gpu.device,
            &gpu.queue,
            &view,
            gpu.config.width,
            gpu.config.height,
            &input,
        ) {
            Ok(()) => {
                gpu.queue.present(frame);
                self.dirty = false;
                self.frames += 1;
                self.last_render = Instant::now();
                self.write_state();
            }
            Err(e) => {
                warn!("render: {e:#}");
                self.error = Some(format!("{e:#}"));
            }
        }
    }
}

impl ApplicationHandler<AppEvent> for App {
    fn resumed(&mut self, elwt: &ActiveEventLoop) {
        if self.window.is_some() {
            return;
        }
        if let Err(e) = self.init_window(elwt) {
            self.error = Some(format!("window: {e:#}"));
            warn!("{e:#}");
            elwt.exit();
        }
    }

    fn user_event(&mut self, elwt: &ActiveEventLoop, _event: AppEvent) {
        self.drain(elwt);
    }

    fn window_event(&mut self, elwt: &ActiveEventLoop, _id: WindowId, event: WindowEvent) {
        match event {
            WindowEvent::CloseRequested => elwt.exit(),
            WindowEvent::Resized(size) => {
                if let Some(gpu) = &mut self.gpu {
                    render::configure_surface(
                        &gpu.surface,
                        &gpu.device,
                        &mut gpu.config,
                        size.width,
                        size.height,
                    );
                }
                self.dirty = true;
                self.write_state();
            }
            WindowEvent::Occluded(false) => self.dirty = true,
            WindowEvent::RedrawRequested => self.redraw(),
            _ => {}
        }
        if self.dirty {
            self.last_state.clear();
            self.write_state();
        }
    }

    fn about_to_wait(&mut self, elwt: &ActiveEventLoop) {
        self.drain(elwt);
        if self.last_heartbeat.elapsed() >= HEARTBEAT {
            self.last_heartbeat = Instant::now();
            // Force a write even when nothing changed: `updated` is the
            // liveness signal the plugin watches.
            self.last_state.clear();
            self.write_state();
        }
        if let Some(at) = self.hide_at {
            if !self.visible {
                if Instant::now() >= at {
                    self.hide_at = None;
                    if let Some(window) = &self.window {
                        window.set_visible(false);
                    }
                } else {
                    elwt.set_control_flow(ControlFlow::WaitUntil(at));
                    return;
                }
            } else {
                self.hide_at = None;
            }
        }
        if self.awaiting_status && self.seen_connected.elapsed() > Duration::from_secs(1) {
            self.awaiting_status = false;
            let pending = std::mem::take(&mut self.pending);
            self.term.feed(&pending);
            self.dirty = true;
        }
        if self.dirty {
            if self.last_render.elapsed() >= Duration::from_millis(33) {
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            } else {
                elwt.set_control_flow(ControlFlow::WaitUntil(
                    self.last_render + Duration::from_millis(33),
                ));
                return;
            }
        }
        // Wake even when the terminal is idle so the heartbeat keeps moving.
        elwt.set_control_flow(ControlFlow::WaitUntil(
            self.last_heartbeat + HEARTBEAT,
        ));
    }
}

#[cfg(target_os = "linux")]
fn set_gamescope_atom(window: &Window) -> anyhow::Result<()> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::ConnectionExt;
    use x11rb::wrapper::ConnectionExt as _;
    let handle = window.window_handle()?.as_raw();
    let xid = match handle {
        RawWindowHandle::Xlib(h) => h.window as u32,
        RawWindowHandle::Xcb(h) => h.window.get(),
        other => {
            info!("not an X11 window ({other:?}); gamescope atom skipped");
            return Ok(());
        }
    };
    let (conn, _screen) = x11rb::connect(None)?;
    let atom = conn
        .intern_atom(false, b"GAMESCOPE_EXTERNAL_OVERLAY")?
        .reply()?
        .atom;
    conn.change_property32(
        x11rb::protocol::xproto::PropMode::REPLACE,
        xid,
        atom,
        x11rb::protocol::xproto::AtomEnum::CARDINAL,
        &[1],
    )?;
    conn.flush()?;
    info!("GAMESCOPE_EXTERNAL_OVERLAY=1 on 0x{xid:x}");
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn set_gamescope_atom(_window: &Window) -> anyhow::Result<()> {
    Ok(())
}
