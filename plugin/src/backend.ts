// Typed bridge to the Python backend. See plugin/main.py for the methods.

import { callable } from "./decky";

export interface StatusRecord {
    id: string;
    state: "idle" | "working" | "blocked" | "done" | "error";
    app?: string;
    msg?: string;
    progress?: number | null;
    kind?: string | null;
    seq: number;
}

export interface Agent {
    name: string;
    command: string;
    cwd: string;
    session: string;
}

export interface RexHost {
    id: string;
    label: string;
    endpoint: string;
    connected?: boolean;
    server_version?: string | null;
    error?: string | null;
    blocks?: number;
}

export interface UnknownSshHost {
    known?: boolean;
    host: string;
    hostname: string;
    port: number;
    key_type: string;
    fingerprint: string;
    known_hosts_line: string;
    known_hosts_file?: string;
}

export interface OverlayConfig {
    render_w: number;
    render_h: number;
}

export interface Config {
    host: string;
    port: number;
    token: string;
    source: string;
    agents: Agent[];
    rex_hosts?: RexHost[];
    overlay: OverlayConfig;
    tts: boolean | null;
    tts_volume: number;
    native: boolean;
    native_opacity: number;
    qam_widths: Record<string, number>;
    theme: "dark" | "light";
    debug?: boolean;
    url: string;
}

export interface SessionSummary {
    session: string;
    alive: boolean;
    exit: number | null;
    records: number;
    worst: StatusRecord | null;
    finished?: FinishedEvent | null;
    theme?: "dark" | "light";
    source?: "rex";
    host_id?: string;
    host_label?: string;
    rex_session_id?: string;
    rex_session_label?: string;
    rex_block_id?: string;
    rex_block_label?: string;
    label?: string;
    title?: string;
    cwd?: string;
}

export interface FinishedEvent {
    id: string;
    state: "done";
    msg?: string;
    title?: string;
    seq: number;
    finished_seq: number;
    at: number;
}

export interface Sessions {
    sessions: SessionSummary[];
    error?: string;
}

export interface TtsStatus {
    enabled: boolean;
    env_enabled?: boolean;
    available: boolean;
    engine: string | null;
    volume?: number;
    error?: string;
}

export interface Sources {
    sources: {
        id: string;
        name: string;
        label?: string;
        monitor: boolean;
    }[];
    default: string;
    default_label?: string;
    sink: string;
    error?: string;
}

export interface VoiceResult {
    ok?: boolean;
    recording?: boolean;
    text?: string;
    sent?: string | null;
    seconds?: number;
    level_dbfs?: number | null;
    reason?: string;
    recorder_error?: string | null;
    wav?: string | null;
    error?: string;
    code?: string;
}

export interface VoiceStatus {
    mode: "idle" | "recording" | "transcribing" | "speaking";
    session: string | null;
    recording: boolean;
    focused: string | null;
    speaking: { session: string; text: string } | null;
    pending: { session: string; state: string; seq: number }[];
    tts?: TtsStatus;
    error?: string;
}

export interface Diagnostics {
    url: string;
    spawn_error?: string | null;
    /** CORNERMAN_DEBUG=1: show the QAM Diagnostics and Test-agent controls. */
    debug?: boolean;
    health?: {
        ok: boolean;
        version?: string;
        alive?: boolean;
        sessions?: string[];
        stt?: { engine: string; model: string; available: boolean };
    };
    health_error?: string;
    env?: {
        HOME?: string;
        USER?: string;
        SSH_AUTH_SOCK?: string;
        ssh_agent?: boolean;
    };
}

export interface VoiceSetupStatus {
    ok?: boolean;
    running: boolean;
    state: "idle" | "running" | "done" | "error";
    step: string;
    error: string | null;
    log_tail?: string;
}

export interface NativeStateFile {
    mode: string;
    session: string;
    preview: string | null;
    visible: boolean;
    qam: boolean;
    scale: number;
    opacity: number;
    dpr: number;
    bounds: UiBounds | null;
    window: { width: number; height: number };
    grid: { cols: number; rows: number };
    cell: { width: number; height: number };
    render: { width: number; height: number };
    font_px: number;
    header_px: number;
    status: string | null;
    connected: boolean;
    error: string | null;
}

export interface NativeStatus {
    enabled: boolean;
    running: boolean;
    pid: number | null;
    exit: number | null;
    starting: boolean;
    error: string | null;
    binary: string;
    log: string;
    state_file?: string;
    opacity?: number;
    log_tail?: string;
    state?: NativeStateFile | null;
}

export interface UiBounds {
    x: number;
    y: number;
    width: number;
    height: number;
}

export interface UiAlert {
    session: string;
    label: string;
    state: "blocked" | "error";
    message: string;
    bounds?: UiBounds;
}

export interface UiState {
    mode: "hidden" | "preview" | "alert" | "mixed";
    session: string;
    preview: string | null;
    bounds: UiBounds | null;
    render_w: number;
    render_h: number;
    opacity: number;
    alerts: UiAlert[];
    qam: boolean;
    dpr: number;
    screen_w: number;
    screen_h: number;
    qam_w: number;
    qam_candidates: number;
    qam_source: string;
    build: string;
}

export interface UiStateReply extends Omit<UiState, "alerts"> {
    seq: number;
    updated: number;
    alerts?: UiAlert[];
    ok?: boolean;
    error?: string;
}

export const getConfig = callable<[], Config>("get_config");
export const setConfig = callable<[string, number, string, string], Config>("set_config");
export const setSource = callable<[string], Config>("set_source");
export const setOverlay =
    callable<[number, number], Config>("set_overlay");
export const getSessions = callable<[], Sessions>("get_sessions");

