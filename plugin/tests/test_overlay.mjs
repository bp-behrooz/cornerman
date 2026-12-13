// L4: the overlay policy and QAM with no Steam — real React, mocked @decky/ui.
// Asserts the /ui payload (preview + sticky cards), in-game gate, focus/seen
// behavior, web fallback, and the auto-saving agents QAM.
// Run: node plugin/tests/test_overlay.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";
import { chromium } from "playwright";

const here = path.dirname(fileURLToPath(import.meta.url));
execFileSync(process.execPath, [path.join(here, "harness/build.mjs")], { stdio: "inherit" });

const browser = await chromium.launch();
try {
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
await page.goto("file://" + path.join(here, "harness/index.html"));
await sleep(500);

const calls = () => page.evaluate(() => window.__calls);
const api = () => page.evaluate(() => window.__apiCalls);
const ui = () => page.evaluate(() => window.__ui);
const panelText = () => page.evaluate(() => document.getElementById("settings").innerText);
const last = (all, kind) => all.filter((c) => c[0] === kind).at(-1);
const of = (all, kind) => all.filter((c) => c[0] === kind);

const waitFor = async (fn, label, timeout = 5000) => {
    const deadline = Date.now() + timeout;
    let lastValue;
    while (Date.now() < deadline) {
        try {
            lastValue = await fn();
            if (lastValue) return lastValue;
        } catch (e) {
            lastValue = e;
        }
        await sleep(80);
    }
    throw new Error(`timed out waiting for ${label}: ${lastValue}`);
};


// --- native policy: hidden, then sticky cards -----------------------------
let payload = await waitFor(async () => {
    const p = await ui();
    return p && p.mode === "hidden" ? p : null;
}, "initial hidden /ui payload");
assert.equal(payload.alerts.length, 0, "no cards on Steam Home");
assert.equal(payload.preview, null);

// Out of game a blocked request cannot be a native card, so it must still
// reach the user as a toast.
await waitFor(async () => (await calls()).some(
    (c) => c[0] === "toast" && /Approve deploy/.test(JSON.stringify(c))),
    "out-of-game blocked toast");
let all = await calls();
assert.equal(of(all, "toast").length, 1, "out-of-game blocked request toasts");
assert.match(JSON.stringify(all.find((c) => c[0] === "toast")),
             /Review.*Approve deploy/,
             "toast names the blocked agent and message");

await page.evaluate(() => { window.__inGame = true; });
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.alerts.length === 1 ? p : null;
}, "blocked card in game");
assert.equal(payload.mode, "alert");
assert.equal(payload.alerts[0].label, "Review");
assert.equal(payload.alerts[0].state, "blocked");
assert.ok(payload.alerts[0].bounds && payload.alerts[0].bounds.width > 100,
          "card carries bounds for native");
assert.equal(payload.alerts[0].bounds.x, 12, "cards stack top-left");

// In game the native card owns the notification; no duplicate toast.
await sleep(300);
all = await calls();
assert.equal(of(all, "toast").length, 1, "in-game card does not also toast");

// Working is row-only; done is a single toast.
await page.evaluate(() => {
    const s = window.__sessions.find((x) => x.session === "remote-pi");
    s.worst = { id: "r2", state: "done", msg: "Applied", seq: 10 };
});
await waitFor(async () => (await calls()).some(
    (c) => c[0] === "toast" && /done/.test(JSON.stringify(c))), "done toast");
all = await calls();
assert.match(JSON.stringify(last(all, "toast")), /Remote pi.*done/,
             "done toast names the agent");

// Pi finishes with idle, so the daemon sends a `finished` completion instead
// of a `done` record. It still gets one toast, and the row reads done.
await page.evaluate(() => {
    const s = window.__sessions.find((x) => x.session === "remote-pi");
    s.worst = { id: "", state: "idle", msg: "All done", seq: 11 };
    s.finished = { id: "finished", state: "done", msg: "All done",
                   seq: 11, finished_seq: 1, at: Date.now() / 1000 };
});
await waitFor(async () => (await calls()).some(
    (c) => c[0] === "toast" && /All done/.test(JSON.stringify(c))),
    "idle completion toast");
await sleep(400);  // subsequent status polls must not repeat it
all = await calls();
assert.equal(of(all, "toast").filter(
    (c) => /All done/.test(JSON.stringify(c))).length, 1,
    "idle completion toasts exactly once");
const finishedRow = await panelText();
assert.match(finishedRow, /Remote pi[\s\S]*?done · All done/,
             "completion shows as a done row in the QAM");

// Max 3 cards, errors first.
await page.evaluate(() => {
    window.__setSessions([
        { session: "remote-pi", alive: true, worst: { id: "e", state: "error", msg: "tests failed", seq: 20 } },
        { session: "review", alive: true, worst: { id: "b", state: "blocked", msg: "Approve?", seq: 21 } },
        { session: "x1", alive: true, worst: { id: "x", state: "blocked", msg: "x1?", seq: 22 } },
        { session: "x2", alive: true, worst: { id: "y", state: "blocked", msg: "x2?", seq: 23 } },
        { session: "x3", alive: true, worst: { id: "z", state: "blocked", msg: "x3?", seq: 24 } },
    ]);
});
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.alerts.length === 3 ? p : null;
}, "three-card cap");
assert.equal(payload.alerts[0].state, "error", "errors sort first");
assert.equal(new Set(payload.alerts.map((a) => a.session)).size, 3,
             "one card per agent");
