// The QAM: agents first. Focus a running agent for a preview; A starts/talks,
// X stops, Y manages. Appearance/Audio/Advanced are self-saving subpages.
import {
    Button,
    ButtonItem,
    Focusable,
    GamepadButton,
    PanelSection,
    PanelSectionRow,
    Router,
    SliderField,
    ToggleField,
} from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import {
    Agent,
    checkSshHost,
    clientLog,
    Config,
    deleteAgent,
    deleteRexHost,
    Diagnostics,
    duplicateAgent,
    ensureCalibrationSession,
    forceHideOverlay,
    getConfig,
    getDiagnostics,
    getNativeStatus,
    getRexHosts,
    getSessions,
    getSources,
    getTts,
    getVoice,
    getVoiceSetup,
    inputStatus,
    installVoice,
    NativeStatus,
    OverlayConfig,
    pttStart,
    pttStop,
    restartNative,
    RexHost,
    saveAgent,
    saveRexHost,
    scrollPreview,
    sendKey,
    SessionSummary,
    setConfig,
    setDebug,
    setNative,
    setNativeOpacity,
    setOverlay,
    setPreviewSession as setRemotePreview,
    setQamWidth,
    setSource,
    setTerminalTheme,
    stopCalibrationSession,
    setTts,
    setTtsVolume,
    spawnTestAgent,
    startAgent,
    StatusRecord,
    stopAgent,
    stopSession,
    stopTestAgent,
    testConnection,
    testRexHost,
    testTts,
    trustSshHost,
    TtsStatus,
    UnknownSshHost,
    updateAgent,
    VoiceSetupStatus,
    VoiceStatus,
} from "./backend";
import { BUILD } from "./build";
import { echoRisk } from "./audio";
import {
    clearDropdownGuard,
    clearPendingDropdown,
    getPendingDropdown,
    isDropdownGuardActive,
    noteQamFocusForDropdown,
    QamDropdown,
} from "./dropdown";
import { previewSession, setPreviewSession as setLocalPreview } from "./preview";
import { QamTextField } from "./textfield";
import { toaster } from "./decky";

type View = "main" | "audio" | "appearance" | "advanced";
type Editing =
    | { kind: "classic"; original: string | null }
    | { kind: "rex"; originalId: string | null };
type PendingSshTrust = {
    scope: "rex" | "classic" | "main";
    host: UnknownSshHost;
    actionLabel: string;
    retry: () => Promise<void>;
};

// Hardware diagnostics: only active when CORNERMAN_DEBUG=1 (diag.debug).
let debugLogging = false;
const clientLogLine = (message: string) => {
    if (!debugLogging) return;
    void clientLog(message).catch(() => {});
};

// Decky can remount the QAM content when a dropdown closes. Keep the current
// subpage outside React so a remount does not dump the user back on the list.
let lastView: View = "main";
// The control that opened the subpage/detail. On the way back, gamepad focus
// returns there instead of jumping to the first row. Module-level for the same
// reason as lastView: a Decky remount must not forget it mid-navigation.
// "agent:<name>" targets an agent row; anything else is a data-nav key.
let returnFocusKey: string | null = null;
// Whether the remembered control already got focus. Kept so a Decky remount
// that lands the main page again does not make the list look like it forgot
// where the user was, while still leaving the page alone once they move.
let returnFocusApplied = false;
// When the last subpage/detail handed the main page back. Inside this window
// the return focus outranks Steam's own entry auto-focus (which can land on
// the first row); after it, a remount only repairs lost focus.
let returnFocusAt = 0;
// Which subpage/detail already claimed entry focus. Decky remounts the panel
// when a dropdown closes; without this the remount would pull focus back to
// the Back button mid-page.
let entryFocusedFor: string | null = null;

// A Decky remount (e.g. a dropdown closed) follows the unmount within a frame
// or two; leaving and re-entering Cornerman does not. Only the former may keep
// the navigation memory -- otherwise the next open focuses the control that
// opened the last subpage ("audio") instead of the top row.
const NAV_REMOUNT_MS = 750;
let navUnmountedAt = 0;
let lastEditing: Editing | null = null;
let lastEditDraft = {
    name: "", command: "", cwd: "",
    rexLabel: "", rexEndpoint: "",
};
const resetNavigation = () => {
    lastView = "main";
    lastEditing = null;
    lastEditDraft = {
        name: "", command: "", cwd: "",
        rexLabel: "", rexEndpoint: "",
    };
    returnFocusKey = null;
    returnFocusApplied = false;
    returnFocusAt = 0;
    entryFocusedFor = null;
};
// Module-level so a Decky remount while the slider moves does not clear the
// calibration preview.
let calibrationPreview = false;
let calibrationPending = false;
// Must match TEST_SESSION in plugin/main.py: the smoke test is a transient
// session, so it has no agent row and needs its own Talk control.
const TEST_SESSION = "cornerman_test_agent";

const ellipsis: React.CSSProperties = {
    overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
    minWidth: 0, maxWidth: "100%",
};

const STATE_COLOR: Record<string, string> = {
    working: "#e5c07b",
    done: "#98c379",
    blocked: "#61afef",
    error: "#e06c75",
    idle: "#8a92a0",
    stopped: "#555b66",
};

const finishedOf = (live: SessionSummary | undefined): StatusRecord | null => {
    if (!live?.finished) return null;
    // Idle means "at rest": show the last completion until the agent works or
    // asks again. Pi finishes with idle rather than done.
    if (live.worst && live.worst.state !== "idle") return null;
    return { ...live.finished, state: "done" };
};

const stateOf = (agent: Agent, sessions: SessionSummary[]) => {
    const live = sessions.find((s) => s.session === agent.session);
    if (!live || !live.alive) return "stopped";
    return finishedOf(live)?.state ?? live.worst?.state ?? "idle";
};

const worstOf = (agent: Agent, sessions: SessionSummary[]) => {
    const live = sessions.find((s) => s.session === agent.session);
    return finishedOf(live) ?? live?.worst ?? null;
};

const RESOLUTIONS = [
    { label: "800 × 600", data: "800x600" },
    { label: "1200 × 900", data: "1200x900" },
    { label: "1600 × 1200", data: "1600x1200" },
    { label: "1280 × 720", data: "1280x720" },
    { label: "1920 × 1080", data: "1920x1080" },
];

const resolution = (overlay: OverlayConfig) =>
    `${overlay.render_w ?? 1280}x${overlay.render_h ?? 720}`;

const parseResolution = (data: unknown): [number, number] => {
    const [w, h] = String(data ?? "1280x720").split("x").map(Number);
    return [w || 1280, h || 720];
};

const isEcho = (source: string, sources: any) =>
    Boolean(source) && echoRisk(source, sources?.sink ?? "");

