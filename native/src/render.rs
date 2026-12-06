//! wgpu + glyphon renderer.
//!
//! One glyph buffer is cached per (char, style, pixel size), then reused at
//! every cell position. That keeps column alignment exact even though the
//! window stretches the terminal instead of reflowing it.

use std::collections::HashMap;

use anyhow::Context;
use bytemuck::{Pod, Zeroable};
use glyphon::{
    Attrs, Buffer, Cache, Color, Family, FontSystem, Metrics, Resolution, Shaping, Style,
    SwashCache, TextArea, TextAtlas, TextBounds, TextRenderer, Viewport, Weight,
};
use wgpu::{
    BlendState, BufferBindingType, BufferDescriptor, BufferUsages, ColorTargetState, ColorWrites,
    Device, Extent3d, MultisampleState, Origin3d, Queue, RenderPipeline, RenderPipelineDescriptor,
    ShaderModuleDescriptor, ShaderSource, SurfaceConfiguration, TexelCopyBufferInfo,
    TexelCopyBufferLayout, TexelCopyTextureInfo, TextureDescriptor, TextureDimension,
    TextureFormat, TextureUsages, TextureView, VertexBufferLayout, VertexStepMode,
};

use crate::protocol::StatusFrame;
use crate::term::{CursorShape, Rgba, Snapshot};

const PAD: f32 = 4.0;

#[derive(Debug, Clone, Copy, Default)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    fn contains(&self, x: f32, y: f32) -> bool {
        x >= self.x && y >= self.y && x < self.x + self.w && y < self.y + self.h
    }

    fn intersects(&self, other: &Rect) -> bool {
        self.x < other.x + other.w
            && self.x + self.w > other.x
            && self.y < other.y + other.h
            && self.y + self.h > other.y
    }
}

/// One sticky, text-only alert card. `rect` is in physical surface pixels.
pub struct AlertCard<'a> {
    pub rect: Rect,
    pub label: &'a str,
    pub state: &'a str,
    pub message: &'a str,
}

pub struct RenderInput<'a> {
    pub snapshot: &'a Snapshot,
    pub status: Option<&'a StatusFrame>,
    pub mode: &'a str,
    pub session: &'a str,
    pub scale: f32,
    /// Panel background opacity (0.3–1.0); the game shows through below 1.
    pub opacity: f32,
    /// Draw the terminal panel at `panel` (preview/mixed modes).
    pub preview: bool,
    /// The terminal panel inside the (possibly full-screen) surface, in pixels.
    pub panel: Rect,
    /// Internal render resolution; the finished image is scaled to `panel`.
    /// `(0,0)` means render at the panel size (1:1).
    pub render: (u32, u32),
    /// Sticky alert cards, drawn above the preview.
    pub alerts: &'a [AlertCard<'a>],
}

#[derive(Debug, Clone, Copy)]
struct Layout {
    panel: Rect,
    content: Rect,
    origin_x: f32,
    origin_y: f32,
    cell_w: f32,
    cell_h: f32,
    font_px: f32,
    /// Glyph scale from the internal resolution to the panel.
    text_scale: f32,
    header: Rect,
}

pub struct MetricsInfo {
    pub cell_w: f32,
    pub cell_h: f32,
    pub font_px: f32,
    pub header_h: f32,
}

/// Exposed for the state file/e2e tests: proves a panel resize changes cell
/// metrics while cols/rows stay fixed.
pub fn metrics(
    panel: Rect,
    render: (u32, u32),
    snapshot: &Snapshot,
    mode: &str,
    scale: f32,
) -> MetricsInfo {
    let layout = layout(panel, render, snapshot, mode, scale);
    MetricsInfo {
        cell_w: layout.cell_w,
        cell_h: layout.cell_h,
        font_px: layout.font_px,
        header_h: layout.header.h,
    }
}

fn layout(
    panel: Rect,
    render: (u32, u32),
    snapshot: &Snapshot,
    mode: &str,
    scale: f32,
) -> Layout {
    let (iw, ih) = if render.0 > 0 && render.1 > 0 {
        (render.0 as f32, render.1 as f32)
    } else {
        (panel.w.max(1.0), panel.h.max(1.0))
    };
    // The preview has no title/header; the QAM rows and notification cards
    // already carry the agent/state information.
    let _ = mode;
    let header_i = 0.0;
    let content_i = Rect {
        x: 0.0,
        y: header_i,
        w: iw,
        h: (ih - header_i).max(1.0),
    };
    let sx = panel.w.max(1.0) / iw;
    let sy = panel.h.max(1.0) / ih;
    let text_scale = sx.min(sy);
    let cell_w = content_i.w / snapshot.cols.max(1) as f32 * sx;
    let cell_h = content_i.h / snapshot.rows.max(1) as f32 * sy;
    let font_px = (cell_h / sy * 0.82)
        .min(cell_w / sx * 1.65)
        .clamp(4.0, 96.0);
    let _ = scale; // legacy field; the render resolution now owns scaling
    Layout {
        panel,
        content: Rect {
            x: panel.x,
            y: panel.y + header_i * sy,
            w: panel.w,
            h: (panel.h - header_i * sy).max(1.0),
        },
        origin_x: panel.x,
        origin_y: panel.y + header_i * sy,
        cell_w,
        cell_h,
        font_px,
        text_scale,
        header: Rect {
            x: panel.x,
            y: panel.y,
            w: panel.w,
            h: header_i * sy,
        },
    }
}