assert.match(payload.alerts[2].message, /\+2 more/,
             "the third card reports agents beyond the cap");

// --- focus preview + seen-by-focus ---------------------------------------
await page.evaluate(() => {
    window.__setSessions([
        { session: "remote-pi", alive: true,
          worst: { id: "w", state: "working", msg: "Reading", seq: 30 } },
        { session: "review", alive: true,
          worst: { id: "b", state: "blocked", msg: "Approve deploy?", seq: 31 } },
    ]);
});
await waitFor(async () => (await ui()).alerts.length === 1, "review card");

const remote = page.locator('[data-agent="Remote pi"]');
await remote.hover();
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.mode === "mixed" && p.preview === "remote-pi" ? p : null;
}, "hover preview payload");
assert.equal(payload.bounds.width, 992,
             "preview fills the space left of the measured QAM");
assert.equal(payload.bounds.x, 0, "preview touches the screen edge");
assert.equal(await page.evaluate(() => window.__cornermanQamWidth), 288,
             "QAM width is measured from its sidebar element");
assert.equal(await page.evaluate(() => window.__cornermanQamWidthSource),
             "floor", "QAM width uses the 22% floor");
assert.ok(payload.bounds.height > 50, "preview has a panel rectangle");
assert.equal(payload.session, "remote-pi");
assert.equal(payload.render_w, 1280);
assert.equal(payload.render_h, 720);
assert.equal(payload.opacity, 0.82);
assert.equal(payload.alerts.length, 1, "other agent's card stays while previewing");

// R3 sends Enter while this agent's preview is up. Steam delivers button
// messages to plugins (41 = right-stick click); the state-change API that used
// to carry sRightStickY is absent on real builds, so the harness mirrors that.
await page.evaluate(() => window.__button(0, 41, true));
const enterKey = await waitFor(async () =>
    (await api()).find((call) => call[0] === "send_key" && call[2] === "enter"),
    "R3 enter");
assert.equal(enterKey[1], "remote-pi", "enter targets the previewed agent");
await page.evaluate(() => window.__button(0, 41, false));

// L3 is the arrow modifier and must not send anything on its own. The stick
// axis is read by the daemon (daemon/tests/test_input.py), because Steam never
// exposes it to plugin JS.
await page.evaluate(() => window.__button(0, 25, true));
await page.evaluate(() => window.__button(0, 25, false));
assert.equal((await api()).filter((c) => c[0] === "send_key").length, 1,
             "L3 alone sends no key");

// The wheel uses the same path (desktop/trackpad). Put the pointer in the
// middle of the console, as a player would, and re-assert gamepad focus so the
// preview survives leaving the row.
const consoleMid = {
    x: payload.bounds.x + payload.bounds.width / 2,
    y: payload.bounds.y + payload.bounds.height / 2,
};
await page.mouse.move(consoleMid.x, consoleMid.y);
await page.evaluate(() => window.__focusables["Remote pi"].onFocus());
await waitFor(async () => (await ui()).preview === "remote-pi",
              "preview survives pointer over console");
await page.mouse.wheel(0, 120);
const wheelScroll = await waitFor(async () =>
    (await api()).find((call) => call[0] === "scroll_preview" && call[2] < 0),
    "wheel preview scroll");
assert.equal(wheelScroll[1], "remote-pi", "wheel scroll targets the preview");
// Tapping the preview shield bounces focus back to the QAM window and ignores
// the brief transient window.blur while document.hasFocus() remains true.
const shield = page.locator('[data-cornerman-preview-shield="1"]');
await waitFor(async () => (await shield.count()) === 1, "preview shield mounts");
await page.evaluate(() => { window.__qamFocusCalls = 0; });
await shield.click();
await page.evaluate(() => window.dispatchEvent(new Event("blur")));
await sleep(200);
assert.ok(
    await page.evaluate(() => (window.__qamFocusCalls || 0) > 0),
    "tapping preview shield restores QAM window focus"
);
assert.equal((await ui()).preview, "remote-pi",
             "preview survives shield tap + transient blur");
// The gamepad focus we re-asserted for the wheel test is still held; blur it
// before continuing with the hover-driven cases.
await page.evaluate(() => window.__focusables["Remote pi"].onBlur());
await waitFor(async () => (await ui()).preview === null, "preview clears on blur");
await waitFor(async () => (await shield.count()) === 0, "preview shield unmounts when hidden");
const keysBefore = (await api()).filter((c) => c[0] === "send_key").length;
await page.evaluate(() => window.__button(0, 41, false));
await page.evaluate(() => window.__button(0, 41, true));
await sleep(300);
assert.equal((await api()).filter((c) => c[0] === "send_key").length,
             keysBefore, "key buttons do nothing without a preview");

// Hovering the card owner marks that seq seen; opening the QAM alone did not.
const review = page.locator('[data-agent="Review"]');
await review.hover();
await waitFor(async () => (await ui()).preview === "review", "review preview");
await page.mouse.move(5, 5);
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.preview === null ? p : null;
}, "preview closed");
assert.equal(payload.alerts.length, 0, "focusing the owner dismissed its card");