export const CornermanSettings = () => {
    // Decide once per mount, before the view state is initialized: a fresh
    // open starts on the main page with no remembered control; a Decky
    // remount of the panel keeps the current page (and its focus).
    const freshMount = useRef<boolean | null>(null);
    if (freshMount.current === null) {
        const fresh = !isDropdownGuardActive()
            && (!navUnmountedAt || Date.now() - navUnmountedAt > NAV_REMOUNT_MS);
        if (fresh) resetNavigation();
        freshMount.current = fresh;
    }
    const [config, setConfigState] = useState<Config | null>(null);
    const [sessions, setSessions] = useState<SessionSummary[]>([]);
    const [view, setViewState] = useState<View>(lastView);
    const setView = (next: View) => {
        lastView = next;
        setViewState(next);
    };
    // Open a subpage and remember which settings button opened it, so leaving
    // the subpage restores focus there.
    const openView = (next: View, from: string) => {
        returnFocusKey = from;
        returnFocusApplied = false;
        setView(next);
    };
    const [editing, setEditingState] = useState<Editing | null>(lastEditing);
    const setEditing = (next: Editing | null) => {
        lastEditing = next;
        setEditingState(next);
    };
    const [editName, setEditNameState] = useState(lastEditDraft.name);
    const setEditName = (v: string) => { lastEditDraft.name = v; setEditNameState(v); };
    const [editCommand, setEditCommandState] = useState(lastEditDraft.command);
    const setEditCommand = (v: string) => { lastEditDraft.command = v; setEditCommandState(v); };
    const [editCwd, setEditCwdState] = useState(lastEditDraft.cwd);
    const setEditCwd = (v: string) => { lastEditDraft.cwd = v; setEditCwdState(v); };
    const [editRexLabel, setEditRexLabelState] = useState(lastEditDraft.rexLabel);
    const setEditRexLabel = (v: string) => {
        lastEditDraft.rexLabel = v;
        setEditRexLabelState(v);
    };
    const [editRexEndpoint, setEditRexEndpointState] = useState(lastEditDraft.rexEndpoint);
    const setEditRexEndpoint = (v: string) => {
        lastEditDraft.rexEndpoint = v;
        setEditRexEndpointState(v);
    };
    const [focused, setFocused] = useState<string | null>(null);
    const [debugEvents, setDebugEvents] = useState<string[]>([]);
    const focusedRef = useRef<string | null>(null);
    // L3 is a momentary modifier: while it is held the right stick sends arrow
    // keys instead of scrolling the preview, and X sends Escape. `l3Held` keeps
    // `actionDescriptionMap` in sync with Steam's footer bar.
    const keyModifier = useRef(false);
    const [l3Held, setL3Held] = useState(false);
    const setKeyModifier = (next: boolean) => {
        if (keyModifier.current === next) return;
        keyModifier.current = next;
        setL3Held(next);
    };
    // R3 can arrive twice (raw state + Decky's DOM event); send Enter once.
    const lastEnterAt = useRef(0);
    const [recording, setRecording] = useState<string | null>(null);
    const [voice, setVoice] = useState<VoiceStatus | null>(null);
    const [note, setNote] = useState("");
    const [tts, setTtsState] = useState<TtsStatus | null>(null);
    const [sources, setSources] = useState<any>(null);
    const [diag, setDiag] = useState<Diagnostics | null>(null);
    const debug = Boolean(config?.debug || diag?.debug);
    const [voiceSetup, setVoiceSetup] = useState<VoiceSetupStatus | null>(null);
    const [native, setNativeState] = useState<NativeStatus | null>(null);
    const [draftHost, setDraftHost] = useState("127.0.0.1");
    const [draftPort, setDraftPort] = useState("8734");
    const [draftToken, setDraftToken] = useState("");
    const [rexHosts, setRexHosts] = useState<RexHost[]>([]);
    const [pendingSsh, setPendingSsh] = useState<PendingSshTrust | null>(null);
    const [trustingSsh, setTrustingSsh] = useState(false);
    const trustingSshRef = useRef(false);
    const lastSaved = useRef("");
    const inFlightSaveSig = useRef<string | null>(null);
    const editorGen = useRef(0);
    const timers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
    const rootRef = useRef<HTMLDivElement | null>(null);
    const blurTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Decky may deliver one B press through both onCancelButton and
    // onButtonDown; only step back once.
    const lastBackAt = useRef(0);
    // Steam's gamepad focus is a nav-tree pointer, not document.activeElement:
    // .focus() alone can move the DOM focus while the drawn/active node stays
    // behind. These refs hand the nav tree the remembered control. navTargets
    // is keyed exactly like returnFocusKey ("agent:<name>" or a data-nav key).
    const navTargets = useRef<Record<string, { current: any }>>({});
    const navRefFor = (key: string) => {
        let ref = navTargets.current[key];
        if (!ref) {
            ref = { current: null };
            navTargets.current[key] = ref;
        }
        return ref;
    };
    // The Focusable wrapping whichever subpage/detail is mounted. Its first
    // focus stop is the Back row, which is where B must find a live nav node.
    const subpageRef = useRef<any>(null);
    const viewRef = useRef(view);
    viewRef.current = view;
    const editingRef = useRef(editing);
    editingRef.current = editing;
    const sessionsRef = useRef(sessions);
    sessionsRef.current = sessions;
    const editRexLabelRef = useRef(editRexLabel);
    editRexLabelRef.current = editRexLabel;
    const editRexEndpointRef = useRef(editRexEndpoint);
    editRexEndpointRef.current = editRexEndpoint;

    // navRef's handle has TakeFocus(); older builds expose the nav node
    // methods instead. Both move Steam's focus pointer (ring, scroll, action
    // descriptions), which .focus() alone does not.
    const takeFocus = (ref: any): boolean => {
        const handle = ref?.current;
        if (!handle) return false;
        try {
            if (typeof handle.TakeFocus === "function") {
                handle.TakeFocus();
                return true;
            }
            if (typeof handle.BTakeFocus === "function") {
                handle.BTakeFocus(0, GamepadButton.INVALID);
                return true;
            }
            if (typeof handle.Node === "function") {
                handle.Node()?.BTakeFocus?.(0, GamepadButton.INVALID);
                return true;
            }
        } catch (e) {
            clientLogLine(`focus: ${String(e)}`);
        }
        return false;
    };

    // Last resort when a navRef was not forwarded by the component: focus the
    // remembered element and paint Steam's own focus class. A plain div needs
    // a tabindex before the browser will focus it.
    const focusFallback = (key: string): boolean => {
        const root = rootRef.current;
        if (!root) return false;
        const escaped = (name: string) =>
            typeof CSS !== "undefined" && CSS.escape
                ? CSS.escape(name) : name.replace(/["\\]/g, "\\$&");
        let holder: HTMLElement | null = null;
        if (key.startsWith("agent:")) {
            holder = root.querySelector(
                `[data-agent="${escaped(key.slice(6))}"]`) as HTMLElement | null;
            // The row may have been renamed or deleted while its editor was
            // open; land on the list rather than nowhere.
            holder = holder ?? root.querySelector("[data-agent]") as HTMLElement | null;
        } else if (key.startsWith("rex:")) {
            holder = root.querySelector(
                `[data-agent="${escaped(key.slice(4))}"]`) as HTMLElement | null;
            holder = holder ?? root.querySelector("[data-agent]") as HTMLElement | null;
        }
        holder = holder ?? root.querySelector(
            `[data-nav="${escaped(key)}"]`) as HTMLElement | null;
        if (!holder) return false;
        const selector = "[tabindex], [role='button'], button, a, input, select, textarea";
        let target: HTMLElement | null = holder.matches(selector)
            ? holder : holder.querySelector(selector) as HTMLElement | null;
        target = target ?? (holder.firstElementChild as HTMLElement | null) ?? holder;
        if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
        // Steam paints the ring from this class; clear any hand-painted one
        // left on a previous target so entry checks do not see a ghost.
        root.querySelectorAll(".gpfocus").forEach((el) => {
            if (el !== target) el.classList.remove("gpfocus");
        });
        target.focus?.();
        target.classList.add("gpfocus");
        return document.activeElement === target;
    };

    // Prefer the nav-tree move (which draws the ring and updates the action
    // footer); verify it took, and fall back to DOM focus + gpfocus when the
    // component did not forward navRef.
    const focusRef = (ref: any, key: string): string => {
        const handle = ref?.current;
        const moved = takeFocus(ref);
        let held = false;
        try {
            held = !!handle?.BFocusWithin?.() || !!handle?.BHasFocus?.();
        } catch { /* older */ }
        if (held) return "nav";
        if (focusFallback(key)) return "dom";
        return moved ? "sent" : "miss";
    };

    const updatePreview = (session: string | null) => {
        if (previewSession() !== session) {
            clientLogLine(`preview -> ${session ?? "none"}`);
        }
        setLocalPreview(session);
        void setRemotePreview(session).catch(() => {});
    };

    const calibrationScreen = () => {
        const g = (globalThis as any).__cornermanScreen;
        if (g?.width) return g;
        const win = Router?.WindowStore?.GamepadUIMainWindowInstance?.BrowserWindow;
        return {
            width: Number(win?.innerWidth) || Number(window.innerWidth) || 0,
            height: Number(win?.innerHeight) || Number(window.innerHeight) || 0,
            dpr: Number(win?.devicePixelRatio) || window.devicePixelRatio || 1,
        };
    };

    const applyConfig = (next: Config, syncConnectionDrafts = false) => {
        setConfigState(next);
        if (syncConnectionDrafts) {
            setDraftHost(next.host);
            setDraftPort(String(next.port));
            setDraftToken(next.token);
        }
    };

    // Auto-save helpers: appearance/audio sliders settle for ~180 ms before the
    // backend is called, so dragging does not flood the daemon.
    const debounce = (key: string, fn: () => void) => {
        clearTimeout(timers.current[key]);
        timers.current[key] = setTimeout(fn, 180);
    };

    useEffect(() => {
        getConfig().then((c) => {
            const pendingOverlay = getPendingDropdown<string>("overlay");
            const pendingSource = getPendingDropdown<string>("source");
            const pendingTheme = getPendingDropdown<string>("theme");
            const next = { ...c };
            if (pendingOverlay) {
                const [render_w, render_h] = parseResolution(pendingOverlay);
                next.overlay = { render_w, render_h };
            }
            if (pendingSource !== undefined) next.source = pendingSource;
            if (pendingTheme) {
                next.theme = pendingTheme === "light" ? "light" : "dark";
            }
            applyConfig(next, true);
        }).catch((e) => setNote(`backend: ${e}`));
        getSources().then(setSources).catch(() => {});
        getTts().then(setTtsState).catch(() => {});
        getDiagnostics().then(setDiag).catch(() => {});
        let stopped = false;
        const nativeTick = async () => {
            try { setNativeState(await getNativeStatus()); } catch { /* daemon */ }
            if (!stopped) setTimeout(nativeTick, 2000);
        };
        nativeTick();
        const tick = async () => {
            try {
                const [r, v, rh] = await Promise.all([
                    getSessions(),
                    getVoice(),
                    getRexHosts().catch(() => ({ hosts: [] })),
                ]);
                if (!stopped) {
                    setSessions(r.sessions ?? []);
                    setVoice(v);
                    setRexHosts(rh.hosts ?? []);
                    // The daemon owns the take; mirror it so a QAM remount,
                    // or a takeover by another component, cannot lose it.
                    setRecording(
                        v.mode === "recording" || v.mode === "transcribing"
                            ? (v.session ?? null) : null);
                }
            } catch { /* daemon not up */ }
            if (!stopped) setTimeout(tick, 1000);
        };
        tick();
        // Decky can remount the QAM content while the calibration slider is in
        // use. The preview is module-level state, so re-publish it after a
        // remount instead of leaving an empty overlay.
        if (calibrationPreview && previewSession()) {
            updatePreview(previewSession());
        }
        return () => {
            stopped = true;
            navUnmountedAt = Date.now();
            for (const timer of Object.values(timers.current)) clearTimeout(timer);
            if (blurTimer.current) clearTimeout(blurTimer.current);
            // Keep the calibration preview alive across a remount; closing the
            // QAM clears it through the blur/visibility handlers.
            if (!calibrationPreview) updatePreview(null);
        };
    }, []);

    useEffect(() => {
        focusedRef.current = focused;
    }, [focused]);

    // Give focus to the new screen: the subpage/detail claims its Back row on
    // entry, and the main page gives the remembered control back on return.
    // Both go through Steam's nav tree, not just document.activeElement, so the
    // focus ring and the next button press land where the user sees them.
    useEffect(() => {
        if (view !== "main" || editing) {
            const entryKey = editing
                ? (editing.kind === "classic"
                    ? `edit:classic:${editing.original ?? "new"}`
                    : `edit:rex:${editing.originalId ?? "new"}`)
                : `view:${view}`;
            const applyEntry = (pass: number) => {
                const handle = subpageRef.current;
                let inside = false;
                try { inside = !!handle?.BFocusWithin?.(); } catch { /* older */ }
                // A Decky remount of the SAME screen (dropdown closed) must not
                // yank focus off the control the user is on. Only claim entry
                // when nothing in this screen already holds it.
                if (entryFocusedFor === entryKey
                        && (inside || !!rootRef.current?.querySelector(".gpfocus"))) {
                    return;
                }
                const how = focusRef(subpageRef, "back");
                if (how !== "miss") entryFocusedFor = entryKey;
                clientLogLine(`focus: entry ${entryKey} ${how} pass ${pass}`);
            };
            const first = setTimeout(() => applyEntry(1), 50);
            const second = setTimeout(() => applyEntry(2), 250);
            return () => { clearTimeout(first); clearTimeout(second); };
        }
        entryFocusedFor = null;
        const key = returnFocusKey;
        if (!key) return;
        const apply = (pass: number) => {
            const how = focusRef(navTargets.current[key], key);
            if (how !== "miss") returnFocusApplied = true;
            clientLogLine(`focus: return ${key} ${how} pass ${pass}`);
        };
        const holdsFocus = () => {
            const handle = navTargets.current[key]?.current;
            let held = false;
            try {
                held = !!handle?.BFocusWithin?.() || !!handle?.BHasFocus?.();
            } catch { /* older */ }
            return held || !!rootRef.current?.querySelector(".gpfocus");
        };
        // 50 ms is after Steam has mounted the page and resolved its own
        // pointer. The first pass is unconditional: this is the return trip,
        // even if Decky already auto-focused the first row. Later passes only
        // repair focus that fell out again (a Decky remount); once focus is
        // anywhere on the page the user is in charge.
        const first = setTimeout(() => {
            if (Date.now() - returnFocusAt < 1000
                    || !returnFocusApplied || !holdsFocus()) apply(1);
        }, 50);
        const second = setTimeout(() => {
            if (!holdsFocus()) apply(2);
        }, 300);
        return () => { clearTimeout(first); clearTimeout(second); };
    }, [view, editing]);

    const refreshVoiceCapabilities = async () => {
        const [d, t] = await Promise.all([
            getDiagnostics().catch(() => null),
            getTts().catch(() => null),
        ]);
        if (d) setDiag(d);
        if (t) setTtsState(t);
        return [d, t] as const;
    };

    // The mic list goes stale across suspend: PipeWire re-enumerates the
    // device and the old node name disappears until it comes back. Refresh
    // while Audio is open so the picker and the "missing" hint stay honest.
    useEffect(() => {
        if (view !== "audio") return;
        let stopped = false;
        const tick = async () => {
            try {
                const s = await getSources();
                if (!stopped) setSources(s);
            } catch { /* daemon not up */ }
            if (!stopped) setTimeout(tick, 4000);
        };
        tick();
        void refreshVoiceCapabilities();
        void getVoiceSetup().then((st) => {
            if (!stopped) setVoiceSetup(st);
        }).catch(() => {});
        return () => { stopped = true; };
    }, [view]);

    // When voice setup is running in Audio view, poll until it settles.
    useEffect(() => {
        if (view !== "audio" || !voiceSetup?.running) return;
        let stopped = false;
        let timer: ReturnType<typeof setTimeout> | null = null;
        const pollSetup = async () => {
            try {
                const st = await getVoiceSetup();
                if (stopped) return;
                setVoiceSetup(st);
                if (!st.running && st.state === "done") {
                    for (let attempt = 0; attempt < 6; attempt++) {
                        const [d, t] = await refreshVoiceCapabilities();
                        if (stopped) return;
                        if (d?.health?.stt?.available && t?.available) break;
                        if (attempt < 5) {
                            await new Promise((r) => setTimeout(r, 500));
                            if (stopped) return;
                        }
                    }
                    setNote("voice support ready");
                    return;
                }
                if (st.running && !stopped) {
                    timer = setTimeout(() => void pollSetup(), 1000);
                }
            } catch { /* backend unavailable */ }
        };
        timer = setTimeout(() => void pollSetup(), 1000);
        return () => {
            stopped = true;
            if (timer) clearTimeout(timer);
        };
    }, [view, voiceSetup?.running]);

    const agents = config?.agents ?? [];
    const rexSessions = sessions.filter((s) => s.source === "rex");

    const showCalibrationPreview = () => {
        const liveAgent = agents.find((agent) =>
            sessions.find((s) => s.session === agent.session)?.alive);
        if (liveAgent) {
            const session = liveAgent.session;
            const changed = !calibrationPreview || previewSession() !== session;
            calibrationPreview = true;
            if (changed) {
                updatePreview(session);
                setNote(`preview: ${liveAgent.name}`);
            }
            return;
        }
        // No agent is running: spawn a throwaway pty so calibration still has
        // a real terminal to align against. Slider drags fire many changes, so
        // only one spawn request may be in flight at a time.
        calibrationPreview = true;
        if (calibrationPending) return;
        calibrationPending = true;
        void ensureCalibrationSession().then((r) => {
            if (!calibrationPreview) {
                void stopCalibrationSession().catch(() => {});
                return;
            }
            if (!r.session) {
                calibrationPreview = false;
                setNote(r.error ?? "start an agent first");
                return;
            }
            updatePreview(r.session);
            setNote("preview: calibration");
        }).catch((e) => {
            calibrationPreview = false;
            setNote(`preview: ${e}`);
        }).finally(() => {
            calibrationPending = false;
        });
    };
    const hideCalibrationPreview = () => {
        if (!calibrationPreview) return;
        calibrationPreview = false;
        updatePreview(null);
        void stopCalibrationSession().catch(() => {});
    };

    const cancelBlur = () => {
        if (blurTimer.current) {
            clearTimeout(blurTimer.current);
            blurTimer.current = null;
        }
    };
    const clearFocus = () => {
        cancelBlur();
        const wasCalibration = calibrationPreview;
        calibrationPreview = false;
        focusedRef.current = null;
        setFocused(null);
        updatePreview(null);
        if (wasCalibration) void stopCalibrationSession().catch(() => {});
    };
    const scheduleBlur = () => {
        cancelBlur();
        blurTimer.current = setTimeout(() => {
            blurTimer.current = null;
            clearFocus();
        }, 250);
    };
    const focusAgent = (agent: Agent) => {
        // A take belongs to the agent that started it; do not let focus drift
        // to another row until it is sent or discarded.
        if (recording && agent.session !== recording) {
            setNote("finish the current take first");
            return;
        }
        setKeyModifier(false);
        cancelBlur();
        setFocused(agent.name);
        focusedRef.current = agent.name;
        // Re-publish even when `focused` is already this row: a blur clears
        // the preview without necessarily clearing the focused state first,
        // so relying on the state effect alone can leave the overlay empty.
        const live = sessions.find((s) => s.session === agent.session)?.alive;
        if (!calibrationPreview && live) {
            updatePreview(agent.session);
        }
    };
    const blurAgent = (agent: Agent) => {
        setKeyModifier(false);
        if (focusedRef.current !== agent.name) return;
        if (recording && agent.session === recording) return;
        // The preview is transient and must disappear immediately. Keep the
        // focused row for a moment so the action bar below the list can claim
        // focus without vanishing.
        updatePreview(null);
        scheduleBlur();
    };

    const focusRex = (sess: SessionSummary) => {
        if (recording && sess.session !== recording) {
            setNote("finish the current take first");
            return;
        }
        setKeyModifier(false);
        cancelBlur();
        setFocused(sess.session);
        focusedRef.current = sess.session;
        if (!calibrationPreview && sess.alive) {
            updatePreview(sess.session);
        }
    };
    const blurRex = (sess: SessionSummary) => {
        setKeyModifier(false);
        if (focusedRef.current !== sess.session) return;
        if (recording && sess.session === recording) return;
        updatePreview(null);
        scheduleBlur();
    };

    // The preview follows the focused row and its live state. This also clears
    // it when the agent stops, disappears, or the QAM list loses focus.
    useEffect(() => {
        if (calibrationPreview || blurTimer.current) return;
        if (!focused) {
            if (previewSession()) updatePreview(null);
            return;
        }
        const agent = agents.find((a) => a.name === focused);
        const liveAgent = agent
            ? sessions.find((s) => s.session === agent.session)
            : undefined;
        const liveRex = !agent
            ? rexSessions.find((s) => s.session === focused)
            : undefined;
        const next = agent && liveAgent?.alive ? agent.session
            : liveRex?.alive ? liveRex.session : null;
        if (previewSession() !== next) updatePreview(next);
    }, [focused, config?.agents, sessions]);

    // Subpages and the editor own the screen; never leave a preview running
    // behind them (or behind a remount caused by a dropdown). Calibration
    // lives in Appearance now, so that subpage is allowed to keep it.
    useEffect(() => {
        if (calibrationPreview && view === "appearance") return;
        if (calibrationPreview) hideCalibrationPreview();
        if (view === "main" && !editing) return;
        focusedRef.current = null;
        setFocused(null);
        updatePreview(null);
    }, [view, editing]);

    // Gamepad focus is not guaranteed to reach a row's onFocus (Decky builds
    // differ). Poll the focused element as a fallback, and drop the preview as
    // soon as the QAM content is hidden/unmounted or focus leaves the rows.
    useEffect(() => {
        const clear = () => clearFocus();
        const onWindowBlur = () => {
            const tapAt = Number((globalThis as any).__cornermanShieldTapAt) || 0;
            if ((globalThis as any).__cornermanQamNavActive || Date.now() - tapAt < 300) {
                setTimeout(() => {
                    const active = Boolean((globalThis as any).__cornermanQamNavActive)
                        || (typeof document !== "undefined" && document.hasFocus());
                    if (!active) clearFocus();
                }, 100);
                return;
            }
            clearFocus();
        };
        const visibility = () => {
            if (document.visibilityState === "hidden") clear();
        };
        const focusout = (event: FocusEvent) => {
            const target = event.target as HTMLElement | null;
            if (!target?.closest?.("[data-agent]")) return;
            // Wait for the next focus target; moving to another row or the
            // action bar must not close the preview.
            setTimeout(() => {
                const active = document.activeElement as HTMLElement | null;
                if (!active?.closest?.("[data-agent]")) clearFocus();
            }, 0);
        };
        window.addEventListener("blur", onWindowBlur);
        document.addEventListener("visibilitychange", visibility);
        document.addEventListener("focusout", focusout, true);
        return () => {
            window.removeEventListener("blur", onWindowBlur);
            document.removeEventListener("visibilitychange", visibility);
            document.removeEventListener("focusout", focusout, true);
        };
    }, []);

    // Right stick scrolls the previewed terminal. The left stick still moves
    // QAM focus (Steam owns that); we only read the right-stick Y axis while a
    // preview is up. Some Steam builds hide the raw controller API from the
    // QAM, so fall back to the Web Gamepad API and button messages.
    useEffect(() => {
        const g = globalThis as any;
        const Input = g.SteamClient?.Input;
        const stateApi = typeof Input?.RegisterForControllerStateChanges
            === "function";
        const buttonApi = typeof Input?.RegisterForControllerInputMessages
            === "function";
        const analogApi = typeof Input?.RegisterForControllerAnalogInputMessages
            === "function";
        const keysOf = (obj: any) => {
            if (!obj) return [] as string[];
            try {
                return [...new Set([
                    ...Object.keys(obj),
                    ...Object.getOwnPropertyNames(
                        Object.getPrototypeOf(obj) ?? {}),
                ])];
            } catch {
                return Object.keys(obj);
            }
        };
        const regFns = keysOf(Input).filter((k) => /^Register/i.test(k));
        let pads: any[] = [];
        try {
            pads = Array.from(navigator.getGamepads?.() ?? []).filter(Boolean);
        } catch { /* not available */ }
        clientLogLine(`input setup: SteamClient=${!!g.SteamClient}`
            + ` Input=${!!Input} state=${stateApi}`
            + ` buttons=${buttonApi} analog=${analogApi}`
            + ` pads=${pads.length}:`
            + pads.map((p: any) => `${String(p.id).slice(0, 20)}`
                + `/${p.axes?.length}a`).join("|"));
        clientLogLine(`input fns: ${regFns.slice(0, 24).join(",")}`);
        clientLogLine(`input keys: ${keysOf(Input).slice(0, 40).join(",")}`);

        const DEADZONE = 0.18;
        const LINES_PER_SECOND = 55;
        const TICK_MS = 35;
        const MIN_POST_MS = 55;
        const ARROW_ZONE = 0.55;
        const ARROW_FIRST_MS = 260;
        const ARROW_REPEAT_MS = 120;
        const L3_BIT = 1 << 22;
        const R3_BIT = 1 << 26;
        let stickY = 0;
        let changedAt = 0;
        let accumulated = 0;
        let lastTick = performance.now();
        let lastPost = 0;
        let arrowDir: "up" | "down" | null = null;
        let nextArrowAt = 0;
        let lastTickLog = 0;
        let lastRawLog = 0;
        let lastScrollLog = 0;
        let lastAnalogLog = 0;
        let packets = 0;
        let lastButtons = 0;
        let padSeen = false;
        let source = "none";
        const registrations: any[] = [];

        // The daemon reads the physical controller's right stick over evdev:
        // Steam hands plugin JS buttons only. When that reader proves it is
        // receiving events, it owns scrolling, R3 and L3 so we do not double
        // send. Until then the message/gamepad paths below stay as fallback.
        let daemonInput = false;
        let daemonInfo = "?";
        const pollDaemon = () => {
            void inputStatus().then((r: any) => {
                const active = !!r?.active;
                if (active !== daemonInput) {
                    daemonInput = active;
                    clientLogLine(`daemon input ${active ? "active" : "off"}`
                        + ` src=${r?.source ?? "?"} dev=${r?.device ?? ""}`
                        + ` events=${r?.events ?? 0}`);
                }
                daemonInfo = `${r?.source ?? "?"}/${r?.events ?? 0}`
                    + ` y=${Number(r?.y ?? 0).toFixed(2)}`
                    + ` s=${r?.scrolls ?? 0} k=${r?.keys ?? 0}`
                    + `${r?.error ? ` ${r.error}` : ""}`;
                g.__cornermanDaemonActive = active;
                g.__cornermanDaemonInput = daemonInfo;
            }).catch((e) => {
                g.__cornermanDaemonInput = `error: ${e}`;
            });
        };
        pollDaemon();
        const pollTimer = window.setInterval(pollDaemon, 2000);

        const send = (session: string, key: string, from = "") => {
            g.__cornermanKeysSent = (g.__cornermanKeysSent ?? 0) + 1;
            g.__cornermanKeyLast = `${session}:${key}`;
            clientLogLine(`key ${session} ${key}${from ? ` (${from})` : ""}`);
            return sendKey(session, key).then((r: any) => {
                if (r?.ok === false) {
                    clientLogLine(`key failed ${session} ${key}: ${r.error}`);
                }
                return r;
            });
        };
        const sendEnter = (session: string | null, from: string) => {
            if (!session) return;
            const now = performance.now();
            if (now - lastEnterAt.current < 250) return;
            lastEnterAt.current = now;
            void send(session, "enter", from).catch(() => {});
        };
        const handleButtons = (buttons: number, session: string | null,
                               from: string) => {
            const pressed = buttons & ~lastButtons;
            lastButtons = buttons;
            setKeyModifier((buttons & L3_BIT) !== 0);
            // Enter stays on this path: it already works through Steam's
            // button messages, and the daemon deliberately does not send it.
            if (pressed & R3_BIT) sendEnter(session, from);
        };
        const setStick = (value: number) => {
            if (!Number.isFinite(value)) return;
            const raw = Math.abs(value) > 1 ? value / 32768 : value;
            const next = Math.max(-1, Math.min(1, raw));
            if (Math.abs(next) >= DEADZONE) {
                stickY = next;
                changedAt = performance.now();
            } else {
                stickY = 0;
                changedAt = 0;
            }
        };

        const timer = window.setInterval(() => {
            const now = performance.now();
            const dt = Math.min((now - lastTick) / 1000, 0.25);
            lastTick = now;
            const session = previewSession();

            // Web Gamepad fallback. Steam usually remaps the controller, but
            // when the raw API is missing this is the only in-page source.
            if (!stateApi || packets === 0) {
                let pad: any = null;
                try {
                    pad = Array.from(navigator.getGamepads?.() ?? [])
                        .find((p: any) => p?.connected && p.axes?.length >= 4);
                } catch { /* not available */ }
                if (pad) {
                    if (!padSeen) {
                        padSeen = true;
                        source = "pad";
                        clientLogLine(`pad source: ${pad.id} axes=${pad.axes.length}`
                            + ` buttons=${pad.buttons?.length}`
                            + ` mapping=${pad.mapping}`);
                    }
                    setStick(Number(pad.axes[3]));
                    const buttons = (pad.buttons?.[10]?.pressed ? L3_BIT : 0)
                        | (pad.buttons?.[11]?.pressed ? R3_BIT : 0);
                    handleButtons(buttons, session, "pad");
                }
            }

            // A stick that stopped reporting is centred; do not drift forever.
            const y = now - changedAt > 600 ? 0 : stickY;
            if (now - lastTickLog > (session ? 1000 : 5000)) {
                lastTickLog = now;
                clientLogLine(`tick preview=${session ?? "none"}`
                    + ` y=${y.toFixed(2)} mod=${keyModifier.current ? 1 : 0}`
                    + ` src=${source} packets=${packets}`
                    + ` daemon=${daemonInfo}`
                    + ` scrolls=${g.__cornermanScrollSent ?? 0}`);
            }
            if (daemonInput) {
                accumulated = 0;
                arrowDir = null;
                return;
            }
            if (!session) {
                accumulated = 0;
                arrowDir = null;
                return;
            }
            // L3 + right stick = arrow keys (no scroll). First step is
            // immediate, then a short repeat delay while the stick is held.
            if (keyModifier.current) {
                accumulated = 0;
                if (Math.abs(y) < ARROW_ZONE) {
                    arrowDir = null;
                    return;
                }
                const dir = y < 0 ? "up" : "down";
                if (dir !== arrowDir) {
                    arrowDir = dir;
                    nextArrowAt = now + ARROW_FIRST_MS;
                    void send(session, dir).catch(() => {});
                    return;
                }
                if (now < nextArrowAt) return;
                nextArrowAt = now + ARROW_REPEAT_MS;
                void send(session, dir).catch(() => {});
                return;
            }
            arrowDir = null;
            if (Math.abs(y) < DEADZONE) {
                accumulated = 0;
                return;
            }
            // Right stick up is negative Y; scroll up is positive history.
            accumulated += -y * LINES_PER_SECOND
                * Math.pow(Math.abs(y), 0.35) * dt;
            const lines = Math.trunc(accumulated);
            if (!lines || now - lastPost < MIN_POST_MS) return;
            accumulated -= lines;
            lastPost = now;
            g.__cornermanScrollSent = (g.__cornermanScrollSent ?? 0) + 1;
            g.__cornermanScrollLast = `${session}:${lines}`;
            if (now - lastScrollLog > 800) {
                lastScrollLog = now;
                clientLogLine(`scroll ${session} ${lines}`);
            }
            void scrollPreview(session, lines).then((r: any) => {
                if (r?.ok === false) {
                    clientLogLine(`scroll failed ${session}: ${r.error}`);
                }
            }).catch((e) => clientLogLine(`scroll error: ${e}`));
        }, TICK_MS);

        if (stateApi) {
            try {
                registrations.push(Input.RegisterForControllerStateChanges(
                    (changes: any) => {
                        // The API documents an array; accept one packet too.
                        const list = Array.isArray(changes) ? changes : [changes];
                        for (const change of list) {
                            const state = change?.state ?? change;
                            if (!state) continue;
                            packets++;
                            source = "raw";
                            const value = Number(state.sRightStickY);
                            const buttons = Number(state.ulButtons);
                            const hasButtons = Number.isFinite(buttons);
                            setStick(value);
                            if (hasButtons) {
                                handleButtons(buttons, previewSession(), "raw");
                            }
                            g.__cornermanStick = `y=${stickY.toFixed(2)}`
                                + ` btn=0x${(hasButtons ? buttons : 0).toString(16)}`
                                + ` l3=${keyModifier.current ? 1 : 0}`;
                            const rawNow = performance.now();
                            if (rawNow - lastRawLog > 200) {
                                lastRawLog = rawNow;
                                clientLogLine(`raw y=${stickY.toFixed(3)}`
                                    + ` btn=0x${(hasButtons ? buttons : 0).toString(16)}`
                                    + ` preview=${previewSession() ?? "none"}`);
                            }
                        }
                    }));
                g.__cornermanInput = "registered";
                clientLogLine("input registered");
            } catch (e) {
                g.__cornermanInput = `error: ${String(e)}`;
                clientLogLine(`input error: ${String(e)}`);
            }
        } else if (buttonApi) {
            try {
                registrations.push(Input.RegisterForControllerInputMessages(
                    (a: any, b: any, c: any) => {
                        const raw = Array.isArray(a) ? a[0] : a;
                        const msg = (raw && typeof raw === "object") ? raw : null;
                        const index = msg
                            ? (msg.nControllerIndex ?? msg.unControllerIndex)
                            : raw;
                        const button = msg
                            ? (msg.gamepadButton ?? msg.nButton
                                ?? msg.eButton ?? msg.button) : b;
                        const pressed = msg
                            ? !!(msg.pressed ?? msg.bPressed
                                ?? msg.isButtonPressed) : !!c;
                        clientLogLine(`btn idx=${index} button=${button}`
                            + ` pressed=${pressed}`);
                        if (button === 25) setKeyModifier(pressed);
                        else if (button === 41 && pressed) {
                            sendEnter(previewSession(), "msg");
                        }
                    }));
                g.__cornermanInput = "button messages";
                clientLogLine("input registered (button messages)");
            } catch (e) {
                clientLogLine(`button messages error: ${String(e)}`);
            }
        } else {
            g.__cornermanInput = "no controller API";
            clientLogLine("input: no controller API; relying on gamepad/DOM");
        }
        if (analogApi) {
            try {
                registrations.push(Input.RegisterForControllerAnalogInputMessages(
                    (msgs: any) => {
                        if (performance.now() - lastAnalogLog < 250) return;
                        lastAnalogLog = performance.now();
                        let text = "";
                        try { text = JSON.stringify(msgs); }
                        catch { text = String(msgs); }
                        clientLogLine(`analog ${text.slice(0, 400)}`);
                    }));
            } catch (e) {
                clientLogLine(`analog registration error: ${String(e)}`);
            }
        }

        return () => {
            window.clearInterval(timer);
            window.clearInterval(pollTimer);
            for (const reg of registrations) {
                reg?.unregister?.();
                reg?.Unregister?.();
            }
        };
    }, []);

    // Decky's focus system also emits gamepad DOM events. Use them as a fallback
// for R3/L3 in case a Steam build does not deliver raw controller packets to
// the QAM context. The raw handler above is the primary path; Enter is
// de-duplicated so both firing is harmless.
    useEffect(() => {
        const buttonOf = (event: any) =>
            event?.detail?.button ?? event?.button;
        const onDown = (event: any) => {
            const button = buttonOf(event);
            const session = previewSession();
            if (!session) return;
            if (button === GamepadButton.LSTICK_CLICK) {
                setKeyModifier(true);
                clientLogLine("modifier on (dom)");
                return;
            }
            if ((globalThis as any).__cornermanDaemonActive) return;
            if (button === GamepadButton.RSTICK_CLICK) {
                const now = performance.now();
                if (now - lastEnterAt.current < 250) return;
                lastEnterAt.current = now;
                clientLogLine(`key ${session} enter (dom)`);
                void sendKey(session, "enter").then((r: any) => {
                    if (r?.ok === false) {
                        clientLogLine(`key failed (dom): ${r.error}`);
                    }
                }).catch((e) => clientLogLine(`key error (dom): ${e}`));
            }
        };
        const onUp = (event: any) => {
            if (buttonOf(event) === GamepadButton.LSTICK_CLICK) {
                setKeyModifier(false);
                clientLogLine("modifier off (dom)");
            }
        };
        document.addEventListener("gamepadbuttondown", onDown, true);
        document.addEventListener("gamepadbuttonup", onUp, true);
        return () => {
            document.removeEventListener("gamepadbuttondown", onDown, true);
            document.removeEventListener("gamepadbuttonup", onUp, true);
        };
    }, []);

    // Mouse/trackpad wheel anywhere over the console (or the QAM) does the same
    // thing while a preview is open. Capture non-passively so the QAM list
    // itself does not scroll under the user.
    useEffect(() => {
        let lastWheelLog = 0;
        const onWheel = (event: WheelEvent) => {
            const session = previewSession();
            const now = performance.now();
            if (now - lastWheelLog > 250) {
                lastWheelLog = now;
                clientLogLine(`wheel preview=${session ?? "none"} dy=${event.deltaY}`);
            }
            if (!session || !event.deltaY) return;
            // Trackpads emit many tiny deltas; always move at least one line.
            const lines = Math.trunc(event.deltaY / 30) || Math.sign(event.deltaY);
            event.preventDefault();
            event.stopPropagation();
            void scrollPreview(session, -lines).then((r: any) => {
                if (r?.ok === false) {
                    clientLogLine(`wheel scroll failed ${session}: ${r.error}`);
                }
            }).catch((e) => clientLogLine(`wheel scroll error: ${e}`));
        };
        document.addEventListener("wheel", onWheel,
                                  { passive: false, capture: true });
        return () => document.removeEventListener("wheel", onWheel, true);
    }, []);

    // Record focus/gamepad events for Diagnostics only when CORNERMAN_DEBUG=1.
    useEffect(() => {
        debugLogging = debug;
        if (!debug) {
            setDebugEvents([]);
            return () => { debugLogging = false; };
        }
        const describe = (event: Event) => {
            const el = event.target as HTMLElement | null;
            const row = el?.closest?.("[data-agent]") as HTMLElement | null;
            const active = document.activeElement as HTMLElement | null;
            const activeRow = active?.closest?.("[data-agent]") as HTMLElement | null;
            const label = row?.dataset.agent ?? "";
            const activeLabel = activeRow?.dataset.agent ?? active?.tagName ?? "?";
            const button = (event as any)?.detail?.button;
            return `${event.type}:${el?.tagName ?? "?"}`
                + `${label ? `[${label}]` : ""} active=${activeLabel}`
                + `${button != null ? ` btn=${button}` : ""}`;
        };
        const types = ["focusin", "focusout", "gamepadfocus", "gamepadblur",
                       "gamepadbuttondown", "gamepadbuttonup", "keydown",
                       "pointerdown"];
        const handlers = types.map((type) => {
            const handler = (event: Event) => {
                if (type === "keydown") {
                    const key = (event as KeyboardEvent).key;
                    if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
                          "Enter", "Escape"].includes(key)) return;
                }
                const line = describe(event);
                setDebugEvents((prev) => [...prev.slice(-4), line]);
            };
            document.addEventListener(type, handler, true);
            return [type, handler] as const;
        });
        return () => {
            debugLogging = false;
            for (const [type, handler] of handlers) {
                document.removeEventListener(type, handler, true);
            }
        };
    }, [debug]);

    // Only use the poll to notice that the QAM content itself is gone. Do NOT
    // infer agent focus from document.activeElement: Decky keeps the last row
    // as activeElement after gamepad focus has visually moved to Settings,
    // which used to re-open the preview every 300 ms.
    useEffect(() => {
        const timer = setInterval(() => {
            const root = rootRef.current;
            if (!root) return;
            const visible = root.isConnected
                && root.getClientRects().length > 0
                && (typeof root.checkVisibility === "function"
                    ? root.checkVisibility() : true);
            const qamFlag = (globalThis as any).__cornermanQam;
            noteQamFocusForDropdown(qamFlag !== false);
            const docHidden = typeof document !== "undefined"
                && (document.visibilityState === "hidden" || !visible);
            const hidden = docHidden || qamFlag === false;
            if (hidden) {
                clearFocus();
                // A closed QAM is not a remount: the next open starts fresh,
                // unless a Steam dropdown popup temporarily owns focus.
                if (docHidden || !isDropdownGuardActive()) {
                    clearDropdownGuard();
                    resetNavigation();
                    editorGen.current += 1;
                    inFlightSaveSig.current = null;
                    setViewState("main");
                    setEditingState(null);
                }
            }
        }, 300);
        return () => clearInterval(timer);
    }, []);

    const flushAgentSave = async () => {
        if (!editing || editing.kind !== "classic") return;
        const name = editName.trim();
        if (!name) return;
        const original = editing.original;
        const cmd = editCommand;
        const cwd = editCwd;
        const signature = JSON.stringify([original, name, cmd, cwd]);
        if (signature === lastSaved.current || signature === inFlightSaveSig.current) return;
        inFlightSaveSig.current = signature;
        try {
            const r = original
                ? await updateAgent(original, name, cmd, cwd)
                : await saveAgent(name, cmd || "bash", cwd);
            if (r.ok === false) {
                setNote(`save: ${r.error ?? "save failed"}`);
                return;
            }
            lastSaved.current = JSON.stringify([name, name, cmd, cwd]);
            applyConfig(r);
        } catch (e) {
            setNote(`save: ${e}`);
        } finally {
            if (inFlightSaveSig.current === signature) {
                inFlightSaveSig.current = null;
            }
        }
    };

    const closeEditing = () => {
        editorGen.current += 1;
        inFlightSaveSig.current = null;
        setEditing(null);
        setPendingSsh(null);
        lastEditDraft = {
            name: "", command: "", cwd: "",
            rexLabel: "", rexEndpoint: "",
        };
    };

    const goBack = () => {
        setKeyModifier(false);
        setPendingSsh(null);
        updatePreview(null);
        focusedRef.current = null;
        setFocused(null);
        if (editing) {
            returnFocusAt = Date.now();
            void flushAgentSave();
            closeEditing();
            setNote("");
            return;
        }
        if (view !== "main") {
            returnFocusAt = Date.now();
            setView("main");
        }
    };
    // B is normally the QAM's close button. On a subpage/detail it must step
    // back instead; both handlers are present because Decky builds differ in
    // whether they deliver onCancelButton or only onButtonDown. Decky's own
    // PluginView also has an onCancelButton (close the plugin) on an ancestor,
    // so both paths must consume the event instead of letting it bubble.
    const back = (event?: any) => {
        const now = Date.now();
        if (now - lastBackAt.current < 250) return true;
        lastBackAt.current = now;
        event?.preventDefault?.();
        event?.stopPropagation?.();
        goBack();
        return true;
    };
    const cancelProps = {
        onCancelButton: (event: any) => back(event),
        onButtonDown: (event: any) => {
            const button = event?.detail?.button ?? event?.button;
            if (button !== GamepadButton.CANCEL) return false;
            return back(event);
        },
    };
    const backLatest = useRef(back);
    backLatest.current = back;
    // The wrapper handlers above only see B when the focused nav node is inside
    // the wrapper. A view switch can leave Steam's pointer on a node whose
    // element was just unmounted; B then misses us and reaches Decky's
    // PluginView, which closes the whole plugin. Catch it in the capture phase
    // while a subpage/detail is showing, and only when B was aimed at our
    // content (a dropdown's menu is a separate nav tree, with its own target).
    useEffect(() => {
        const isText = (el: HTMLElement | null) => !!el && (el.tagName === "INPUT"
            || el.tagName === "TEXTAREA" || el.isContentEditable);
        const onButton = (event: any) => {
            if (event?.detail?.button !== GamepadButton.CANCEL) return;
            if (!editingRef.current && viewRef.current === "main") {
                // B on the main page exits Cornerman (Decky handles the
                // close). Drop the navigation memory before we unmount, so
                // the next open cannot focus the subpage control that was
                // last visited.
                clearDropdownGuard();
                resetNavigation();
                return;
            }
            const root = rootRef.current;
            const target = event.target as HTMLElement | null;
            if (!root || !target || !root.contains(target)) return;
            if (isText(target)
                    || isText(document.activeElement as HTMLElement | null)) return;
            if (document.querySelector(".virtualkeyboard")) return;
            backLatest.current(event);
        };
        document.addEventListener("vgp_onbuttondown", onButton, true);
        return () => document.removeEventListener("vgp_onbuttondown", onButton, true);
    }, []);

    const markSession = (session: string, alive: boolean) => {
        setSessions((prev) => {
            const found = prev.find((s) => s.session === session);
            if (!found) {
                return alive ? [...prev, {
                    session, alive: true, exit: null, records: 0, worst: null,
                }] : prev;
            }
            return prev.map((s) => s.session === session
                ? { ...s, alive, ...(alive ? {} : { worst: null }) } : s);
        });
    };

    const reportVoiceFailure = (r: VoiceResult) => {
        const raw = (r.error ?? "").trim();
        const isSttMissing = r.code === "stt_missing" || /stt.*not installed/i.test(raw);
        const cleaned = raw.replace(/^\d{3}:\s*/, "");
        const msg = isSttMissing
            ? "Voice input needs STT — open Settings → Audio to install voice support"
            : (cleaned || "voice failed");
        setNote(isSttMissing ? msg : `voice: ${msg}`);
        toaster?.toast?.({ title: "Cornerman", body: msg });
    };

    const activate = async (agent: Agent) => {
        try {
            const live = sessionsRef.current.find((s) => s.session === agent.session);
            if (!live?.alive) {
                setPendingSsh(null);
                setNote(`starting ${agent.name}…`);
                const r = await startAgent(agent.name);
                if (r.ok === false) {
                    if (r.unknown_host) {
                        const host = r.unknown_host;
                        setPendingSsh({
                            scope: "main",
                            host,
                            actionLabel: "Trust & start",
                            retry: () => activate(agent),
                        });
                        setNote(`verify SSH key for ${host.host}`);
                        return;
                    }
                    setNote(`${agent.name}: ${r.error}`);
                    return;
                }
                markSession(agent.session, true);
                setFocused(agent.name);
                focusedRef.current = agent.name;
                updatePreview(agent.session);
                if (!r.already) {
                    setNote(`${agent.name} started`);
                    return;
                }
            }
            if (recording) {
                if (recording === agent.session) {
                    const r = await pttStop(agent.session);
                    setRecording(null);
                    setNote(r.ok === false ? r.error ?? "voice failed"
                        : r.reason ? `voice: ${r.reason}`
                        : `sent: ${r.sent ?? r.text ?? ""}`);
                } else {
                    setNote("finish the current take first");
                }
                return;
            }
            const r = await pttStart(config?.source ?? "", agent.session);
            if (r.ok === false) {
                reportVoiceFailure(r);
                return;
            }
            setRecording(agent.session);
            setNote(`talking to ${agent.name}`);
        } catch (e) {
            setNote(`${agent.name}: ${e}`);
        }
    };

    const stopAgentNow = async (agent: Agent) => {
        try {
            const r = await stopAgent(agent.name);
            if (r.ok === false) {
                setNote(r.error ?? "stop failed");
                return;
            }
            setNote(`${agent.name} stopped`);
            markSession(agent.session, false);
            if (recording === agent.session) setRecording(null);
            if (focusedRef.current === agent.name) {
                focusedRef.current = null;
                setFocused(null);
                updatePreview(null);
            }
            toaster?.toast?.({ title: "Cornerman", body: `${agent.name} stopped` });
        } catch (e) {
            setNote(`stop failed: ${e}`);
        }
    };

    const activateRex = async (sess: SessionSummary) => {
        const label = sess.label || sess.session;
        try {
            if (recording) {
                if (recording === sess.session) {
                    const r = await pttStop(sess.session);
                    setRecording(null);
                    setNote(r.ok === false ? r.error ?? "voice failed"
                        : r.reason ? `voice: ${r.reason}`
                        : `sent: ${r.sent ?? r.text ?? ""}`);
                } else {
                    setNote("finish the current take first");
                }
                return;
            }
            const r = await pttStart(config?.source ?? "", sess.session);
            if (r.ok === false) {
                reportVoiceFailure(r);
                return;
            }
            setRecording(sess.session);
            setNote(`talking to ${label}`);
        } catch (e) {
            setNote(`${label}: ${e}`);
        }
    };

    const stopRexNow = async (sess: SessionSummary) => {
        const label = sess.label || sess.session;
        try {
            const r = await stopSession(sess.session);
            if (r.ok === false) {
                setNote(r.error ?? "stop failed");
                return;
            }
            setNote(`${label} closed`);
            markSession(sess.session, false);
            if (recording === sess.session) setRecording(null);
            if (focusedRef.current === sess.session) {
                focusedRef.current = null;
                setFocused(null);
                updatePreview(null);
            }
        } catch (e) {
            setNote(`stop failed: ${e}`);
        }
    };

    const openAgent = (agent: Agent) => {
        editorGen.current += 1;
        inFlightSaveSig.current = null;
        returnFocusKey = `agent:${agent.name}`;
        returnFocusApplied = false;
        setEditing({ kind: "classic", original: agent.name });
        setEditName(agent.name);
        setEditCommand(agent.command);
        setEditCwd(agent.cwd);
        lastSaved.current = JSON.stringify([agent.name, agent.name,
                                             agent.command, agent.cwd]);
        setNote("");
    };

    const openRexHost = (host: RexHost, focusKey?: string) => {
        editorGen.current += 1;
        inFlightSaveSig.current = null;
        returnFocusKey = focusKey ?? `rex-host:${host.id}`;
        returnFocusApplied = false;
        setEditing({ kind: "rex", originalId: host.id });
        setEditRexLabel(host.label);
        setEditRexEndpoint(host.endpoint);
        setNote("");
    };

    const newAgent = () => {
        editorGen.current += 1;
        inFlightSaveSig.current = null;
        returnFocusKey = "new-agent";
        returnFocusApplied = false;
        setEditing({ kind: "classic", original: null });
        setEditName("");
        setEditCommand("");
        setEditCwd("");
        setEditRexLabel("");
        setEditRexEndpoint("");
        lastSaved.current = "";
        setNote("");
    };

    // Classic agent edits auto-save after a short idle. A new agent is only
    // saved once it has a name.
    useEffect(() => {
        if (!editing || editing.kind !== "classic") return;
        const name = editName.trim();
        if (!name) return;
        const original = editing.original;
        const cmd = editCommand;
        const cwd = editCwd;
        const signature = JSON.stringify([original, name, cmd, cwd]);
        if (signature === lastSaved.current || signature === inFlightSaveSig.current) return;
        const gen = editorGen.current;
        const timer = setTimeout(async () => {
            if (editorGen.current !== gen) return;
            inFlightSaveSig.current = signature;
            try {
                const r = original
                    ? await updateAgent(original, name, cmd, cwd)
                    : await saveAgent(name, cmd || "bash", cwd);
                if (r.ok === false) {
                    setNote(`save: ${r.error}`);
                    return;
                }
                lastSaved.current = JSON.stringify([name, name, cmd, cwd]);
                applyConfig(r);
                if (editorGen.current !== gen) return;
                setEditing({ kind: "classic", original: name });
                setNote("saved");
            } catch (e) {
                setNote(`save: ${e}`);
            } finally {
                if (inFlightSaveSig.current === signature) {
                    inFlightSaveSig.current = null;
                }
            }
        }, 400);
        return () => clearTimeout(timer);
    }, [editing, editName, editCommand, editCwd]);

    const deleteEditing = async () => {
        if (!editing || editing.kind !== "classic" || !editing.original) return;
        const original = editing.original;
        try {
            const agent = agents.find((a) => a.name === original);
            if (agent) {
                await stopAgent(agent.name);
                markSession(agent.session, false);
            }
            const r = await deleteAgent(original);
            if (r.ok === false) {
                setNote(r.error ?? "delete failed");
                return;
            }
            applyConfig(r);
            closeEditing();
            setNote("deleted");
            toaster?.toast?.({ title: "Cornerman", body: `${original} deleted` });
        } catch (e) {
            setNote(`delete failed: ${e}`);
        }
    };

    const duplicateEditing = async () => {
        if (!editing || editing.kind !== "classic" || !editing.original) return;
        try {
            const r = await duplicateAgent(editing.original);
            if (r.ok === false) {
                setNote(r.error ?? "duplicate failed");
                return;
            }
            applyConfig(r);
            setNote("duplicated");
        } catch (e) {
            setNote(`duplicate failed: ${e}`);
        }
    };

    const runTestRex = async () => {
        setPendingSsh(null);
        setNote("testing Rex server…");
        try {
            const r = await testRexHost(editRexEndpointRef.current);
            if (!r.ok && r.unknown_host) {
                const host = r.unknown_host;
                setPendingSsh({
                    scope: "rex",
                    host,
                    actionLabel: "Trust & test",
                    retry: runTestRex,
                });
                setNote(`verify SSH key for ${host.host}`);
                return;
            }
            setNote(r.ok
                ? `rex ${r.version ?? "?"} (${r.sessions ?? 0} sessions)`
                : `rex: ${r.error}`);
        } catch (e) {
            setNote(`rex: ${e}`);
        }
    };

    const saveEditingRex = async () => {
        const curEditing = editingRef.current;
        if (!curEditing || curEditing.kind !== "rex") return;
        const isNew = !curEditing.originalId;
        const label = editRexLabelRef.current;
        const endpoint = editRexEndpointRef.current;
        setPendingSsh(null);
        try {
            const r = await saveRexHost(
                label, endpoint, curEditing.originalId ?? "");
            if (r.ok === false) {
                if (r.unknown_host) {
                    const host = r.unknown_host;
                    setPendingSsh({
                        scope: "rex",
                        host,
                        actionLabel: isNew ? "Trust & add" : "Trust & save",
                        retry: saveEditingRex,
                    });
                    setNote(`verify SSH key for ${host.host}`);
                    return;
                }
                setNote(`rex: ${r.error}`);
                return;
            }
            applyConfig(r);
            void getRexHosts().then((res) => setRexHosts(res.hosts ?? []))
                .catch(() => {});
            const savedLabel = r.host?.label ?? label.trim();
            if (isNew) {
                returnFocusAt = Date.now();
                closeEditing();
                setNote(`added ${savedLabel}`);
            } else {
                setNote("saved");
            }
        } catch (e) {
            setNote(`rex: ${e}`);
        }
    };

    const deleteEditingRex = async () => {
        if (!editing || editing.kind !== "rex" || !editing.originalId) return;
        const hostId = editing.originalId;
        const host = rexHosts.find((h) => h.id === hostId);
        const label = host?.label ?? editRexLabel.trim() ?? hostId;
        try {
            const r = await deleteRexHost(hostId);
            if (r.ok === false) {
                setNote(`rex: ${r.error}`);
                return;
            }
            applyConfig(r);
            setRexHosts((prev) => prev.filter((x) => x.id !== hostId));
            setSessions((prev) => prev.filter((s) => s.host_id !== hostId));
            returnFocusAt = Date.now();
            closeEditing();
            setNote(`removed ${label}`);
            toaster?.toast?.({ title: "Cornerman", body: `${label} removed` });
        } catch (e) {
            setNote(`rex: ${e}`);
        }
    };

    const changeOverlay = (next: OverlayConfig, immediate = false) => {
        if (!config) return;
        const prevOverlay = config.overlay;
        setConfigState({ ...config, overlay: next });
        const save = () => {
            void setOverlay(next.render_w, next.render_h).then((c) => {
                if (c.overlay) setConfigState((old) => old ? { ...old, overlay: c.overlay } : old);
                setNote("appearance saved");
            }).catch((e) => {
                setConfigState((old) => old ? { ...old, overlay: prevOverlay } : old);
                setNote(`appearance: ${e}`);
            }).finally(() => clearPendingDropdown("overlay"));
        };
        // Dropdown selections remount the QAM in some Decky builds; persist
        // them before that happens. Sliders can settle first.
        if (immediate) {
            clearTimeout(timers.current.overlay);
            save();
        } else {
            debounce("overlay", save);
        }
    };

    const changeOpacity = (value: number) => {
        if (!config) return;
        const prevOpacity = config.native_opacity;
        setConfigState({ ...config, native_opacity: value });
        debounce("opacity", () => {
            void setNativeOpacity(value).then((c) => {
                setConfigState((old) => old ? { ...old, native_opacity: c.native_opacity } : old);
                setNote("appearance saved");
            }).catch((e) => {
                setConfigState((old) => old ? { ...old, native_opacity: prevOpacity } : old);
                setNote(`appearance: ${e}`);
            });
        });
    };

    const changeVolume = (value: number) => {
        if (!config) return;
        const prevVolume = config.tts_volume;
        setConfigState({ ...config, tts_volume: value });
        debounce("volume", () => {
            void setTtsVolume(value).then((c) => {
                setConfigState((old) => old ? { ...old, tts_volume: c.tts_volume } : old);
                setNote("volume saved");
            }).catch((e) => {
                setConfigState((old) => old ? { ...old, tts_volume: prevVolume } : old);
                setNote(`volume: ${e}`);
            });
        });
    };

    const overlay = config?.overlay;
    const audio = (
        <Focusable {...cancelProps} data-nav="back"
                   {...({ navRef: subpageRef } as any)}>
            <Back onClick={goBack} />
            <PanelSection title="Microphone">
                <PanelSectionRow>
                    <QamDropdown
                        menuLabel="Microphone"
                        persistKey="source"
                        rgOptions={[
                            { label: `system default${sources?.default_label
                                ? ` (${sources.default_label})` : ""}`, data: "" },
                            ...(sources?.sources ?? [])
                                .filter((s: any) => !s.monitor)
                                .map((s: any) => ({
                                    label: s.label || s.name, data: s.name,
                                })),
                        ]}
                        selectedOption={config?.source ?? ""}
                        onChange={(o) => {
                            const source = String(o.data ?? "");
                            void setSource(source).then((c) => {
                                applyConfig(c);
                                setNote("microphone saved");
                            }).catch((e) => {
                                setNote(`microphone: ${e}`);
                            }).finally(() => clearPendingDropdown("source"));
                        }}
                    />
                </PanelSectionRow>
                {sources?.sources?.length === 0 ? (
                    <PanelSectionRow><div style={hint}>
                        no microphone list (pactl missing or daemon down)
                    </div></PanelSectionRow>
                ) : null}
                {config?.source && sources?.sources?.length
                    && !sources.sources.some((s: any) => s.name === config.source) ? (
                    <PanelSectionRow><div style={hint}>
                        saved mic is missing (sleep or unplug) — PTT falls back to
                        the system default until it returns
                    </div></PanelSectionRow>
                ) : null}
                {isEcho(config?.source ?? "", sources) ? (
                    <PanelSectionRow><div style={hint}>
                        mic and speakers are the same device — use headphones to avoid echo
                    </div></PanelSectionRow>
                ) : null}
            </PanelSection>
            <PanelSection title="Voice">
                <PanelSectionRow>
                    <ToggleField
                        label="Speak blocked/error"
                        checked={!!tts?.enabled}
                        onChange={(v) => {
                            void setTts(v).then((r) => {
                                if (r.error) setNote(`tts: ${r.error}`);
                                else setTtsState({ ...(tts ?? {} as TtsStatus),
                                                   enabled: v });
                            }).catch((e) => setNote(`tts: ${e}`));
                        }}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <SliderField
                        label="TTS volume"
                        value={config?.tts_volume ?? 80}
                        min={0}
                        max={100}
                        step={1}
                        valueSuffix="%"
                        onChange={changeVolume}
                    />
                </PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" onClick={() => {
                        void testTts("Cornerman voice test").then((r) => {
                            setNote(r.ok === false ? r.error ?? "test failed"
                                : `test voice (${r.engine ?? "?"}, ${r.volume ?? "?"}%)`);
                        }).catch((e) => setNote(`tts: ${e}`));
                    }}>Test voice</ButtonItem>
                </PanelSectionRow>
                <PanelSectionRow>
                    <div style={hint}>
                        engine: {tts?.engine ?? "not found"} · volume {config?.tts_volume ?? 80}%
                    </div>
                </PanelSectionRow>
                <PanelSectionRow>
                    <div style={hint}>
                        STT: {diag?.health?.stt
                            ? `${diag.health.stt.model} · ${diag.health.stt.available
                                ? "ready" : "not installed"}`
                            : "unknown"}
                    </div>
                </PanelSectionRow>
                {(() => {
                    const voiceLoaded = diag !== null && tts !== null;
                    const voiceMissing = voiceLoaded && (!diag?.health?.stt?.available || !tts?.available);
                    return (voiceMissing || voiceSetup?.running || voiceSetup?.state === "error") ? (
                    <>
                        <PanelSectionRow>
                            <ButtonItem
                                layout="below"
                                disabled={Boolean(voiceSetup?.running)}
                                onClick={() => {
                                    void installVoice().then((st) => {
                                        setVoiceSetup(st);
                                        if (st.ok === false && st.error) {
                                            setNote(`voice setup: ${st.error}`);
                                        }
                                    }).catch((e) => setNote(`voice setup: ${e}`));
                                }}
                            >
                                {voiceSetup?.running
                                    ? "Installing voice support…"
                                    : "Install voice support"}
                            </ButtonItem>
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <div style={hint}>
                                {voiceSetup?.running
                                    ? (voiceSetup.step || "installing…")
                                    : voiceSetup?.state === "error"
                                        ? (voiceSetup.error || "setup failed")
                                        : "installs faster-whisper + Piper into ~/.local/venvs/cornerman (~250 MB)"}
                            </div>
                        </PanelSectionRow>
                    </>
                ) : null;
                })()}
            </PanelSection>
        </Focusable>
    );

    const appearance = (
        <Focusable {...cancelProps} data-nav="back"
                   {...({ navRef: subpageRef } as any)}>
            <Back onClick={goBack} />
            {overlay ? (
                <>
                    <PanelSection title="Appearance">
                        <PanelSectionRow>
                            <QamDropdown
                                menuLabel="Render resolution"
                                persistKey="overlay"
                                rgOptions={RESOLUTIONS}
                                selectedOption={resolution(overlay)}
                                onChange={(o) => {
                                    const [rw, rh] = parseResolution(o.data);
                                    changeOverlay({ ...overlay, render_w: rw, render_h: rh }, true);
                                }}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <SliderField
                                label="Overlay opacity (native)"
                                value={config?.native_opacity ?? 0.82}
                                min={0}
                                max={1}
                                step={0.02}
                                onChange={changeOpacity}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <QamDropdown
                                menuLabel="Terminal theme"
                                persistKey="theme"
                                rgOptions={[
                                    { label: "Dark (default)", data: "dark" },
                                    { label: "Light", data: "light" },
                                ]}
                                selectedOption={config?.theme ?? "dark"}
                                onChange={(o) => {
                                    const theme = String(o.data ?? "dark");
                                    void setTerminalTheme(theme).then((c) => {
                                        applyConfig(c);
                                        setNote(theme === "light"
                                            ? "light scheme for new agents"
                                            : "dark scheme for new agents");
                                    }).catch((e) => {
                                        setNote(`theme: ${e}`);
                                    }).finally(() => clearPendingDropdown("theme"));
                                }}
                            />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <div style={hint}>
                                the preview fills the space left of the QAM; render resolution
                                is the internal image, upscaled to that space. Its aspect is
                                locked and the pty never reflows. Opacity 0 leaves text only.
                                Terminal theme is what new agents are told their terminal is;
                                restart a running agent to repaint it. The preview chrome
                                stays dark.
                            </div>
                        </PanelSectionRow>
                    </PanelSection>
                    <PanelSection title="QAM width">
                <PanelSectionRow><div style={hint}>
                    {(() => {
                        const screen = calibrationScreen();
                        const key = screen
                            ? `${Math.round(screen.width)}x${Math.round(screen.height)}@${screen.dpr}`
                            : "";
                        const manual = config?.qam_widths?.[key] ?? 0;
                        const auto = Number(
                            (globalThis as any).__cornermanQamWidthAuto) || 0;
                        return `screen ${key || "?"} · auto ${auto || "?"}px`
                            + ` · manual ${manual || "auto"}`;
                    })()}
                </div></PanelSectionRow>
                <PanelSectionRow>
                    <div style={{ width: "100%" }} onFocus={showCalibrationPreview}>
                        <SliderField
                            label="QAM width (this screen)"
                            value={(() => {
                                const screen = calibrationScreen();
                                const key = screen
                                    ? `${Math.round(screen.width)}x${Math.round(screen.height)}@${screen.dpr}`
                                    : "";
                                return config?.qam_widths?.[key]
                                    ?? (Number((globalThis as any).__cornermanQamWidthAuto) || 330);
                            })()}
                            min={80}
                            max={600}
                            step={1}
                            valueSuffix="px"
                            onChange={(v) => {
                                if (!config) return;
                                const screen = calibrationScreen();
                                const key = screen
                                    ? `${Math.round(screen.width)}x${Math.round(screen.height)}@${screen.dpr}`
                                    : "";
                                if (!key) return;
                                showCalibrationPreview();
                                setConfigState({
                                    ...config,
                                    qam_widths: {
                                        ...(config.qam_widths || {}), [key]: v,
                                    },
                                });
                                debounce("qam_width", () => {
                                    void setQamWidth(key, v).then((c) => {
                                        setConfigState(c);
                                        setNote("QAM width saved");
                                    });
                                });
                            }}
                        />
                    </div>
                </PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" onClick={() => {
                        if (!config) return;
                        const screen = calibrationScreen();
                        const key = screen
                            ? `${Math.round(screen.width)}x${Math.round(screen.height)}@${screen.dpr}`
                            : "";
                        if (!key) return;
                        const widths = { ...(config.qam_widths || {}) };
                        delete widths[key];
                        setConfigState({ ...config, qam_widths: widths });
                        void setQamWidth(key, 0).then((c) => {
                            setConfigState(c);
                            setNote("QAM width auto");
                        }).catch((e) => setNote(`QAM width: ${e}`));
                    }}>Auto QAM width</ButtonItem>
                </PanelSectionRow>
                <PanelSectionRow><div style={hint}>
                    the preview appears while you adjust; saved per screen/dpr
                </div></PanelSectionRow>
            </PanelSection>
                </>
            ) : (
                <PanelSection title="Appearance">
                    <PanelSectionRow><div style={hint}>loading…</div></PanelSectionRow>
                </PanelSection>
            )}
        </Focusable>
    );

    // Diagnostics and the Test agent are development tools. `CORNERMAN_DEBUG=1`
    // in the plugin environment makes them visible; a normal install only sees
    // Agents, Audio, Appearance, the native renderer, and Connection.
    const debugText = () => {
        const g = globalThis as any;
        return [
            `build ${BUILD}`,
            `version ${diag?.health?.version ?? diag?.health_error ?? "?"}`,
            `input ${String(g.__cornermanInput ?? "?")}`,
            `stick ${String(g.__cornermanStick ?? "?")}`,
            `daemon ${String(g.__cornermanDaemonInput ?? "?")}`,
            `scrolls ${String(g.__cornermanScrollSent ?? 0)} `
                + `${String(g.__cornermanScrollLast ?? "")}`,
            `keys ${String(g.__cornermanKeysSent ?? 0)} `
                + `${String(g.__cornermanKeyLast ?? "")}`,
            `focus ${focused ?? "none"}`,
            `preview ${previewSession() ?? "none"}`,
            `voice ${voice?.mode ?? "?"}`,
            `qam ${String(g.__cornermanQam)}`,
            `reserve ${String(g.__cornermanQamWidth ?? "?")}px `
                + `(${String(g.__cornermanQamWidthSource ?? "pending")})`,
            `win ${String(g.__cornermanQamWindowWidth ?? "?")} `
                + `cand ${String(g.__cornermanQamCandidates ?? "?")}`,
            `class ${(g.__cornermanQamClassNames ?? [])
                .filter(Boolean).join(" / ") || "none"}`,
            `screen ${g.__cornermanScreen?.width ?? "?"}x`
                + `${g.__cornermanScreen?.height ?? "?"} `
                + `dpr ${g.__cornermanScreen?.dpr ?? "?"}`,
            `bounds ${g.__cornermanBounds?.width ?? "?"}x`
                + `${g.__cornermanBounds?.height ?? "?"}`,
            ...debugEvents,
        ].join("\n");
    };
    const copyDiagnostics = async () => {
        try {
            await navigator.clipboard.writeText(debugText());
            setNote("diagnostics copied");
        } catch (e) {
            setNote(`copy failed: ${e}`);
        }
    };
    const diagnosticsRows = (
        <>
            <PanelSectionRow><div style={hint}>
                build {BUILD} · daemon {diag?.health?.version
                    ?? diag?.health_error ?? "?"}
            </div></PanelSectionRow>
            <PanelSectionRow><div style={hint}>
                input {String((globalThis as any).__cornermanInput ?? "?")}
                {" "}· stick {String((globalThis as any).__cornermanStick ?? "?")}
                {" "}· daemon {String((globalThis as any).__cornermanDaemonInput ?? "?")}
                {" "}· scrolls {String((globalThis as any).__cornermanScrollSent ?? 0)}
                {" "}{String((globalThis as any).__cornermanScrollLast ?? "")}
                {" "}· keys {String((globalThis as any).__cornermanKeysSent ?? 0)}
                {" "}{String((globalThis as any).__cornermanKeyLast ?? "")}
            </div></PanelSectionRow>
            <PanelSectionRow><div style={hint}>
                focus {focused ?? "none"} · preview {previewSession() ?? "none"}
                {" "}· voice {voice?.mode ?? "?"}
            </div></PanelSectionRow>
            <PanelSectionRow><div style={hint}>
                qam {String((globalThis as any).__cornermanQam)}
                {" "}· reserve {(globalThis as any).__cornermanQamWidth ?? "?"}px
                {" "}({(globalThis as any).__cornermanQamWidthSource ?? "pending"})
                {" "}· win {(globalThis as any).__cornermanQamWindowWidth ?? "?"}
                {" "}· cand {(globalThis as any).__cornermanQamCandidates ?? "?"}
            </div></PanelSectionRow>
            <PanelSectionRow><div style={hint}>
                class {((globalThis as any).__cornermanQamClassNames ?? []).filter(Boolean).join(" / ") || "none"}
            </div></PanelSectionRow>
            <PanelSectionRow><div style={hint}>
                screen {((globalThis as any).__cornermanScreen?.width) ?? "?"}x
                {((globalThis as any).__cornermanScreen?.height) ?? "?"}
                {" "}dpr {((globalThis as any).__cornermanScreen?.dpr) ?? "?"}
                {" "}· preview {((globalThis as any).__cornermanBounds?.width) ?? "?"}x
                {((globalThis as any).__cornermanBounds?.height) ?? "?"}
            </div></PanelSectionRow>
            <PanelSectionRow>
                <ButtonItem layout="below"
                            onClick={() => void copyDiagnostics()}>
                    Copy diagnostics
                </ButtonItem>
            </PanelSectionRow>
            <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => {
                    void forceHideOverlay().then((r) => {
                        setNote(r.ok === false
                            ? r.error ?? "force hide failed"
                            : "force hide sent (10s)");
                    });
                }}>Force hide overlay (10s)</ButtonItem>
            </PanelSectionRow>
            {debugEvents.map((line, index) => (
                <PanelSectionRow key={`${index}-${line}`}>
                    <div style={hint}>{line}</div>
                </PanelSectionRow>
            ))}
        </>
    );

    const advanced = (
        <Focusable {...cancelProps} data-nav="back"
                   {...({ navRef: subpageRef } as any)}>
            <Back onClick={goBack} />
            <PanelSection title="Native renderer">
                <PanelSectionRow>
                    <ToggleField
                        label="Native renderer"
                        checked={config?.native ?? true}
                        onChange={(v) => {
                            void setNative(v).then((r) => {
                                applyConfig(r.config);
                                setNativeState(r.native);
                                setNote(v ? "native enabled" : "native disabled");
                            }).catch((e) => setNote(`native: ${e}`));
                        }}
                    />
                </PanelSectionRow>
                <PanelSectionRow><div style={hint}>
                    {native?.running ? `running (pid ${native.pid})`
                        : native?.error ?? "not running"}
                    {native?.state ? ` · ${native.state.mode} · `
                        + `${native.state.visible ? "visible" : "hidden"} · `
                        + `qam ${native.state.qam ? "open" : "closed"}` : ""}
                </div></PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" onClick={() => {
                        void restartNative().then((s) => {
                            setNativeState(s);
                            setNote(s.running ? "renderer restarted" : s.error ?? "restart failed");
                        }).catch((e) => setNote(`renderer: ${e}`));
                    }}>Restart renderer</ButtonItem>
                </PanelSectionRow>
                {native?.log_tail ? (
                    <PanelSectionRow><pre style={logStyle}>{native.log_tail}</pre></PanelSectionRow>
                ) : null}
            </PanelSection>
            <PanelSection title="Connection">
                <PanelSectionRow>
                    <QamTextField label="Host" value={draftHost}
                                  onChange={(e) => setDraftHost(e.target.value)} />
                </PanelSectionRow>
                <PanelSectionRow>
                    <QamTextField label="Port" value={draftPort} mustBeNumeric
                                  onChange={(e) => setDraftPort(e.target.value)} />
                </PanelSectionRow>
                <PanelSectionRow>
                    <QamTextField label="Token" value={draftToken} bIsPassword
                                  enterKeyHint="done"
                                  onChange={(e) => setDraftToken(e.target.value)} />
                </PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" onClick={() => {
                        void setConfig(draftHost, Number(draftPort) || 8734,
                                      draftToken, config?.source ?? "")
                            .then((c) => { applyConfig(c, true); setNote("connection saved"); })
                            .catch((e) => setNote(`connection: ${e}`));
                    }}>Save &amp; test</ButtonItem>
                </PanelSectionRow>
                <PanelSectionRow>
                    <ButtonItem layout="below" onClick={() => {
                        void testConnection().then((r) => {
                            setNote(r.ok ? `daemon ${r.version ?? "?"}`
                                : `daemon: ${r.error}`);
                        }).catch((e) => setNote(`daemon: ${e}`));
                    }}>Test connection</ButtonItem>
                </PanelSectionRow>
                <PanelSectionRow><div style={hint}>
                    daemon {diag?.health?.version ?? diag?.health_error ?? "?"}
                    {diag?.env?.ssh_agent ? " · ssh-agent yes" : " · ssh-agent no"}
                </div></PanelSectionRow>
            </PanelSection>
            <PanelSection title="Debug">
                <PanelSectionRow>
                    <ToggleField
                        label="Debug mode"
                        description="Verbose logs, Diagnostics, and Test agent"
                        checked={debug}
                        onChange={(v) => {
                            void setDebug(v).then((r) => {
                                applyConfig(r.config);
                                setNativeState(r.native);
                                setDiag((old) => old ? { ...old, debug: r.debug } : old);
                                setNote(r.env_forced
                                    ? "debug forced by CORNERMAN_DEBUG env"
                                    : r.debug ? "debug enabled" : "debug disabled");
                            }).catch((e) => setNote(`debug: ${e}`));
                        }}
                    />
                </PanelSectionRow>
            </PanelSection>
            {debug ? (
                <PanelSection title="Test agent">
                    <PanelSectionRow>
                        <ButtonItem layout="below" onClick={() => {
                            void spawnTestAgent().then((r) => {
                                setNote(r.ok === false ? r.error ?? "test agent failed"
                                    : r.already ? "Test agent already running"
                                    : "Test agent started (transient)");
                                getSessions().then((s) =>
                                    setSessions(s.sessions ?? [])).catch(() => {});
                            }).catch((e) => setNote(`test agent: ${e}`));
                        }}>Start Test agent</ButtonItem>
                    </PanelSectionRow>
                    <PanelSectionRow>
                        <ButtonItem layout="below" onClick={() => {
                            if (recording === TEST_SESSION) {
                                void pttStop(TEST_SESSION).then((r) => {
                                    setRecording(null);
                                    setNote(r.ok === false ? r.error ?? "voice failed"
                                        : r.reason ? `voice: ${r.reason}`
                                        : `sent: ${r.sent ?? r.text ?? ""}`);
                                }).catch((e) => setNote(`voice: ${e}`));
                            } else if (recording) {
                                setNote("finish the current take first");
                            } else if (!sessions.some((s) =>
                                s.session === TEST_SESSION && s.alive)) {
                                setNote("start the test agent first");
                            } else {
                                void pttStart(config?.source ?? "", TEST_SESSION)
                                    .then((r) => {
                                        if (r.ok === false) {
                                            reportVoiceFailure(r);
                                        } else {
                                            setRecording(TEST_SESSION);
                                            setNote("talking to Test agent");
                                        }
                                    }).catch((e) => setNote(`voice: ${e}`));
                            }
                        }}>{recording === TEST_SESSION
                            ? "Send take (Test agent)" : "Talk to Test agent"}</ButtonItem>
                    </PanelSectionRow>
                    <PanelSectionRow>
                        <ButtonItem layout="below" onClick={() => {
                            void stopTestAgent().then((r) => {
                                setNote(r.ok === false ? r.error ?? "stop failed"
                                    : r.stopped ? "Test agent stopped"
                                    : "Test agent not running");
                                if (recording === TEST_SESSION) setRecording(null);
                            }).catch((e) => setNote(`test agent: ${e}`));
                        }}>Stop Test agent</ButtonItem>
                    </PanelSectionRow>
                </PanelSection>
            ) : null}
            {debug ? (
                <PanelSection title="Diagnostics">
                    {diagnosticsRows}
                </PanelSection>
            ) : null}
        </Focusable>
    );

    const renderSshTrust = (scope: PendingSshTrust["scope"]) => {
        if (!pendingSsh || pendingSsh.scope !== scope) return null;
        const { host, actionLabel, retry } = pendingSsh;
        return (
            <PanelSectionRow>
                <div style={{
                    width: "100%",
                    boxSizing: "border-box",
                    padding: "8px 10px",
                    borderLeft: `3px solid ${STATE_COLOR.blocked}`,
                    background: "rgba(97,175,239,.12)",
                    borderRadius: "4px",
                }}>
                    <div style={{ fontSize: "12px", fontWeight: 600, color: STATE_COLOR.blocked }}>
                        Unknown SSH host: {host.host}
                    </div>
                    <div style={{
                        ...hint,
                        fontFamily: "monospace",
                        marginTop: "4px",
                        marginBottom: "8px",
                    }}>
                        {host.key_type} {host.fingerprint}
                    </div>
                    <div style={{ display: "flex", gap: "6px", width: "100%" }}>
                        <Button style={{ flex: 1 }} disabled={trustingSsh} onClick={() => {
                            if (trustingSshRef.current) return;
                            trustingSshRef.current = true;
                            setTrustingSsh(true);
                            void (async () => {
                                try {
                                    const tr = await trustSshHost(
                                        host.known_hosts_line,
                                        host.fingerprint,
                                        host.known_hosts_file ?? "",
                                    );
                                    if (tr.ok === false) {
                                        setNote(`ssh trust: ${tr.error}`);
                                        return;
                                    }
                                    setPendingSsh(null);
                                    await retry();
                                } catch (e) {
                                    setNote(`ssh trust: ${e}`);
                                } finally {
                                    trustingSshRef.current = false;
                                    setTrustingSsh(false);
                                }
                            })();
                        }}>{trustingSsh ? "Trusting…" : actionLabel}</Button>
                        <Button style={{ flex: 1 }} disabled={trustingSsh} onClick={() => {
                            setPendingSsh(null);
                            setNote("SSH host key not trusted");
                        }}>Cancel</Button>
                    </div>
                </div>
            </PanelSectionRow>
        );
    };

    const isNewEditing = editing
        ? (editing.kind === "classic" ? !editing.original : !editing.originalId)
        : false;
    const detailTitle = isNewEditing ? "New agent"
        : editing?.kind === "rex" ? "Rex server" : "Agent";
    const editingRexHost = editing?.kind === "rex" && editing.originalId
        ? rexHosts.find((h) => h.id === editing.originalId) : undefined;
    const isClassicSshCmd = /^(?:\/\S+\/)?ssh(?:\s|$)/.test(editCommand.trim());

    const detail = editing ? (
        <Focusable {...cancelProps} data-nav="back"
                   {...({ navRef: subpageRef } as any)}>
            <Back onClick={goBack} />
            <PanelSection title={detailTitle}>
                {isNewEditing ? (
                    <PanelSectionRow>
                        <QamDropdown
                            menuLabel="Type"
                            rgOptions={[
                                { label: "Classic", data: "classic" },
                                { label: "Rex server", data: "rex" },
                            ]}
                            selectedOption={editing.kind}
                            onChange={(o) => {
                                const kind = o.data === "rex" ? "rex" : "classic";
                                setEditing(kind === "rex"
                                    ? { kind: "rex", originalId: null }
                                    : { kind: "classic", original: null });
                                setPendingSsh(null);
                                setNote("");
                            }}
                        />
                    </PanelSectionRow>
                ) : null}
                {editing.kind === "classic" ? (
                    <>
                        <PanelSectionRow><QamTextField label="Name" value={editName}
                            onChange={(e) => setEditName(e.target.value)} /></PanelSectionRow>
                        <PanelSectionRow><QamTextField label="Command" value={editCommand}
                            onChange={(e) => {
                                setPendingSsh(null);
                                setEditCommand(e.target.value);
                            }} /></PanelSectionRow>
                        <PanelSectionRow><QamTextField label="Working dir" value={editCwd}
                            enterKeyHint="done"
                            onChange={(e) => setEditCwd(e.target.value)} /></PanelSectionRow>
                        <PanelSectionRow><div style={hint}>
                            {editName.trim() ? "saved automatically" : "a name is required"}
                            {editing.original ? ` · session ${agents.find(
                                (a) => a.name === editing.original)?.session ?? "?"}` : ""}
                        </div></PanelSectionRow>
                        {isClassicSshCmd ? (
                            <PanelSectionRow>
                                <ButtonItem layout="below" onClick={() => {
                                    setPendingSsh(null);
                                    setNote("checking SSH host…");
                                    void checkSshHost("", editCommand).then((r) => {
                                        if (!r.ok) {
                                            setNote(`ssh: ${r.error}`);
                                        } else if (r.known) {
                                            setNote(`SSH host ${r.host ?? ""} trusted`.trim());
                                        } else if (r.fingerprint && r.known_hosts_line) {
                                            const host = r as UnknownSshHost;
                                            setPendingSsh({
                                                scope: "classic",
                                                host,
                                                actionLabel: "Trust host",
                                                retry: async () => {
                                                    setNote(`SSH host ${host.host} trusted`);
                                                },
                                            });
                                            setNote(`verify SSH key for ${host.host}`);
                                        }
                                    }).catch((e) => setNote(`ssh: ${e}`));
                                }}>Check SSH host</ButtonItem>
                            </PanelSectionRow>
                        ) : null}
                        {renderSshTrust("classic")}
                        {editing.original ? (
                            <PanelSectionRow>
                                <div style={{ display: "flex", gap: "6px", width: "100%" }}>
                                    <Button style={{ flex: 1 }} onClick={() => void duplicateEditing()}>
                                        Duplicate
                                    </Button>
                                    <Button style={{ flex: 1 }} onClick={() => void deleteEditing()}>
                                        Delete
                                    </Button>
                                </div>
                            </PanelSectionRow>
                        ) : null}
                        {note ? (
                            <PanelSectionRow><div style={hint}>{note}</div></PanelSectionRow>
                        ) : null}
                    </>
                ) : (
                    <>
                        <PanelSectionRow>
                            <QamTextField label="Label" value={editRexLabel}
                                          onChange={(e) => setEditRexLabel(e.target.value)} />
                        </PanelSectionRow>
                        <PanelSectionRow>
                            <QamTextField label="Endpoint" value={editRexEndpoint}
                                          enterKeyHint="done"
                                          onChange={(e) => {
                                              setPendingSsh(null);
                                              setEditRexEndpoint(e.target.value);
                                          }} />
                        </PanelSectionRow>
                        {editingRexHost ? (
                            <PanelSectionRow>
                                <div style={hint}>
                                    {editingRexHost.connected
                                        ? `● connected · ${editingRexHost.blocks ?? 0} ${(editingRexHost.blocks ?? 0) === 1 ? "pane" : "panes"}`
                                        : `○ ${editingRexHost.error || "connecting…"}`}
                                </div>
                            </PanelSectionRow>
                        ) : (
                            <PanelSectionRow>
                                <div style={hint}>
                                    ssh://user@host or https://host.ts.net
                                </div>
                            </PanelSectionRow>
                        )}
                        <PanelSectionRow>
                            <div style={{ display: "flex", gap: "6px", width: "100%" }}>
                                <Button style={{ flex: 1 }} onClick={() => void runTestRex()}>Test</Button>
                                <Button style={{ flex: 1 }} onClick={() => void saveEditingRex()}>
                                    {editing.originalId ? "Save" : "Add server"}
                                </Button>
                            </div>
                        </PanelSectionRow>
                        {renderSshTrust("rex")}
                        {editing.originalId ? (
                            <PanelSectionRow>
                                <ButtonItem layout="below" onClick={() => void deleteEditingRex()}>
                                    Delete
                                </ButtonItem>
                            </PanelSectionRow>
                        ) : null}
                        {note ? (
                            <PanelSectionRow>
                                <div style={hint}>
                                    {note}
                                </div>
                            </PanelSectionRow>
                        ) : null}
                    </>
                )}
            </PanelSection>
        </Focusable>
    ) : null;

    const renderRexRow = (sess: SessionSummary, host?: RexHost, rowTitle?: string) => {
        const finished = finishedOf(sess);
        const state = !sess.alive ? "stopped"
            : finished?.state ?? sess.worst?.state ?? "idle";
        const worst = finished ?? sess.worst ?? null;
        const color = STATE_COLOR[state] ?? STATE_COLOR.idle;
        const active = focused === sess.session;
        const escMod = l3Held && active && previewSession() === sess.session;
        const title = rowTitle || sess.rex_block_label || sess.label || sess.session;
        return (
            <PanelSectionRow key={sess.session}>
                <Focusable
                    data-agent={sess.session}
                    {...({ navRef: navRefFor(`rex:${sess.session}`) } as any)}
                    style={{ width: "100%" }}
                    onFocus={() => focusRex(sess)}
                    onGamepadFocus={() => focusRex(sess)}
                    onBlur={() => blurRex(sess)}
                    onGamepadBlur={() => blurRex(sess)}
                    onOKButton={() => void activateRex(sess)}
                    onSecondaryButton={() => {
                        if (keyModifier.current
                                && previewSession() === sess.session) {
                            clientLogLine(`key ${sess.session} escape (mod)`);
                            void sendKey(sess.session, "escape").catch(() => {});
                            return;
                        }
                        void stopRexNow(sess);
                    }}
                    {...(host ? {
                        onOptionsButton: () => openRexHost(host, `rex:${sess.session}`),
                    } : {})}
                    actionDescriptionMap={{
                        // Steam's footer doesn't map LSTICK_CLICK/RSTICK_CLICK to glyphs; they fall through onto (A).
                        [GamepadButton.OK]: recording === sess.session ? "Send" : "Talk",
                        [GamepadButton.SECONDARY]: escMod ? "Escape" : "Close",
                        ...(host ? { [GamepadButton.OPTIONS]: "Manage" } : {}),
                    }}>
                    <div data-agent={sess.session}
                         onClick={() => {
                             focusRex(sess);
                             void activateRex(sess);
                         }}
                         onMouseEnter={() => focusRex(sess)}
                         onMouseLeave={() => blurRex(sess)}
                         style={{
                             width: "100%",
                             boxSizing: "border-box",
                             padding: "8px 10px",
                             borderLeft: `3px solid ${color}`,
                             background: active ? "rgba(97,175,239,.18)" : "transparent",
                             borderRadius: "4px",
                             cursor: "pointer",
                         }}>
                        <div style={{ ...ellipsis, color, fontWeight: 600 }}>
                            {state === "stopped" ? "○" : "●"} {title}
                        </div>
                        <div style={{ fontSize: "11px", opacity: 0.7, ...ellipsis }}>
                            {state}
                            {worst?.msg ? ` · ${worst.msg}` : ""}
                            {worst?.progress != null ? ` · ${worst.progress}%` : ""}
                            {recording === sess.session ? " · recording — A sends" : ""}
                        </div>
                    </div>
                </Focusable>
            </PanelSectionRow>
        );
    };

    const groupRexBySession = (items: SessionSummary[], hostLabel: string) => {
        const groups: Array<{
            key: string;
            sessionLabel: string;
            title: string;
            items: SessionSummary[];
        }> = [];
        for (const sess of items) {
            const sessionLabel = sess.rex_session_label || "";
            const key = sess.rex_session_id || sessionLabel || "";
            const existing = groups.find((g) => g.key === (key || "default"));
            if (existing) {
                existing.items.push(sess);
            } else {
                groups.push({
                    key: key || "default",
                    sessionLabel,
                    title: sessionLabel ? `${hostLabel} · ${sessionLabel}` : hostLabel,
                    items: [sess],
                });
            }
        }
        return groups;
    };

    const knownHostIds = new Set(rexHosts.map((h) => h.id));
    const orphanRexByHost = new Map<string, SessionSummary[]>();
    for (const sess of rexSessions) {
        if (sess.host_id && knownHostIds.has(sess.host_id)) continue;
        const label = sess.host_label || "Rex";
        const bucket = orphanRexByHost.get(label);
        if (bucket) bucket.push(sess);
        else orphanRexByHost.set(label, [sess]);
    }
    const orphanRexGroups: Array<{
        key: string;
        sessionLabel: string;
        title: string;
        items: SessionSummary[];
    }> = [];
    for (const [label, items] of orphanRexByHost) {
        for (const grp of groupRexBySession(items, label)) {
            orphanRexGroups.push({
                ...grp,
                key: `orphan-${label}-${grp.key}`,
            });
        }
    }

    const main = (
        <>
            {config === null || agents.length > 0 || rexHosts.length === 0 ? (
                <PanelSection title="Agents">
                    {config === null ? (
                        <PanelSectionRow><div style={hint}>loading…</div></PanelSectionRow>
                    ) : null}
                    {agents.length === 0 && rexHosts.length === 0 && config ? (
                        <PanelSectionRow><div style={hint}>
                            no agents yet — New agent below
                        </div></PanelSectionRow>
                    ) : null}
                    {agents.map((agent) => {
                        const state = stateOf(agent, sessions);
                        const worst = worstOf(agent, sessions);
                        const live = sessions.find((s) => s.session === agent.session);
                        const color = STATE_COLOR[state] ?? STATE_COLOR.idle;
                        const active = focused === agent.name;
                        const escMod = l3Held && active && previewSession() === agent.session;
                        return (
                            <PanelSectionRow key={agent.name}>
                                <Focusable
                                    data-agent={agent.name}
                                    {...({ navRef: navRefFor(
                                        `agent:${agent.name}`) } as any)}
                                    style={{ width: "100%" }}
                                    onFocus={() => focusAgent(agent)}
                                    onGamepadFocus={() => focusAgent(agent)}
                                    onBlur={() => blurAgent(agent)}
                                    onGamepadBlur={() => blurAgent(agent)}
                                    onOKButton={() => void activate(agent)}
                                    onSecondaryButton={() => {
                                        // L3 is the terminal layer: with it
                                        // held, X means Escape instead of
                                        // stopping the agent.
                                        if (keyModifier.current
                                                && previewSession()
                                                    === agent.session) {
                                            clientLogLine(
                                                `key ${agent.session} escape (mod)`);
                                            void sendKey(agent.session, "escape")
                                                .then((r: any) => {
                                                    if (r?.ok === false) {
                                                        clientLogLine(
                                                            "key failed "
                                                            + `${agent.session} escape: ${r.error}`);
                                                    }
                                                })
                                                .catch((e) => clientLogLine(
                                                    `key error: ${e}`));
                                            return;
                                        }
                                        if (!live?.alive) return;
                                        void stopAgentNow(agent);
                                    }}
                                    onOptionsButton={() => openAgent(agent)}
                                    actionDescriptionMap={{
                                        // Steam's footer doesn't map LSTICK_CLICK/RSTICK_CLICK to glyphs; they fall through onto (A).
                                        [GamepadButton.OK]: !live?.alive
                                            ? "Start"
                                            : recording === agent.session ? "Send" : "Talk",
                                        ...(live?.alive ? {
                                            [GamepadButton.SECONDARY]: escMod ? "Escape" : "Stop",
                                        } : {}),
                                        [GamepadButton.OPTIONS]: "Manage",
                                    }}>
                                    <div data-agent={agent.name}
                                         onClick={() => {
                                             focusAgent(agent);
                                             void activate(agent);
                                         }}
                                         onMouseEnter={() => focusAgent(agent)}
                                         onMouseLeave={() => blurAgent(agent)}
                                         style={{
                                             width: "100%",
                                             boxSizing: "border-box",
                                             padding: "8px 10px",
                                             borderLeft: `3px solid ${color}`,
                                             background: active ? "rgba(97,175,239,.18)" : "transparent",
                                             borderRadius: "4px",
                                             cursor: "pointer",
                                         }}>
                                        <div style={{ ...ellipsis, color, fontWeight: 600 }}>
                                            {state === "stopped" ? "○" : "●"} {agent.name}
                                        </div>
                                        <div style={{ fontSize: "11px", opacity: 0.7, ...ellipsis }}>
                                            {state}
                                            {worst?.msg ? ` · ${worst.msg}` : ""}
                                            {worst?.progress != null ? ` · ${worst.progress}%` : ""}
                                            {recording === agent.session ? " · recording — A sends" : ""}
                                            {!live?.alive ? " · A starts" : ""}
                                        </div>
                                    </div>
                                </Focusable>
                            </PanelSectionRow>
                        );
                    })}
                </PanelSection>
            ) : null}
            {rexHosts.map((host) => {
                const hostSessions = rexSessions.filter((s) => s.host_id === host.id);
                if (hostSessions.length > 0) {
                    return groupRexBySession(hostSessions, host.label).map((grp) => (
                        <PanelSection key={`rex-host-${host.id}-${grp.key}`} title={grp.title}>
                            {grp.items.map((sess) => renderRexRow(
                                sess,
                                host,
                                grp.sessionLabel
                                    ? (sess.rex_block_label || sess.title || sess.label || sess.session)
                                    : (sess.rex_block_label || sess.label || sess.session),
                            ))}
                        </PanelSection>
                    ));
                }
                return (
                    <PanelSection key={`rex-host-${host.id}`} title={host.label}>
                        <PanelSectionRow>
                            <Focusable
                                data-nav={`rex-host:${host.id}`}
                                {...({ navRef: navRefFor(`rex-host:${host.id}`) } as any)}
                                style={{ width: "100%" }}
                                onFocus={clearFocus}
                                onMouseEnter={clearFocus}
                                onOKButton={() => openRexHost(host)}
                                onOptionsButton={() => openRexHost(host)}
                                actionDescriptionMap={{
                                    [GamepadButton.OK]: "Manage",
                                    [GamepadButton.OPTIONS]: "Manage",
                                }}>
                                <div onClick={() => openRexHost(host)}
                                     style={{
                                         ...hint,
                                         cursor: "pointer",
                                         padding: "4px 2px",
                                     }}>
                                    {host.connected
                                        ? "● connected · no open panes · A/Y Manage"
                                        : `○ ${host.error || "connecting…"} · A/Y Manage`}
                                </div>
                            </Focusable>
                        </PanelSectionRow>
                    </PanelSection>
                );
            })}
            {orphanRexGroups.map((grp) => (
                <PanelSection key={grp.key} title={grp.title}>
                    {grp.items.map((sess) => renderRexRow(
                        sess,
                        undefined,
                        grp.sessionLabel
                            ? (sess.rex_block_label || sess.title || sess.label || sess.session)
                            : (sess.rex_block_label || sess.label || sess.session),
                    ))}
                </PanelSection>
            ))}
            <PanelSection>
                {renderSshTrust("main")}
                <PanelSectionRow><div style={hint}>
                    A Start/Talk · X Stop · Y Manage
                    <br />
                    Preview: right stick scrolls · hold L3 + ↑↓ arrows ·
                    R3 enter · L3+X esc
                </div></PanelSectionRow>
                <PanelSectionRow>
                    <Focusable data-nav="new-agent"
                               {...({ navRef: navRefFor("new-agent") } as any)}
                               onFocus={clearFocus} onMouseEnter={clearFocus}
                               style={{ width: "100%" }}>
                        <ButtonItem layout="below" onClick={newAgent}>New agent</ButtonItem>
                    </Focusable>
                </PanelSectionRow>
            </PanelSection>
            <PanelSection title="Settings">
                <PanelSectionRow>
                    <div onFocus={clearFocus} onMouseEnter={clearFocus}
                         style={{ display: "flex", gap: "6px", width: "100%" }}>
                        <Focusable data-nav="settings-audio"
                                   {...({ navRef: navRefFor("settings-audio") } as any)}
                                   style={{ flex: 1, display: "flex" }}>
                            <Button style={{ flex: 1 }}
                                    onClick={() => openView("audio", "settings-audio")}>
                                Audio
                            </Button>
                        </Focusable>
                        <Focusable data-nav="settings-appearance"
                                   {...({ navRef: navRefFor("settings-appearance") } as any)}
                                   style={{ flex: 1, display: "flex" }}>
                            <Button style={{ flex: 1 }}
                                    onClick={() => openView("appearance",
                                                           "settings-appearance")}>
                                Appearance
                            </Button>
                        </Focusable>
                        <Focusable data-nav="settings-advanced"
                                   {...({ navRef: navRefFor("settings-advanced") } as any)}
                                   style={{ flex: 1, display: "flex" }}>
                            <Button style={{ flex: 1 }}
                                    onClick={() => openView("advanced", "settings-advanced")}>
                                Advanced
                            </Button>
                        </Focusable>
                    </div>
                </PanelSectionRow>
                <PanelSectionRow><div style={hint}>{note}</div></PanelSectionRow>
            </PanelSection>
        </>
    );

    return (
        <div ref={rootRef} data-cornerman-root="" style={{ width: "100%" }}>
            {editing ? detail : view === "audio" ? audio
                : view === "appearance" ? appearance
                : view === "advanced" ? advanced : main}
        </div>
    );
};

const hint: React.CSSProperties = {
    fontSize: "11px",
    opacity: 0.7,
    lineHeight: 1.4,
    whiteSpace: "normal",
    overflowWrap: "anywhere",
    wordBreak: "break-word",
    minWidth: 0,
    maxWidth: "100%",
};

const logStyle: React.CSSProperties = {
    margin: 0, width: "100%", maxHeight: "64px", overflow: "hidden",
    fontSize: "10px", opacity: 0.7, whiteSpace: "pre-wrap",
    wordBreak: "break-all",
};

const Back = ({ onClick }: { onClick: () => void }) => (
    <PanelSectionRow>
        <ButtonItem layout="below" onClick={onClick}>← Agents</ButtonItem>
    </PanelSectionRow>
);
