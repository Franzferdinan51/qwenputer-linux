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
| `chipformer/rv/test_desktop_backend.py` | 29 unit tests (fakes for terminal/seat/store). Wired into `experimental/x86-baremetal/qwenputer/check_all.sh` as Phase A0. |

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