// A new seq while that agent is focused is seen (row/TTS only, no card).
await review.hover();
await page.evaluate(() => {
    const s = window.__sessions.find((x) => x.session === "review");
    s.worst = { id: "b2", state: "blocked", msg: "And this?", seq: 32 };
});
await sleep(500);
assert.equal((await ui()).alerts.length, 0,
             "new seq for the focused agent is already seen");
await page.mouse.move(5, 5);
await waitFor(async () => (await ui()).preview === null,
              "preview clears before the next record");
await page.evaluate(() => {
    const s = window.__sessions.find((x) => x.session === "review");
    s.worst = { id: "b3", state: "blocked", msg: "New question", seq: 33 };
});
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.alerts.length === 1 ? p : null;
}, "new seq after blur shows a card");
assert.equal(payload.alerts[0].message, "New question");

// In-game gate: no cards on Steam Home, preview still works.
await page.evaluate(() => { window.__inGame = false; });
await waitFor(async () => (await ui()).alerts.length === 0, "cards gated off");
await remote.hover();
await waitFor(async () => (await ui()).preview === "remote-pi", "preview without game");
assert.equal((await ui()).mode, "preview", "preview bypasses the in-game gate");
await page.mouse.move(5, 5);
await waitFor(async () => (await ui()).preview === null,
              "preview clears before hovering stopped agent");

// --- QAM: agents list, A/X/Y, edit-only detail ---------------------------
let text = await panelText();
assert.match(text, /Remote pi/);
assert.match(text, /A Start\/Talk · X Stop · Y Manage/);
assert.match(text, /blocked/, "rows carry the notification color/state");

const local = page.locator('[data-agent="Local shell"]');
await local.hover();
assert.equal(await ui().then((p) => p.preview), null,
             "stopped agent does not preview");
assert.deepEqual(
    await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap),
    { 1: "Start", 4: "Manage" },
    "stopped classic agent shows Start + Manage and omits Stop and stick clicks"
);
await local.click();
await waitFor(async () => (await api()).some((c) => c[0] === "start_agent"),
              "A starts a stopped agent");
let callsNow = await api();
assert.ok(callsNow.some((c) => c[0] === "start_agent" && c[1] === "Local shell"));
await waitFor(async () => !/stopped/.test(await local.innerText()),
              "local agent is alive");
assert.deepEqual(
    await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap),
    { 1: "Talk", 3: "Stop", 4: "Manage" },
    "live classic agent shows Talk/Stop/Manage with no stick-click keys"
);
// Talking when STT is missing fails fast with a clear Settings -> Audio toast.
await page.evaluate(() => { window.__voiceAvailable = false; });
await local.click();
await waitFor(async () => (await calls()).some(
    (c) => c[0] === "toast" && /Settings.*Audio/i.test(JSON.stringify(c))),
    "missing STT toast points to Settings -> Audio");
assert.equal(
    await page.evaluate(() => window.__voice?.recording ?? false),
    false,
    "missing STT does not enter recording state"
);
await page.evaluate(() => { window.__voiceAvailable = true; });
await local.click();
await waitFor(async () => (await api()).some((c) => c[0] === "ptt_start"),
              "A talks to a running agent");
await waitFor(async () => (await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap[1])) === "Send",
              "recording flips A action description to Send");
callsNow = await api();
assert.ok(callsNow.some((c) => c[0] === "ptt_start" && c[2] === "local-shell"),
          "talk targets the focused agent's session");
await local.click();
await waitFor(async () => (await api()).some((c) => c[0] === "ptt_stop"),
              "A sends the take");

await remote.hover();
await page.evaluate(() => window.__focusables["Remote pi"].onSecondaryButton());
await waitFor(async () => (await api()).some((c) => c[0] === "stop_agent"
                                             && c[1] === "Remote pi"),
              "X stops the focused agent");

await local.hover();
await page.evaluate(() => window.__focusables["Local shell"].onOptionsButton());
await sleep(200);
text = await panelText();
assert.match(text, /saved automatically/);
assert.equal(await page.getByLabel("Working dir").count(), 1,
             "detail has the working-dir field");
assert.doesNotMatch(text, /Show/, "detail has no Show control");
assert.doesNotMatch(text, /Talk/, "detail is edit-only");

// New agent auto-saves after a name/command/cwd edit.
await page.getByRole("button", { name: "← Agents" }).click();
await page.getByRole("button", { name: "New agent" }).click();
await page.getByLabel("Name").fill("Build bot");
await page.getByLabel("Command").fill("make");
await page.getByLabel("Working dir").fill("~/build");
await waitFor(async () => (await api()).some((c) => c[0] === "save_agent"
                                             && c[1] === "Build bot"),
              "new agent auto-save");
callsNow = await api();
assert.ok(callsNow.some((c) => c[0] === "save_agent" && c[1] === "Build bot"
                         && c[2] === "make" && c[3] === "~/build"));
await page.getByRole("button", { name: "← Agents" }).click();
assert.match(await panelText(), /Build bot/);

