# Qwenputer Desktop — Backend API (Workstream A)

Implemented in `desktop_backend.py` (Python 3, **stdlib only**, same
stack as `chipformer/rv/dashboard.py`). All paths are relative; the
backend serves the desktop frontend itself (see `GET /`), so page and
API are always same-origin. Default bind `0.0.0.0:8952` — the
dashboard's old port, which the desktop replaces
(`python3 desktop_backend.py [--host H] [--port P]`).

Conventions: JSON bodies in/out (`application/json`); streaming
endpoints are SSE (`text/event-stream`, events are
`data: {json}\n\n`); errors are `{"error": "<msg>"}` with the HTTP
codes noted per endpoint.

## The three real systems behind the API

| Concept | Real thing | Source in repo |
|---|---|---|
| Persistent store | Guest `/root` mirrored to host at `~/qwenputer-test/mind/root/` by `mindmirror`. API path `""` = store root = guest `/root`. The agent's PUT/GET/LIST/DEL tools act on guest `/root`; mindmirror syncs it to/from this directory. **Writes via this API edit the host mirror** — they reach the live guest on the next mindmirror restore/snapshot cycle, not instantly in guest RAM. | `chipformer/rv/mindmirror.py`, `dashboard._read_mind` |
| Terminal / console | **Plain HTTP — no websockets.** `GET {TERM}/api/out?since=N → {"data","until"}`, `POST {TERM}/api/in {"data"}`, `GET {TERM}/api/stats`. Default `TERM=http://127.0.0.1:8951` (the RISC-V guest's liveterm). The console target is **configurable** (`QWENPUTER_TERM_BASE`): the desktop's machine target is switching to the x86 Qwenputer OS console, which speaks the same liveterm-style API on Robin — run the backend with e.g. `QWENPUTER_TERM_BASE=http://<robin>:8953` and the terminal proxy, `/api/status` (`term_base`) and the agent's `sys.run` all follow. | `chipformer/rv/liveterm.py` |
| Seat / chat | OpenAI-compatible endpoint from the dashboard settings (`~/qwenputer-test/dash-settings.json`, default `http://127.0.0.1:1234`). Model resolved by the dashboard's builtin rule — the already-loaded qwen3.5-4b family member (`QWEN_FAMILY` overrides); the backend **never loads a model** and never silently substitutes one. | `dashboard.load_settings / resolve_model` (imported when a checkout is importable, else the same rule re-implemented) |

Configuration (env): `QWENPUTER_STORE_ROOT`, `QWENPUTER_TERM_BASE`,
`QWENPUTER_REPO`, `QWEN_DASH_SETTINGS`, `QWEN_DESKTOP_SETTINGS`,
`QWEN_DESKTOP_MAX_FILE` (default 1048576).

---

## GET /api/status

Seat, guest state, rates, server uptime. When the repo's dashboard
module is importable, its full `get_status()/get_activity()/get_sys()`
payloads are embedded under `extra` — the frontend may read either
level.

```json
{
  "time": "18:20:00",
  "version": "65b99c0",                  // git short sha of the running checkout (dashboard's), or null
  "arch": "RV32IMA - CPU compiled into Qwen3.5-4B weights",
  "uptime_s": 123,                       // desktop backend uptime (not guest)
  "server": "qwenputer-desktop-backend",
  "seat":   {"model": "qwen3.5-4b-…|null", "error": "…|null",
             "backend": "http://127.0.0.1:1234"},
  "guest":  {"state": "live|offline", "terminal_up": true,
             "store_present": true,
             "queue": 0, "active": false},        // queue/active only when dashboard telemetry is available
  "tok_s":  {"chat": 0.0,                          // real, from chat token events, 60 s window
             "circuit_tok_min": 123.4|null,        // dashboard circuit rate (tokens/min, as upstream reports it)
             "guest_steps_per_s": 512000|null},    // liveterm engine steps/s via dashboard sys sampler
  "chat_open": 0,
  "store_root": "/home/…/qwenputer-test/mind/root",
  "extra":  {"dashboard": {…}, "activity": {…}, "sys": {…}}   // or {} / {"test":…} in tests
}
```

Guest down ⇒ `guest.state:"offline"`, `terminal_up:false`, seat
`model:null` + `error` set. Nothing is faked.

## GET /api/files?path=<store-relative dir>

List one directory of the store. `path` defaults to `""` (root).

```json
{"path": "nb", "guest_root": "/root",
 "entries": [{"name": "2026-12-04.md", "path": "nb/2026-12-04.md",
              "type": "file", "size": 128, "mtime": 1796426233},
             {"name": "skills", "path": "skills", "type": "dir",
              "size": null, "mtime": 1796426200}]}
```

Dirs sort first, then name. Errors: 404 missing dir, 400 not a
directory, 403 path escapes the store.

## GET /api/file?path=<file>

```json
{"path": "MEMORY.md", "content": "…utf-8 text…", "size": 512, "mtime": 1796426233}
```

Errors: 404 missing, 400 is-a-directory, 413 over
`QWEN_DESKTOP_MAX_FILE`, 415 not UTF-8 (binary files are not served
to the editor), 403 escape (incl. symlinks pointing out of the store).

## POST /api/file

Body: `{"path": "nb/new.md", "content": "…"}` → 
`{"path": "nb/new.md", "size": 42, "mtime": …, "ok": true}`.
Parent dirs are created; the write is atomic (temp file + rename).
Errors: 400 root/dir target or non-string content, 413 too large,
403 escape.

## DELETE /api/file?path=<file>  (bonus, mirrors the agent's DEL tool)

`{"path": "…", "ok": true, "deleted": true}`. Directories are
refused (400) — no recursive deletes from the desktop.

**Path safety (all file endpoints):** paths are store-relative;
absolute paths, `..`, NUL bytes, and symlinks resolving outside the
store root are refused (403). Listing never resolves child symlinks
(so a rogue symlink can't break or leak a listing; reading through
one is refused).

## Terminal

### GET /api/term/stream?since=<int>&max_s=<seconds, default 300, 5–3600>

SSE proxy of liveterm's poll API — this is the endpoint the desktop
terminal window should use. The backend long-polls
`{TERM}/api/out?since=` and forwards:

```
data: {"data": "<new console text>", "until": 12345}

data: {"heartbeat": true, "until": 12345}        // every ~15 s of silence
data: {"done": true, "until": 12345}             // max_s reached; reconnect with since=until
data: {"error": "terminal offline: …", "terminal_up": false}   // liveterm unreachable; stream closes
```

`until` is liveterm's absolute byte cursor — persist it client-side
and reconnect with `since=<until>` to resume without gaps/repeats.

### POST /api/term/input

Body: `{"data": "ls\n"}` → `{"ok": true}`. Bytes are fed verbatim
to the guest UART (same semantics as liveterm's own page: send
control characters as literal chars, e.g. `"\u0003"` for Ctrl-C).
Errors: 400 non-string `data`, 503 terminal offline.

### GET /api/term/out?since=<int>  (poll fallback)

One-shot proxy: `{"data": "…", "until": N}` — identical shape to
liveterm's own `/api/out`. For clients that can't hold SSE open.

### GET /api/term/stats

Proxy of liveterm `/api/stats`: `{"steps": N, "out_bytes": N}`, or
503 `{"error":"terminal offline"}` on older/down liveterms.

## GET /api/apps

On-Qwenputer apps only. INVENTORY.md is definitive: the installed,
live-verified guest apps are exactly the five below. MicroPython,
Doom and the bare-metal agent are **not installed in this guest**
and are not listed at all (Duckets' standing rule: the launcher
lists only apps on the Qwenputer).

```json
{"apps": [
   {"id": "terminal",        "name": "live terminal",   "kind": "guest",    "command": null,                       "launch": {"type": "terminal"}},
   {"id": "ask",             "name": "ask",             "kind": "guest",    "command": "ask \"your question\"",    "launch": {"type": "terminal", "command": "ask \"your question\""}},
   {"id": "agent",           "name": "hermes-agent",    "kind": "guest",    "command": "hermes-agent \"your task\"", "launch": {"type": "terminal", "command": "…"}},
   {"id": "notebook",        "name": "notebook",        "kind": "guest",    "command": "nb list",                  "launch": {"type": "terminal", "command": "nb list"}},
   {"id": "calc",            "name": "calc",            "kind": "guest",    "command": "calc 123456789*987654321", "launch": {"type": "terminal", "command": "…"}}
 ],
 "built": [{"id": "built-demo", "name": "demo", "kind": "built",
            "launch": {"type": "file", "path": "apps/demo.md"}}],
 "skills": [{"id": "skill-upkeep", "name": "upkeep", "kind": "skill",
             "launch": {"type": "file", "path": "skills/upkeep.md"}}],
 "terminal_up": true}
```

Each app also carries `icon` and `description` (see code). `built`
is read live from the store's `apps/` dir and `skills` from
`skills/*.md` (the same sources the dashboard's mind view lists) —
the launcher renders both as dynamic sections.

## GET /api/theme · POST /api/theme

Server-side persisted theme, stored as `{"theme": {…}}` in
`desktop-settings.json` beside the server module (env
`QWEN_DESKTOP_SETTINGS` overrides) — same pattern as the dashboard's
`dash-settings.json`.

```json
{"theme": {"mode": "dark",            // "dark" | "light" (validated)
           "accent": "#39d98a",       // #rrggbb (validated)
           "wallpaper": "phosphor",   // phosphor|circuit|dusk|slate (validated)
           "terminal_scheme": "green"}}  // green|amber|white|solarized (validated)
```

The id sets are the frontend's exact sets (aligned at integration);
a saved theme can never name a wallpaper/scheme the frontend lacks.
POST accepts `{"theme": {…partial…}}` or a bare partial object;
unknown keys are ignored, any invalid value → 400. Response is the
full merged `{"theme": {…}}`. Stale/foreign saved values are
sanitized back to defaults on load.

## POST /api/chat

SSE chat with the seat; **event shapes are byte-compatible with the
existing dashboard chat**, so the frontend chat window can share its
renderer.

Request: `{"messages": [{"role": "user", "content": "…"}, …]}`
(400 if `messages` is missing/empty.) The shorthand
`{"message": "…"}` is also accepted and wrapped as one user message.

Events:

```
data: {"delta": "partial text"}
data: {"reasoning": "…", "thinking": "…"}   // reasoning_content chunk, under BOTH
                                             // names: dashboard renders {reasoning},
                                             // the desktop frontend renders {thinking}
data: {"done": true}
data: {"error": "brain unreachable: …"}           // seat down / model not loaded; stream then closes
```

Scope note: `/api/chat` is seat-only streaming (no tools). The
desktop's chat window does **not** use it — it uses `/api/agent`
below, which is the same seat with real UI + system control. The
dashboard chat's `TASK:` guest-delegation is a separate, older
mechanism and is not part of either endpoint.

## POST /api/agent — the agent control loop

The desktop agent: the seat model (resolved by the same
Qwen4-first `resolve_seat` chain as chat) with **real UI and
system control**. Request shape is identical to `/api/chat`
(`{"messages": [...]}` or the `{"message": "..."}` shorthand).

**Protocol.** The model emits structured action lines inside its
reply text:

```
ACTION {"tool":"ui.close","args":{"app":"terminal"}}
```

The backend strips ACTION lines from the visible text, executes
each action against the real desktop / console / store, appends
the results to the conversation as a `TOOL RESULTS (real, from
the machine)` user message, and asks the model to continue —
looping until a reply contains no ACTION lines (that text is the
final answer) or the **action budget (6 executed actions per
turn)** is exhausted, after which one final answers-only
completion is taken (ACTION lines in it are shown, never
executed). Malformed ACTION lines are never executed; they stay
visible text.

**Tools** (the whole list — there is no arbitrary host shell in
this layer; `sys.run` reaches the Qwenputer console only, never
the Mac/Robin host shell):

| Tool | Args | Effect |
|---|---|---|
| `ui.open` / `ui.close` / `ui.focus` | `{"app": "<id>"}` | Emit a UI event (see `/api/ui/events`); the user's open desktop applies it live. Ids: `terminal, chat, files, editor, notebook, calc, ask, agent, settings, status, launcher` (aliases like "terminal app", "file manager" are normalized). |
| `ui.list` | `{}` | Windows the frontend last reported via `/api/ui/state`, plus the backend's optimistic updates from its own UI actions this turn. `{"reported": bool, "windows": [{"app","open","focused"}]}`. |
| `sys.run` | `{"command": "<one line>"}` | Type one line into the console at `QWENPUTER_TERM_BASE` and capture the reply: ends at a fresh prompt (`agent>` / `~ #` / `#`), after 1.2 s of silence with output in hand, or at a 25 s deadline (`timed_out` says which). Echo + trailing prompt are stripped; output capped at 8000 chars. Multi-line commands and commands over 900 chars are refused (the guest tty truncates near 1021 chars). Result: `{"ok": true, "command", "output", "timed_out"}`. |
| `files.list` | `{"path": ""}` | Same as `GET /api/files`. |
| `files.read` | `{"path": "..."}` | Same as `GET /api/file`; content handed to the model is capped at 4000 chars (`truncated: true` when cut). |
| `files.write` | `{"path": "...", "content": "..."}` | Same as `POST /api/file`. |
| `apps.list` | `{}` | The launcher apps (ids + names), incl. agent-built apps and skills. |

**Events** (SSE, same framing as `/api/chat`):

```
data: {"reasoning": "…", "thinking": "…"}        // seat thinking, both names
data: {"action": {"tool": "ui.close", "args": {"app": "terminal"},
                  "ok": true, "result": {...}, "ts": 1796…}}
                                                  // one per EXECUTED action
data: {"delta": "visible reply text"}
data: {"done": true, "actions": [ …every action record this turn… ]}
data: {"error": "brain unreachable: …"}           // seat down; done follows
```

Every executed action is also logged to the backend log
(`[desktop-agent] <tool> <args> -> ok|ERROR …`) and kept in
`/api/status` under `agent_actions` (last 10).

**Parked honesty.** If the console target is down, the seat is
never consulted: the stream is a single
`{"delta": "<parked reply>", "parked": true}` followed by
`{"done": true, "actions": [], "parked": true}`. The agent's
system prompt states plainly that its tools are real and wired
to the machine beside the chat; an agent that has a tool in its
list and claims otherwise is wrong by construction.

**Acceptance scenario** (covered by `AgentTest` with mocks; the
live-test script is in desktop.md): user says *"close the
terminal app"* → the model emits
`ACTION {"tool":"ui.close","args":{"app":"terminal"}}` → the
backend emits the UI event, the desktop closes its Terminal
window with a toast, the result is fed back, and the model's
final text confirms the close.

## GET /api/ui/events?since=<id>&max_s=<seconds, default 300>

SSE stream of agent-driven UI events, for the frontend to apply
to the user's own desktop. Each event is sent with an `id:` line:

```
id: 7
data: {"id": 7, "ts": 1796…, "type": "ui", "action": "close",
       "app": "terminal", "source": "agent"}
```

`action` is `open` | `close` | `focus`. Reconnect with
`?since=<last id>` or the standard `Last-Event-ID` header
(EventSource sends it automatically) and the bus replays missed
events from its 300-event backlog. `{"heartbeat": true}` every
~15 s of silence; `{"done": true}` when `max_s` is reached.

## GET /api/ui/state · POST /api/ui/state

The frontend reports its real window state so the agent's
`ui.list` tells the truth:

```
POST {"windows": [{"app": "terminal", "open": true, "focused": true}, …]}
  -> {"ok": true, "windows": [ …sanitized… ]}   // unknown app ids are dropped
GET  -> {"windows": [...], "reported": bool}
```

Only open windows are reported (`open: true`); the backend also
updates this state optimistically when the agent itself drives
the UI, so a `ui.list` later in the same turn sees the effect.

## GET /  (and /index.html)

The desktop frontend itself: the single-file export
`qwenputer-desktop.html` — `$QWEN_DESKTOP_HTML` when set, else the
file beside `desktop_backend.py`. When no frontend file exists it
falls back to `{"server": "qwenputer-desktop-backend", "api":
"/api/status"}` (liveness/index only).
