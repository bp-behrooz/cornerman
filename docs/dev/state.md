# State model — agents, attention, voice, and the overlay

This is the source of truth for who owns state and which transitions are allowed.
If code and this document disagree, stop and reconcile them before continuing.
The wire protocol lives in [protocol.md](protocol.md).

## Why this exists

TTS once started while the user was holding PTT and an agent was already on
screen. The cause was structural, not a single race: recording, speech,
preview, and notifications each had their own owner, and nothing arbitrated the
shared resources (microphone, speaker, screen).

The rule that fixes it:

> **Agents publish state. Cornerman decides effects.**

An agent can say `state=blocked`. It cannot open the mic, speak, show a card, or
ask for attention. Only the daemon turns a published state into an effect, and
only after checking the voice and UI regions.

## Regions

Cornerman is a small composite statechart with one global voice region, one
serial speech region, a concurrent attention set, and a UI region:

```text
Cornerman
├── agents        per-session mirrors, concurrent, externally driven
│   ├── agent A   RecordStore (observed, not controlled)
│   └── agent B   RecordStore
├── attention     concurrent set derived from the mirrors
├── voice         global, exclusive, preemptive
│   idle → recording → transcribing → idle
│   speaking is a child of idle/speech, not a peer
├── speech        global, serial, bounded queue (the only queue)
└── ui            QAM/preview/calibration; projections to /ui
```

There is deliberately **no** global Cornerman state that sequences agents.
Agent A being `blocked` must not affect agent B, and neither can block PTT.

## 1. Agent mirrors (concurrent, observed)

Each pty session owns a `RecordStore` (`daemon/osc7501.py`). The external
agent process is authoritative; the store is a projection of the OSC 7501
reports it emitted.

| Field | Meaning |
|---|---|
| `session` | pty/session that emitted the report; assigned by the daemon, never by the agent |
| `id` | record path inside that session |
| `state` | `idle`, `working`, `blocked`, `done`, `error` |
| `kind` | `permission`, `question`, `auth`, … |
| `title`, `msg` | human text (already sanitized by the parser) |
| `seq` | monotonic per daemon; used for dedupe and "seen" |
| `updated_ms` | last change |

Lifetimes are the OSC 7501 rules: `working`/`blocked` disappear on process exit
or shell prompt; `done`/`error` stay until acknowledged or cleared.

Some agents (Pi) finish with `idle`, not `done`. A `working` or `blocked`
record that changes to `idle` therefore also records a **completion event** on
the session: `{state: "done", msg, title, seq, finished_seq}` with a monotonic
`finished_seq`. It is a projection for the UI, not a new agent state. An
initial `idle` and repeated `idle` reports are not completions, and a `done`
transition does not create one (the record already carries `done`).
Acknowledging or clearing the completion removes it.

The daemon does **not** drive these transitions. It only observes them, mirrors
them for the UI, and forwards them to attention.

## 2. Attention (concurrent set, never a queue)

Every current `blocked` or `error` record is an attention entry:

```text
{ session, id, state, kind, title, msg, seq, seen }
```

This set drives, in order of preference:

1. QAM rows (all agents, always);
2. native alert cards (one per agent, max 3, plus an overflow count);
3. toasts (only when a card cannot be shown);
4. eligibility for speech (not every attention entry must be spoken).

It is a **set**, not a queue:

- entries are ordered by priority (`error` before `blocked`, then oldest first);
- entries do not wait for each other;
- acknowledging or resolving a record removes its entry;
- focusing/previewing an agent marks its current `seq` seen and removes it from
  speech eligibility, matching the existing card behaviour.

Cards show the top 3 and report the remainder as `+N more`; the QAM rows and
toasts cover the rest.

## 3. Voice (global, exclusive, preemptive)

The voice region is the only global exclusive machine:

```text
        ptt_start                 ptt_stop             stt done
idle ──────────────► recording ──────────────► transcribing ──────────► idle
  ▲                     │                            │
  └─────────────────────┴────────────────────────────┘
        recorder error / watchdog / stt error
```

| From | Event | To | Effects |
|---|---|---|---|
| `idle` | `ptt_start(session, source)` | `recording` | cancel current speech, clear the speech queue, start recorder |
| `recording` | `ptt_stop` | `transcribing` | stop recorder, trim silence, run STT |
| `transcribing` | STT result | `idle` | inject transcript or report `no audio`/`silence` |
| `recording`/`transcribing` | recorder/STT error | `idle` | visible error; never leave the mic held |
| any | PTT watchdog (30 s) | `idle` | release the mic, log |
| `idle`/`speaking` | new eligible announcement | unchanged | hand to the speech queue |
| `recording`/`transcribing` | any announcement | unchanged | **drop** it (do not queue); the card/row still appears |

`recording` remembers its target session. Starting a second take is refused;
the QAM cannot silently switch the target mid-take.

PTT always wins:

- starting a take terminates the current utterance and empties the queue;
- announcements that arrive during the take or its transcription are dropped,
  not replayed later (they would be stale);
- a new announcement after `idle` may speak normally.

## 4. Speech (global serial queue — the only queue)

