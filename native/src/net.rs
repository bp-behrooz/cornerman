//! WebSocket pty feed + `/ui` control polling, on a background Tokio runtime.
//!
//! The window loop never blocks on the network: this task pushes bytes/status
//! into a channel and wakes winit with a user event.

use std::sync::mpsc::Sender;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use log::{info, warn};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};
use tokio_tungstenite::connect_async;
use tokio_tungstenite::tungstenite::{Error as WsError, Message};
use url::Url;
use winit::event_loop::EventLoopProxy;

use crate::protocol::{StatusFrame, UiState};

pub enum AppEvent {
    Wake,
}

#[derive(Debug, Clone)]
pub enum NetEvent {
    Connected { session: String },
    Bytes(Vec<u8>),
    Status(StatusFrame),
    Exit(Option<i64>),
    /// Viewport scroll from the QAM (positive = up into history). The bool
    /// says whether the app has mouse tracking on; None means the daemon did
    /// not say, so use this renderer's own terminal mode.
    Scroll(i32, Option<bool>),
    Disconnected(String),
    Waiting(String),
    Ui(UiState),
    Warning(String),
}

#[derive(Debug, Clone)]
pub enum NetCommand {
    Switch(String),
    /// Raw pty input (the renderer's wheel reports for alt-screen apps).
    Input(String),
    Stop,
}

#[derive(Clone)]
pub struct NetConfig {
    pub url: String,
    pub token: String,
    pub session: String,
    /// Headless screenshot mode supplies its own geometry and does not need
    /// the QAM mailbox.
    pub poll_ui: bool,
}

pub struct NetHandle {
    tx: UnboundedSender<NetCommand>,
}

impl NetHandle {
    pub fn switch(&self, session: impl Into<String>) {
        let _ = self.tx.send(NetCommand::Switch(session.into()));
    }

    /// Write raw bytes into the pty. `enter` is false: these are escape
    /// sequences (wheel reports), never a line submission.
    pub fn input(&self, text: impl Into<String>) {
        let _ = self.tx.send(NetCommand::Input(text.into()));
    }

    pub fn stop(&self) {
        let _ = self.tx.send(NetCommand::Stop);
    }
}

struct Sink {
    tx: Sender<NetEvent>,
    proxy: Option<EventLoopProxy<AppEvent>>,
}

impl Sink {
    fn send(&self, event: NetEvent) {
        if self.tx.send(event).is_ok() {
            if let Some(proxy) = &self.proxy {
                let _ = proxy.send_event(AppEvent::Wake);
            }
        }
    }

    fn warn(&self, message: impl Into<String>) {
        let message = message.into();
        warn!("{message}");
        self.send(NetEvent::Warning(message));
    }
}

pub fn spawn(
    cfg: NetConfig,
    tx: Sender<NetEvent>,
    proxy: Option<EventLoopProxy<AppEvent>>,
) -> NetHandle {
    let (cmd_tx, cmd_rx) = unbounded_channel();
    std::thread::Builder::new()
        .name("cornerman-net".into())
        .spawn(move || {
            let runtime = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .worker_threads(2)
                .build()
                .expect("tokio runtime");
            runtime.block_on(run(cfg, Sink { tx, proxy }, cmd_rx));
        })
        .expect("spawn net thread");
    NetHandle { tx: cmd_tx }
}

