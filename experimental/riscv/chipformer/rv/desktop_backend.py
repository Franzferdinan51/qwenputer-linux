#!/usr/bin/env python3
"""Qwenputer Desktop backend - the API layer for the browser desktop.

Workstream A (backend) for the Qwenputer Desktop WebUI. This module is
a staging deliverable: it is NOT wired into the franz repo yet. The
integration step drops it next to the existing dashboard
(chipformer/rv/dashboard.py in Franzferdinan51/qwenputer-linux) and
serves the desktop frontend against these relative endpoints.

Design rules, inherited from the existing dashboard:

  * stdlib only (http.server ThreadingHTTPServer, urllib, json) -
    same stack as dashboard.py / liveterm.py, no new dependencies.
  * never loads a model: the seat is resolved from what the
    OpenAI-compatible backend already has loaded - 'auto' prefers a
    Qwen4 family member (the desktop's brain, per Duckets
    2026-12-04), falling back to the guest circuit's qwen3.5-4b
    family; QWEN_FAMILY overrides the preference chain.
  * honest offline states: when the guest / seat / terminal is down,
    endpoints answer with explicit *_up / error fields, never faked
    data (the guest is parked at time of writing, so this is the
    common case until the rig is relaunched).

Real interfaces this codes against (read from the tree, 2026-12-04):

  * Persistent filesystem / memory store: the guest's /root is
    mirrored to the host by chipformer.rv.mindmirror at
    ~/qwenputer-test/mind/root/ (MIND_DIR/root in dashboard.py;
    _read_mind reads MEMORY.md, USER.md, FAILURES.md, PLAN.md, jobs,
    nb/*.md, skills/, apps/ from there). That host directory IS the
    persistent store behind the agent's PUT/GET/LIST/DEL tools: the
    tools run in the guest on /root, mindmirror syncs /root <-> this
    directory. API paths are store-relative: "/" == store root ==
    guest /root. Writes here are picked up by mindmirror restore /
    the next snapshot cycle; they do NOT write live guest RAM.
  * Terminal: liveterm.py (:8951) is plain HTTP, no websockets:
        GET  {term}/api/out?since=<int>  -> {"data": str, "until": int}
        POST {term}/api/in  {"data": str} -> 200 (bytes fed to UART)
        GET  {term}/api/stats            -> {"steps": int, "out_bytes": int}
    The desktop proxies this as SSE (see /api/term/stream) plus a
    poll fallback (/api/term/out) that mirrors the original page.
  * Chat: dashboard.py POST /api/chat is an SSE proxy to the seat's
    /v1/chat/completions. This module reuses dashboard's
    load_settings / resolve_model when the repo is importable
    (QWENPUTER_REPO or the default franz clone path) and otherwise
    falls back to the same rules re-implemented locally. Event shapes
    are identical to the dashboard's: {"delta": ...},
    {"reasoning": ...}, {"status": ...}, {"error": ...},
    {"done": true}. v1 difference: no TASK: guest delegation in the
    desktop chat (see API.md "Open questions").

Run:  python3 desktop_backend.py [--port 8952] [--host 0.0.0.0]
      (serves qwenputer-desktop.html at / when it sits beside this
      module or $QWEN_DESKTOP_HTML names it)

Env:
  QWENPUTER_STORE_ROOT   store root (default ~/qwenputer-test/mind/root)
  QWENPUTER_TERM_BASE    liveterm base (default http://127.0.0.1:8951)
  QWENPUTER_REPO         qwenputer-linux checkout to import dashboard
                         helpers from (default: auto-detect the franz
                         clone's experimental/riscv dir)
  QWEN_DASH_SETTINGS     dashboard settings file (seat config)
  QWEN_DESKTOP_SETTINGS  desktop theme file (default: desktop-settings.json
                         beside this module, like dash-settings.json)
  QWEN_DESKTOP_MAX_FILE  max text-file bytes for read/write (default 1 MiB)
"""

import argparse
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

START = time.time()
DEFAULT_STORE = os.path.expanduser("~/qwenputer-test/mind/root")
DEFAULT_TERM = "http://127.0.0.1:8951"
MAX_FILE = int(os.environ.get("QWEN_DESKTOP_MAX_FILE", 1024 * 1024))

