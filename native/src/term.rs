//! `alacritty_terminal` wrapper: bytes in, renderable cells out.
//!
//! The grid size comes from the pty, never from the window. Resizing the
//! overlay only changes the pixel metrics in `render.rs`, which is what makes it
//! a scaled preview instead of a reflowing terminal.

use std::sync::OnceLock;

use alacritty_terminal::event::VoidListener;
use alacritty_terminal::grid::{Dimensions, Scroll};
use alacritty_terminal::index::Point;
use alacritty_terminal::term::cell::Flags;
use alacritty_terminal::term::{Config, Term, TermMode};
use alacritty_terminal::vte::ansi::{Color, NamedColor, Processor, Rgb};
use serde::Deserialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rgba {
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub a: u8,
}

impl Rgba {
    pub const fn new(r: u8, g: u8, b: u8, a: u8) -> Self {
        Self { r, g, b, a }
    }

    pub fn mix(self, other: Rgba, t: f32) -> Rgba {
        let lerp = |a: u8, b: u8| (a as f32 + (b as f32 - a as f32) * t).round() as u8;
        Rgba::new(
            lerp(self.r, other.r),
            lerp(self.g, other.g),
            lerp(self.b, other.b),
            lerp(self.a, other.a),
        )
    }

}

/// The only hand-edited terminal palette. The daemon reads the same file and
/// the web bundle imports it, so the preview and the OSC replies cannot drift.
const THEME_JSON: &str = include_str!("../../theme.json");

#[derive(Debug, Deserialize)]
struct ThemeSpec {
    fg: String,
    bg: String,
    cursor: String,
    ansi: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct ThemeFile {
    dark: ThemeSpec,
    light: ThemeSpec,
}

static THEMES: OnceLock<ThemeFile> = OnceLock::new();

fn theme_file() -> &'static ThemeFile {
    THEMES.get_or_init(|| {
        serde_json::from_str(THEME_JSON).expect("theme.json must match ThemeFile")
    })
}

fn parse_rgb(value: &str) -> Rgba {
    let hex = value.strip_prefix('#').unwrap_or(value);
    assert!(
        hex.len() == 6 && hex.bytes().all(|b| b.is_ascii_hexdigit()),
        "theme color must be #rrggbb: {value}"
    );
    let channel = |i: usize| {
        u8::from_str_radix(&hex[i..i + 2], 16)
            .unwrap_or_else(|_| panic!("bad theme color: {value}"))
    };
    Rgba::new(channel(0), channel(2), channel(4), 0xff)
}

fn theme_from(spec: &ThemeSpec) -> Theme {
    assert_eq!(spec.ansi.len(), 16, "theme needs 16 ANSI colors");
    let mut ansi = [(0, 0, 0); 16];
    for (slot, value) in ansi.iter_mut().zip(&spec.ansi) {
        let color = parse_rgb(value);
        *slot = (color.r, color.g, color.b);
    }
    Theme {
        fg: parse_rgb(&spec.fg),
        bg: parse_rgb(&spec.bg),
        cursor: parse_rgb(&spec.cursor),
        ansi,
    }
}

pub fn dark_theme() -> Theme {
    theme_from(&theme_file().dark)
}

pub fn light_theme() -> Theme {
    theme_from(&theme_file().light)
}

/// The terminal defaults behind SGR 39/49 and the named colors. A light app
/// paints its own light panels but leaves text on the terminal default, so the
/// preview must switch these together with the daemon's OSC replies.
#[derive(Debug, Clone, Copy)]
pub struct Theme {
    pub fg: Rgba,
    pub bg: Rgba,
    pub cursor: Rgba,
    pub ansi: [(u8, u8, u8); 16],
}

impl Theme {
    pub fn from_name(name: &str) -> Self {
        if name.eq_ignore_ascii_case("light") {
            light_theme()
        } else {
            dark_theme()
        }
    }
}

fn indexed(i: u8, theme: &Theme) -> Rgba {
    match i {
        0..=15 => {
            let (r, g, b) = theme.ansi[i as usize];
            Rgba::new(r, g, b, 0xff)
        }
        16..=231 => {
            let n = i - 16;
            let steps = [0u8, 95, 135, 175, 215, 255];
            Rgba::new(
                steps[(n / 36) as usize],
                steps[((n / 6) % 6) as usize],
                steps[(n % 6) as usize],
                0xff,
            )
        }
        _ => {
            let v = 8 + (i - 232) * 10;
            Rgba::new(v, v, v, 0xff)
        }
    }
}