// Unified New agent -> Type: Rex server (across Steam popup focus loss + remount) -> per-server section -> Y Manage -> Delete.
await page.getByRole("button", { name: "New agent" }).click();
await page.getByLabel("Type").click();
await page.evaluate(() => { window.__qamVisible = false; });
await sleep(450);
await page.getByLabel("Type").selectOption("rex");
await waitFor(async () => (await page.getByLabel("Endpoint").count()) === 1,
              "rex form visible under New agent despite QAM focus loss");
await page.evaluate(() => window.__remountSettings());
await sleep(450);
await page.evaluate(() => { window.__qamVisible = true; });
await waitFor(async () => (await page.getByLabel("Endpoint").count()) === 1,
              "rex form survives remount");
await page.getByLabel("Label").fill("devbox");
await page.getByLabel("Endpoint").fill("ssh://devbox");
await page.evaluate(() => {
    window.__unknownSshHosts = {
        devbox: {
            host: "devbox",
            hostname: "devbox",
            port: 22,
            key_type: "ssh-ed25519",
            fingerprint: "SHA256:testfp123",
            known_hosts_line: "devbox ssh-ed25519 AAAA",
            known_hosts_file: "/tmp/kh",
        },
    };
});
await page.getByRole("button", { name: "Add server" }).click();
await waitFor(async () => /Unknown SSH host: devbox/.test(await panelText()),
              "unknown SSH host prompt shown on Add server");
assert.match(await panelText(), /SHA256:testfp123/);
await page.getByRole("button", { name: "Trust & add" }).click();
await waitFor(async () => (await api()).some(
    (c) => c[0] === "trust_ssh_host" && c[1] === "devbox ssh-ed25519 AAAA"),
    "trust_ssh_host called from Trust & add");
await waitFor(async () => (await api()).some(
    (c) => c[0] === "save_rex_host" && c[1] === "devbox" && c[2] === "ssh://devbox"),
    "add rex server succeeds after trusting host");
await page.evaluate(() => {
    window.__setSessions([
        ...window.__sessions,
        {
            session: "rex_devbox_1",
            alive: true,
            exit: null,
            records: 0,
            worst: null,
            source: "rex",
            host_id: "devbox",
            host_label: "devbox",
            rex_session_id: "s-foo",
            rex_session_label: "foo",
            rex_block_label: "pi",
            label: "foo · pi",
        },
        {
            session: "rex_devbox_2",
            alive: true,
            exit: null,
            records: 0,
            worst: null,
            source: "rex",
            host_id: "devbox",
            host_label: "devbox",
            rex_session_id: "s-foo",
            rex_session_label: "foo",
            rex_block_label: "claude",
            label: "foo · claude",
        },
        {
            session: "rex_devbox_3",
            alive: true,
            exit: null,
            records: 0,
            worst: null,
            source: "rex",
            host_id: "devbox",
            host_label: "devbox",
            rex_session_id: "s-bar",
            rex_session_label: "bar",
            rex_block_label: "opencode",
            label: "bar · opencode",
        },
        {
            session: "rex_devbox_4",
            alive: true,
            exit: null,
            records: 0,
            worst: null,
            source: "rex",
            host_id: "devbox",
            host_label: "devbox",
            rex_session_id: "s-bar",
            rex_session_label: "bar",
            rex_block_label: "agy",
            label: "bar · agy",
        },
    ]);
});
const whFooSection = page.locator('[data-panel="devbox · foo"]');
const whBarSection = page.locator('[data-panel="devbox · bar"]');
await waitFor(async () => /claude/.test(await whFooSection.innerText().catch(() => "")),
              "per-session section shows tabs for foo");
const whFooText = await whFooSection.innerText();
assert.ok(whFooText.indexOf("pi") < whFooText.indexOf("claude"),
          "foo tabs keep order pi then claude");
assert.doesNotMatch(whFooText, /foo · pi/,
                    "foo tab row does not repeat session prefix");
assert.equal((whFooText.match(/devbox/g) || []).length, 1,
             "server label appears only in foo section header");

await waitFor(async () => /agy/.test(await whBarSection.innerText().catch(() => "")),
              "per-session section shows tabs for bar");
const whBarText = await whBarSection.innerText();
assert.ok(whBarText.indexOf("opencode") < whBarText.indexOf("agy"),
          "bar tabs keep order opencode then agy");
assert.doesNotMatch(whBarText, /bar · opencode/,
                    "bar tab row does not repeat session prefix");
assert.equal((whBarText.match(/devbox/g) || []).length, 1,
             "server label appears only in bar section header");