async fn run(cfg: NetConfig, sink: Sink, mut cmd_rx: UnboundedReceiver<NetCommand>) {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_millis(1200))
        .build()
        .unwrap_or_default();
    let mut session = cfg.session.clone();
    let mut last_ui_seq = u64::MAX;
    let mut last_connect_error = String::new();

    // /ui is polled independently of the pty socket. A session that has not
    // been spawned yet is a normal state (409), and the QAM may still be
    // switching the target; blocking the control loop on the WS would leave us
    // stuck on the wrong session forever.
    let (ui_tx, mut ui_rx) = tokio::sync::mpsc::unbounded_channel::<UiState>();
    let mut poll_ui = cfg.poll_ui;
    if poll_ui {
        // Seed so the first connection already targets the plugin's session.
        if let Ok(ui) = fetch_ui(&client, &cfg).await {
            if ui.seq > 0 {
                session = ui.shown_session();
            }
            last_ui_seq = ui.seq;
            sink.send(NetEvent::Ui(ui));
        }
        let control_cfg = cfg.clone();
        let control_client = client.clone();
        tokio::spawn(async move {
            let mut last_error = String::new();
            loop {
                match fetch_ui(&control_client, &control_cfg).await {
                    Ok(ui) => {
                        last_error.clear();
                        if ui_tx.send(ui).is_err() {
                            return;
                        }
                    }
                    Err(e) => {
                        let message = format!("ui: {e}");
                        if message != last_error {
                            last_error = message.clone();
                            warn!("{message}");
                        }
                    }
                }
                tokio::time::sleep(Duration::from_millis(200)).await;
            }
        });
    }

    loop {
        let url = match ws_url(&cfg, &session) {
            Ok(url) => url,
            Err(e) => {
                sink.warn(format!("bad daemon URL: {e}"));
                let retry_at = tokio::time::Instant::now() + Duration::from_secs(2);
                loop {
                    tokio::select! {
                        _ = tokio::time::sleep_until(retry_at) => break,
                        cmd = cmd_rx.recv() => {
                            match cmd {
                                Some(NetCommand::Stop) | None => return,
                                Some(NetCommand::Switch(next)) => { session = next; }
                                Some(NetCommand::Input(_)) => {}
                            }
                        }
                    }
                }
                continue;
            }
        };
        let connected = tokio::time::timeout(
            Duration::from_secs(3),
            connect_async(url.as_str()),
        )
        .await;
        match connected {
            Ok(Ok((mut ws, _response))) => {
                info!("connected to {}", redacted_ws_url(&url, &session));
                last_connect_error.clear();
                sink.send(NetEvent::Connected { session: session.clone() });
                loop {
                    tokio::select! {
                        incoming = ws.next() => {
                            match incoming {
                                Some(Ok(message)) => {
                                    if !handle_ws(message, &sink) {
                                        break;
                                    }
                                }
                                Some(Err(e)) => {
                                    sink.send(NetEvent::Disconnected(e.to_string()));
                                    break;
                                }
                                None => {
                                    sink.send(NetEvent::Disconnected("closed".into()));
                                    break;
                                }
                            }
                        }
                        ui = ui_rx.recv(), if poll_ui => {
                            let Some(ui) = ui else {
                                poll_ui = false;
                                continue;
                            };
                            let target = ui.shown_session();
                            let seq = ui.seq;
                            if seq != last_ui_seq {
                                last_ui_seq = seq;
                                sink.send(NetEvent::Ui(ui));
                            }
                            if seq > 0 && target != session {
                                info!("ui session {session} -> {target}");
                                session = target;
                                break;
                            }
                        }
                        cmd = cmd_rx.recv() => {
                            match cmd {
                                Some(NetCommand::Input(text)) => {
                                    let frame = serde_json::json!({
                                        "type": "input",
                                        "text": text,
                                        "enter": false,
                                    });
                                    if let Err(e) = ws
                                        .send(Message::Text(frame.to_string().into()))
                                        .await
                                    {
                                        sink.send(NetEvent::Disconnected(e.to_string()));
                                        break;
                                    }
                                }
                                Some(NetCommand::Switch(next)) => {
                                    if next != session {
                                        info!("switching session {session} -> {next}");
                                        session = next;
                                        break;
                                    }
                                }
                                Some(NetCommand::Stop) | None => {
                                    let _ = ws.close(None).await;
                                    return;
                                }
                            }
                        }
                    }
                }
                // Dropping ws closes the TCP socket; the daemon removes the sub.
            }
            Ok(Err(e)) => {
                let (message, missing_session) = classify_connect_error(&e, &session);
                if message != last_connect_error {
                    last_connect_error = message.clone();
                    // A missing pty is normal before the user starts a session.
                    sink.send(NetEvent::Waiting(message));
                }
                if !missing_session {
                    sink.send(NetEvent::Disconnected(format!("connect: {e}")));
                }
            }
            Err(_) => {
                let message = "connect: timed out".to_string();
                if message != last_connect_error {
                    last_connect_error = message.clone();
                    sink.send(NetEvent::Waiting(message));
                }
            }
        }

        // Wait before reconnecting, but keep reading the control mailbox and
        // Stop/Switch while a pty is absent.
        let retry_at = tokio::time::Instant::now() + Duration::from_secs(1);
        loop {
            tokio::select! {
                _ = tokio::time::sleep_until(retry_at) => break,
                cmd = cmd_rx.recv() => {
                    match cmd {
                        Some(NetCommand::Switch(next)) => {
                            if next != session {
                                session = next;
                                break;
                            }
                        }
                        Some(NetCommand::Input(_)) => {}
                        Some(NetCommand::Stop) | None => return,
                    }
                }
                ui = ui_rx.recv(), if poll_ui => {
                    let Some(ui) = ui else {
                        poll_ui = false;
                        continue;
                    };
                    let target = ui.shown_session();
                    let seq = ui.seq;
                    if seq != last_ui_seq {
                        last_ui_seq = seq;
                        sink.send(NetEvent::Ui(ui));
                    }
                    if seq > 0 && target != session {
                        session = target;
                        break;
                    }
                }
            }
        }
    }
}