fn named(n: NamedColor, theme: &Theme) -> Rgba {
    match n {
        NamedColor::Black => indexed(0, theme),
        NamedColor::Red => indexed(1, theme),
        NamedColor::Green => indexed(2, theme),
        NamedColor::Yellow => indexed(3, theme),
        NamedColor::Blue => indexed(4, theme),
        NamedColor::Magenta => indexed(5, theme),
        NamedColor::Cyan => indexed(6, theme),
        NamedColor::White => indexed(7, theme),
        NamedColor::BrightBlack => indexed(8, theme),
        NamedColor::BrightRed => indexed(9, theme),
        NamedColor::BrightGreen => indexed(10, theme),
        NamedColor::BrightYellow => indexed(11, theme),
        NamedColor::BrightBlue => indexed(12, theme),
        NamedColor::BrightMagenta => indexed(13, theme),
        NamedColor::BrightCyan => indexed(14, theme),
        NamedColor::BrightWhite => indexed(15, theme),
        NamedColor::Foreground | NamedColor::BrightForeground => theme.fg,
        NamedColor::Background => theme.bg,
        NamedColor::Cursor => theme.cursor,
        NamedColor::DimBlack => indexed(0, theme).mix(theme.bg, 0.45),
        NamedColor::DimRed => indexed(1, theme).mix(theme.bg, 0.45),
        NamedColor::DimGreen => indexed(2, theme).mix(theme.bg, 0.45),
        NamedColor::DimYellow => indexed(3, theme).mix(theme.bg, 0.45),
        NamedColor::DimBlue => indexed(4, theme).mix(theme.bg, 0.45),
        NamedColor::DimMagenta => indexed(5, theme).mix(theme.bg, 0.45),
        NamedColor::DimCyan => indexed(6, theme).mix(theme.bg, 0.45),
        NamedColor::DimWhite => indexed(7, theme).mix(theme.bg, 0.45),
        NamedColor::DimForeground => theme.fg.mix(theme.bg, 0.45),
    }
}

fn to_rgb(c: Rgb) -> Rgba {
    Rgba::new(c.r, c.g, c.b, 0xff)
}

fn resolve(
    color: Color,
    colors: &alacritty_terminal::term::color::Colors,
    theme: &Theme,
) -> Rgba {
    match color {
        Color::Spec(rgb) => to_rgb(rgb),
        Color::Indexed(i) => colors[i as usize]
            .map(to_rgb)
            .unwrap_or_else(|| indexed(i, theme)),
        Color::Named(n) => colors[n].map(to_rgb).unwrap_or_else(|| named(n, theme)),
    }
}

fn brighten(color: Color) -> Color {
    match color {
        Color::Named(n) => Color::Named(match n {
            NamedColor::Black => NamedColor::BrightBlack,
            NamedColor::Red => NamedColor::BrightRed,
            NamedColor::Green => NamedColor::BrightGreen,
            NamedColor::Yellow => NamedColor::BrightYellow,
            NamedColor::Blue => NamedColor::BrightBlue,
            NamedColor::Magenta => NamedColor::BrightMagenta,
            NamedColor::Cyan => NamedColor::BrightCyan,
            NamedColor::White => NamedColor::BrightWhite,
            other => other,
        }),
        other => other,
    }
}

#[derive(Debug, Clone, Copy)]
pub struct CellView {
    pub ch: char,
    pub fg: Rgba,
    pub bg: Rgba,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub strikeout: bool,
    pub hidden: bool,
    pub wide: bool,
    pub wide_spacer: bool,
}

impl Default for CellView {
    fn default() -> Self {
        Self::blank(&dark_theme())
    }
}

