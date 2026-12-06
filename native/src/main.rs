//! Cornerman's native, display-only terminal overlay.
//!
//! Two modes:
//!   * window mode (default): transparent X11/gamescope window, follows /ui
//!   * `--screenshot out.png`: headless render with the same code path, used by
//!     the e2e tests and to produce reviewable screenshots

mod app;
mod net;
mod protocol;
mod render;
mod term;

use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::channel;
use std::time::{Duration, Instant};

use anyhow::Context;
use log::{error, info};

use net::{NetConfig, NetEvent};
use protocol::StatusFrame;
use render::RenderInput;
use term::TermModel;

struct Args {
    url: String,
    token: String,
    session: String,
    scale: f32,
    opacity: f32,
    render_w: u32,
    render_h: u32,
    mode: String,
    width: u32,
    height: u32,
    screenshot: Option<PathBuf>,
    state_file: Option<PathBuf>,
    wait_ms: u64,
    keep_mapped: bool,
    hide_grace_ms: u64,
    verbose: bool,
}

fn parse_args() -> anyhow::Result<Args> {
    parse_args_from(std::env::args().skip(1))
}

fn parse_args_from<I, S>(iter: I) -> anyhow::Result<Args>
where
    I: IntoIterator<Item = S>,
    S: Into<String>,
{
    let mut args = iter.into_iter().map(Into::into);
    let mut out = Args {
        url: std::env::var("CORNERMAN_URL")
            .ok()
            .filter(|v| !v.is_empty())
            .or_else(|| std::env::var("CORNEMAN_URL").ok().filter(|v| !v.is_empty()))
            .unwrap_or_else(|| "http://127.0.0.1:8734".into()),
        token: std::env::var("CORNERMAN_TOKEN")
            .ok()
            .filter(|v| !v.is_empty())
            .or_else(|| std::env::var("CORNEMAN_TOKEN").ok().filter(|v| !v.is_empty()))
            .unwrap_or_default(),
        session: "main".into(),
        scale: 1.0,
        opacity: 0.82,
        render_w: 0,
        render_h: 0,
        mode: String::new(),
        width: 794,
        height: 400,
        screenshot: None,
        state_file: None,
        wait_ms: 1200,
        keep_mapped: false,
        hide_grace_ms: 0,
        verbose: false,
    };
    while let Some(arg) = args.next() {
        let mut value = |name: &str| {
            args.next()
                .ok_or_else(|| anyhow::anyhow!("{name} needs a value"))
        };
        match arg.as_str() {
            "--url" => out.url = value("--url")?,
            "--token" => out.token = value("--token")?,
            "--session" => out.session = value("--session")?,
            "--scale" => out.scale = value("--scale")?.parse().context("--scale")?,
            "--opacity" => out.opacity = value("--opacity")?.parse().context("--opacity")?,
            "--render-width" => out.render_w = value("--render-width")?.parse().context("--render-width")?,
            "--render-height" => out.render_h = value("--render-height")?.parse().context("--render-height")?,
            "--mode" => out.mode = value("--mode")?,
            "--width" => out.width = value("--width")?.parse().context("--width")?,
            "--height" => out.height = value("--height")?.parse().context("--height")?,
            "--screenshot" => out.screenshot = Some(value("--screenshot")?.into()),
            "--state-file" => out.state_file = Some(value("--state-file")?.into()),
            "--wait" => out.wait_ms = value("--wait")?.parse().context("--wait")?,
            "--keep-mapped" => out.keep_mapped = true,
            "--hide-grace-ms" => out.hide_grace_ms = value("--hide-grace-ms")?
                .parse().context("--hide-grace-ms")?,
            "--verbose" | "-v" => out.verbose = true,
            "--help" | "-h" => {
                println!(
                    "cornerman-overlay [--url URL] [--token T] [--session NAME]\n\
                     \x20                  [--scale 1.0] [--opacity 0.82]\n\
                     \x20                  [--mode expanded|pill|preview]\n\
                     \x20                  [--state-file PATH] [--verbose]\n\
                     \x20                  [--screenshot PNG --width W --height H --wait MS]"
                );
                std::process::exit(0);
            }
            other => anyhow::bail!("unknown argument: {other}"),
        }
    }
    if out.mode.is_empty() {
        out.mode = if out.screenshot.is_some() { "expanded" } else { "hidden" }.into();
    }
    Ok(out)
}