await page.evaluate(() => window.__focusables["rex_devbox_1"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "rex_devbox_1",
              "focus Rex pane for L3 footer check");
assert.equal(
    await page.evaluate(() => window.__focusables["rex_devbox_1"].actionDescriptionMap[3]),
    "Close",
    "Rex pane X action defaults to Close"
);
assert.equal(
    await page.evaluate(() => window.__focusables["rex_devbox_1"].actionDescriptionMap[15]),
    undefined,
    "Rex pane does not set LSTICK_CLICK in actionDescriptionMap"
);
assert.equal(
    await page.evaluate(() => window.__focusables["rex_devbox_1"].actionDescriptionMap[16]),
    undefined,
    "Rex pane does not set RSTICK_CLICK in actionDescriptionMap"
);
await page.evaluate(() => window.__button(0, 25, true));
await waitFor(async () =>
    (await page.evaluate(() => window.__focusables["rex_devbox_1"].actionDescriptionMap[3])) === "Escape",
    "L3 held flips Rex pane X action to Escape");
await page.evaluate(() => window.__button(0, 25, false));
await waitFor(async () =>
    (await page.evaluate(() => window.__focusables["rex_devbox_1"].actionDescriptionMap[3])) === "Close",
    "releasing L3 restores Rex pane X action to Close");
await page.evaluate(() => window.__focusables["rex_devbox_1"].onGamepadBlur());
await waitFor(async () => (await ui()).preview === null, "blur Rex pane");

await page.evaluate(() => window.__focusables["Local shell"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "local-shell",
              "focus Local shell for L3 footer check");
assert.equal(
    await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap[3]),
    "Stop",
    "classic agent X action defaults to Stop"
);
await page.evaluate(() => window.__button(0, 25, true));
await waitFor(async () =>
    (await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap[3])) === "Escape",
    "L3 held flips classic agent X action to Escape");
await page.evaluate(() => window.__button(0, 25, false));
await waitFor(async () =>
    (await page.evaluate(() => window.__focusables["Local shell"].actionDescriptionMap[3])) === "Stop",
    "releasing L3 restores classic agent X action to Stop");
await page.evaluate(() => window.__focusables["Local shell"].onGamepadBlur());
await waitFor(async () => (await ui()).preview === null, "blur Local shell");

const hintWhiteSpace = await page.evaluate(() => {
    const divs = Array.from(document.querySelectorAll("#settings div"));
    const el = divs.find((d) => d.textContent?.includes("Preview: right stick scrolls"));
    return el ? getComputedStyle(el).whiteSpace : null;
});
assert.equal(hintWhiteSpace, "normal", "controls hint wraps instead of clipping");

await page.evaluate(() => window.__focusables["rex_devbox_1"].onOptionsButton());
await waitFor(async () => /Rex server/.test(await panelText()),
              "Y Manage on Rex pane opens Rex server detail");
await page.getByRole("button", { name: "Delete" }).click();
await waitFor(async () => (await api()).some(
    (c) => c[0] === "delete_rex_host" && c[1] === "devbox"),
    "delete rex server");
await waitFor(async () => (await page.locator('[data-panel="devbox · foo"]').count()) === 0
                              && (await page.locator('[data-panel="devbox · bar"]').count()) === 0,
              "deleted rex server sections disappear");

// Classic SSH agent unknown host -> inline Trust & start on main page.
await page.evaluate(() => {
    window.__unknownSshHosts = {
        agent: {
            host: "agent",
            hostname: "agent",
            port: 22,
            key_type: "ssh-ed25519",
            fingerprint: "SHA256:classicfp456",
            known_hosts_line: "agent ssh-ed25519 BBBB",
            known_hosts_file: "/tmp/kh",
        },
    };
});
await remote.click();
await waitFor(async () => /Unknown SSH host: agent/.test(await panelText()),
              "classic ssh agent shows inline host key prompt");
assert.match(await panelText(), /SHA256:classicfp456/);
await page.getByRole("button", { name: "Trust & start" }).click();
await waitFor(async () => (await api()).some(
    (c) => c[0] === "trust_ssh_host" && c[1] === "agent ssh-ed25519 BBBB"),
    "trust_ssh_host called from Trust & start");
await waitFor(async () => !/stopped/.test(await remote.innerText()),
              "classic ssh agent starts after Trust & start");

