// Global overlay policy. The QAM is the agent list; this component publishes
// focus preview + sticky alert cards to the native renderer (and toasts when
// native is unavailable or out of game).
import {
    Router,
    findClassByName,
    findModuleChild,
    findModuleExport,
    getGamepadNavigationTrees,
} from "@decky/ui";
import { useEffect, useMemo, useRef, useState } from "react";
import {
    Config,
    getConfig,
    getNativeStatus,
    getPreviewSession,
    getSessions,
    NativeStatus,
    SessionSummary,
    setPreviewSession,
    setUi,
    UiAlert,
    UiState,
} from "./backend";
import { BUILD } from "./build";
import { toaster } from "./decky";

enum UIComposition {
    Hidden = 0,
    Notification = 1,
    Overlay = 2,
    Opaque = 3,
    OverlayKeyboard = 4,
}

const isCompositionHook = (fn: any) => {
    if (typeof fn !== "function") return false;
    const src = fn.toString();
    return src.includes("AddMinimumCompositionStateRequest")
        && src.includes("ChangeMinimumCompositionStateRequest")
        && src.includes("RemoveMinimumCompositionStateRequest")
        && !src.includes("m_mapCompositionStateRequests");
};

const useUIComposition: ((c: UIComposition) => void) | undefined =
    findModuleExport?.(isCompositionHook)
    ?? findModuleChild?.((m: any) => {
        if (typeof m !== "object") return undefined;
        for (const prop in m) if (isCompositionHook(m[prop])) return m[prop];
    });

(globalThis as any).__cornermanComposition =
    useUIComposition ? "hook found" : "missing";

interface Rect { x: number; y: number; width: number; height: number }
interface Screen { width: number; height: number; dpr: number }

const FALLBACK_SCREEN = { width: 854, height: 534 };

const screenSize = (): Screen => {
    const win = Router?.WindowStore?.GamepadUIMainWindowInstance?.BrowserWindow;
    return {
        width: Number(win?.innerWidth) || FALLBACK_SCREEN.width,
        height: Number(win?.innerHeight) || FALLBACK_SCREEN.height,
        dpr: Number(win?.devicePixelRatio) || 1,
    };
};

interface QamMeasureInfo {
    width: number;
    autoWidth: number;
    source: string;
    windowWidth: number;
    candidates: number;
    classNames: string[];
}

let qamMeasure = {
    at: 0,
    width: 0,
    screen: "",
    source: "",
    windowWidth: 0,
    candidates: 0,
    classNames: ["", "", ""],
};