fn state_color(state: &str) -> Rgba {
    match state {
        "blocked" => Rgba::new(0x61, 0xaf, 0xef, 0xff),
        "error" => Rgba::new(0xe0, 0x6c, 0x75, 0xff),
        "working" => Rgba::new(0xe5, 0xc0, 0x7b, 0xff),
        "done" => Rgba::new(0x98, 0xc3, 0x79, 0xff),
        _ => Rgba::new(0x8a, 0x92, 0xa0, 0xff),
    }
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Vertex {
    pos: [f32; 2],
    color: [f32; 4],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct ScreenUniform {
    size: [f32; 2],
    _pad: [f32; 2],
}

#[derive(Hash, PartialEq, Eq, Clone, Copy)]
struct GlyphKey {
    ch: char,
    bold: bool,
    italic: bool,
    px_q: u16,
}

struct GlyphEntry {
    buffer: Buffer,
    advance: f32,
}

pub struct Renderer {
    quad_pipeline: RenderPipeline,
    quad_bind: wgpu::BindGroup,
    screen_buf: wgpu::Buffer,
    vertex_buf: wgpu::Buffer,
    vertex_cap: usize,
    vertices: Vec<Vertex>,
    font_system: FontSystem,
    swash: SwashCache,
    _cache: Cache,
    viewport: Viewport,
    atlas: TextAtlas,
    text: TextRenderer,
    glyphs: HashMap<GlyphKey, GlyphEntry>,
    glyph_px: f32,
}

impl Renderer {
    pub fn new(device: &Device, queue: &Queue, format: TextureFormat) -> Self {
        let shader = device.create_shader_module(ShaderModuleDescriptor {
            label: Some("cornerman quads"),
            source: ShaderSource::Wgsl(include_str!("quad.wgsl").into()),
        });
        let bind_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("cornerman screen"),
            entries: &[wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::VERTEX,
                ty: wgpu::BindingType::Buffer {
                    ty: BufferBindingType::Uniform,
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            }],
        });
        let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("cornerman quads"),
            bind_group_layouts: &[Some(&bind_layout)],
            immediate_size: 0,
        });
        let quad_pipeline = device.create_render_pipeline(&RenderPipelineDescriptor {
            label: Some("cornerman quads"),
            layout: Some(&pipeline_layout),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: Some("vs"),
                compilation_options: Default::default(),
                buffers: &[Some(VertexBufferLayout {
                    array_stride: std::mem::size_of::<Vertex>() as u64,
                    step_mode: VertexStepMode::Vertex,
                    attributes: &[
                        wgpu::VertexAttribute {
                            format: wgpu::VertexFormat::Float32x2,
                            offset: 0,
                            shader_location: 0,
                        },
                        wgpu::VertexAttribute {
                            format: wgpu::VertexFormat::Float32x4,
                            offset: 8,
                            shader_location: 1,
                        },
                    ],
                })],
            },
            primitive: wgpu::PrimitiveState::default(),
            depth_stencil: None,
            multisample: MultisampleState::default(),
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: Some("fs"),
                compilation_options: Default::default(),
                targets: &[Some(ColorTargetState {
                    format,
                    blend: Some(BlendState::PREMULTIPLIED_ALPHA_BLENDING),
                    write_mask: ColorWrites::ALL,
                })],
            }),
            multiview_mask: None,
            cache: None,
        });
        let screen_buf = device.create_buffer(&BufferDescriptor {
            label: Some("cornerman screen uniform"),
            size: std::mem::size_of::<ScreenUniform>() as u64,
            usage: BufferUsages::UNIFORM | BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let quad_bind = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("cornerman screen"),
            layout: &bind_layout,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: screen_buf.as_entire_binding(),
            }],
        });
        let vertex_cap = 4096;
        let vertex_buf = device.create_buffer(&BufferDescriptor {
            label: Some("cornerman vertices"),
            size: (vertex_cap * std::mem::size_of::<Vertex>()) as u64,
            usage: BufferUsages::VERTEX | BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        let font_system = FontSystem::new();
        let swash = SwashCache::new();
        let cache = Cache::new(device);
        let viewport = Viewport::new(device, &cache);
        let mut atlas = TextAtlas::new(device, queue, &cache, format);
        let text = TextRenderer::new(&mut atlas, device, MultisampleState::default(), None);

        Self {
            quad_pipeline,
            quad_bind,
            screen_buf,
            vertex_buf,
            vertex_cap,
            vertices: Vec::new(),
            font_system,
            swash,
            _cache: cache,
            viewport,
            atlas,
            text,
            glyphs: HashMap::new(),
            glyph_px: 0.0,
        }
    }

    fn push(&mut self, rect: Rect, color: Rgba, alpha: f32) {
        if rect.w <= 0.0 || rect.h <= 0.0 {
            return;
        }
        let a = (color.a as f32 / 255.0) * alpha;
        if a <= 0.0 {
            return;
        }
        // Straight sRGB + alpha; quad.wgsl linearizes and premultiplies. The
        // target is an sRGB surface, so doing it here would double-encode.
        let c = [
            color.r as f32 / 255.0,
            color.g as f32 / 255.0,
            color.b as f32 / 255.0,
            a,
        ];
        let (x0, y0) = (rect.x, rect.y);
        let (x1, y1) = (rect.x + rect.w, rect.y + rect.h);
        let v = |x, y| Vertex { pos: [x, y], color: c };
        self.vertices.extend_from_slice(&[
            v(x0, y0),
            v(x1, y0),
            v(x1, y1),
            v(x0, y0),
            v(x1, y1),
            v(x0, y1),
        ]);
    }

    fn ensure_glyph(&mut self, ch: char, bold: bool, italic: bool, font_px: f32) {
        let px_q = (font_px * 4.0).round().max(1.0) as u16;
        let key = GlyphKey { ch, bold, italic, px_q };
        if self.glyphs.contains_key(&key) {
            return;
        }
        let px = px_q as f32 / 4.0;
        let mut buffer = Buffer::new(&mut self.font_system, Metrics::new(px, px * 1.2));
        buffer.set_size(Some(px * 4.0), Some(px * 1.5));
        let mut attrs = Attrs::new().family(Family::Monospace);
        if bold {
            attrs = attrs.weight(Weight::BOLD);
        }
        if italic {
            attrs = attrs.style(Style::Italic);
        }
        buffer.set_text(&ch.to_string(), &attrs, Shaping::Advanced, None);
        buffer.shape_until_scroll(&mut self.font_system, false);
        let advance = buffer
            .layout_runs()
            .next()
            .map(|run| run.line_w)
            .unwrap_or(px * 0.6);
        self.glyphs.insert(key, GlyphEntry { buffer, advance });
    }

    fn ensure_glyphs(&mut self, snapshot: &Snapshot, font_px: f32) {
        if (self.glyph_px - font_px).abs() > 0.5 {
            self.glyphs.clear();
            self.glyph_px = font_px;
        }
        // Warm only the glyphs actually on screen; a fresh screen has a few
        // dozen unique chars, not the whole Unicode range.
        for cell in &snapshot.cells {
            if cell.hidden || cell.wide_spacer || cell.ch.is_whitespace() || cell.ch.is_control() {
                continue;
            }
            self.ensure_glyph(cell.ch, cell.bold, cell.italic, font_px);
        }
    }

    fn build_quads(&mut self, layout: &Layout, input: &RenderInput) {
        self.vertices.clear();
        if input.preview {
            self.build_preview_quads(layout, input);
        }
        for card in input.alerts {
            let accent = state_color(card.state);
            self.push(card.rect, Rgba::new(0x0c, 0x10, 0x15, 0xff), 0.92);
            self.push(
                Rect { x: card.rect.x, y: card.rect.y, w: 3.0, h: card.rect.h },
                accent,
                1.0,
            );
        }
    }

    /// The color covering most of the grid. TUIs such as opencode paint their
    /// own background; treating it as the panel background (instead of drawing
    /// an opaque rectangle per cell) is what keeps the game visible through it.
    fn dominant_bg(snapshot: &Snapshot) -> (u8, u8, u8) {
        let mut counts: HashMap<(u8, u8, u8), usize> = HashMap::new();
        for cell in &snapshot.cells {
            if cell.hidden {
                continue;
            }
            *counts.entry((cell.bg.r, cell.bg.g, cell.bg.b)).or_default() += 1;
        }
        counts
            .into_iter()
            .max_by(|(c1, n1), (c2, n2)| n1.cmp(n2).then_with(|| c2.cmp(c1)))
            .map(|(color, _)| color)
            .unwrap_or((snapshot.theme.bg.r, snapshot.theme.bg.g, snapshot.theme.bg.b))
    }

    fn build_preview_quads(&mut self, layout: &Layout, input: &RenderInput) {
        let alpha = input.opacity.clamp(0.0, 1.0);
        let dominant = Self::dominant_bg(input.snapshot);
        let panel_bg = Rgba::new(dominant.0, dominant.1, dominant.2, 0xff);
        self.push(layout.panel, panel_bg, alpha);

        if input.mode == "pill" {
            return;
        }

        let snap = input.snapshot;
        for row in 0..snap.rows {
            for col in 0..snap.cols {
                let Some(cell) = snap.cell(row, col) else { continue };
                let x = layout.origin_x + col as f32 * layout.cell_w;
                let y = layout.origin_y + row as f32 * layout.cell_h;
                if x + layout.cell_w <= layout.content.x
                    || y + layout.cell_h <= layout.content.y
                    || x >= layout.content.x + layout.content.w
                    || y >= layout.content.y + layout.content.h
                {
                    continue;
                }
                let key = (cell.bg.r, cell.bg.g, cell.bg.b);
                let default = (snap.theme.bg.r, snap.theme.bg.g, snap.theme.bg.b);
                if key != default && key != dominant {
                    self.push(
                        Rect { x, y, w: layout.cell_w, h: layout.cell_h },
                        cell.bg,
                        alpha,
                    );
                }
                if cell.underline {
                    self.push(
                        Rect {
                            x,
                            y: y + layout.cell_h - 1.0,
                            w: layout.cell_w,
                            h: 1.0,
                        },
                        cell.fg,
                        1.0,
                    );
                }
                if cell.strikeout {
                    self.push(
                        Rect {
                            x,
                            y: y + layout.cell_h * 0.5,
                            w: layout.cell_w,
                            h: 1.0,
                        },
                        cell.fg,
                        1.0,
                    );
                }
            }
        }

        if let Some((row, col, shape)) = snap.cursor {
            let x = layout.origin_x + col as f32 * layout.cell_w;
            let y = layout.origin_y + row as f32 * layout.cell_h;
            let c = snap.theme.cursor;
            let color = Rgba::new(c.r, c.g, c.b, 0xd0);
            match shape {
                CursorShape::Block => self.push(
                    Rect { x, y, w: layout.cell_w, h: layout.cell_h },
                    color,
                    0.72,
                ),
                CursorShape::Beam => self.push(
                    Rect { x, y, w: (layout.cell_w * 0.12).max(1.0), h: layout.cell_h },
                    color,
                    0.95,
                ),
                CursorShape::Underline => self.push(
                    Rect {
                        x,
                        y: y + layout.cell_h - 2.0,
                        w: layout.cell_w,
                        h: 2.0,
                    },
                    color,
                    0.95,
                ),
                CursorShape::Hollow => {
                    self.push(Rect { x, y, w: layout.cell_w, h: 1.0 }, color, 0.9);
                    self.push(
                        Rect { x, y: y + layout.cell_h - 1.0, w: layout.cell_w, h: 1.0 },
                        color,
                        0.9,
                    );
                    self.push(Rect { x, y, w: 1.0, h: layout.cell_h }, color, 0.9);
                    self.push(
                        Rect { x: x + layout.cell_w - 1.0, y, w: 1.0, h: layout.cell_h },
                        color,
                        0.9,
                    );
                }
                CursorShape::Hidden => {}
            }
        }
    }

    fn upload_quads(&mut self, device: &Device, queue: &Queue) {
        if self.vertices.len() > self.vertex_cap {
            self.vertex_cap = self.vertices.len().next_power_of_two();
            self.vertex_buf = device.create_buffer(&BufferDescriptor {
                label: Some("cornerman vertices"),
                size: (self.vertex_cap * std::mem::size_of::<Vertex>()) as u64,
                usage: BufferUsages::VERTEX | BufferUsages::COPY_DST,
                mapped_at_creation: false,
            });
        }
        if !self.vertices.is_empty() {
            queue.write_buffer(&self.vertex_buf, 0, bytemuck::cast_slice(&self.vertices));
        }
    }

    fn status_text(input: &RenderInput) -> String {
        let mut line = input.session.to_string();
        if input.mode == "pill" {
            let state = input.status.map(|s| s.state()).unwrap_or("idle");
            line.insert_str(0, &format!("{state} · "));
        }
        if let Some(status) = input.status {
            if let Some(record) = status.worst() {
                if let Some(app) = record.app.as_deref().filter(|s| !s.is_empty()) {
                    line.push_str(" · ");
                    line.push_str(app);
                }
                if let Some(msg) = record.msg.as_deref().filter(|s| !s.is_empty()) {
                    line.push_str(" · ");
                    line.push_str(msg);
                }
            } else {
                line.push_str(if status.alive { " · idle" } else { " · stopped" });
            }
        }
        if input.mode == "preview" {
            line.insert_str(0, "preview · ");
        }
        line
    }

    pub fn render(
        &mut self,
        device: &Device,
        queue: &Queue,
        view: &TextureView,
        width: u32,
        height: u32,
        input: &RenderInput,
    ) -> anyhow::Result<()> {
        let layout = layout(input.panel, input.render, input.snapshot, input.mode, input.scale);
        if input.preview && input.mode != "pill" {
            self.ensure_glyphs(input.snapshot, layout.font_px);
        }
        self.build_quads(&layout, input);
        self.upload_quads(device, queue);
        queue.write_buffer(
            &self.screen_buf,
            0,
            bytemuck::bytes_of(&ScreenUniform {
                size: [width.max(1) as f32, height.max(1) as f32],
                _pad: [0.0, 0.0],
            }),
        );

        // Status/header buffers must outlive the TextAreas that borrow them.
        let mut scratch: Vec<Buffer> = Vec::new();
        let mut header_idx: Option<usize> = None;
        let mut pill_idx: Option<usize> = None;
        let header_px = (layout.header.h * 0.58).clamp(9.0, 17.0);
        if input.preview && input.mode != "pill" && layout.header.h >= 8.0 {
            let mut buffer = Buffer::new(
                &mut self.font_system,
                Metrics::new(header_px, layout.header.h.max(header_px * 1.2)),
            );
            buffer.set_size(
                Some((layout.panel.w - 24.0).max(1.0)),
                Some(layout.header.h.max(1.0)),
            );
            let attrs = Attrs::new().family(Family::Monospace).weight(Weight::BOLD);
            buffer.set_text(&Self::status_text(input), &attrs, Shaping::Advanced, None);
            buffer.shape_until_scroll(&mut self.font_system, false);
            header_idx = Some(scratch.len());
            scratch.push(buffer);
        }
        if input.preview && input.mode == "pill" {
            let px = (layout.panel.h * 0.52).clamp(8.0, 18.0);
            let mut buffer = Buffer::new(
                &mut self.font_system,
                Metrics::new(px, layout.panel.h.max(px * 1.2)),
            );
            buffer.set_size(
                Some((layout.panel.w - 16.0).max(1.0)),
                Some(layout.panel.h.max(1.0)),
            );
            let attrs = Attrs::new().family(Family::Monospace);
            buffer.set_text(&Self::status_text(input), &attrs, Shaping::Advanced, None);
            buffer.shape_until_scroll(&mut self.font_system, false);
            pill_idx = Some(scratch.len());
            scratch.push(buffer);
        }

        // Card buffers follow the optional header/pill buffer.
        let card_start = scratch.len();
        for card in input.alerts {
            let px = (card.rect.h * 0.24).clamp(10.0, 18.0);
            let mut buffer = Buffer::new(
                &mut self.font_system,
                Metrics::new(px, px * 1.25),
            );
            buffer.set_size(Some((card.rect.w - 24.0).max(24.0)),
                            Some((card.rect.h - 10.0).max(px * 1.25)));
            let attrs = Attrs::new().family(Family::Monospace);
            let message = if card.message.is_empty() { card.state } else { card.message };
            buffer.set_text(
                &format!("{} · {}\n{}", card.label, card.state, message),
                &attrs,
                Shaping::Advanced,
                None,
            );
            buffer.shape_until_scroll(&mut self.font_system, false);
            scratch.push(buffer);
        }

        let mut areas: Vec<TextArea<'_>> = Vec::new();
        if input.preview && input.mode == "pill" {
            let state = input.status.map(|s| s.state()).unwrap_or("idle");
            let c = state_color(state);
            if let Some(buffer) = pill_idx.and_then(|i| scratch.get(i)) {
                areas.push(TextArea {
                    buffer,
                    left: layout.panel.x + 8.0,
                    top: layout.panel.y + 2.0,
                    scale: 1.0,
                    bounds: TextBounds {
                        left: layout.panel.x as i32,
                        top: layout.panel.y as i32,
                        right: (layout.panel.x + layout.panel.w) as i32,
                        bottom: (layout.panel.y + layout.panel.h) as i32,
                    },
                    default_color: Color::rgba(c.r, c.g, c.b, 255),
                    custom_glyphs: &[],
                });
            }
        } else if input.preview {
            if let Some(buffer) = header_idx.and_then(|i| scratch.get(i)) {
                let state = input.status.map(|s| s.state()).unwrap_or("idle");
                let c = state_color(state);
                areas.push(TextArea {
                    buffer,
                    left: layout.panel.x + PAD + 12.0,
                    top: layout.panel.y + (layout.header.h - header_px * 1.2) / 2.0,
                    scale: 1.0,
                    bounds: TextBounds {
                        left: layout.panel.x as i32,
                        top: layout.panel.y as i32,
                        right: (layout.panel.x + layout.panel.w) as i32,
                        bottom: (layout.panel.y + layout.header.h) as i32 + 1,
                    },
                    default_color: Color::rgba(c.r, c.g, c.b, 255),
                    custom_glyphs: &[],
                });
            }

            let content_bounds = TextBounds {
                left: layout.content.x as i32,
                top: layout.content.y as i32,
                right: (layout.content.x + layout.content.w) as i32,
                bottom: (layout.content.y + layout.content.h) as i32,
            };
            let snap = input.snapshot;
            for row in 0..snap.rows {
                for col in 0..snap.cols {
                    let Some(cell) = snap.cell(row, col) else { continue };
                    if cell.hidden || cell.wide_spacer || cell.ch.is_whitespace() || cell.ch.is_control() {
                        continue;
                    }
                    let x = layout.origin_x + col as f32 * layout.cell_w;
                    let y = layout.origin_y + row as f32 * layout.cell_h;
                    if !layout.content.contains(x + layout.cell_w / 2.0, y + layout.cell_h / 2.0) {
                        continue;
                    }
                    let span = if cell.wide { 2.0 } else { 1.0 };
                    let span_w = layout.cell_w * span;
                    let cell_rect = Rect { x, y, w: span_w, h: layout.cell_h };
                    if input.alerts.iter().any(|card| cell_rect.intersects(&card.rect)) {
                        continue;
                    }
                    let key = GlyphKey {
                        ch: cell.ch,
                        bold: cell.bold,
                        italic: cell.italic,
                        px_q: (layout.font_px * 4.0).round().max(1.0) as u16,
                    };
                    let Some(entry) = self.glyphs.get(&key) else { continue };
                    let left = x + (span_w - entry.advance * layout.text_scale) / 2.0;
                    let top = y + (layout.cell_h
                        - layout.font_px * 1.2 * layout.text_scale) / 2.0;
                    let cursor_here = matches!(snap.cursor, Some((r, c, CursorShape::Block)) if r == row && c == col);
                    let color = if cursor_here { cell.bg } else { cell.fg };
                    areas.push(TextArea {
                        buffer: &entry.buffer,
                        left,
                        top,
                        scale: layout.text_scale,
                        bounds: content_bounds,
                        default_color: Color::rgba(color.r, color.g, color.b, 255),
                        custom_glyphs: &[],
                    });
                }
            }
        }

        for (i, card) in input.alerts.iter().enumerate() {
            let Some(buffer) = scratch.get(card_start + i) else { continue };
            areas.push(TextArea {
                buffer,
                left: card.rect.x + 12.0,
                top: card.rect.y + 5.0,
                scale: 1.0,
                bounds: TextBounds {
                    left: card.rect.x as i32 + 4,
                    top: card.rect.y as i32,
                    right: (card.rect.x + card.rect.w) as i32 - 6,
                    bottom: (card.rect.y + card.rect.h) as i32,
                },
                default_color: Color::rgba(0xf0, 0xf0, 0xea, 255),
                custom_glyphs: &[],
            });
        }

        self.viewport.update(
            queue,
            Resolution { width: width.max(1), height: height.max(1) },
        );
        self.text
            .prepare(
                device,
                queue,
                &mut self.font_system,
                &mut self.atlas,
                &self.viewport,
                areas,
                &mut self.swash,
            )
            .context("prepare text")?;

        let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("cornerman frame"),
        });
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("cornerman frame"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view,
                    resolve_target: None,
                    depth_slice: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                ..Default::default()
            });
            pass.set_pipeline(&self.quad_pipeline);
            pass.set_bind_group(0, &self.quad_bind, &[]);
            pass.set_vertex_buffer(0, self.vertex_buf.slice(..));
            pass.draw(0..self.vertices.len() as u32, 0..1);
            self.text
                .render(&self.atlas, &self.viewport, &mut pass)
                .context("render text")?;
        }
        queue.submit(Some(encoder.finish()));
        self.atlas.trim();
        Ok(())
    }
}

