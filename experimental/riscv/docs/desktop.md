# Qwenputer Desktop — a Linux desktop for the Qwenputer, in the browser

A windowed desktop environment that fronts the **real** RISC-V
Qwenputer-Linux guest: draggable/resizable windows, a terminal wired
to the guest's serial console, a file manager + editor over the
guest's persistent store, an agent chat window, and customisable
themes. Nothing is simulated in the browser — when the guest is
parked, the desktop says so.

## Pieces

| File | What |
|---|---|
| `chipformer/rv/qwenputer-desktop.html` | The desktop itself: one self-contained HTML file (no external references), builder-made face. |
| `chipformer/rv/desktop_backend.py` | Stdlib-only API server; serves the HTML at `/` and the API on the same origin. Full contract: [desktop-api.md](desktop-api.md). |
| `chipformer/rv/test_desktop_backend.py` | 47 unit tests (fakes for terminal/seat/store/console, incl. the agent loop). Wired into `experimental/x86-baremetal/qwenputer/check_all.sh` as Phase A0. |

## How it wires to the real systems

- **Terminal** — the backend proxies liveterm (:8951, plain HTTP
  poll) as SSE (`/api/term/stream`, resumable `until` cursor) +
  `POST /api/term/input`. One serial console, shared by design:
  terminal, chat delegation, and the mind mirror all gate on the
  console being idle at `agent>`.
- **Files** — the store is the mind mirror: guest `/root` ⇄
  `~/qwenputer-test/mind/root/`. Browsing/editing acts on the mirror;
  edits reach the live guest on the next mindmirror restore (restore
  caps files at 8192 B and chunks under the ~1021-char tty limit).
- **Chat** — SSE proxy to the LM Studio seat with the dashboard's
  exact event shapes (`{delta}` / `{reasoning}` — also emitted as
  `{thinking}` for the desktop renderer — / `{done}` / `{error}`).
  The seat resolves from models already loaded: 'auto' prefers a
  Qwen4 family member (the desktop's brain), falling back to the
  guest circuit's qwen3.5-4b family; `/api/status` reports the
  resolved model + family. The backend **never loads a model**.
  (The guest circuit itself is architecture-bound to its in-weights
  Qwen3.5-family computer and does not change.)
- **Agent brain** — the guest's own agent (agentshell / hermes-agent /
  ask) thinks through the QWEN: coprocessor, whose host backend is
  liveterm's `--backend builtin` (qwenbackend.py): an LM Studio model
  resolved at liveterm startup, `QWEN_MODEL` pinning an exact id and
  `QWEN_FAMILY` the family. The Mac deploy pins it to the loaded
  Qwen4 (`QWEN_MODEL=qwen4-35b-a3b`), so the agent is powered by the
  same Qwen4-first brain as chat; liveterm's `/api/stats` reports the
  resolved id as `backend_model`, and the desktop's `/api/status`
  surfaces it as `agent_brain` (model + family), exactly like the
  chat `seat`. The guest CPU circuit itself remains the in-weights
  Qwen3.5-family computer — that is architecture, not a setting.
- **Apps** — the launcher lists only what is installed on the
  Qwenputer (standing rule): **live terminal, ask, hermes-agent,
  notebook (nb), calc**, plus dynamic sections from the mirror —
  apps the guest agent built (`/root/apps/`) and its skills
  (`/root/skills/`). Ask/Agent/Calc/Notebook windows drive the real
  guest programs through the console; they are not browser toys.
  MicroPython, Doom and the bare-metal agent are proven elsewhere
  but **not installed in this guest**, so they are not listed.

## The agent has hands — UI + system control

The desktop chat talks to **the agent** (`POST /api/agent`, full
protocol in [desktop-api.md](desktop-api.md)), not a bare seat.
The model emits `ACTION {"tool":...,"args":{...}}` lines; the
backend executes them against the real systems, feeds the results
back, and loops (max 6 actions/turn) until the model answers in
plain text. Tools: `ui.open/close/focus/list` (desktop windows —
pushed live to the user's own desktop over `/api/ui/events` SSE,
which applies them and toasts, e.g. "agent closed Terminal"),
`sys.run` (one line on the Qwenputer console at
`QWENPUTER_TERM_BASE`, output captured — **the Qwenputer console
only, never a host shell**), `files.list/read/write` (the store),
`apps.list`. Every executed action is logged
(`[desktop-agent] …` in the backend log, last 10 in
`/api/status.agent_actions`) and streamed to the chat window,
which lists what the agent did under its reply. The frontend
reports its real window state (`POST /api/ui/state`) so the
agent's `ui.list` is ground truth. When the console target is
down, `/api/agent` never consults the seat: it answers with the
honest parked reply, exactly like chat always did.

The agent's system prompt says, in plain words, that the
computer beside the chat is real and the tools in its list are
its hands — an agent denying them is wrong. (This layer exists
because the pre-tool agent did exactly that: told "close the
terminal app", it answered that it had no shell and no tools.)

**Console target.** The backend's machine target is one env var,
`QWENPUTER_TERM_BASE` — any liveterm-style console API
(`/api/out`, `/api/in`, `/api/stats`). Default
`http://127.0.0.1:8951` (RISC-V liveterm). For the x86 Qwenputer
OS console on Robin, start the backend with
`QWENPUTER_TERM_BASE=http://<robin>:8953`; terminal, status
(`term_base`), and `sys.run` all follow.

### Live-test script (acceptance)

With the guest up (liveterm answering, desktop open in a
browser, Terminal window open on the desktop):

1. In Agent Chat, send: **close the terminal app**
2. Expect, in order: a chat line `agent · ui.close
   {"app":"terminal"} → done`; the Terminal window on *your*
   desktop closes with the toast **"agent closed Terminal"**;
   the agent's reply confirms the close. At no point may the
   agent claim it lacks tools or a shell.
3. Follow-ups that exercise the rest: "what windows are open?"
   (`ui.list`), "open the files app" (`ui.open`), "run `calc
   123456*789` on the machine" (`sys.run` → 97406784),
   "save a note in the notebook folder" (`files.write`, then
   check Files).
4. Parked check: stop the console, send any message — the reply
   must be the honest parked message, with no seat call.

## Run it (Mac rig, ~/qwenputer-test)

```sh
# guest (liveterm, builtin circuit backend, fast machine)
cd ~/qwenputer-test
PYTHONPATH=<checkout>/experimental/riscv nohup python3 -m \
  chipformer.rv.liveterm Image --port 8951 --backend builtin \
  --fast --fast-bin ./fastlinux > liveterm.log 2>&1 &

# desktop (replaces dashboard.py on :8952)
QWENPUTER_REPO=<checkout>/experimental/riscv \
QWEN_DESKTOP_SETTINGS=~/qwenputer-test/desktop-settings.json \
PYTHONPATH=<checkout>/experimental/riscv nohup python3 -m \
  chipformer.rv.desktop_backend --host 0.0.0.0 --port 8952 \
  > desktop.log 2>&1 &

# after the guest reaches ASK_READY / idle at agent>, restore the mind
PYTHONPATH=<checkout>/experimental/riscv python3 -m \
  chipformer.rv.mindmirror restore
```

Then open `http://100.68.208.113:8952/` (tailnet). `/api/status`
reports the running checkout's git sha under `version`.