const measureQamWidth = (screen: Screen,
                         manual?: Record<string, number> | null): QamMeasureInfo => {
    const key = `${Math.round(screen.width)}x${Math.round(screen.height)}@${screen.dpr}`;
    const manualWidth = manual?.[key];
    if (manualWidth && manualWidth >= 80) {
        const width = Math.max(80, Math.min(600, Math.round(manualWidth)));
        return {
            width,
            autoWidth: qamMeasure.width || width,
            source: "manual",
            windowWidth: qamMeasure.windowWidth,
            candidates: qamMeasure.candidates,
            classNames: qamMeasure.classNames,
        };
    }
    const now = Date.now();
    if (qamMeasure.width && qamMeasure.screen === key
        && now - qamMeasure.at < 3000) {
        return {
            width: qamMeasure.width,
            autoWidth: qamMeasure.width,
            source: qamMeasure.source,
            windowWidth: qamMeasure.windowWidth,
            candidates: qamMeasure.candidates,
            classNames: qamMeasure.classNames,
        };
    }
    let measured = 0;
    let source = "fallback";
    let candidateCount = 0;
    try {
        const win: any = quickAccessWindow();
        const doc: any = win?.document;
        const vw = Number(win?.innerWidth) || screen.width;
        const vh = Number(win?.innerHeight) || screen.height;
        // The QuickAccess window can be a physical-pixel viewport (3840 at 4K)
        // while the main BrowserWindow reports CSS pixels (1500).
        const norm = vw > screen.width * 1.1 ? screen.width / vw : 1;
        const candidates: { width: number; solid: boolean }[] = [];
        const consider = (el: any, out = candidates) => {
            const r = el?.getBoundingClientRect?.();
            if (!r) return;
            const width = (Number(r.width) || 0) * norm;
            const height = Number(r.height) || 0;
            if (width < 80 || width > Math.min(600, screen.width * 0.55)) return;
            if (height < vh * 0.55) return;
            if (r.right < vw - 32 || r.left < vw * 0.35) return;
            let solid = false;
            try {
                const style = win?.getComputedStyle?.(el);
                const bg = String(style?.backgroundColor ?? "");
                const alpha = bg.startsWith("rgba")
                    ? Number(bg.slice(bg.lastIndexOf(",") + 1, -1)) : 1;
                solid = bg.startsWith("rgb") && (Number.isNaN(alpha) || alpha >= 0.8);
            } catch { /* geometry only */ }
            out.push({ width: Math.round((vw - r.left) * norm), solid });
        };
        const considerMain = (el: any, out = candidates) => {
            const r = el?.getBoundingClientRect?.();
            if (!r) return;
            const width = Number(r.width) || 0;
            const height = Number(r.height) || 0;
            if (width < 80 || width > Math.min(600, screen.width * 0.55)) return;
            if (height < screen.height * 0.55) return;
            if (r.right < screen.width - 32
                || r.left < screen.width * 0.35) return;
            let solid = false;
            try {
                const style = (globalThis as any).getComputedStyle?.(el);
                const bg = String(style?.backgroundColor ?? "");
                const alpha = bg.startsWith("rgba")
                    ? Number(bg.slice(bg.lastIndexOf(",") + 1, -1)) : 1;
                solid = bg.startsWith("rgb")
                    && (Number.isNaN(alpha) || alpha >= 0.8);
            } catch { /* geometry only */ }
            out.push({ width: Math.round(screen.width - r.left), solid });
        };

        // Best source: Decky's Steam class map. These are the real QAM DOM
        // nodes, including the sidebar container, so we are not guessing a
        // percentage.
        const classCandidates: { width: number; solid: boolean }[] = [];
        for (const name of ["QuickAccessMenuEmbeddedContainer",
                            "QuickAccessMenuEmbedded", "QuickAccessMenu"]) {
            const cls = (findClassByName as any)?.(name);
            if (!cls) continue;
            const mainEl = (globalThis as any).document?.querySelector?.(`.${cls}`);
            if (mainEl) considerMain(mainEl, classCandidates);
            const qamEl = doc?.querySelector?.(`.${cls}`);
            if (qamEl) consider(qamEl, classCandidates);
        }
        if (classCandidates.length) {
            candidates.push(...classCandidates);
            const solid = classCandidates.filter((c) => c.solid);
            const pool = solid.length ? solid : classCandidates;
            // The border box excludes the QAM's drop shadow; a few CSS pixels
            // of shadow still overlap the game.
            measured = Math.max(...pool.map((c) => c.width)) + 4;
            source = "class";
        } else {
            // Fallbacks for Steam builds without a matching class map.
            const walk = (node: any, depth = 0) => {
                if (!node || depth > 8) return;
                consider(node.m_element);
                for (const key of ["m_rgChildren", "m_children", "children"]) {
                    const kids = node[key];
                    if (Array.isArray(kids)) {
                        for (const kid of kids) walk(kid, depth + 1);
                    }
                }
            };
            for (const tree of getGamepadNavigationTrees() ?? []) {
                const id = String(tree?.id ?? "").toLowerCase();
                if (!id.includes("quickaccess") && !id.includes("qam")) continue;
                walk(tree?.m_Root);
            }
            for (const fraction of [0.25, 0.5, 0.75]) {
                const stack = doc?.elementsFromPoint?.(vw - 4, vh * fraction);
                if (stack) for (const el of stack) consider(el);
            }
            if (!candidates.length) {
                const nodes = doc?.querySelectorAll?.(
                    "aside, section, [role='dialog'], div");
                if (nodes) for (const el of nodes) consider(el);
            }
            if (!candidates.length && typeof document !== "undefined") {
                for (const fraction of [0.25, 0.5, 0.75]) {
                    const stack = (document as any).elementsFromPoint?.(
                        screen.width - 4, screen.height * fraction);
                    if (stack) for (const el of stack) considerMain(el);
                }
            }
            if (candidates.length) {
                const solid = candidates.filter((c) => c.solid);
                const pool = solid.length ? solid : candidates;
                measured = Math.max(...pool.map((c) => c.width));
                source = "measured";
                const panelLeft = vw - measured / norm;
                const railStack = doc?.elementsFromPoint?.(
                    Math.max(0, panelLeft - 20), vh * 0.5);
                if (railStack) for (const el of railStack) {
                    const r = el?.getBoundingClientRect?.();
                    if (!r) continue;
                    const width = (Number(r.width) || 0) * norm;
                    const height = Number(r.height) || 0;
                    if (width < 30 || width > 120 || height < vh * 0.55) continue;
                    if (r.left >= panelLeft || r.right < panelLeft - 24
                        || r.right > panelLeft + 24) continue;
                    measured = Math.max(
                        measured, Math.round((vw - r.left) * norm));
                }
            }
        }
        candidateCount = candidates.length;
        const winWidth = Number(win?.innerWidth) || 0;
        if (!measured && winWidth >= 80 && winWidth <= screen.width * 0.9) {
            measured = winWidth < screen.width * 0.5
                ? Math.round(winWidth) : Math.round(winWidth * 0.4035);
            source = winWidth < screen.width * 0.5 ? "window" : "window40";
        }
    } catch { /* use the floor */ }
    // The measured box can still be a few pixels short of the visible QAM
    // shadow; 22.5% of the CSS viewport is a resolution-independent floor.
    const floor = Math.min(480,
        Math.max(100, Math.round(screen.width * 0.225)));
    const width = Math.max(measured, floor);
    if (measured < floor) source = "floor";
    else if (!measured) source = "fallback";
    const windowWidth = Number((quickAccessWindow() as any)?.innerWidth) || 0;
    const classNames = [
        (findClassByName as any)?.("QuickAccessMenuEmbeddedContainer") || "",
        (findClassByName as any)?.("QuickAccessMenuEmbedded") || "",
        (findClassByName as any)?.("QuickAccessMenu") || "",
    ];
    qamMeasure = {
        at: now,
        width,
        screen: key,
        source,
        windowWidth,
        candidates: candidateCount,
        classNames,
    };
    return {
        width,
        autoWidth: width,
        source,
        windowWidth,
        candidates: candidateCount,
        classNames,
    };
};