# ---------------------------------------------------------------- apps
# Source: dashboard.py PAGE - the APPS array (guest entry points) and
# the UPSTREAM array (MicroPython / Doom / bare-metal agent). Agent C
# owns the definitive list; ids here are stable slugs for the launcher.
APPS = [
    {"id": "terminal", "name": "live terminal", "icon": "▸",
     "description": "the Qwen-Linux guest shell itself - everything "
                    "below runs here",
     "kind": "guest", "command": None,
     "launch": {"type": "terminal"}},
    {"id": "ask", "name": "ask", "icon": "?",
     "description": "ask the built-in weights a question; the answer "
                    "is typed back into the guest",
     "kind": "guest", "command": 'ask "your question"',
     "launch": {"type": "terminal", "command": 'ask "your question"'}},
    {"id": "agent", "name": "hermes-agent", "icon": "◎",
     "description": "the guest agent - works through the weights with "
                    "the whole Linux side: files, exact arithmetic, "
                    "the notebook",
     "kind": "guest", "command": 'hermes-agent "your task"',
     "launch": {"type": "terminal", "command": 'hermes-agent "your task"'}},
    {"id": "notebook", "name": "notebook", "icon": "▕",
     "description": "the guest's dated notes at /root/nb - the agent "
                    "writes plans and facts there and reads them back",
     "kind": "guest", "command": "nb list",
     "launch": {"type": "terminal", "command": "nb list"}},
    {"id": "calc", "name": "calc", "icon": "∆",
     "description": "exact integer arithmetic for the agent (no "
                    "bc/awk/python in the guest)",
     "kind": "guest", "command": "calc 123456789*987654321",
     "launch": {"type": "terminal", "command": "calc 123456789*987654321"}},
    # Integration note (INVENTORY.md is definitive): MicroPython, Doom
    # and the bare-metal agent are NOT installed in this guest, so they
    # are not listed here at all - the launcher only ever shows apps
    # that are really on the Qwenputer (Duckets' standing rule).
]

# Theme ids are the frontend's exact sets (qwenputer-desktop.html);
# backend and frontend were aligned at integration - a saved theme can
# never name a wallpaper / scheme the frontend doesn't have.
THEME_DEFAULTS = {
    "mode": "dark",            # "dark" | "light"
    "accent": "#39d98a",       # frontend default accent (phosphor green)
    "wallpaper": "phosphor",   # phosphor | circuit | dusk | slate
    "terminal_scheme": "green",  # green | amber | white | solarized
}
WALLPAPERS = ("phosphor", "circuit", "dusk", "slate")
TERM_SCHEMES = ("green", "amber", "white", "solarized")
_ACCENT_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


