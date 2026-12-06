//! Wire types shared with the daemon (`/ui`, `/status`, WS status frames).

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Record {
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub app: Option<String>,
    #[serde(default)]
    pub msg: Option<String>,
    #[serde(default)]
    pub seq: u64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StatusFrame {
    #[serde(default)]
    pub session: String,
    #[serde(default)]
    pub alive: bool,
    #[serde(default)]
    pub exit: Option<i64>,
    #[serde(default)]
    pub records: Vec<Record>,
    /// Added in daemon 0.4.5; older daemons omit these.
    #[serde(default)]
    pub cols: Option<usize>,
    #[serde(default)]
    pub rows: Option<usize>,
    /// Terminal color scheme reported to the session ("dark"/"light"); defaults to dark.
    #[serde(default)]
    pub theme: Option<String>,
}

impl StatusFrame {
    /// The most urgent record (blocked/error win over working/done/idle).
    pub fn worst(&self) -> Option<&Record> {
        let rank = |s: &str| match s {
            "error" => 5,
            "blocked" => 4,
            "working" => 3,
            "done" => 2,
            "idle" => 1,
            _ => 0,
        };
        self.records
            .iter()
            .max_by_key(|r| (rank(&r.state), r.seq))
    }

    pub fn state(&self) -> &str {
        self.worst().map(|r| r.state.as_str()).unwrap_or(if self.alive {
            "idle"
        } else {
            "stopped"
        })
    }

}

#[derive(Debug, Clone, Copy, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct Bounds {
    #[serde(default)]
    pub x: i32,
    #[serde(default)]
    pub y: i32,
    #[serde(default)]
    pub width: u32,
    #[serde(default)]
    pub height: u32,
}