const previewRect = (screen: Screen, config: Config | null,
                     qamWidth: number, reservedTop = 0): Rect => {
    const overlay = config?.overlay;
    const aspect = overlay?.render_w && overlay.render_h
        ? overlay.render_w / overlay.render_h : 16 / 9;
    // No margins: the preview uses everything between the screen edge and the
    // QAM. Height follows the render aspect and is centered.
    const width = Math.max(240, screen.width - qamWidth);
    const top = Math.max(0, reservedTop);
    const availableH = Math.max(120, screen.height - top);
    let height = Math.round(width / aspect);
    let finalWidth = width;
    if (height > availableH) {
        height = availableH;
        finalWidth = Math.round(height * aspect);
    }
    return {
        x: 0,
        y: top + Math.round((availableH - height) / 2),
        width: finalWidth,
        height,
    };
};

const quickAccessTree = (): any => {
    try {
        const trees = typeof getGamepadNavigationTrees === "function"
            ? getGamepadNavigationTrees() : null;
        if (!Array.isArray(trees)) return null;
        for (const tree of trees) {
            const id = String(tree?.id ?? "").toLowerCase();
            if (!id.includes("quickaccess") && !id.includes("qam")) continue;
            if (tree?.m_Root?.m_element?.ownerDocument?.defaultView) return tree;
        }
        return null;
    } catch { return null; }
};

const quickAccessWindow = (): Window | null =>
    quickAccessTree()?.m_Root?.m_element?.ownerDocument?.defaultView ?? null;