// --- appearance: auto-save, no Save button -------------------------------
// Move the mouse off the agent rows before triggering gamepad focus so
// collapsing the SSH banner above does not trigger onMouseEnter(clearFocus).
await page.mouse.move(0, 0);
// Gamepad focus (not mouse hover) must move the preview between rows.
await page.evaluate(() => window.__focusables["Review"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "review",
              "gamepad focus previews the row");
await page.evaluate(() => window.__focusables["Local shell"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "local-shell",
              "gamepad focus moves the preview");
await page.evaluate(() => window.__focusables["Local shell"].onGamepadBlur());
await waitFor(async () => (await ui()).preview === null,
              "gamepad blur clears the preview");
await local.hover();
await waitFor(async () => (await ui()).preview === "local-shell",
              "preview before window blur");
await page.evaluate(() => window.dispatchEvent(new Event("blur")));
await waitFor(async () => (await ui()).preview === null,
              "window blur clears the preview");
await page.evaluate(() => window.__focusables["Local shell"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "local-shell",
              "preview before QAM close");
await page.evaluate(() => { window.__qamVisible = false; });
await waitFor(async () => (await ui()).preview === null,
              "QAM close clears the preview");
await page.evaluate(() => { window.__qamVisible = true; });
await waitFor(async () => page.evaluate(() => window.__cornermanQam === true),
              "QAM visible flag");
// When QuickAccess nav tree is still active (e.g. Steam Home tap stole DOM
// focus), QAM must stay visible and previews/focus must survive.
await page.evaluate(() => window.__focusables["Local shell"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "local-shell",
              "preview before navActive blur test");
await page.evaluate(() => {
    window.__navTrees[0].BIsActiveFocus = () => true;
    window.__qamVisible = false;
});
await waitFor(async () => page.evaluate(() => window.__cornermanQamNavActive === true),
              "navActive becomes true");
await page.evaluate(() => window.dispatchEvent(new Event("blur")));
await sleep(400);
assert.equal(await page.evaluate(() => window.__cornermanQam), true,
             "QAM stays visible while QuickAccess nav tree is active");
assert.equal((await ui()).preview, "local-shell",
             "preview survives blur while QuickAccess nav tree is active");
await page.evaluate(() => window.__focusables["Review"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "review",
              "gamepad navigation still switches preview while nav tree is active");
await page.evaluate(() => {
    window.__navTrees[0].BIsActiveFocus = () => false;
});
await waitFor(async () => (await ui()).preview === null,
              "preview clears when nav tree becomes inactive");
await page.evaluate(() => {
    delete window.__navTrees[0].BIsActiveFocus;
    window.__qamVisible = true;
});
await waitFor(async () => page.evaluate(() => window.__cornermanQam === true),
              "QAM visible flag restored");
await page.evaluate(() => window.__focusables["Local shell"].onGamepadFocus());
await waitFor(async () => (await ui()).preview === "local-shell",
              "preview before opening a subpage");
await page.getByRole("button", { name: "Appearance" }).focus();
await waitFor(async () => (await ui()).preview === null,
              "focusing a settings button clears the preview");
await page.getByRole("button", { name: "Appearance" }).click();
await waitFor(async () => /Overlay opacity/.test(await panelText()),
              "appearance opens");
assert.doesNotMatch(await panelText(), /\bSave\b/, "appearance has no Save button");
await page.getByLabel("Render resolution").selectOption("1600x1200");
await waitFor(async () => (await api()).some((c) => c[0] === "set_overlay"
                                             && c[1] === 1600 && c[2] === 1200),
              "resolution auto-save");
// A remount right after a dropdown choice must keep the new resolution.
await page.evaluate(() => window.__remountSettings());
await waitFor(async () => /Overlay opacity/.test(await panelText()),
              "appearance survives the resolution remount");
assert.equal(await page.getByLabel("Render resolution").inputValue(),
             "1600x1200", "resolution survives a remount");
await page.getByLabel("Overlay opacity (native)").evaluate((el) => {
    const setValue = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, "value").set;
    setValue.call(el, "0.5");
    el.dispatchEvent(new Event("input", { bubbles: true }));
});
await waitFor(async () => (await api()).some((c) => c[0] === "set_native_opacity"
                                             && c[1] === 0.5),
              "opacity auto-save");
callsNow = await api();
const overlaySaves = callsNow.filter((c) => c[0] === "set_overlay");
assert.equal(overlaySaves.at(-1)[1], 1600, "resolution persisted");

// B steps back to the agent list instead of closing the QAM.
await page.evaluate(() => window.__focusable.onCancelButton?.());
await waitFor(async () => {
    const text = await panelText();
    return /A Start\/Talk/.test(text) && !/Overlay opacity/.test(text);
}, "B returns to the agent list");

// A Decky remount (dropdown close) must keep the current subpage.
await page.getByRole("button", { name: "Appearance" }).click();
await page.evaluate(() => window.__remountSettings());
await waitFor(async () => /Appearance/.test(await panelText()),
              "subpage survives a remount");
assert.match(await panelText(), /Overlay opacity/);
await page.evaluate(() => window.__focusable.onCancelButton?.());
await waitFor(async () => {
    const text = await panelText();
    return /A Start\/Talk/.test(text) && !/Overlay opacity/.test(text);
}, "B after remount returns to the agent list");

// --- audio: volume + test voice ------------------------------------------
await page.getByRole("button", { name: "Audio" }).click();
assert.doesNotMatch(await panelText(), /\bSave\b/, "audio has no Save button");
await page.getByLabel("TTS volume").evaluate((el) => {
    const setValue = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, "value").set;
    setValue.call(el, "35");
    el.dispatchEvent(new Event("input", { bubbles: true }));
});
await waitFor(async () => (await api()).some((c) => c[0] === "set_tts_volume"
                                             && c[1] === 35),
              "volume auto-save");
await page.getByRole("button", { name: "Test voice" }).click();
await waitFor(async () => (await api()).some((c) => c[0] === "test_tts"),
              "test voice");
await page.getByLabel("Microphone").selectOption("mic.test");
await waitFor(async () => (await api()).some((c) => c[0] === "set_source"
                                             && c[1] === "mic.test"),
              "mic auto-save");
await page.getByLabel("Speak blocked/error").check();
await waitFor(async () => (await api()).some((c) => c[0] === "set_tts"
                                             && c[1] === true),
              "tts toggle");
// Scripted voice setup button appears when STT/TTS are missing, then hides after install.
await page.evaluate(() => {
    window.__voiceAvailable = false;
    window.__voiceSetup = { running: false, state: "idle", step: "", error: null };
    window.__remountSettings();
});
await waitFor(async () => /Install voice support/.test(await panelText()),
              "Install voice support shown when STT/TTS missing");
await page.getByRole("button", { name: "Install voice support" }).click();
await waitFor(async () => (await api()).some((c) => c[0] === "install_voice"),
              "install_voice invoked from QAM Audio");
await waitFor(async () => /base\.en · ready/.test(await panelText())
                              && !/Install voice support/.test(await panelText()),
              "voice status refreshes and install button hides when ready");
// onButtonDown is the second path for builds that do not deliver onCancelButton.
await page.evaluate(() => {
    const event = { detail: { button: 2 }, preventDefault() {}, stopPropagation() {} };
    window.__focusable.onButtonDown?.(event);
});
await waitFor(async () => {
    const text = await panelText();
    return /A Start\/Talk/.test(text) && !/TTS volume/.test(text);
}, "B from audio returns to the agent list");

// --- QamTextField: Enter advances focus / dismisses at end ----------------
const activeLabel = () => page.evaluate(() => {
    const el = document.activeElement;
    if (!el) return null;
    return el.getAttribute("aria-label") || el.textContent?.trim() || el.tagName;
});

// 1) Rex server editor: Label -> Endpoint -> Test button
await page.getByRole("button", { name: "New agent" }).click();
await waitFor(async () => /New agent/.test(await panelText()),
              "new agent opens for Enter test");
await page.getByLabel("Type").selectOption("rex");
await waitFor(async () => (await page.getByLabel("Endpoint").count()) === 1,
              "rex server fields appear for Enter test");
await page.getByLabel("Label").focus();
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Endpoint",
             "Enter on Label moves focus to Endpoint");
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Test",
             "Enter on Endpoint blurs input and focuses Test button");

// 2) Classic agent editor (non-SSH -> blur on last field; SSH -> Check SSH host)
await page.getByLabel("Type").selectOption("classic");
await waitFor(async () => (await page.getByLabel("Working dir").count()) === 1,
              "classic agent fields appear for Enter test");
await page.getByLabel("Name").focus();
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Command",
             "Enter on Name moves focus to Command");
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Working dir",
             "Enter on Command moves focus to Working dir");