impl Bounds {
    pub fn is_empty(&self) -> bool {
        self.width == 0 || self.height == 0
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct UiAlert {
    #[serde(default)]
    pub session: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub message: String,
    /// Card position in CSS pixels; `None` stacks it top-left.
    #[serde(default)]
    pub bounds: Option<Bounds>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct UiState {
    #[serde(default)]
    pub seq: u64,
    #[serde(default = "default_mode")]
    pub mode: String,
    #[serde(default = "default_session")]
    pub session: String,
    #[serde(default)]
    pub preview: Option<String>,
    #[serde(default)]
    pub alerts: Vec<UiAlert>,
    #[serde(default)]
    pub bounds: Option<Bounds>,
    /// Internal render resolution; 0 means "use the panel size".
    #[serde(default)]
    pub render_w: u32,
    #[serde(default)]
    pub render_h: u32,
    /// CSS viewport size; used to map bounds to the actual surface when the
    /// browser dpr and gamescope output resolution disagree (4K TV at 1080p).
    #[serde(default)]
    pub screen_w: u32,
    #[serde(default)]
    pub screen_h: u32,
    #[serde(default)]
    pub qam_w: u32,
    #[serde(default)]
    pub qam_candidates: u32,
    #[serde(default)]
    pub qam_source: String,
    #[serde(default)]
    pub build: String,
    #[serde(default = "default_scale")]
    pub scale: f32,
    #[serde(default = "default_opacity")]
    pub opacity: f32,
    #[serde(default)]
    pub qam: bool,
    #[serde(default = "default_dpr")]
    pub dpr: f32,
}

fn default_mode() -> String {
    "expanded".into()
}
fn default_session() -> String {
    "main".into()
}
fn default_scale() -> f32 {
    1.0
}
fn default_opacity() -> f32 {
    0.82
}
fn default_dpr() -> f32 {
    1.0
}

impl Default for UiState {
    fn default() -> Self {
        Self {
            seq: 0,
            mode: default_mode(),
            session: default_session(),
            preview: None,
            alerts: Vec::new(),
            bounds: None,
            render_w: 0,
            render_h: 0,
            screen_w: 0,
            screen_h: 0,
            qam_w: 0,
            qam_candidates: 0,
            qam_source: String::new(),
            build: String::new(),
            scale: 1.0,
            opacity: 0.82,
            qam: false,
            dpr: 1.0,
        }
    }
}

impl UiState {
    /// Which session the renderer should show. Preview wins so hovering a row
    /// in the QAM can show that pty without changing the active target.
    pub fn shown_session(&self) -> String {
        if matches!(self.mode.as_str(), "preview" | "mixed") {
            self.preview.clone().unwrap_or_else(|| self.session.clone())
        } else {
            self.session.clone()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ui_state_json_deserialization_defaults() {
        let ui: UiState = serde_json::from_str("{}").expect("empty object should deserialize");
        assert_eq!(ui.seq, 0);
        assert_eq!(ui.mode, "expanded");
        assert_eq!(ui.session, "main");
        assert_eq!(ui.preview, None);
        assert!(ui.alerts.is_empty());
        assert_eq!(ui.bounds, None);
        assert_eq!(ui.render_w, 0);
        assert_eq!(ui.render_h, 0);
        assert_eq!(ui.screen_w, 0);
        assert_eq!(ui.screen_h, 0);
        assert_eq!(ui.qam_w, 0);
        assert_eq!(ui.qam_candidates, 0);
        assert_eq!(ui.qam_source, "");
        assert_eq!(ui.build, "");
        assert!((ui.scale - 1.0).abs() < f32::EPSILON);
        assert!((ui.opacity - 0.82).abs() < f32::EPSILON);
        assert!(!ui.qam);
        assert!((ui.dpr - 1.0).abs() < f32::EPSILON);

        let partial: UiState = serde_json::from_str(
            r#"{"mode":"alert","alerts":[{"session":"dev","state":"blocked"}]}"#,
        )
        .expect("partial object should deserialize");
        assert_eq!(partial.mode, "alert");
        assert_eq!(partial.session, "main");
        assert_eq!(partial.alerts.len(), 1);
        assert_eq!(partial.alerts[0].session, "dev");
        assert_eq!(partial.alerts[0].state, "blocked");
        assert_eq!(partial.alerts[0].label, "");
        assert_eq!(partial.alerts[0].message, "");
        assert_eq!(partial.alerts[0].bounds, None);
    }

    #[test]
    fn status_frame_worst_priority_and_tie_break() {
        let empty_alive = StatusFrame { alive: true, ..Default::default() };
        assert!(empty_alive.worst().is_none());
        assert_eq!(empty_alive.state(), "idle");

        let empty_dead = StatusFrame { alive: false, ..Default::default() };
        assert!(empty_dead.worst().is_none());
        assert_eq!(empty_dead.state(), "stopped");

        let frame = StatusFrame {
            alive: true,
            records: vec![
                Record { state: "unknown".into(), seq: 100, ..Default::default() },
                Record { state: "idle".into(), seq: 50, ..Default::default() },
                Record { state: "done".into(), seq: 40, ..Default::default() },
                Record { state: "working".into(), seq: 30, ..Default::default() },
                Record { state: "blocked".into(), seq: 20, ..Default::default() },
            ],
            ..Default::default()
        };
        assert_eq!(frame.worst().unwrap().state, "blocked");
        assert_eq!(frame.state(), "blocked");

        let with_error = StatusFrame {
            alive: true,
            records: vec![
                Record { state: "blocked".into(), seq: 99, ..Default::default() },
                Record { state: "error".into(), seq: 1, ..Default::default() },
            ],
            ..Default::default()
        };
        assert_eq!(with_error.worst().unwrap().state, "error");

        let tied = StatusFrame {
            alive: true,
            records: vec![
                Record { state: "blocked".into(), msg: Some("first".into()), seq: 10, ..Default::default() },
                Record { state: "blocked".into(), msg: Some("second".into()), seq: 25, ..Default::default() },
            ],
            ..Default::default()
        };
        assert_eq!(tied.worst().unwrap().msg.as_deref(), Some("second"));
    }

    #[test]
    fn bounds_is_empty() {
        assert!(Bounds { x: 10, y: 20, width: 0, height: 0 }.is_empty());
        assert!(Bounds { x: 0, y: 0, width: 0, height: 100 }.is_empty());
        assert!(Bounds { x: 0, y: 0, width: 100, height: 0 }.is_empty());
        assert!(!Bounds { x: 0, y: 0, width: 1, height: 1 }.is_empty());
    }

    #[test]
    fn shown_session_respects_mode_and_preview() {
        let base = UiState {
            session: "main".into(),
            preview: Some("hover".into()),
            ..Default::default()
        };

        for mode in ["hidden", "alert", "expanded", "pill"] {
            let ui = UiState { mode: mode.into(), ..base.clone() };
            assert_eq!(ui.shown_session(), "main", "mode={mode} should ignore preview");
        }

        for mode in ["preview", "mixed"] {
            let with_preview = UiState { mode: mode.into(), ..base.clone() };
            assert_eq!(
                with_preview.shown_session(),
                "hover",
                "mode={mode} should prefer preview"
            );

            let without_preview = UiState {
                mode: mode.into(),
                preview: None,
                ..base.clone()
            };
            assert_eq!(
                without_preview.shown_session(),
                "main",
                "mode={mode} without preview should fall back to session"
            );
        }
    }
}