pub fn configure_surface(
    surface: &wgpu::Surface<'_>,
    device: &Device,
    current: &mut SurfaceConfiguration,
    width: u32,
    height: u32,
) {
    current.width = width.max(1);
    current.height = height.max(1);
    surface.configure(device, current);
}

pub fn headless_device(
    width: u32,
    height: u32,
) -> anyhow::Result<(Device, Queue, TextureFormat)> {
    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
    let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::LowPower,
        force_fallback_adapter: false,
        compatible_surface: None,
        ..Default::default()
    }))
    .context("no wgpu adapter")?;
    let (device, queue) = pollster::block_on(
        adapter.request_device(&wgpu::DeviceDescriptor::default()),
    )
    .context("wgpu device")?;
    let _ = (width, height);
    Ok((device, queue, TextureFormat::Rgba8UnormSrgb))
}

pub fn capture(
    device: &Device,
    queue: &Queue,
    renderer: &mut Renderer,
    width: u32,
    height: u32,
    input: &RenderInput,
) -> anyhow::Result<Vec<u8>> {
    let width = width.max(1);
    let height = height.max(1);
    let texture = device.create_texture(&TextureDescriptor {
        label: Some("cornerman capture"),
        size: Extent3d { width, height, depth_or_array_layers: 1 },
        mip_level_count: 1,
        sample_count: 1,
        dimension: TextureDimension::D2,
        format: TextureFormat::Rgba8UnormSrgb,
        usage: TextureUsages::RENDER_ATTACHMENT | TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let view = texture.create_view(&Default::default());
    renderer.render(device, queue, &view, width, height, input)?;

    let bytes_per_pixel = 4u32;
    let unpadded = width * bytes_per_pixel;
    let align = wgpu::COPY_BYTES_PER_ROW_ALIGNMENT;
    let padded = unpadded.div_ceil(align) * align;
    let buffer = device.create_buffer(&BufferDescriptor {
        label: Some("cornerman capture readback"),
        size: (padded * height) as u64,
        usage: BufferUsages::COPY_DST | BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    let mut encoder = device.create_command_encoder(&Default::default());
    encoder.copy_texture_to_buffer(
        TexelCopyTextureInfo {
            texture: &texture,
            mip_level: 0,
            origin: Origin3d::ZERO,
            aspect: wgpu::TextureAspect::All,
        },
        TexelCopyBufferInfo {
            buffer: &buffer,
            layout: TexelCopyBufferLayout {
                offset: 0,
                bytes_per_row: Some(padded),
                rows_per_image: Some(height),
            },
        },
        Extent3d { width, height, depth_or_array_layers: 1 },
    );
    queue.submit(Some(encoder.finish()));
    buffer.slice(..).map_async(wgpu::MapMode::Read, |_| {});
    device.poll(wgpu::PollType::wait_indefinitely())?;
    let mapped = buffer.slice(..).get_mapped_range()?;
    let mut rgba = Vec::with_capacity((unpadded * height) as usize);
    for row in 0..height {
        let start = (row * padded) as usize;
        rgba.extend_from_slice(&mapped[start..start + unpadded as usize]);
    }
    drop(mapped);
    buffer.unmap();
    Ok(rgba)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::Record;
    use crate::term::{CellView, dark_theme};

    fn blank_snapshot(cols: usize, rows: usize) -> Snapshot {
        let theme = dark_theme();
        let mut cell = CellView::default();
        cell.bg = theme.bg;
        cell.fg = theme.fg;
        Snapshot {
            cols,
            rows,
            cells: vec![cell; cols * rows],
            cursor: None,
            display_offset: 0,
            theme,
        }
    }

    #[test]
    fn layout_and_metrics_scale_with_render_resolution_and_clamp() {
        let snap = blank_snapshot(100, 30);
        let panel = Rect { x: 100.0, y: 50.0, w: 640.0, h: 480.0 };

        // 1:1 when render is (0, 0)
        let l1 = layout(panel, (0, 0), &snap, "preview", 1.0);
        assert!((l1.cell_w - 6.4).abs() < 1e-4);
        assert!((l1.cell_h - 16.0).abs() < 1e-4);
        assert!((l1.text_scale - 1.0).abs() < 1e-4);
        assert!((l1.origin_x - 100.0).abs() < 1e-4);
        assert!((l1.origin_y - 50.0).abs() < 1e-4);
        assert!((l1.header.h - 0.0).abs() < 1e-4);

        // Internal render resolution 800x600 scaled down to 640x480 panel
        let l2 = layout(panel, (800, 600), &snap, "preview", 1.0);
        assert!((l2.text_scale - 0.8).abs() < 1e-4);
        assert!((l2.cell_w - 6.4).abs() < 1e-4);
        assert!((l2.cell_h - 16.0).abs() < 1e-4);
        // font_px = min(20.0 * 0.82, 8.0 * 1.65) = min(16.4, 13.2) = 13.2
        assert!((l2.font_px - 13.2).abs() < 1e-4);

        let m = metrics(panel, (800, 600), &snap, "preview", 1.0);
        assert!((m.cell_w - l2.cell_w).abs() < 1e-6);
        assert!((m.cell_h - l2.cell_h).abs() < 1e-6);
        assert!((m.font_px - l2.font_px).abs() < 1e-6);
        assert!((m.header_h - 0.0).abs() < 1e-6);

        // Clamp lower bound (4.0) on tiny render resolution
        let tiny = layout(Rect { x: 0.0, y: 0.0, w: 20.0, h: 10.0 }, (20, 10), &snap, "preview", 1.0);
        assert!((tiny.font_px - 4.0).abs() < 1e-4);

        // Clamp upper bound (96.0) on huge render resolution with few cells
        let few = blank_snapshot(10, 5);
        let huge = layout(
            Rect { x: 0.0, y: 0.0, w: 4000.0, h: 3000.0 },
            (4000, 3000),
            &few,
            "preview",
            1.0,
        );
        assert!((huge.font_px - 96.0).abs() < 1e-4);

        // Zero-sized panel/grid is safely clamped to >= 1
        let zero = layout(
            Rect { x: 0.0, y: 0.0, w: 0.0, h: 0.0 },
            (0, 0),
            &blank_snapshot(0, 0),
            "preview",
            1.0,
        );
        assert!(zero.cell_w.is_finite() && zero.cell_w >= 1.0);
        assert!(zero.cell_h.is_finite() && zero.cell_h >= 1.0);
    }

    #[test]
    fn rect_contains_checks_half_open_bounds() {
        let r = Rect { x: 10.0, y: 20.0, w: 100.0, h: 50.0 };
        assert!(r.contains(10.0, 20.0));
        assert!(r.contains(109.9, 69.9));
        assert!(!r.contains(110.0, 20.0));
        assert!(!r.contains(10.0, 70.0));
        assert!(!r.contains(9.9, 20.0));
    }

    #[test]
    fn state_color_maps_known_and_fallback_states() {
        assert_eq!(state_color("blocked"), Rgba::new(0x61, 0xaf, 0xef, 0xff));
        assert_eq!(state_color("error"), Rgba::new(0xe0, 0x6c, 0x75, 0xff));
        assert_eq!(state_color("working"), Rgba::new(0xe5, 0xc0, 0x7b, 0xff));
        assert_eq!(state_color("done"), Rgba::new(0x98, 0xc3, 0x79, 0xff));
        assert_eq!(state_color("idle"), Rgba::new(0x8a, 0x92, 0xa0, 0xff));
        assert_eq!(state_color("anything-else"), Rgba::new(0x8a, 0x92, 0xa0, 0xff));
    }

    #[test]
    fn dominant_bg_ignores_hidden_cells_and_falls_back_to_theme() {
        let mut snap = blank_snapshot(4, 2);
        let paint = Rgba::new(0x30, 0x30, 0x30, 0xff);
        for cell in &mut snap.cells[..6] {
            cell.bg = paint;
        }
        assert_eq!(Renderer::dominant_bg(&snap), (0x30, 0x30, 0x30));

        // If all painted cells are hidden, the remaining visible theme cells win
        for cell in &mut snap.cells[..6] {
            cell.hidden = true;
        }
        assert_eq!(
            Renderer::dominant_bg(&snap),
            (snap.theme.bg.r, snap.theme.bg.g, snap.theme.bg.b)
        );

        // Empty grid falls back to theme.bg
        let empty = blank_snapshot(0, 0);
        assert_eq!(
            Renderer::dominant_bg(&empty),
            (empty.theme.bg.r, empty.theme.bg.g, empty.theme.bg.b)
        );
    }

    #[test]
    fn status_text_formats_modes_and_worst_record() {
        let snap = blank_snapshot(10, 4);
        let panel = Rect { x: 0.0, y: 0.0, w: 400.0, h: 200.0 };

        let status = StatusFrame {
            session: "dev".into(),
            alive: true,
            records: vec![
                Record {
                    state: "working".into(),
                    app: Some("make".into()),
                    msg: Some("building".into()),
                    seq: 1,
                },
                Record {
                    state: "blocked".into(),
                    app: Some("codex".into()),
                    msg: Some("approve?".into()),
                    seq: 2,
                },
            ],
            ..Default::default()
        };

        let preview_input = RenderInput {
            snapshot: &snap,
            status: Some(&status),
            mode: "preview",
            session: "dev",
            scale: 1.0,
            opacity: 0.82,
            preview: true,
            panel,
            render: (400, 200),
            alerts: &[],
        };
        assert_eq!(
            Renderer::status_text(&preview_input),
            "preview · dev · codex · approve?"
        );

        let pill_input = RenderInput {
            mode: "pill",
            status: None,
            session: "main",
            ..preview_input
        };
        assert_eq!(Renderer::status_text(&pill_input), "idle · main");

        let stopped = StatusFrame { alive: false, ..Default::default() };
        let expanded_stopped = RenderInput {
            mode: "expanded",
            status: Some(&stopped),
            session: "main",
            ..preview_input
        };
        assert_eq!(Renderer::status_text(&expanded_stopped), "main · stopped");
    }
}