impl CellView {
    /// An empty cell painted with the session's default colors, so a light app
    /// does not get a dark preview grid behind its own light panels.
    fn blank(theme: &Theme) -> Self {
        Self {
            ch: ' ',
            fg: theme.fg,
            bg: theme.bg,
            bold: false,
            italic: false,
            underline: false,
            strikeout: false,
            hidden: false,
            wide: false,
            wide_spacer: true,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CursorShape {
    Block,
    Beam,
    Underline,
    Hollow,
    Hidden,
}

#[derive(Debug, Clone)]
pub struct Snapshot {
    pub cols: usize,
    pub rows: usize,
    pub cells: Vec<CellView>,
    pub cursor: Option<(usize, usize, CursorShape)>,
    /// Lines above the bottom visible in this snapshot (0 = live prompt).
    pub display_offset: usize,
    /// Default colors behind SGR 39/49 and the cursor.
    pub theme: Theme,
}

impl Snapshot {
    pub fn cell(&self, row: usize, col: usize) -> Option<&CellView> {
        if row < self.rows && col < self.cols {
            self.cells.get(row * self.cols + col)
        } else {
            None
        }
    }
}

struct Size {
    cols: usize,
    rows: usize,
}

impl Dimensions for Size {
    fn total_lines(&self) -> usize {
        self.rows
    }
    fn screen_lines(&self) -> usize {
        self.rows
    }
    fn columns(&self) -> usize {
        self.cols
    }
}

pub struct TermModel {
    term: Term<VoidListener>,
    parser: Processor,
    cols: usize,
    rows: usize,
    theme: Theme,
}

impl TermModel {
    pub fn new(cols: usize, rows: usize) -> Self {
        let cols = cols.clamp(2, 1000);
        let rows = rows.clamp(1, 500);
        let config = Config { scrolling_history: 2_000, ..Config::default() };
        let term = Term::new(config, &Size { cols, rows }, VoidListener);
        Self { term, parser: Processor::new(), cols, rows, theme: dark_theme() }
    }

    /// Match the scheme the daemon reports to this session's app. The app
    /// leaves SGR 39/49 text on the terminal default, so a light app needs the
    /// preview's defaults (and palette) switched together with the OSC replies.
    pub fn set_theme(&mut self, name: &str) {
        self.theme = Theme::from_name(name);
    }

    pub fn cols(&self) -> usize {
        self.cols
    }

    pub fn rows(&self) -> usize {
        self.rows
    }

    /// The daemon is the size authority. If a web client resizes the pty, follow
    /// it here too; a window resize never calls this.
    pub fn resize(&mut self, cols: usize, rows: usize) {
        let cols = cols.clamp(2, 1000);
        let rows = rows.clamp(1, 500);
        if cols == self.cols && rows == self.rows {
            return;
        }
        self.term.resize(Size { cols, rows });
        self.cols = cols;
        self.rows = rows;
    }

    pub fn feed(&mut self, bytes: &[u8]) {
        self.parser.advance(&mut self.term, bytes);
    }

    /// Scroll the viewport. Positive counts move up into scrollback, matching
    /// `alacritty_terminal::grid::Scroll::Delta`; 0 is the live bottom.
    pub fn scroll_delta(&mut self, delta: i32) {
        if delta != 0 {
            self.term.scroll_display(Scroll::Delta(delta));
        }
    }

    /// True when the application owns the visible grid and takes the mouse
    /// (opencode and other TUIs enable the alternate screen plus SGR mouse).
    /// There is no scrollback there, so the wheel has to be sent to the pty.
    pub fn mouse_mode(&self) -> bool {
        self.term.mode().intersects(TermMode::MOUSE_MODE)
    }

    pub fn snapshot(&self) -> Snapshot {
        let content = self.term.renderable_content();
        let display_offset = content.display_offset as i32;
        let mut cells = vec![CellView::blank(&self.theme); self.cols * self.rows];

        for indexed in content.display_iter {
            let point: Point = indexed.point;
            let row = point.line.0 + display_offset;
            let col = point.column.0;
            if row < 0 || col >= self.cols {
                continue;
            }
            let row = row as usize;
            if row >= self.rows {
                continue;
            }
            let cell = indexed.cell;
            let flags = cell.flags;
            let spacer = flags.intersects(Flags::WIDE_CHAR_SPACER | Flags::LEADING_WIDE_CHAR_SPACER);
            let wide = flags.contains(Flags::WIDE_CHAR);
            let inverse = flags.contains(Flags::INVERSE);
            let mut fg = resolve(cell.fg, content.colors, &self.theme);
            let mut bg = resolve(cell.bg, content.colors, &self.theme);
            if flags.contains(Flags::BOLD) {
                fg = resolve(brighten(cell.fg), content.colors, &self.theme);
            }
            if inverse {
                std::mem::swap(&mut fg, &mut bg);
            }
            if flags.contains(Flags::DIM) {
                fg = fg.mix(bg, 0.40);
            }
            cells[row * self.cols + col] = CellView {
                ch: if spacer { ' ' } else { cell.c },
                fg,
                bg,
                bold: flags.contains(Flags::BOLD),
                italic: flags.contains(Flags::ITALIC),
                underline: flags.intersects(Flags::ALL_UNDERLINES),
                strikeout: flags.contains(Flags::STRIKEOUT),
                hidden: flags.contains(Flags::HIDDEN),
                wide,
                wide_spacer: spacer,
            };
        }

        let cursor_point = content.cursor.point;
        let cursor_row = cursor_point.line.0 + display_offset;
        let cursor_col = cursor_point.column.0;
        let cursor = if matches!(
            content.cursor.shape,
            alacritty_terminal::vte::ansi::CursorShape::Hidden
        ) || cursor_row < 0
            || cursor_row >= self.rows as i32
            || cursor_col >= self.cols
        {
            None
        } else {
            Some((
                cursor_row as usize,
                cursor_col,
                match content.cursor.shape {
                    alacritty_terminal::vte::ansi::CursorShape::Beam => CursorShape::Beam,
                    alacritty_terminal::vte::ansi::CursorShape::Underline => CursorShape::Underline,
                    alacritty_terminal::vte::ansi::CursorShape::HollowBlock => CursorShape::Hollow,
                    alacritty_terminal::vte::ansi::CursorShape::Hidden => CursorShape::Hidden,
                    _ => CursorShape::Block,
                },
            ))
        };

        Snapshot {
            cols: self.cols,
            rows: self.rows,
            cells,
            cursor,
            display_offset: content.display_offset,
            theme: self.theme,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alt_screen_apps_report_mouse_mode() {
        let mut term = TermModel::new(80, 20);
        assert!(!term.mouse_mode());
        term.feed(b"\x1b[?1049h\x1b[?1000h\x1b[?1006h");
        assert!(term.mouse_mode(), "SGR mouse mode must reach TermMode");
        term.feed(b"\x1b[?1000l");
        assert!(!term.mouse_mode(), "disabling tracking turns it off");
    }

    #[test]
    fn theme_file_feeds_both_schemes() {
        let dark = dark_theme();
        let light = light_theme();
        assert_ne!(dark.bg, light.bg, "dark and light must not be copies");
        assert_eq!(dark.ansi.len(), 16);
        assert_eq!(light.ansi.len(), 16);
        assert_ne!(dark.ansi, light.ansi, "both palettes must be loaded");
    }

    #[test]
    fn theme_switches_default_and_blank_cells() {
        let mut term = TermModel::new(20, 4);
        term.feed(b"hi");
        let dark_theme = dark_theme();
        let dark = term.snapshot();
        assert_eq!(dark.cells[0].fg, dark_theme.fg, "dark default text");
        assert_eq!(dark.cells[0].bg, dark_theme.bg, "dark default background");

        term.set_theme("light");
        let light_theme = light_theme();
        let light = term.snapshot();
        assert_eq!(light.theme.bg, light_theme.bg);
        assert_eq!(light.cells[0].fg, light_theme.fg, "default text follows the theme");
        assert_eq!(light.cells[0].bg, light_theme.bg, "blank cells follow the theme");
        assert_eq!(
            light.cells[light.cells.len() - 1].bg,
            light_theme.bg,
            "empty rows too, or a light app's input line stays white-on-white"
        );
    }

    #[test]
    fn feed_and_snapshot_capture_text_attributes_and_cursor() {
        let mut term = TermModel::new(20, 4);
        term.feed(b"\x1b[1;3;4;9mA\x1b[0m\x1b[7mB\x1b[0m");
        let snap = term.snapshot();
        assert_eq!(snap.cols, 20);
        assert_eq!(snap.rows, 4);
        assert!(snap.cell(4, 0).is_none());
        assert!(snap.cell(0, 20).is_none());

        let a = snap.cell(0, 0).expect("cell (0,0)");
        assert_eq!(a.ch, 'A');
        assert!(a.bold);
        assert!(a.italic);
        assert!(a.underline);
        assert!(a.strikeout);
        assert!(!a.wide);

        let b = snap.cell(0, 1).expect("cell (0,1)");
        assert_eq!(b.ch, 'B');
        assert_eq!(b.fg, snap.theme.bg, "inverse swaps fg and bg");
        assert_eq!(b.bg, snap.theme.fg, "inverse swaps bg and fg");

        assert_eq!(snap.cursor, Some((0, 2, CursorShape::Block)));
    }

    #[test]
    fn resize_updates_dimensions_clamps_minimum_and_keeps_content() {
        let mut term = TermModel::new(40, 10);
        term.feed(b"hello");
        term.resize(40, 10); // no-op
        assert_eq!((term.cols(), term.rows()), (40, 10));

        term.resize(80, 24);
        assert_eq!((term.cols(), term.rows()), (80, 24));
        let snap = term.snapshot();
        assert_eq!((snap.cols, snap.rows), (80, 24));
        assert_eq!(snap.cell(0, 0).unwrap().ch, 'h');
        assert_eq!(snap.cell(0, 4).unwrap().ch, 'o');

        term.resize(0, 0);
        assert_eq!((term.cols(), term.rows()), (2, 1));

        term.resize(5000, 2000);
        assert_eq!((term.cols(), term.rows()), (1000, 500));
    }

    #[test]
    fn scroll_delta_moves_into_scrollback_and_back_to_bottom() {
        let mut term = TermModel::new(20, 5);
        for i in 1..=20 {
            term.feed(format!("line {i:02}\r\n").as_bytes());
        }
        let bottom = term.snapshot();
        assert_eq!(bottom.display_offset, 0);
        let row0_num = |s: &Snapshot| (s.cell(0, 5).unwrap().ch, s.cell(0, 6).unwrap().ch);
        let bottom_num = row0_num(&bottom);

        term.scroll_delta(0);
        assert_eq!(term.snapshot().display_offset, 0);

        term.scroll_delta(5);
        let scrolled = term.snapshot();
        assert_eq!(scrolled.display_offset, 5);
        assert_eq!(scrolled.cursor, None, "cursor scrolled off bottom must be None");
        assert_ne!(row0_num(&scrolled), bottom_num);

        term.scroll_delta(-20);
        let reset = term.snapshot();
        assert_eq!(reset.display_offset, 0);
        assert_eq!(row0_num(&reset), bottom_num);
    }

    #[test]
    fn indexed_named_and_brighten_color_resolution() {
        let theme = dark_theme();

        // 16 ANSI colors
        let (r1, g1, b1) = theme.ansi[1];
        assert_eq!(indexed(1, &theme), Rgba::new(r1, g1, b1, 0xff));
        let (r9, g9, b9) = theme.ansi[9];
        assert_eq!(indexed(9, &theme), Rgba::new(r9, g9, b9, 0xff));

        // 6x6x6 cube (16..=231)
        assert_eq!(indexed(16, &theme), Rgba::new(0, 0, 0, 0xff));
        assert_eq!(indexed(196, &theme), Rgba::new(255, 0, 0, 0xff));
        assert_eq!(indexed(231, &theme), Rgba::new(255, 255, 255, 0xff));

        // Grayscale ramp (232..=255)
        assert_eq!(indexed(232, &theme), Rgba::new(8, 8, 8, 0xff));
        assert_eq!(indexed(255, &theme), Rgba::new(238, 238, 238, 0xff));

        // Named colors
        assert_eq!(named(NamedColor::Foreground, &theme), theme.fg);
        assert_eq!(named(NamedColor::Background, &theme), theme.bg);
        assert_eq!(named(NamedColor::Cursor, &theme), theme.cursor);
        assert_eq!(named(NamedColor::Red, &theme), indexed(1, &theme));
        assert_eq!(named(NamedColor::BrightRed, &theme), indexed(9, &theme));
        assert_eq!(
            named(NamedColor::DimRed, &theme),
            indexed(1, &theme).mix(theme.bg, 0.45)
        );

        // Brighten maps standard named colors to bright equivalents and leaves others intact
        assert_eq!(
            brighten(Color::Named(NamedColor::Red)),
            Color::Named(NamedColor::BrightRed)
        );
        assert_eq!(
            brighten(Color::Named(NamedColor::BrightRed)),
            Color::Named(NamedColor::BrightRed)
        );
        assert_eq!(brighten(Color::Indexed(42)), Color::Indexed(42));
        assert_eq!(
            brighten(Color::Spec(Rgb { r: 10, g: 20, b: 30 })),
            Color::Spec(Rgb { r: 10, g: 20, b: 30 })
        );

        // Bold + SGR 31 in VT feed resolves to bright red
        let mut term = TermModel::new(10, 2);
        term.feed(b"\x1b[1;31mX\x1b[0m");
        let snap = term.snapshot();
        assert_eq!(snap.cell(0, 0).unwrap().fg, indexed(9, &theme));
    }
}