const qamVisibleNow = () => {
    const tree = quickAccessTree();
    const win = tree?.m_Root?.m_element?.ownerDocument?.defaultView ?? null;
    if (!win) {
        (globalThis as any).__cornermanQamNavActive = false;
        (globalThis as any).__cornermanQam = false;
        return false;
    }
    try {
        const doc: any = win.document;
        if (doc.hidden) {
            (globalThis as any).__cornermanQamNavActive = false;
            (globalThis as any).__cornermanQam = false;
            return false;
        }
        const domFocus = typeof doc.hasFocus === "function" ? !!doc.hasFocus() : true;
        let navActive = false;
        try {
            if (typeof tree?.BIsActiveFocus === "function") {
                navActive = !!tree.BIsActiveFocus();
            } else if (typeof tree?.BIsActive === "function") {
                navActive = !!tree.BIsActive();
            } else if (typeof tree?.m_Root?.BFocusWithin === "function") {
                navActive = !!tree.m_Root.BFocusWithin();
            }
        } catch { /* older Steam build */ }
        const visible = domFocus || navActive;
        (globalThis as any).__cornermanQamNavActive = navActive;
        (globalThis as any).__cornermanQam = visible;
        return visible;
    } catch {
        (globalThis as any).__cornermanQamNavActive = false;
        return false;
    }
};

const useQamVisible = () => {
    const [visible, setVisible] = useState(qamVisibleNow);
    useEffect(() => {
        setVisible(qamVisibleNow());
        const id = setInterval(() => setVisible(qamVisibleNow()), 200);
        return () => clearInterval(id);
    }, []);
    return visible;
};

const inGameNow = () => {
    try {
        const root: any = Router?.WindowStore?.GamepadUIMainWindowInstance;
        const store = root?.BrowserWindow?.NotificationStore
            ?? (globalThis as any).NotificationStore;
        if (store && typeof store.BIsUserInGame === "function") {
            return !!store.BIsUserInGame();
        }
        return true;
    } catch { return true; }
};

const useInGame = () => {
    const [inGame, setInGame] = useState(inGameNow);
    useEffect(() => {
        setInGame(inGameNow());
        const id = setInterval(() => setInGame(inGameNow()), 1000);
        return () => clearInterval(id);
    }, []);
    return inGame;
};

const useConfig = () => {
    const [config, setConfig] = useState<Config | null>(null);
    useEffect(() => {
        let stopped = false;
        const tick = async () => {
            try {
                const c = await getConfig();
                if (!stopped) setConfig(c);
            } catch { /* backend not up */ }
            if (!stopped) setTimeout(tick, 250);
        };
        tick();
        return () => { stopped = true; };
    }, []);
    return config;
};

const useBackendPreview = () => {
    const [session, setSession] = useState<string | null>(null);
    useEffect(() => {
        let stopped = false;
        const tick = async () => {
            try {
                const r = await getPreviewSession();
                if (!stopped) setSession(r.session ?? null);
            } catch { /* backend not up */ }
            if (!stopped) setTimeout(tick, 250);
        };
        tick();
        return () => { stopped = true; };
    }, []);
    return session;
};

const useSessions = () => {
    const [state, setState] = useState<{ sessions: SessionSummary[]; loaded: boolean }>({
        sessions: [],
        loaded: false,
    });
    useEffect(() => {
        let stopped = false;
        const tick = async () => {
            try {
                const r = await getSessions();
                if (!stopped) setState({ sessions: r.sessions ?? [], loaded: true });
            } catch { /* daemon not up */ }
            if (!stopped) setTimeout(tick, 250);
        };
        tick();
        return () => { stopped = true; };
    }, []);
    return state;
};

const useNative = () => {
    const [native, setNative] = useState<NativeStatus | null>(null);
    useEffect(() => {
        let stopped = false;
        const tick = async () => {
            try {
                const n = await getNativeStatus();
                if (!stopped) setNative(n);
            } catch { /* backend not up */ }
            if (!stopped) setTimeout(tick, 1500);
        };
        tick();
        return () => { stopped = true; };
    }, []);
    return native;
};

const cardRect = (screen: Screen, index: number): Rect => {
    const width = Math.min(400, Math.round(screen.width * 0.42));
    const height = 52;
    return { x: 12, y: 12 + index * (height + 8), width, height };
};