Audio is one channel, so TTS is serialized by a single worker:

- **Consumer, not authority.** The queue consumes eligible attention entries;
  it does not own agent state.
- **Priority.** `error` before `blocked`, then oldest first.
- **Dedupe per agent.** A newer eligible record replaces that agent's pending
  utterance. One agent cannot stack five stale questions.
- **Bounded.** Max 4 pending. On overflow the oldest blocked item is dropped and
  logged; errors are kept over blocked items.
- **Focus-aware.** Focusing/previewing a session removes its pending item and
  suppresses further speech for that session while it stays focused.
- **Ack-aware.** Acknowledging a record removes its pending item.
- **Preempted by PTT.** `ptt_start` terminates the running engine and clears the
  queue.
- **One utterance at a time.** The speaker subprocess is tracked so it can be
  terminated; there is no per-announcement thread and no self-overlap.

The voice controller dedupes an announcement on
`(session, record id, state, text)`. Agents re-emit the same blocked record with
a new `seq` (and sometimes a new id); neither is a new question, so the text is
not spoken twice. The queue's own bookkeeping key is
`(session, record id, seq)` and is never a global `seq`: two agents may
legitimately both be at `seq=3`. Acking/clearing the record, or the agent
publishing a different state, resets the announcement signature.

`Test voice` is user-initiated: it may preempt the queue, but PTT still cancels
it. It reports a visible error when no engine is installed.

## 5. UI (QAM, preview, overlay)

The QAM is an agent list; preview is transient.

- **Canonical preview state** is the plugin backend's `_preview_session`
  (`set_preview_session` / `get_preview_session`), not a React-local copy.
  The QAM's `focused` row is presentation state; a remount re-publishes the
  shared preview.
- **Native `/ui`** is a projection, not a source. The overlay polls it and
  draws `mode`/`preview`/`alerts`.
- **Focus is published to the daemon** as `POST /focus` whenever the shared
  preview changes (including calibration). The daemon uses it to suppress
  speech for the agent already being looked at.

Closing the QAM clears the preview and focus; the daemon then treats every
agent as eligible again.

## 6. Protocol additions

```text
GET  /voice
     { "mode": "idle"|"recording"|"transcribing"|"speaking",
       "session": "oc"|null,          # recording/transcribing target
       "recording": false,
       "focused": "oc"|null,
       "speaking": {"session":…, "text":…}|null,
       "pending": [{"session":…, "state":…, "seq":…}, …],
       "tts": {"enabled":…, "volume":…, "engine":…, "available":…} }

POST /focus   {"session": "oc"}        # "" clears
     -> {"ok": true, "focused": "oc"|null}
```

`/ptt/start` and `/ptt/stop` keep their existing request/response shapes;
`/voice` is the observable state the plugin mirrors, so a QAM remount cannot
lose a live take.

## 7. Invariants

1. Only the voice controller hands text to the speaker. Agents and the plugin
   have no direct TTS path.
2. No speech starts while `recording` or `transcribing`.
3. At most one utterance plays at a time.
4. A focused session has no pending speech and receives no new speech.
5. Attention is never serialized; no agent can block another agent or PTT.
6. Suppressing speech never suppresses the visual notification: the row, card,
   toast, or overflow count still appears.
7. `/voice` is derived from the real recorder/speaker, not from plugin-local
   guesses. A QAM remount re-reads it.
8. State transitions are idempotent: a repeated stop, focus change, or ack does
   not resurrect stale work.

## 8. Failure behaviour

| Failure | Behaviour |
|---|---|
| Recorder cannot open (post-suspend, missing node) | `ptt_start` returns 503, state stays `idle`, QAM shows the error |
| Recorder hangs | 30 s watchdog stops it; state returns to `idle` |
| STT raises | `transcribing → idle`; error returned; mic already released |
| No TTS engine | `tts.available=false`; Test voice returns a visible error; attention still shows cards/toasts |
| Speaker engine exits non-zero | logged, queue advances to the next item |
| Focus/preview clears mid-utterance | current utterance may finish; the agent becomes eligible for new announcements (dropped items are not resurrected) |
| Plugin reload | in-memory `seen` may re-show cards once (accepted); `/voice` recovers a live take |

## 9. Tests

- `daemon/tests/test_voice.py` — voice FSM, speech queue, preemption, focus,
  cross-session dedupe, priority, bound, ack removal.
- `daemon/tests/test_daemon.py` — `/voice` shape, `/focus`, PTT lifecycle over
  HTTP, announcement dropped during a take.
- `plugin/tests/test_main.py` — preview changes publish focus; `/voice` is
  proxied to the frontend.
- `plugin/tests/test_overlay.mjs` — cards/overflow still surface when speech is
  suppressed; preview and focus stay in sync across remounts.

## 10. Explicit non-goals

- No Cornerman FSM that sequences agents.
- No queue of agents or of attention entries. Only audio is queued.
- No agent-visible "speak" or "open mic" capability.
- No change to the OSC 7501 parsing/lifetime rules.
- No change to native rendering; it consumes the same `/ui` projection.