fn classify_http_status(status: u16, status_display: &str, session: &str) -> (String, bool) {
    if status == 409 {
        return (format!("session {session} is not started yet"), true);
    }
    (format!("connect: HTTP {status_display}"), false)
}

fn classify_connect_error(error: &WsError, session: &str) -> (String, bool) {
    if let WsError::Http(response) = error {
        return classify_http_status(
            response.status().as_u16(),
            &response.status().to_string(),
            session,
        );
    }
    (format!("connect: {error}"), false)
}

fn handle_ws(message: Message, sink: &Sink) -> bool {
    match message {
        Message::Binary(bytes) => {
            sink.send(NetEvent::Bytes(bytes.to_vec()));
            true
        }
        Message::Text(text) => {
            let text = text.as_str();
            if let Ok(value) = serde_json::from_str::<serde_json::Value>(text) {
                match value.get("type").and_then(|v| v.as_str()) {
                    Some("status") => {
                        if let Ok(frame) = serde_json::from_value::<StatusFrame>(value) {
                            sink.send(NetEvent::Status(frame));
                        }
                    }
                    Some("exit") => {
                        let code = value
                            .get("code")
                            .and_then(|c| c.as_i64());
                        sink.send(NetEvent::Exit(code));
                    }
                    Some("scroll") => {
                        if let Some(delta) = value.get("delta").and_then(|d| d.as_i64()) {
                            let delta = delta.clamp(-200, 200) as i32;
                            let mouse = value.get("mouse").and_then(|m| m.as_bool());
                            sink.send(NetEvent::Scroll(delta, mouse));
                        }
                    }
                    _ => {}
                }
            }
            true
        }
        Message::Close(_) => false,
        Message::Ping(_) | Message::Pong(_) | Message::Frame(_) => true,
    }
}

fn redacted_ws_url(url: &Url, session: &str) -> String {
    let host = url.host_str().unwrap_or("");
    let port = url.port().map(|p| format!(":{p}")).unwrap_or_default();
    format!("{}://{host}{port}{}?session={session}", url.scheme(), url.path())
}

fn ws_url(cfg: &NetConfig, session: &str) -> anyhow::Result<Url> {
    let mut url = Url::parse(&cfg.url)?;
    match url.scheme() {
        "http" | "ws" => {}
        "https" | "wss" => {
            anyhow::bail!("TLS schemes (https/wss) are not supported; use http/ws");
        }
        other => {
            anyhow::bail!("unsupported URL scheme: {other}");
        }
    }
    url.set_scheme("ws")
        .map_err(|_| anyhow::anyhow!("cannot set ws scheme"))?;
    url.set_path("/term");
    {
        let mut query = url.query_pairs_mut();
        query.append_pair("session", session);
        // Replay on every connection: a reconnect must not leave a blank
        // terminal, and the renderer resets its grid on Connected.
        query.append_pair("replay", "1");
        if !cfg.token.is_empty() {
            query.append_pair("token", &cfg.token);
        }
    }
    Ok(url)
}