const alertKey = (s: SessionSummary) =>
    `${s.session}:${s.worst?.seq ?? s.worst?.msg ?? s.worst?.state}`;

// Transient diagnostics are not in `agents`, so give them a readable name.
const SESSION_LABELS: Record<string, string> = {
    cornerman_test_agent: "Test agent",
};

const sessionLabel = (session: string, config: Config | null,
                      sessions?: SessionSummary[]) => {
    const agent = config?.agents.find((a) => a.session === session)?.name;
    if (agent) return agent;
    const live = sessions?.find((s) => s.session === session);
    if (live?.label) {
        return live.host_label ? `${live.host_label} · ${live.label}` : live.label;
    }
    return SESSION_LABELS[session] ?? session;
};

const cardFor = (s: SessionSummary, config: Config | null,
                 sessions?: SessionSummary[]): UiAlert | null => {
    const worst = s.worst;
    if (!worst || (worst.state !== "blocked" && worst.state !== "error")) return null;
    return {
        session: s.session,
        label: sessionLabel(s.session, config, sessions),
        state: worst.state,
        message: worst.msg ?? worst.state,
    };
};

export const CornermanOverlay = () => {
    useUIComposition?.(UIComposition.Notification);

    const config = useConfig();
    const { sessions, loaded: sessionsLoaded } = useSessions();
    const native = useNative();
    const qamVisible = useQamVisible();
    const inGame = useInGame();
    const previewName = useBackendPreview();
    // Preview is transient: it exists only while the QAM is open and a row is
    // focused/hovered.
    const preview = qamVisible ? previewName : null;
    const [screen, setScreen] = useState<Screen>(screenSize);
    const [qamInfo, setQamInfo] = useState<QamMeasureInfo>(() =>
        measureQamWidth(screen, config?.qam_widths));
    const [seen, setSeen] = useState<Set<string>>(new Set());
    const notified = useRef<Set<string>>(new Set());
    const doneSeeded = useRef(false);
    const finishedSeen = useRef<Map<string, number>>(new Map());
    const lastUi = useRef({ signature: "", at: 0 });
    const wasQamVisible = useRef(qamVisible);

    useEffect(() => {
        const onResize = () => setScreen(screenSize());
        window.addEventListener("resize", onResize);
        return () => window.removeEventListener("resize", onResize);
    }, []);

    useEffect(() => {
        setQamInfo(measureQamWidth(screen, config?.qam_widths));
    }, [screen, config?.qam_widths, qamVisible]);

    // Closing the QAM must also clear the shared preview state, even if the
    // QAM component stays mounted.
    useEffect(() => {
        const prev = wasQamVisible.current;
        wasQamVisible.current = qamVisible;
        if (prev && !qamVisible) void setPreviewSession(null).catch(() => {});
    }, [qamVisible]);

    // Focused agent's cards are considered seen; opening the QAM alone does not
    // mark anything. A new seq for the focused agent is also immediately seen.
    useEffect(() => {
        if (!qamVisible || !preview) return;
        setSeen((prev) => {
            let changed = false;
            const next = new Set(prev);
            for (const s of sessions) {
                if (s.session !== preview) continue;
                if (s.worst?.state !== "blocked" && s.worst?.state !== "error") continue;
                const key = alertKey(s);
                if (!next.has(key)) { next.add(key); changed = true; }
            }
            return changed ? next : prev;
        });
    }, [qamVisible, preview, sessions]);

    // Prune seen and alert-notification keys for alerts that are no longer live.
    useEffect(() => {
        const liveAlerts = new Set<string>();
        for (const s of sessions) {
            if (s.alive && (s.worst?.state === "blocked" || s.worst?.state === "error")) {
                liveAlerts.add(alertKey(s));
            }
        }
        setSeen((prev) => {
            if (prev.size === 0) return prev;
            let changed = false;
            const next = new Set<string>();
            for (const key of prev) {
                if (liveAlerts.has(key)) next.add(key);
                else changed = true;
            }
            return changed ? next : prev;
        });
        for (const key of notified.current) {
            if (key.startsWith("alert:") && !liveAlerts.has(key.slice("alert:".length))) {
                notified.current.delete(key);
            }
        }
    }, [sessions]);

    const gatedCards = useMemo(() => {
        if (!inGame) return [];
        const ranked = sessions
            .filter((s) => s.alive)
            .map((s) => ({ s, card: cardFor(s, config, sessions) }))
            .filter((x) => x.card && !seen.has(alertKey(x.s)))
            .sort((a, b) => (a.card!.state === "error" ? -1 : 1)
                - (b.card!.state === "error" ? -1 : 1));
        const cards = ranked.slice(0, 3)
            .map((x, i) => ({ ...x.card!, bounds: cardRect(screen, i) }));
        // Keep the three-card cap while still telling the player that agents are
        // waiting beyond it. The QAM rows list every agent; this is the summary.
        const overflow = Math.max(0, ranked.length - cards.length);
        if (overflow && cards.length) {
            const last = cards[cards.length - 1];
            last.message = `${last.message} · +${overflow} more`;
        }
        return cards;
    }, [inGame, sessions, config, seen, screen]);

    const livePreview = preview
        ? sessions.find((s) => s.session === preview && s.alive) : null;
    const cardStack = gatedCards.length * 60 + 12;
    const previewBounds = useMemo(
        () => (livePreview
            ? previewRect(screen, config, qamInfo.width, cardStack) : null),
        [livePreview, screen, config, qamInfo.width, cardStack],
    );
    const previewSession = livePreview?.session ?? null;

    // Done toasts once per record; working stays silent. A toast is the
    // only signal on Steam Home/QAM, so it is not gated on the game.
    useEffect(() => {
        if (!sessionsLoaded) return;
        const liveDoneKeys = new Set<string>();
        if (!doneSeeded.current) {
            doneSeeded.current = true;
            for (const s of sessions) {
                if (s.worst?.state === "done") {
                    notified.current.add(`done:${alertKey(s)}`);
                }
            }
            return;
        }
        for (const s of sessions) {
            if (s.worst?.state !== "done") continue;
            const key = `done:${alertKey(s)}`;
            liveDoneKeys.add(key);
            if (notified.current.has(key)) continue;
            notified.current.add(key);
            const label = sessionLabel(s.session, config, sessions);
            toaster?.toast?.({ title: "Cornerman", body: `${label} · done` });
        }
        for (const key of notified.current) {
            if (key.startsWith("done:") && !liveDoneKeys.has(key)) {
                notified.current.delete(key);
            }
        }
    }, [sessions, sessionsLoaded, config]);

    // Pi (and similar agents) finish with `idle`, not `done`, so the daemon
    // records a working/blocked -> idle completion. Toast it once, but do not
    // resurrect an old completion after a plugin reload.
    useEffect(() => {
        const liveFinished = new Set<string>();
        for (const s of sessions) {
            const f = s.finished;
            if (!f) continue;
            liveFinished.add(s.session);
            const key = f.finished_seq ?? f.seq;
            if (finishedSeen.current.get(s.session) === key) continue;
            finishedSeen.current.set(s.session, key);
            if (f.at && Date.now() / 1000 - f.at > 30) continue;
            const label = sessionLabel(s.session, config, sessions);
            toaster?.toast?.({
                title: "Cornerman", body: `${label} · ${f.msg || "done"}`,
            });
        }
        for (const session of finishedSeen.current.keys()) {
            if (!liveFinished.has(session)) finishedSeen.current.delete(session);
        }
    }, [sessions, config]);

    // If native cannot cover the current context, the cards are transient
    // toasts (the rows still carry the persistent color in the QAM). Native
    // cards only render in-game, so an out-of-game or unavailable renderer
    // must still surface a blocked/error request visibly.
    const nativeActive = !!config?.native && !!native
        && (native.running || native.starting);
    const nativeKnown = native !== null;
    useEffect(() => {
        if (!nativeKnown || (nativeActive && inGame)) return;
        for (const s of sessions) {
            const worst = s.worst;
            if (!s.alive || !worst
                || (worst.state !== "blocked" && worst.state !== "error")) continue;
            if (seen.has(alertKey(s))) continue;
            const key = `alert:${alertKey(s)}`;
            if (notified.current.has(key)) continue;
            notified.current.add(key);
            toaster?.toast?.({
                title: worst.state === "error"
                    ? "Cornerman error" : "Cornerman question",
                body: `${sessionLabel(s.session, config, sessions)} — ${worst.msg ?? worst.state}`,
            });
        }
    }, [nativeActive, nativeKnown, inGame, sessions, seen, config]);

    let mode: UiState["mode"] = "hidden";
    if (previewBounds && gatedCards.length) mode = "mixed";
    else if (previewBounds) mode = "preview";
    else if (gatedCards.length) mode = "alert";

    useEffect(() => {
        if (!config?.native) return;
        const payload: UiState = {
            mode,
            session: previewSession ?? "",
            preview: previewSession,
            bounds: previewBounds ? {
                x: Math.round(previewBounds.x),
                y: Math.round(previewBounds.y),
                width: Math.round(previewBounds.width),
                height: Math.round(previewBounds.height),
            } : null,
            render_w: config.overlay.render_w,
            render_h: config.overlay.render_h,
            opacity: config.native_opacity,
            alerts: gatedCards,
            qam: qamVisible,
            dpr: screen.dpr,
            screen_w: Math.round(screen.width),
            screen_h: Math.round(screen.height),
            qam_w: qamInfo.width,
            qam_candidates: qamInfo.candidates,
            qam_source: qamInfo.source,
            build: BUILD,
        };
        const signature = JSON.stringify(payload);
        const now = Date.now();
        if (signature === lastUi.current.signature
            && now - lastUi.current.at < 1200) return;
        lastUi.current = { signature, at: now };
        void setUi(payload).catch(() => {});
    }, [config?.native, mode, previewSession, previewBounds?.x, previewBounds?.y,
        previewBounds?.width, previewBounds?.height, config?.overlay.render_w,
        config?.overlay.render_h, config?.native_opacity, gatedCards, qamVisible,
        screen.width, screen.height, screen.dpr, qamInfo.width,
        qamInfo.candidates, qamInfo.source]);

    // Diagnostics.
    useEffect(() => {
        (globalThis as any).__cornermanInGame = inGame;
        (globalThis as any).__cornermanScreen = screen;
        (globalThis as any).__cornermanBounds = previewBounds;
        (globalThis as any).__cornermanActive = Boolean(previewSession);
        (globalThis as any).__cornermanQamWidth = qamInfo.width;
        (globalThis as any).__cornermanQamWidthAuto = qamInfo.autoWidth;
        (globalThis as any).__cornermanQamWidthSource = qamInfo.source;
        (globalThis as any).__cornermanQamWindowWidth = qamInfo.windowWidth;
        (globalThis as any).__cornermanQamCandidates = qamInfo.candidates;
        (globalThis as any).__cornermanQamClassNames = qamInfo.classNames;
    }, [inGame, screen, previewBounds, previewSession, qamInfo]);

    const absorbPreviewTouch = (event: any) => {
        event.preventDefault();
        event.stopPropagation();
        (globalThis as any).__cornermanShieldTapAt = Date.now();
        const restore = () => {
            const win = quickAccessWindow();
            try { win?.focus?.(); } catch { /* ignore */ }
        };
        restore();
        setTimeout(restore, 0);
        setTimeout(restore, 50);
    };

    if (!previewBounds) return null;
    return (
        <div
            data-cornerman-preview-shield="1"
            onPointerDown={absorbPreviewTouch}
            onMouseDown={absorbPreviewTouch}
            onTouchStart={absorbPreviewTouch}
            onClick={absorbPreviewTouch}
            style={{
                position: "fixed",
                left: `${Math.round(previewBounds.x)}px`,
                top: `${Math.round(previewBounds.y)}px`,
                width: `${Math.round(previewBounds.width)}px`,
                height: `${Math.round(previewBounds.height)}px`,
                background: "transparent",
                pointerEvents: "auto",
                touchAction: "none",
                zIndex: 9999,
            }}
        />
    );
};