# ------------------------------------------------------- dashboard glue
def _load_dashboard():
    """Import chipformer.rv.dashboard for its settings/model/status
    helpers when a checkout is available; None otherwise. Importing is
    safe: dashboard.py only starts a server under __main__."""
    candidates = []
    env = os.environ.get("QWENPUTER_REPO")
    if env:
        candidates += [env, os.path.join(env, "experimental", "riscv")]
    # this module lives in chipformer/rv/, so the checkout it ships in
    # is two levels up (experimental/riscv) - works in any clone.
    candidates.append(os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..")))
    candidates.append(os.path.expanduser(
        "~/workspace/qwenputer-linux-franz/experimental/riscv"))
    for cand in candidates:
        if cand and os.path.isdir(os.path.join(cand, "chipformer", "rv")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            try:
                from chipformer.rv import dashboard
                return dashboard
            except Exception:
                continue
    return None


DASH = _load_dashboard()

_FALLBACK_DEFAULTS = {
    "backend_url": "http://127.0.0.1:1234",
    "model": "auto",
    "temperature": 0.2,
    "max_tokens": 4096,
    "system_prompt": "",
}
_DASH_SETTINGS_PATH = os.environ.get(
    "QWEN_DASH_SETTINGS",
    os.path.expanduser("~/qwenputer-test/dash-settings.json"))


def load_seat_settings():
    if DASH is not None:
        return DASH.load_settings()
    s = dict(_FALLBACK_DEFAULTS)
    try:
        with open(_DASH_SETTINGS_PATH) as f:
            s.update(json.load(f))
    except Exception:
        pass
    return s


def seat_family(model):
    """Family label for a resolved seat id (status reporting)."""
    m = (model or "").lower()
    if "qwen4" in m:
        return "qwen4"
    if "qwen3.5" in m or "qwen3_5" in m:
        return "qwen3.5"
    return None


def resolve_seat(s):
    """(model, error) - explicit settings id must already be loaded
    (dashboard's rule, delegated when importable). 'auto' walks the
    family preference chain - Qwen4 first (the desktop's brain),
    then the guest circuit's qwen3.5-4b family - over the ids the
    backend already lists; QWEN_FAMILY replaces the chain with a
    single family. Pristine-ish ids first; never loads anything."""
    want = (s.get("model") or "auto").strip()
    if want != "auto" and DASH is not None:
        return DASH.resolve_model(s)
    try:
        url = s["backend_url"].rstrip("/") + "/v1/models"
        with urllib.request.urlopen(url, timeout=5) as r:
            ids = [d.get("id") for d in json.load(r).get("data", [])
                   if d.get("id")]
    except Exception as e:
        return None, str(e)[:160]
    if not ids:
        return None, "backend listed no models"
    if want != "auto":
        if want in ids:
            return want, None
        return None, "model %r is not loaded" % want
    env_fam = os.environ.get("QWEN_FAMILY")
    chain = [env_fam.lower()] if env_fam else ["qwen4", "qwen3.5-4b"]
    for family in chain:
        fam = [i for i in ids if family in i.lower()]
        if fam:
            fam.sort(key=lambda i: ("3d-coder" in i.lower(), i))
            return fam[0], None
    return None, "no %s model loaded (have: %s)" % (
        " or ".join(chain), ", ".join(ids)[:120])


def tcp_up(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except Exception:
        return False


# ---------------------------------------------------------------- store
class StoreError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


class FileStore:
    """The Qwenputer persistent store (mind-mirror root == guest /root).

    Every API path is resolved inside the root; anything that escapes
    (.., absolute paths, symlinks pointing out) is refused.
    """

    def __init__(self, root):
        self.root = Path(root).expanduser()

    def _resolve(self, api_path, must_exist=False):
        if api_path is None:
            api_path = ""
        if "\x00" in api_path:
            raise StoreError("bad path", 400)
        rel = api_path.strip().lstrip("/")
        p = (self.root / rel) if rel else self.root
        try:
            rp = p.resolve()
            root_rp = self.root.resolve()
        except Exception:
            raise StoreError("bad path", 400)
        if rp != root_rp and root_rp not in rp.parents:
            raise StoreError("path escapes the Qwenputer store", 403)
        if must_exist and not rp.exists():
            raise StoreError("not found", 404)
        return rp

    def _rel(self, p):
        r = str(p.relative_to(self.root.resolve()))
        return "" if r == "." else r

    def list(self, api_path=""):
        d = self._resolve(api_path, must_exist=True)
        if not d.is_dir():
            raise StoreError("not a directory", 400)
        base = self._rel(d)
        entries = []
        for child in sorted(d.iterdir(), key=lambda c: (not c.is_dir(),
                                                         c.name.lower())):
            try:
                st = child.stat()
            except Exception:
                continue
            # logical path only - never child.resolve(): a symlink in
            # the store may point outside it (its read is refused at
            # read time), and resolving here would crash the listing.
            entries.append({
                "name": child.name,
                "path": (base + "/" + child.name) if base else child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": st.st_size if child.is_file() else None,
                "mtime": int(st.st_mtime),
            })
        return {"path": self._rel(d), "guest_root": "/root",
                "entries": entries}

    def read(self, api_path):
        p = self._resolve(api_path, must_exist=True)
        if not p.is_file():
            raise StoreError("not a file", 400)
        if p.stat().st_size > MAX_FILE:
            raise StoreError("file too large for the text editor", 413)
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise StoreError("not a UTF-8 text file", 415)
        return {"path": self._rel(p), "content": text,
                "size": len(raw), "mtime": int(p.stat().st_mtime)}

    def write(self, api_path, content):
        if not isinstance(content, str):
            raise StoreError("content must be a string", 400)
        if len(content.encode("utf-8")) > MAX_FILE:
            raise StoreError("content too large", 413)
        p = self._resolve(api_path)
        if p == self.root.resolve():
            raise StoreError("cannot write the store root", 400)
        if p.exists() and p.is_dir():
            raise StoreError("is a directory", 400)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp-desktop")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, p)  # atomic, like a careful editor save
        return {"path": self._rel(p), "size": p.stat().st_size,
                "mtime": int(p.stat().st_mtime), "ok": True}

    def delete(self, api_path):
        p = self._resolve(api_path, must_exist=True)
        if p == self.root.resolve() or p.is_dir():
            raise StoreError("refusing to delete a directory", 400)
        p.unlink()
        return {"path": self._rel(p), "ok": True, "deleted": True}


# ------------------------------------------------------------- terminal
class LivetermClient:
    """Proxy client for liveterm.py's plain-HTTP console API."""

    def __init__(self, base=DEFAULT_TERM, timeout=10):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _get_json(self, path):
        with urllib.request.urlopen(self.base + path,
                                    timeout=self.timeout) as r:
            return json.loads(r.read())

    def up(self):
        try:
            port = urllib.parse.urlparse(self.base).port or 8951
            return tcp_up(port)
        except Exception:
            return False

    def out_since(self, since=0):
        return self._get_json("/api/out?since=%d" % max(0, int(since)))

    def stats(self):
        try:
            return self._get_json("/api/stats")
        except Exception:
            return None

    def send_input(self, data):
        req = urllib.request.Request(
            self.base + "/api/in",
            data=json.dumps({"data": data}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=self.timeout).read()
        return True


# ---------------------------------------------------------------- theme
class ThemeStore:
    """Desktop theme persisted as JSON beside the server, mirroring
    dashboard.py's dash-settings.json pattern (load-with-defaults,
    save-on-POST, unknown keys ignored)."""

    def __init__(self, path=None):
        self.path = path or os.environ.get(
            "QWEN_DESKTOP_SETTINGS",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "desktop-settings.json"))
        self._lock = threading.Lock()

    def load(self):
        t = dict(THEME_DEFAULTS)
        try:
            with open(self.path) as f:
                saved = json.load(f).get("theme", {})
            for k in THEME_DEFAULTS:
                if k in saved:
                    t[k] = saved[k]
        except Exception:
            pass
        # sanitize: a stale/foreign settings file can never resurrect
        # an id the frontend doesn't know
        if t["mode"] not in ("dark", "light"):
            t["mode"] = THEME_DEFAULTS["mode"]
        if not _ACCENT_RE.match(str(t["accent"])):
            t["accent"] = THEME_DEFAULTS["accent"]
        if t["wallpaper"] not in WALLPAPERS:
            t["wallpaper"] = THEME_DEFAULTS["wallpaper"]
        if t["terminal_scheme"] not in TERM_SCHEMES:
            t["terminal_scheme"] = THEME_DEFAULTS["terminal_scheme"]
        return t

    def save(self, new):
        with self._lock:
            t = self.load()
            if not isinstance(new, dict):
                raise StoreError("theme must be an object", 400)
            for k in THEME_DEFAULTS:
                if k in new:
                    v = new[k]
                    if k == "mode" and v not in ("dark", "light"):
                        raise StoreError("mode must be dark|light", 400)
                    if k == "accent" and not _ACCENT_RE.match(str(v)):
                        raise StoreError("accent must be #rrggbb", 400)
                    if k == "wallpaper" and v not in WALLPAPERS:
                        raise StoreError(
                            "wallpaper must be one of %s"
                            % "/".join(WALLPAPERS), 400)
                    if k == "terminal_scheme" and v not in TERM_SCHEMES:
                        raise StoreError(
                            "terminal_scheme must be one of %s"
                            % "/".join(TERM_SCHEMES), 400)
                    t[k] = v
            data = {}
            try:
                with open(self.path) as f:
                    data = json.load(f)
            except Exception:
                pass
            data["theme"] = t
            with open(self.path, "w") as f:
                json.dump(data, f, indent=1)
            return t


# ----------------------------------------------------------------- chat
class SeatChat:
    """SSE chat with the seat, dashboard-compatible event shapes.

    stream(messages) is a generator of dicts; the HTTP layer encodes
    them as `data: {...}\\n\\n`. Token events are counted so /api/status
    can report a real chat tok/s (same idea as dashboard's _ACT).
    """

    def __init__(self):
        self.token_events = []  # [ts, n]
        self.open_streams = 0

    def note_tokens(self, n=1):
        self.token_events.append([time.time(), n])
        del self.token_events[:-4000]

    def tok_per_s(self, window=60):
        now = time.time()
        n = sum(c for ts, c in self.token_events if now - ts < window)
        return round(n / window, 2) if n else 0.0

    def stream(self, messages):
        s = load_seat_settings()
        model, err = resolve_seat(s)
        if err or not model:
            yield {"error": "brain unreachable: %s" % (err or "no model")}
            return
        out = []
        sysp = (s.get("system_prompt") or "").strip()
        if sysp:
            out.append({"role": "system", "content": sysp})
        out.extend(messages)
        payload = {"model": model, "messages": out,
                   "temperature": float(s.get("temperature", 0.2)),
                   "max_tokens": int(s.get("max_tokens", 4096)),
                   "stream": True}
        req = urllib.request.Request(
            s["backend_url"].rstrip("/") + "/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        self.open_streams += 1
        try:
            with urllib.request.urlopen(req, timeout=1200) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except Exception:
                        continue
                    ch = (chunk.get("choices") or [{}])[0]
                    delta = ch.get("delta") or {}
                    if delta.get("content"):
                        self.note_tokens(1)
                        yield {"delta": delta["content"]}
                    if delta.get("reasoning_content"):
                        # "reasoning" is the dashboard's name; the
                        # desktop frontend calls it "thinking" - emit
                        # both keys in one event so both renderers work.
                        yield {"reasoning": delta["reasoning_content"],
                               "thinking": delta["reasoning_content"]}
            yield {"done": True}
        except Exception as e:
            yield {"error": str(e)[:200]}
        finally:
            self.open_streams -= 1


# ------------------------------------------------------------------ app
class DesktopApp:
    """Everything the HTTP handler needs, injectable for tests."""

    def __init__(self, store=None, term=None, chat=None, theme=None,
                 status_extra=None):
        self.store = store or FileStore(
            os.environ.get("QWENPUTER_STORE_ROOT", DEFAULT_STORE))
        self.term = term or LivetermClient(
            os.environ.get("QWENPUTER_TERM_BASE", DEFAULT_TERM))
        self.chat = chat or SeatChat()
        self.theme = theme or ThemeStore()
        # status_extra: optional callable returning dashboard-style
        # status fragments (tests / integration can inject the real
        # dashboard get_status/get_activity/get_sys).
        self.status_extra = status_extra

    # -- status ------------------------------------------------------
    def status(self):
        seat_model, seat_err = (None, None)
        try:
            seat_model, seat_err = resolve_seat(load_seat_settings())
        except Exception as e:  # settings file unreadable etc.
            seat_err = str(e)[:160]
        term_up = False
        try:
            term_up = bool(self.term.up())
        except Exception:
            pass
        # The guest agent's brain: the model liveterm's QWEN:
        # coprocessor backend resolved at ITS startup (builtin
        # backend, QWEN_MODEL/QWEN_FAMILY knobs in qwenbackend.py).
        # Reported the same way as the chat seat; None when liveterm
        # is down or its backend carries no model (echo/off).
        agent_model = None
        if term_up:
            try:
                st = self.term.stats() or {}
                agent_model = st.get("backend_model")
            except Exception:
                agent_model = None
        agent_brain = {"model": agent_model,
                       "family": seat_family(agent_model),
                       "source": "liveterm QWEN: coprocessor backend"}
        store_present = self.store.root.is_dir()
        guest = {"state": "unknown", "terminal_up": term_up,
                 "store_present": store_present}
        tok_s = {"chat": self.chat.tok_per_s() if self.chat else 0.0,
                 "circuit_tok_min": None, "guest_steps_per_s": None}
        extra = {}
        if self.status_extra is not None:
            try:
                extra = self.status_extra() or {}
            except Exception as e:
                extra = {"error": str(e)[:160]}
        elif DASH is not None:
            # Reuse the dashboard's own telemetry when importable;
            # every probe inside it already fails soft.
            try:
                extra = {"dashboard": DASH.get_status(),
                         "activity": DASH.get_activity(),
                         "sys": DASH.get_sys()}
                act = extra["activity"]
                tok_s["circuit_tok_min"] = (
                    act.get("grown", {}).get("tok_min"))
                g = extra["sys"].get("guest", {})
                tok_s["guest_steps_per_s"] = g.get("steps_per_s")
                guest["state"] = ("live" if extra["dashboard"]
                                   .get("terminal_up") else "offline")
                guest["queue"] = act.get("guest_queue")
                guest["active"] = act.get("guest_active")
            except Exception as e:
                extra = {"dashboard_error": str(e)[:160]}
        if guest["state"] == "unknown":
            guest["state"] = "live" if term_up else "offline"
        dash = extra.get("dashboard") if isinstance(extra, dict) \
            else None
        return {
            "time": time.strftime("%H:%M:%S"),
            "uptime_s": int(time.time() - START),
            "server": "qwenputer-desktop-backend",
            "version": (dash or {}).get("version"),
            "arch": "RV32IMA - CPU compiled into Qwen3.5-4B weights",
            "seat": {"model": seat_model, "error": seat_err,
                     "family": seat_family(seat_model),
                     "backend": load_seat_settings().get("backend_url")},
            "agent_brain": agent_brain,
            "guest": guest,
            "tok_s": tok_s,
            "chat_open": getattr(self.chat, "open_streams", 0),
            "store_root": str(self.store.root),
            "extra": extra,
        }

    # -- apps ----------------------------------------------------------
    def apps(self):
        out = list(APPS)
        # Agent-built apps live in the store's apps/ dir (the same
        # place dashboard._read_mind lists them from).
        built = []
        apps_dir = self.store.root / "apps"
        try:
            if apps_dir.is_dir():
                for n in sorted(os.listdir(apps_dir))[:40]:
                    built.append({
                        "id": "built-" + re.sub(r"[^a-z0-9]+", "-",
                                                n.lower()).strip("-"),
                        "name": n[:-3] if n.endswith(".md") else n,
                        "kind": "built", "command": None,
                        "description": "built by the guest agent",
                        "launch": {"type": "file",
                                   "path": "apps/" + n}})
        except Exception:
            pass
        # Skills are the other dynamic, on-Qwenputer content: the
        # guest's /root/skills/*.md, listed by the mind mirror too.
        skills = []
        skills_dir = self.store.root / "skills"
        try:
            if skills_dir.is_dir():
                for n in sorted(os.listdir(skills_dir))[:40]:
                    if n.endswith(".md"):
                        skills.append({
                            "id": "skill-" + re.sub(
                                r"[^a-z0-9]+", "-",
                                n[:-3].lower()).strip("-"),
                            "name": n[:-3],
                            "kind": "skill", "command": None,
                            "description": "a skill the guest agent "
                                           "carries",
                            "launch": {"type": "file",
                                       "path": "skills/" + n}})
        except Exception:
            pass
        return {"apps": out, "built": built, "skills": skills,
                "terminal_up": bool(self.term.up())}


def default_status_extra():
    return None  # DesktopApp falls back to DASH probes itself


# --------------------------------------------------------------- handler
def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        # -- helpers -------------------------------------------------
        def _json(self, obj, code=200):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _desktop_html(self):
            """Serve the desktop frontend (single-file export) when it
            is available: $QWEN_DESKTOP_HTML, else qwenputer-desktop.html
            beside this module. Returns False when there is none."""
            cand = os.environ.get("QWEN_DESKTOP_HTML") or os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "qwenputer-desktop.html")
            try:
                with open(cand, "rb") as f:
                    data = f.read()
            except Exception:
                return False
            self.send_response(200)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return True

        def _err(self, msg, code=400):
            self._json({"error": msg}, code)

        def _body(self):
            n = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(n) if n else b"{}"
            try:
                return json.loads(raw or b"{}")
            except Exception:
                return None

        def _sse_open(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

        def _sse(self, obj):
            self.wfile.write(("data: " + json.dumps(obj) + "\n\n")
                             .encode())
            self.wfile.flush()

        # -- GET -------------------------------------------------------
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(parsed.query)
            path = parsed.path
            try:
                if path in ("/", "/index.html"):
                    if not self._desktop_html():
                        self._json({"server":
                                    "qwenputer-desktop-backend",
                                    "api": "/api/status"})
                elif path == "/api/status":
                    self._json(app.status())
                elif path == "/api/files":
                    self._json(app.store.list(q.get("path", [""])[0]))
                elif path == "/api/file":
                    self._json(app.store.read(q.get("path", [""])[0]))
                elif path == "/api/apps":
                    self._json(app.apps())
                elif path == "/api/theme":
                    self._json({"theme": app.theme.load()})
                elif path == "/api/term/out":
                    since = int(q.get("since", ["0"])[0] or 0)
                    self._json(app.term.out_since(since))
                elif path == "/api/term/stats":
                    st = app.term.stats()
                    if st is None:
                        self._err("terminal offline", 503)
                    else:
                        self._json(st)
                elif path == "/api/term/stream":
                    self._term_stream(q)
                else:
                    self._err("not found", 404)
            except StoreError as e:
                self._err(str(e), e.code)
            except Exception as e:
                self._err(str(e)[:200], 502 if path.startswith(
                    "/api/term") else 500)

        def _term_stream(self, q):
            """SSE proxy of liveterm's poll API: long-poll /api/out on
            the backend's behalf and forward chunks as SSE events.
            Query: ?since=<int>&max_s=<seconds, default 300>.
            Events: {"data": str, "until": int} per chunk, a
            {"heartbeat": true} every ~15 s of silence, and a final
            {"error": ...} / {"done": true} when the stream ends."""
            try:
                since = int(q.get("since", ["0"])[0] or 0)
            except ValueError:
                since = 0
            try:
                max_s = min(3600, max(5, int(q.get("max_s",
                                                   ["300"])[0])))
            except ValueError:
                max_s = 300
            self._sse_open()
            started = time.time()
            last_beat = time.time()
            try:
                while time.time() - started < max_s:
                    try:
                        snap = app.term.out_since(since)
                    except Exception as e:
                        self._sse({"error": "terminal offline: %s"
                                            % str(e)[:120],
                                   "terminal_up": False})
                        return
                    if snap.get("data"):
                        self._sse({"data": snap["data"],
                                   "until": snap["until"]})
                        since = snap["until"]
                        last_beat = time.time()
                    else:
                        since = snap.get("until", since)
                        if time.time() - last_beat >= 15:
                            self._sse({"heartbeat": True,
                                       "until": since})
                            last_beat = time.time()
                        time.sleep(0.25)
                self._sse({"done": True, "until": since})
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.close_connection = True

        # -- POST ------------------------------------------------------
        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._body()
            if body is None and path != "/api/chat":
                return self._err("invalid JSON body", 400)
            try:
                if path == "/api/file":
                    self._json(app.store.write(body.get("path", ""),
                                               body.get("content")))
                elif path == "/api/theme":
                    self._json({"theme": app.theme.save(
                        body.get("theme", body))})
                elif path == "/api/term/input":
                    data = body.get("data", "")
                    if not isinstance(data, str):
                        return self._err("data must be a string", 400)
                    try:
                        app.term.send_input(data)
                    except Exception as e:
                        return self._err("terminal offline: %s"
                                         % str(e)[:120], 503)
                    self._json({"ok": True})
                elif path == "/api/chat":
                    self._chat(body or {})
                else:
                    self._err("not found", 404)
            except StoreError as e:
                self._err(str(e), e.code)
            except Exception as e:
                self._err(str(e)[:200], 500)

        def do_DELETE(self):
            parsed = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(parsed.query)
            try:
                if parsed.path == "/api/file":
                    self._json(app.store.delete(q.get("path", [""])[0]))
                else:
                    self._err("not found", 404)
            except StoreError as e:
                self._err(str(e), e.code)

        # -- chat --------------------------------------------------------
        def _chat(self, body):
            msgs = body.get("messages")
            if (not isinstance(msgs, list) or not msgs) \
                    and isinstance(body.get("message"), str) \
                    and body["message"].strip():
                # single-message form (the desktop chat's shorthand)
                msgs = [{"role": "user", "content": body["message"]}]
            if not isinstance(msgs, list) or not msgs:
                return self._err("messages must be a non-empty list",
                                 400)
            self._sse_open()
            try:
                for obj in app.chat.stream(msgs):
                    self._sse(obj)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.close_connection = True

    return Handler


def create_server(host="127.0.0.1", port=8953, app=None):
    app = app or DesktopApp()
    srv = ThreadingHTTPServer((host, port), make_handler(app))
    srv.daemon_threads = True
    srv.app = app
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8952)
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args()
    srv = create_server(a.host, a.port)
    print("qwenputer desktop backend on %s:%d (store: %s, term: %s)"
          % (a.host, a.port, srv.app.store.root, srv.app.term.base),
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