await page.keyboard.press("Enter");
assert.equal(await page.evaluate(() => document.activeElement?.tagName), "BODY",
             "Enter on Working dir without following button blurs input");

await page.getByLabel("Command").fill("ssh devbox");
await page.getByLabel("Working dir").focus();
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Check SSH host",
             "Enter on Working dir moves focus to Check SSH host button");

await page.getByRole("button", { name: "← Agents" }).click();
await waitFor(async () => {
    const text = await panelText();
    return /A Start\/Talk/.test(text) && (await page.getByLabel("Working dir").count()) === 0;
}, "B returns from New agent after Enter tests");

// 3) Advanced -> Connection: Host -> Port -> Token -> Save & test (+ navTree)
await page.getByRole("button", { name: "Advanced" }).click();
await waitFor(async () => /Native renderer/.test(await panelText()),
              "advanced opens for Enter test");
await page.evaluate(() => {
    window.__navCalls = [];
    const rootEl = document.querySelector("[data-cornerman-root]");
    const portInput = document.querySelector('input[aria-label="Port"]');
    window.__savedNavRoot = window.__navTrees[0].m_Root;
    window.__navTrees[0].m_Root = {
        m_element: rootEl,
        BTakeFocus: () => window.__navCalls.push("ancestor"),
        m_rgChildren: [
            {
                m_element: portInput.parentElement,
                BTakeFocus: () => window.__navCalls.push("port"),
            },
        ],
    };
});
await page.getByLabel("Host").focus();
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Port",
             "Enter on Host moves focus to Port");
assert.deepEqual(await page.evaluate(() => window.__navCalls), ["port"],
                 "Enter calls BTakeFocus on target nav node and not shared ancestor");
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Token",
             "Enter on Port moves focus to Token");
await page.keyboard.press("Enter");
assert.equal(await activeLabel(), "Save & test",
             "Enter on Token focuses Save & test button");
await page.evaluate(() => {
    window.__navTrees[0].m_Root = window.__savedNavRoot;
    delete window.__savedNavRoot;
    delete window.__navCalls;
});
await page.getByRole("button", { name: "← Agents" }).click();
await waitFor(async () => {
    const text = await panelText();
    return /A Start\/Talk/.test(text) && !/Save & test/.test(text);
}, "B returns from Advanced after Enter tests");

// --- calibration preview -------------------------------------------------
// Adjusting the QAM width shows a live preview without a separate toggle.
await page.getByRole("button", { name: "Appearance" }).click();
await waitFor(async () => /QAM width/.test(await panelText()),
              "appearance calibration opens");
await page.getByLabel("QAM width (this screen)").evaluate((el) => {
    const setValue = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, "value").set;
    setValue.call(el, "300");
    el.dispatchEvent(new Event("input", { bubbles: true }));
});
const calibrationSession = await waitFor(async () => {
    const s = await page.evaluate(() => window.__previewSession);
    return s || null;
}, "QAM slider starts a preview");
await waitFor(async () => (await ui()).preview === calibrationSession,
              "calibration preview reaches the overlay");
await waitFor(async () => (await api()).some((c) => c[0] === "set_qam_width"
                                             && c[1] === "1280x800@1.5"
                                             && c[2] === 300),
              "QAM width auto-save");
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.preview === calibrationSession
        && p.bounds?.width === 980 ? p : null;
}, "calibration updates the preview geometry");
// Decky remounts the QAM content on some focus changes; the live calibration
// preview must survive that remount.
await page.evaluate(() => window.__remountSettings());
await waitFor(async () => /QAM width/.test(await panelText()),
              "calibration survives a remount");