async fn fetch_ui(client: &reqwest::Client, cfg: &NetConfig) -> anyhow::Result<UiState> {
    let mut request = client.get(format!("{}/ui", cfg.url.trim_end_matches('/')));
    if !cfg.token.is_empty() {
        request = request.bearer_auth(&cfg.token);
    }
    let response = request.send().await?;
    if !response.status().is_success() {
        anyhow::bail!("HTTP {}", response.status());
    }
    Ok(response.json::<UiState>().await?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(url: &str, token: &str) -> NetConfig {
        NetConfig {
            url: url.into(),
            token: token.into(),
            session: "main".into(),
            poll_ui: true,
        }
    }

    #[test]
    fn ws_url_converts_schemes_and_replaces_path() {
        let http = ws_url(&cfg("http://127.0.0.1:8734", ""), "main").expect("http url");
        assert_eq!(http.scheme(), "ws");
        assert_eq!(http.path(), "/term");
        assert_eq!(http.host_str(), Some("127.0.0.1"));
        assert_eq!(http.port(), Some(8734));

        let ws = ws_url(&cfg("ws://example.com/prefix", "tok"), "dev").expect("ws url");
        assert_eq!(ws.scheme(), "ws");
        assert_eq!(ws.path(), "/term");
        assert!(!redacted_ws_url(&ws, "dev").contains("tok"));

        let https_err = ws_url(&cfg("https://example.com:8443/prefix", "tok"), "dev")
            .err()
            .expect("https should be rejected");
        assert!(https_err.to_string().contains("not supported"));

        let wss_err = ws_url(&cfg("wss://example.com", ""), "main")
            .err()
            .expect("wss should be rejected");
        assert!(wss_err.to_string().contains("not supported"));
    }

    #[test]
    fn ws_url_encodes_session_replay_and_optional_token() {
        let no_token = ws_url(&cfg("http://127.0.0.1:8734", ""), "my session&1=2")
            .expect("url without token");
        let pairs: Vec<(String, String)> = no_token
            .query_pairs()
            .map(|(k, v)| (k.into_owned(), v.into_owned()))
            .collect();
        assert_eq!(
            pairs,
            vec![
                ("session".into(), "my session&1=2".into()),
                ("replay".into(), "1".into()),
            ]
        );
        let raw_query = no_token.query().expect("query string");
        assert!(!raw_query.contains(' '));
        assert!(raw_query.contains("my+session%261%3D2") || raw_query.contains("my%20session%261%3D2"));

        let with_token = ws_url(&cfg("http://127.0.0.1:8734", "a+b/c=d"), "dev")
            .expect("url with token");
        let pairs: Vec<(String, String)> = with_token
            .query_pairs()
            .map(|(k, v)| (k.into_owned(), v.into_owned()))
            .collect();
        assert_eq!(
            pairs,
            vec![
                ("session".into(), "dev".into()),
                ("replay".into(), "1".into()),
                ("token".into(), "a+b/c=d".into()),
            ]
        );
    }

    #[test]
    fn ws_url_rejects_invalid_url() {
        assert!(ws_url(&cfg("not a valid url", ""), "main").is_err());
    }

    #[test]
    fn classify_connect_error_handles_409_other_http_and_transport_errors() {
        let (msg, missing) = classify_http_status(409, "409 Conflict", "agent-1");
        assert_eq!(msg, "session agent-1 is not started yet");
        assert!(missing);

        let (msg, missing) = classify_http_status(503, "503 Service Unavailable", "agent-1");
        assert_eq!(msg, "connect: HTTP 503 Service Unavailable");
        assert!(!missing);

        let (msg, missing) = classify_connect_error(&WsError::ConnectionClosed, "main");
        assert!(msg.starts_with("connect: "));
        assert!(!missing);

        let io_err = WsError::Io(std::io::Error::new(
            std::io::ErrorKind::ConnectionRefused,
            "connection refused",
        ));
        let (msg, missing) = classify_connect_error(&io_err, "main");
        assert!(msg.starts_with("connect: "));
        assert!(!missing);
    }
}