export const getTts = callable<[], TtsStatus>("get_tts");
export const getVoice = callable<[], VoiceStatus>("get_voice");
export const getVoiceSetup = callable<[], VoiceSetupStatus>("get_voice_setup");
export const installVoice = callable<[], VoiceSetupStatus>("install_voice");
export const setTts =
    callable<[boolean], TtsStatus & { ok?: boolean; saved?: boolean; error?: string }>("set_tts");
export const setTtsVolume =
    callable<[number], Config & { ok?: boolean; error?: string }>("set_tts_volume");
export const testTts =
    callable<[string], { ok?: boolean; engine?: string; text?: string; volume?: number; error?: string }>("test_tts");

export const getSources = callable<[], Sources>("get_sources");
export const getDiagnostics = callable<[], Diagnostics>("get_diagnostics");
export const testConnection = callable<[], { ok: boolean; version?: string; sessions?: string[]; error?: string }>("test_connection");

export type AgentReply = Config & { ok?: boolean; error?: string; agent?: string };
export const saveAgent =
    callable<[string, string, string, string?], AgentReply>("save_agent");
export const updateAgent =
    callable<[string, string, string, string], AgentReply>("update_agent");
export const deleteAgent = callable<[string], AgentReply>("delete_agent");
export const duplicateAgent = callable<[string], AgentReply>("duplicate_agent");
export const startAgent =
    callable<[string], { ok?: boolean; pid?: number; already?: boolean; session?: string; name?: string; error?: string; unknown_host?: UnknownSshHost }>("start_agent");
export const stopAgent =
    callable<[string], { ok?: boolean; error?: string }>("stop_agent");
export const spawnTestAgent =
    callable<[], { ok?: boolean; pid?: number; already?: boolean; session?: string; name?: string; error?: string }>("spawn_test_agent");
export const stopTestAgent =
    callable<[], { ok?: boolean; stopped?: boolean; session?: string; error?: string }>("stop_test_agent");
export const ensureCalibrationSession =
    callable<[], { ok?: boolean; already?: boolean; session?: string; error?: string }>("ensure_calibration_session");
export const stopCalibrationSession =
    callable<[], { ok?: boolean; stopped?: boolean; error?: string }>("stop_calibration_session");

export const pttStart = callable<[string, string], VoiceResult>("ptt_start");
export const pttStop = callable<[string], VoiceResult>("ptt_stop");
export const sendInput =
    callable<[string, string, boolean], { ok?: boolean; error?: string }>("send_input");
export const stopSession =
    callable<[string], { ok?: boolean; error?: string }>("stop_session");
export const ackRecord =
    callable<[string, string], { ok?: boolean; changed?: boolean; error?: string }>("ack_record");
export const ackFinished =
    callable<[string], { ok?: boolean; changed?: boolean; error?: string }>("ack_finished");
export const scrollPreview =
    callable<[string, number], { ok?: boolean; delta?: number; error?: string }>("scroll_preview");
export const sendKey =
    callable<[string, string, number?], { ok?: boolean; key?: string; error?: string }>("send_key");
export const inputStatus = callable<[], {
    ok?: boolean;
    active?: boolean;
    source?: string;
    device?: string;
    events?: number;
    y?: number;
    scrolls?: number;
    keys?: number;
    error?: string;
}>("input_status");
export const clientLog =
    callable<[string], { ok?: boolean; error?: string }>("client_log");

export const setUi = callable<[UiState], UiStateReply>("set_ui");
export const forceHideOverlay =
    callable<[], { ok?: boolean; error?: string }>("force_hide_overlay");
export const setPreviewSession =
    callable<[string | null], { ok?: boolean; session?: string | null }>("set_preview_session");
export const getPreviewSession =
    callable<[], { session?: string | null; forced?: boolean }>("get_preview_session");
export const getNativeStatus = callable<[], NativeStatus>("get_native_status");
export const setNative =
    callable<[boolean], { ok: boolean; config: Config; native: NativeStatus }>("set_native");
export const setDebug =
    callable<[boolean], {
        ok: boolean;
        config: Config;
        debug: boolean;
        env_forced?: boolean;
        native: NativeStatus;
    }>("set_debug");
export const setNativeOpacity = callable<[number], Config>("set_native_opacity");
export const setTerminalTheme = callable<[string], Config>("set_terminal_theme");
export const setQamWidth =
    callable<[string, number], Config & { ok?: boolean; error?: string }>("set_qam_width");
export const restartNative = callable<[], NativeStatus>("restart_native");

export type RexHostReply = Config & {
    ok?: boolean;
    error?: string;
    host?: RexHost;
    unknown_host?: UnknownSshHost;
};
export const getRexHosts = callable<[], { hosts: RexHost[] }>("get_rex_hosts");
export const saveRexHost =
    callable<[string, string, string?], RexHostReply>("save_rex_host");
export const deleteRexHost = callable<[string], RexHostReply>("delete_rex_host");
export const testRexHost =
    callable<[string], { ok: boolean; version?: string; platform?: string; sessions?: number; error?: string; unknown_host?: UnknownSshHost }>("test_rex_host");
export const checkSshHost =
    callable<[string?, string?], { ok?: boolean; ssh?: boolean; known?: boolean; error?: string } & Partial<UnknownSshHost>>("check_ssh_host");
export const trustSshHost =
    callable<[string, string?, string?], { ok?: boolean; host?: string; key_type?: string; fingerprint?: string; file?: string; error?: string }>("trust_ssh_host");
export const spawnRexSession =
    callable<[string, string?, string?, string?], { ok?: boolean; session?: string; error?: string }>("spawn_rex_session");