assert.equal(await page.evaluate(() => window.__previewSession),
             calibrationSession, "remount keeps the calibration preview");
await waitFor(async () => (await ui()).preview === calibrationSession,
              "remount keeps the overlay preview");
await page.evaluate(() => window.__focusable.onCancelButton?.());
await waitFor(async () => (await ui()).preview === null,
              "calibration preview clears on B");

// With no live terminal, calibration spawns a temporary one and stops it.
await page.evaluate(() => window.__setSessions([]));
await sleep(1200);
await page.getByRole("button", { name: "Appearance" }).click();
await waitFor(async () => /QAM width/.test(await panelText()),
              "calibration reopens with no live sessions");
await page.getByLabel("QAM width (this screen)").evaluate((el) => {
    const setValue = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, "value").set;
    setValue.call(el, "310");
    el.dispatchEvent(new Event("input", { bubbles: true }));
});
await waitFor(async () => (await page.evaluate(() => window.__previewSession))
                           === "cornerman_calibration_preview",
              "calibration spawns a temporary terminal");
await waitFor(async () => (await api()).some(
    (c) => c[0] === "ensure_calibration_session"),
    "calibration session requested");
await waitFor(async () => (await ui()).preview === "cornerman_calibration_preview",
              "temporary calibration preview reaches the overlay");
await page.evaluate(() => window.__focusable.onCancelButton?.());
await waitFor(async () => (await ui()).preview === null,
              "temporary calibration preview clears");
await waitFor(async () => (await api()).some(
    (c) => c[0] === "stop_calibration_session"),
    "calibration session stopped");

// Config from the backend now drives the native payload.
payload = await waitFor(async () => {
    const p = await ui();
    return p && p.render_w === 1600 && p.render_h === 1200
        && p.opacity === 0.5 ? p : null;
}, "native payload follows appearance");
assert.equal(payload.opacity, 0.5);

// Diagnostics and the Test agent are hidden unless CORNERMAN_DEBUG=1.
await page.evaluate(() => window.__remountSettings());
await waitFor(async () => /Advanced/.test(await panelText()),
              "settings main after normal remount");
assert.doesNotMatch(await panelText(),
                    /Copy diagnostics|Force hide overlay|build [0-9a-f]/,
                    "normal main page has no diagnostics");
await page.getByRole("button", { name: "Advanced" }).click();
await waitFor(async () => /Native renderer/.test(await panelText()),
              "advanced opens for a normal user");
const normalAdvancedText = await panelText();
assert.match(normalAdvancedText, /Restart renderer/,
             "Restart renderer is always available in Advanced");
assert.match(normalAdvancedText, /Debug mode/,
             "Debug mode toggle is available in Advanced");
assert.doesNotMatch(normalAdvancedText,
                    /Diagnostics|Copy diagnostics|Start Test agent|Force hide overlay/,
                    "normal advanced page hides debug-only sections");

await page.getByLabel("Debug mode").click();
await waitFor(async () => (await api()).some(
    (c) => c[0] === "set_debug" && c[1] === true),
    "Debug mode toggle calls set_debug(true)");
await waitFor(async () => /Diagnostics/.test(await panelText()),
              "diagnostics visible when Debug mode is enabled");
const toggledDebugText = await panelText();
assert.match(toggledDebugText, /Copy diagnostics/, "toggled debug shows copy diagnostics");
assert.match(toggledDebugText, /Force hide overlay/, "toggled debug shows force hide");
assert.match(toggledDebugText, /Start Test agent/, "toggled debug shows test agent");

await page.getByLabel("Debug mode").click();
await waitFor(async () => (await api()).some(
    (c) => c[0] === "set_debug" && c[1] === false),
    "Debug mode toggle calls set_debug(false)");
await waitFor(async () => !/Diagnostics/.test(await panelText()),
              "diagnostics hide again when Debug mode is disabled");

await page.evaluate(() => {
    window.__debug = true;
    window.__remountSettings();
});
await waitFor(async () => /Agents|Diagnostics/.test(await panelText()),
              "settings after debug remount");
if (!/Diagnostics/.test(await panelText())) {
    await page.getByRole("button", { name: "Advanced" }).click();
}
await waitFor(async () => /Diagnostics/.test(await panelText()),
              "diagnostics visible with CORNERMAN_DEBUG");
const debugText = await panelText();
assert.match(debugText, /Copy diagnostics/, "diagnostics are copyable");
assert.match(debugText, /Force hide overlay/, "force hide is debug-only");
assert.match(debugText, /Restart renderer/, "manual restart is debug-only");
assert.match(debugText, /Start Test agent/, "test agent is debug-only");

for (const c of of(await calls(), "composition")) {
    assert.equal(c[1], 1, "composition stays Notification");
}
assert.ok(of(await calls(), "composition").length > 0, "composition hook ran");
assert.deepEqual(errors, [], "no page errors");

console.log("L4 overlay/QAM: PASS");
} finally {
    await browser.close();
}