fn main() -> anyhow::Result<()> {
    let args = parse_args()?;
    let level = if args.verbose { "info" } else { "warn" };
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or(level))
        .format_timestamp_millis()
        .init();

    if let Some(path) = args.screenshot.clone() {
        return screenshot(&args, &path);
    }

    let event_loop = winit::event_loop::EventLoop::<net::AppEvent>::with_user_event()
        .build()
        .context("event loop")?;
    event_loop.set_control_flow(winit::event_loop::ControlFlow::Wait);
    let mut app = app::App::new(
        &event_loop,
        app::Options {
            url: args.url,
            token: args.token,
            session: args.session,
            mode: args.mode,
            opacity: args.opacity,
            keep_mapped: args.keep_mapped,
            hide_grace: std::time::Duration::from_millis(args.hide_grace_ms),
            state_file: args.state_file,
        },
    );
    event_loop.run_app(&mut app).context("run app")?;
    Ok(())
}

fn screenshot(args: &Args, path: &PathBuf) -> anyhow::Result<()> {
    let (tx, rx) = channel();
    let handle = net::spawn(
        NetConfig {
            url: args.url.clone(),
            token: args.token.clone(),
            session: args.session.clone(),
            poll_ui: false,
        },
        tx,
        None,
    );
    let mut term = TermModel::new(120, 30);
    let mut status: Option<StatusFrame> = None;
    let mut pending = Vec::new();
    let mut awaiting_status = false;
    let mut connected = false;
    let deadline = Instant::now() + Duration::from_millis(args.wait_ms);
    while Instant::now() < deadline {
        let left = deadline.saturating_duration_since(Instant::now());
        match rx.recv_timeout(left.min(Duration::from_millis(100))) {
            Ok(NetEvent::Connected { .. }) => {
                connected = true;
                awaiting_status = true;
                pending.clear();
                term = TermModel::new(120, 30);
                status = None;
            }
            Ok(NetEvent::Bytes(bytes)) => {
                if awaiting_status {
                    pending.extend_from_slice(&bytes);
                } else {
                    term.feed(&bytes);
                }
            }
            Ok(NetEvent::Status(frame)) => {
                if let Some(theme) = frame.theme.as_deref() {
                    term.set_theme(theme);
                }
                if let (Some(cols), Some(rows)) = (frame.cols, frame.rows) {
                    term.resize(cols, rows);
                }
                if awaiting_status {
                    term.feed(&pending);
                    pending.clear();
                    awaiting_status = false;
                }
                status = Some(frame);
            }
            Ok(NetEvent::Disconnected(message)) => {
                info!("disconnected: {message}");
                if !pending.is_empty() {
                    term.feed(&pending);
                    pending.clear();
                }
                awaiting_status = false;
            }
            Ok(NetEvent::Warning(message)) => error!("{message}"),
            Ok(NetEvent::Waiting(message)) => info!("{message}"),
            Ok(NetEvent::Scroll(delta, _)) => term.scroll_delta(delta),
            Ok(NetEvent::Exit(_)) | Ok(NetEvent::Ui(_)) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    handle.stop();
    if !connected {
        anyhow::bail!("could not connect to {} (is the daemon up?)", args.url);
    }
    if !pending.is_empty() {
        term.feed(&pending);
    }

    let width = args.width.max(32);
    let height = args.height.max(32);
    let (device, queue, format) = render::headless_device(width, height)?;
    let mut renderer = render::Renderer::new(&device, &queue, format);
    let snapshot = term.snapshot();
    let ui_mode = if args.mode.is_empty() { "expanded" } else { &args.mode };
    let panel = render::Rect {
        x: 0.0,
        y: 0.0,
        w: width as f32,
        h: height as f32,
    };
    let render_size = if args.render_w > 0 && args.render_h > 0 {
        (args.render_w, args.render_h)
    } else {
        (width, height)
    };
    let input = RenderInput {
        snapshot: &snapshot,
        status: status.as_ref(),
        mode: ui_mode,
        session: &args.session,
        scale: args.scale,
        opacity: args.opacity,
        preview: true,
        panel,
        render: render_size,
        alerts: &[],
    };
    let rgba = render::capture(&device, &queue, &mut renderer, width, height, &input)?;
    let image = image::RgbaImage::from_raw(width, height, rgba)
        .context("RGBA buffer size")?;
    image.save(path)?;
    let metrics = render::metrics(
        panel,
        render_size,
        &snapshot,
        ui_mode,
        args.scale,
    );
    println!(
        "{}",
        serde_json::json!({
            "path": path.display().to_string(),
            "width": width,
            "height": height,
            "cols": snapshot.cols,
            "rows": snapshot.rows,
            "cell_w": metrics.cell_w,
            "cell_h": metrics.cell_h,
            "font_px": metrics.font_px,
            "mode": ui_mode,
            "scale": args.scale,
            "opacity": args.opacity,
            "render": {
                "width": render_size.0,
                "height": render_size.1,
            },
            "status": status.as_ref().map(|s| s.state().to_string()),
            "bytes": std::fs::metadata(path).map(|m| m.len()).unwrap_or(0),
        })
    );
    std::io::stdout().flush().ok();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_args_defaults() {
        let args = parse_args_from(std::iter::empty::<String>()).expect("empty args");
        assert_eq!(args.session, "main");
        assert!((args.scale - 1.0).abs() < f32::EPSILON);
        assert!((args.opacity - 0.82).abs() < f32::EPSILON);
        assert_eq!(args.render_w, 0);
        assert_eq!(args.render_h, 0);
        assert_eq!(args.mode, "hidden");
        assert_eq!(args.width, 794);
        assert_eq!(args.height, 400);
        assert_eq!(args.screenshot, None);
        assert_eq!(args.state_file, None);
        assert_eq!(args.wait_ms, 1200);
        assert!(!args.keep_mapped);
        assert_eq!(args.hide_grace_ms, 0);
        assert!(!args.verbose);
    }

    #[test]
    fn parse_args_flags_and_values() {
        let args = parse_args_from([
            "--url", "http://127.0.0.1:9999",
            "--token", "secret",
            "--session", "dev",
            "--scale", "1.5",
            "--opacity", "0.9",
            "--render-width", "1280",
            "--render-height", "720",
            "--mode", "pill",
            "--width", "500",
            "--height", "300",
            "--screenshot", "/tmp/out.png",
            "--state-file", "/tmp/state.json",
            "--wait", "700",
            "--keep-mapped",
            "--hide-grace-ms", "250",
            "-v",
        ])
        .expect("valid flags");

        assert_eq!(args.url, "http://127.0.0.1:9999");
        assert_eq!(args.token, "secret");
        assert_eq!(args.session, "dev");
        assert!((args.scale - 1.5).abs() < f32::EPSILON);
        assert!((args.opacity - 0.9).abs() < f32::EPSILON);
        assert_eq!(args.render_w, 1280);
        assert_eq!(args.render_h, 720);
        assert_eq!(args.mode, "pill");
        assert_eq!(args.width, 500);
        assert_eq!(args.height, 300);
        assert_eq!(args.screenshot, Some(PathBuf::from("/tmp/out.png")));
        assert_eq!(args.state_file, Some(PathBuf::from("/tmp/state.json")));
        assert_eq!(args.wait_ms, 700);
        assert!(args.keep_mapped);
        assert_eq!(args.hide_grace_ms, 250);
        assert!(args.verbose);
    }

    #[test]
    fn parse_args_screenshot_defaults_mode_to_expanded() {
        let args = parse_args_from(["--screenshot", "shot.png"]).expect("screenshot args");
        assert_eq!(args.mode, "expanded");
        assert_eq!(args.screenshot, Some(PathBuf::from("shot.png")));

        let explicit = parse_args_from(["--screenshot", "shot.png", "--mode", "preview"])
            .expect("screenshot with explicit mode");
        assert_eq!(explicit.mode, "preview");
    }

    #[test]
    fn parse_args_errors_on_missing_values_invalid_numbers_and_unknown_flags() {
        for flag in [
            "--url",
            "--token",
            "--session",
            "--scale",
            "--opacity",
            "--render-width",
            "--render-height",
            "--mode",
            "--width",
            "--height",
            "--screenshot",
            "--state-file",
            "--wait",
            "--hide-grace-ms",
        ] {
            let err = parse_args_from([flag]).err().expect("missing value should fail");
            assert!(
                err.to_string().contains("needs a value"),
                "unexpected error for {flag}: {err}"
            );
        }

        let bad_width = parse_args_from(["--width", "abc"]).err().expect("non-int width");
        assert!(bad_width.to_string().contains("--width"));

        let bad_scale = parse_args_from(["--scale", "nope"]).err().expect("non-float scale");
        assert!(bad_scale.to_string().contains("--scale"));

        let unknown = parse_args_from(["--bogus"]).err().expect("unknown flag");
        assert!(unknown.to_string().contains("unknown argument: --bogus"));
    }
}
