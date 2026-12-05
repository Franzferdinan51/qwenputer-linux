#!/usr/bin/env python3
"""Smoke/unit tests for desktop_backend.py - no live guest needed.

The store is a temp dir, the terminal is a fake liveterm client, and
the chat seat is a fake provider, exactly the injection seams
DesktopApp exposes. Run:  python3 -m unittest test_desktop_backend -v
(or: python3 test_desktop_backend.py)
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

try:
    from chipformer.rv import desktop_backend as db
except ImportError:  # run from inside chipformer/rv/ (staging layout)
    import desktop_backend as db


class FakeTerm:
    def __init__(self):
        self.buf = "buildroot login: \r\n~ # "
        self.sent = []
        self._up = True

    def up(self):
        return self._up

    def out_since(self, since=0):
        if not self._up:
            raise ConnectionError("fake term down")
        return {"data": self.buf[since:], "until": len(self.buf)}

    def stats(self):
        return {"steps": 12345, "out_bytes": len(self.buf),
                "backend_model": "qwen4-35b-a3b-fake"}

    def send_input(self, data):
        if not self._up:
            raise ConnectionError("fake term down")
        self.sent.append(data)
        self.buf += data  # echo, like a UART
        return True


class FakeChat:
    open_streams = 0

    def tok_per_s(self):
        return 0.0

    def stream(self, messages):
        yield {"delta": "hello "}
        yield {"reasoning": "thinking"}
        yield {"delta": "world"}
        yield {"done": True}


def req(method, url, body=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type":
                                        "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            payload = resp.read()
            return resp.status, (payload if raw
                                 else json.loads(payload or b"{}"))
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            return e.code, json.loads(payload or b"{}")
        except Exception:
            return e.code, {}


class BackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = os.path.join(cls.tmp.name, "mind", "root")
        os.makedirs(os.path.join(root, "nb"))
        os.makedirs(os.path.join(root, "skills"))
        os.makedirs(os.path.join(root, "apps"))
        with open(os.path.join(root, "MEMORY.md"), "w") as f:
            f.write("# brain\nremember the kumquat\n")
        with open(os.path.join(root, "nb", "2026-12-04.md"), "w") as f:
            f.write("today we built a desktop\n")
        with open(os.path.join(root, "apps", "demo.md"), "w") as f:
            f.write("# demo\nline\nan agent-built app\n")
        with open(os.path.join(root, "skills", "upkeep.md"), "w") as f:
            f.write("# upkeep\nkeep the mind tidy\n")
        # a symlink that escapes the store - must never be readable
        os.symlink("/etc/hostname", os.path.join(root, "escape"))
        cls.term = FakeTerm()
        app = db.DesktopApp(
            store=db.FileStore(root),
            term=cls.term,
            chat=FakeChat(),
            theme=db.ThemeStore(os.path.join(cls.tmp.name,
                                             "desktop-settings.json")),
            status_extra=lambda: {"test": True})
        cls.srv = db.create_server("127.0.0.1", 0, app)
        cls.port = cls.srv.server_address[1]
        cls.t = threading.Thread(target=cls.srv.serve_forever,
                                 daemon=True)
        cls.t.start()
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    # -- status ------------------------------------------------------
    def test_status_shape(self):
        code, j = req("GET", self.base + "/api/status")
        self.assertEqual(code, 200)
        for k in ("seat", "guest", "tok_s", "uptime_s", "store_root"):
            self.assertIn(k, j)
        self.assertTrue(j["guest"]["store_present"])
        self.assertEqual(j["extra"], {"test": True})

    def test_status_agent_brain(self):
        # the guest agent's brain is reported like the chat seat:
        # model + family, sourced from liveterm's backend stats.
        code, j = req("GET", self.base + "/api/status")
        self.assertEqual(code, 200)
        self.assertIn("agent_brain", j)
        self.assertEqual(j["agent_brain"]["model"],
                         "qwen4-35b-a3b-fake")
        self.assertEqual(j["agent_brain"]["family"], "qwen4")

    # -- files ---------------------------------------------------------
    def test_files_list_root(self):
        code, j = req("GET", self.base + "/api/files?path=")
        self.assertEqual(code, 200)
        names = {e["name"] for e in j["entries"]}
        self.assertIn("MEMORY.md", names)
        self.assertIn("nb", names)
        mem = [e for e in j["entries"] if e["name"] == "MEMORY.md"][0]
        self.assertEqual(mem["type"], "file")
        self.assertGreater(mem["size"], 0)

    def test_files_list_subdir(self):
        code, j = req("GET", self.base + "/api/files?path=nb")
        self.assertEqual(code, 200)
        self.assertEqual(j["entries"][0]["path"], "nb/2026-12-04.md")

    def test_file_read(self):
        code, j = req("GET", self.base + "/api/file?path=MEMORY.md")
        self.assertEqual(code, 200)
        self.assertIn("kumquat", j["content"])

    def test_file_write_and_readback(self):
        code, j = req("POST", self.base + "/api/file",
                      {"path": "nb/new.md", "content": "fresh note\n"})
        self.assertEqual(code, 200)
        self.assertTrue(j["ok"])
        code, j = req("GET", self.base + "/api/file?path=nb/new.md")
        self.assertEqual(code, 200)
        self.assertEqual(j["content"], "fresh note\n")

    def test_file_write_creates_dirs(self):
        code, j = req("POST", self.base + "/api/file",
                      {"path": "deep/er/note.txt", "content": "x"})
        self.assertEqual(code, 200)
        code, j = req("GET", self.base + "/api/file?path=deep/er/note.txt")
        self.assertEqual(j["content"], "x")

    def test_traversal_refused(self):
        for p in ("../secret", "..%2f..%2fetc/passwd", "/etc/passwd"):
            code, j = req("GET", self.base + "/api/file?path=" + p)
            self.assertIn(code, (400, 403, 404), p)
            self.assertNotIn("content", j)

    def test_symlink_escape_refused(self):
        code, j = req("GET", self.base + "/api/file?path=escape")
        self.assertEqual(code, 403)

    def test_read_missing_404(self):
        code, _ = req("GET", self.base + "/api/file?path=nope.md")
        self.assertEqual(code, 404)

    def test_delete_file(self):
        req("POST", self.base + "/api/file",
            {"path": "tmp-del.md", "content": "bye"})
        code, j = req("DELETE", self.base + "/api/file?path=tmp-del.md")
        self.assertEqual(code, 200)
        self.assertTrue(j["deleted"])
        code, _ = req("GET", self.base + "/api/file?path=tmp-del.md")
        self.assertEqual(code, 404)

    def test_delete_dir_refused(self):
        code, _ = req("DELETE", self.base + "/api/file?path=nb")
        self.assertEqual(code, 400)

    # -- apps ----------------------------------------------------------
    def test_apps(self):
        code, j = req("GET", self.base + "/api/apps")
        self.assertEqual(code, 200)
        ids = {a["id"] for a in j["apps"]}
        # INVENTORY.md is definitive: only the five installed guest
        # apps. MicroPython / Doom / bare-metal agent are NOT installed
        # in this guest and must not be listed as runnable.
        for want in ("terminal", "ask", "agent", "notebook", "calc"):
            self.assertIn(want, ids)
        for absent in ("micropython", "doom", "bare-metal-agent"):
            self.assertNotIn(absent, ids)
        self.assertEqual([b["name"] for b in j["built"]], ["demo"])
        self.assertEqual([s["name"] for s in j["skills"]], ["upkeep"])
        self.assertEqual(j["skills"][0]["launch"]["path"],
                         "skills/upkeep.md")

    # -- theme -----------------------------------------------------------
    def test_theme_defaults_and_save(self):
        code, j = req("GET", self.base + "/api/theme")
        self.assertEqual(code, 200)
        self.assertEqual(j["theme"]["mode"], "dark")
        code, j = req("POST", self.base + "/api/theme",
                      {"theme": {"mode": "light", "accent": "#57c7ff",
                                 "wallpaper": "dusk",
                                 "terminal_scheme": "solarized"}})
        self.assertEqual(code, 200)
        self.assertEqual(j["theme"]["accent"], "#57c7ff")
        code, j = req("GET", self.base + "/api/theme")
        self.assertEqual(j["theme"]["wallpaper"], "dusk")
        self.assertEqual(j["theme"]["terminal_scheme"], "solarized")

    def test_theme_bad_accent_refused(self):
        code, _ = req("POST", self.base + "/api/theme",
                      {"theme": {"accent": "not-a-color"}})
        self.assertEqual(code, 400)

    def test_theme_bad_mode_refused(self):
        code, _ = req("POST", self.base + "/api/theme",
                      {"theme": {"mode": "sepia"}})
        self.assertEqual(code, 400)

    def test_theme_bad_wallpaper_refused(self):
        # theme ids are the frontend's exact sets - anything else 400s
        code, _ = req("POST", self.base + "/api/theme",
                      {"theme": {"wallpaper": "dunes"}})
        self.assertEqual(code, 400)

    def test_theme_bad_scheme_refused(self):
        code, _ = req("POST", self.base + "/api/theme",
                      {"theme": {"terminal_scheme": "solarized-light"}})
        self.assertEqual(code, 400)

    # -- terminal ---------------------------------------------------------
    def test_term_out_poll(self):
        code, j = req("GET", self.base + "/api/term/out?since=0")
        self.assertEqual(code, 200)
        self.assertIn("buildroot login", j["data"])
        self.assertGreater(j["until"], 0)

    def test_term_input_forwards(self):
        code, j = req("POST", self.base + "/api/term/input",
                      {"data": "ls\n"})
        self.assertEqual(code, 200)
        self.assertIn("ls\n", self.term.sent)

    def test_term_stats(self):
        code, j = req("GET", self.base + "/api/term/stats")
        self.assertEqual(code, 200)
        self.assertEqual(j["steps"], 12345)

    def test_term_stream_sse(self):
        r = urllib.request.Request(self.base +
                                   "/api/term/stream?since=0&max_s=5")
        with urllib.request.urlopen(r, timeout=10) as resp:
            self.assertIn("text/event-stream",
                          resp.headers.get("Content-Type", ""))
            chunk = resp.readline()
            while chunk and not chunk.startswith(b"data:"):
                chunk = resp.readline()
            evt = json.loads(chunk[5:])
            self.assertIn("buildroot login", evt["data"])
            self.assertIn("until", evt)

    # -- chat --------------------------------------------------------------
    def test_chat_sse(self):
        r = urllib.request.Request(
            self.base + "/api/chat", method="POST",
            data=json.dumps({"messages": [
                {"role": "user", "content": "hi"}]}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            body = resp.read().decode()
        self.assertIn('"delta": "hello "', body)
        self.assertIn('"reasoning": "thinking"', body)
        self.assertIn('"done": true', body)

    def test_chat_requires_messages(self):
        code, _ = req("POST", self.base + "/api/chat", {"messages": []})
        self.assertEqual(code, 400)

    def test_chat_message_shorthand(self):
        # the desktop chat's {message: "..."} form is accepted too
        r = urllib.request.Request(
            self.base + "/api/chat", method="POST",
            data=json.dumps({"message": "hi"}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            body = resp.read().decode()
        self.assertIn('"delta": "hello "', body)
        self.assertIn('"done": true', body)

    def test_chat_reasoning_has_thinking_alias(self):
        # the real SeatChat emits reasoning under BOTH names so the
        # dashboard renderer ({reasoning}) and the desktop frontend
        # ({thinking}) both work off the same stream
        from unittest import mock

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                yield (b'data: {"choices": [{"delta": '
                       b'{"content": "hi", '
                       b'"reasoning_content": "why"}}]}\n')
                yield b"data: [DONE]\n"

        settings = {"backend_url": "http://seat.invalid",
                    "model": "auto", "temperature": 0.2,
                    "max_tokens": 16, "system_prompt": ""}
        with mock.patch.object(db, "load_seat_settings",
                               lambda: settings), \
                mock.patch.object(db, "resolve_seat",
                                  lambda s: ("fake-model", None)), \
                mock.patch.object(db.urllib.request, "urlopen",
                                  lambda req, timeout=None: FakeResp()):
            events = list(db.SeatChat().stream(
                [{"role": "user", "content": "hi"}]))
        think = [e for e in events if "reasoning" in e]
        self.assertEqual(len(think), 1)
        self.assertEqual(think[0]["reasoning"], "why")
        self.assertEqual(think[0]["thinking"], "why")
        self.assertIn({"delta": "hi"}, events)
        self.assertIn({"done": True}, events)

    def test_root_serves_desktop_html(self):
        html = os.path.join(self.tmp.name, "qwenputer-desktop.html")
        with open(html, "w") as f:
            f.write("<!doctype html><title>Qwenputer Desktop</title>")
        old = os.environ.get("QWEN_DESKTOP_HTML")
        os.environ["QWEN_DESKTOP_HTML"] = html
        try:
            with urllib.request.urlopen(self.base + "/",
                                        timeout=10) as resp:
                self.assertIn("text/html",
                              resp.headers.get("Content-Type", ""))
                self.assertIn(b"Qwenputer Desktop", resp.read())
        finally:
            if old is None:
                del os.environ["QWEN_DESKTOP_HTML"]
            else:
                os.environ["QWEN_DESKTOP_HTML"] = old

    # -- misc ----------------------------------------------------------------
    def test_404(self):
        code, _ = req("GET", self.base + "/api/nope")
        self.assertEqual(code, 404)


class FakeConsole:
    """A liveterm-shaped fake whose console actually answers:
    `echo X` prints X and a fresh `agent> ` prompt, like the guest
    shell; anything else prints ok. Echoes input like a UART."""

    def __init__(self):
        self.buf = "agent> "
        self.sent = []
        self._up = True

    def up(self):
        return self._up

    def out_since(self, since=0):
        if not self._up:
            raise ConnectionError("fake console down")
        return {"data": self.buf[since:], "until": len(self.buf)}

    def stats(self):
        return {"steps": 999, "out_bytes": len(self.buf),
                "backend_model": "qwen4-fake"}

    def send_input(self, data):
        if not self._up:
            raise ConnectionError("fake console down")
        self.sent.append(data)
        self.buf += data  # UART echo
        cmd = data.strip()
        if cmd.startswith("echo "):
            self.buf += "\r\n" + cmd[5:] + "\r\nagent> "
        elif cmd:
            self.buf += "\r\nok\r\nagent> "
        return True


class ScriptedSeat:
    """A seat whose stream() replays scripted replies (strings, or
    callables of the message list) and records every call."""

    open_streams = 0

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def tok_per_s(self):
        return 0.0

    def stream(self, messages):
        self.calls.append([dict(m) for m in messages])
        r = self.replies.pop(0) if self.replies else "done"
        if callable(r):
            r = r(messages)
        yield {"delta": r}
        yield {"done": True}


def sse_body(url, payload):
    r = urllib.request.Request(
        url, method="POST", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return resp.read().decode()


def sse_events(body):
    out = []
    for chunk in body.split("\n\n"):
        line = chunk.strip()
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:]))
            except Exception:
                pass
    return out


class ParseActionsTest(unittest.TestCase):
    def test_two_actions_and_prose(self):
        text = ('Doing it.\n'
                'ACTION {"tool":"ui.close","args":{"app":"terminal"}}\n'
                'ACTION {"tool":"ui.list"}\n'
                'Almost there.')
        visible, acts = db.parse_actions(text)
        self.assertNotIn("ACTION", visible)
        self.assertIn("Doing it.", visible)
        self.assertEqual([a["tool"] for a in acts],
                         ["ui.close", "ui.list"])
        self.assertEqual(acts[0]["args"], {"app": "terminal"})
        self.assertEqual(acts[1]["args"], {})

    def test_malformed_action_line_stays_visible(self):
        visible, acts = db.parse_actions('ACTION {not json}\nhi')
        self.assertEqual(acts, [])
        self.assertIn("ACTION {not json}", visible)

    def test_normalize_ui_app_aliases(self):
        self.assertEqual(db.normalize_ui_app("terminal"), "terminal")
        self.assertEqual(db.normalize_ui_app("Terminal App"),
                         "terminal")
        self.assertEqual(db.normalize_ui_app("file manager"), "files")
        self.assertIsNone(db.normalize_ui_app("spotify"))


class AgentTest(unittest.TestCase):
    """The agent control loop, end to end over HTTP with mocks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.join(self.tmp.name, "mind", "root")
        os.makedirs(root)
        self.console = FakeConsole()
        self.seat = ScriptedSeat([])
        app = db.DesktopApp(
            store=db.FileStore(root), term=self.console,
            chat=self.seat,
            theme=db.ThemeStore(os.path.join(self.tmp.name,
                                             "desktop-settings.json")),
            status_extra=lambda: {})
        self.app = app
        self.srv = db.create_server("127.0.0.1", 0, app)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever,
                                  daemon=True)
        self.t.start()
        self.base = "http://127.0.0.1:%d" % self.port

    def tearDown(self):
        self.srv.shutdown()
        self.tmp.cleanup()

    def agent(self, text):
        body = sse_body(self.base + "/api/agent", {"message": text})
        return body, sse_events(body)

    # -- THE acceptance scenario -------------------------------------
    def test_close_terminal_app(self):
        # frontend reports Terminal + Chat open
        code, _ = req("POST", self.base + "/api/ui/state",
                      {"windows": [
                          {"app": "terminal", "open": True,
                           "focused": True},
                          {"app": "chat", "open": True,
                           "focused": False}]})
        self.assertEqual(code, 200)
        self.seat.replies = [
            'Closing it now.\n'
            'ACTION {"tool":"ui.close","args":{"app":"terminal"}}',
            "Done - the Terminal window is closed.",
        ]
        body, events = self.agent("close the terminal app")
        actions = [e["action"] for e in events if "action" in e]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["tool"], "ui.close")
        self.assertEqual(actions[0]["args"], {"app": "terminal"})
        self.assertTrue(actions[0]["ok"])
        deltas = "".join(e.get("delta", "") for e in events)
        self.assertIn("Terminal window is closed", deltas)
        # the failure that prompted this layer must not recur
        self.assertNotIn("don't have", body.lower())
        self.assertNotIn("no shell", body.lower())
        self.assertNotIn("no tools", body.lower())
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertEqual(len(done[0]["actions"]), 1)
        # the UI event is on the bus for the frontend to apply
        backlog = self.app.ui_bus.backlog_since(0)
        ui = [e for e in backlog if e["type"] == "ui"]
        self.assertEqual(len(ui), 1)
        self.assertEqual(ui[0]["action"], "close")
        self.assertEqual(ui[0]["app"], "terminal")
        # optimistic state: terminal now reads closed
        wins = {w["app"]: w for w in self.app.ui_windows()}
        self.assertFalse(wins["terminal"]["open"])
        # the action was logged
        self.assertEqual(self.app.action_log[-1]["tool"], "ui.close")

    def test_ui_events_sse_replays_backlog(self):
        self.app.ui_bus.emit("close", "terminal")
        r = urllib.request.Request(
            self.base + "/api/ui/events?since=0&max_s=5")
        with urllib.request.urlopen(r, timeout=10) as resp:
            self.assertIn("text/event-stream",
                          resp.headers.get("Content-Type", ""))
            found = None
            while True:
                line = resp.readline()
                if not line:
                    break
                if line.startswith(b"data:"):
                    ev = json.loads(line[5:])
                    if ev.get("type") == "ui":
                        found = ev
                        break
            self.assertIsNotNone(found)
            self.assertEqual(found["app"], "terminal")
            self.assertEqual(found["action"], "close")

    def test_ui_state_endpoints(self):
        code, j = req("POST", self.base + "/api/ui/state",
                      {"windows": [{"app": "files", "open": True,
                                    "focused": True},
                                   {"app": "bogus", "open": True}]})
        self.assertEqual(code, 200)
        self.assertEqual(len(j["windows"]), 1)  # bogus filtered out
        code, j = req("GET", self.base + "/api/ui/state")
        self.assertEqual(code, 200)
        self.assertTrue(j["reported"])
        self.assertEqual(j["windows"][0]["app"], "files")

    # -- the loop -------------------------------------------------------
    def test_tool_result_fed_back(self):
        req("POST", self.base + "/api/ui/state",
            {"windows": [{"app": "terminal", "open": True,
                          "focused": False}]})
        self.seat.replies = [
            'ACTION {"tool":"ui.list"}',
            "Terminal is open.",
        ]
        body, events = self.agent("what windows are open?")
        self.assertEqual(len(self.seat.calls), 2)
        second = self.seat.calls[1]
        tool_msgs = [m["content"] for m in second
                     if m.get("role") == "user"
                     and "TOOL RESULTS (real" in m.get("content", "")]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("terminal", tool_msgs[0])
        deltas = "".join(e.get("delta", "") for e in events)
        self.assertIn("Terminal is open", deltas)

    def test_sys_run_against_mock_console(self):
        self.seat.replies = [
            'ACTION {"tool":"sys.run",'
            '"args":{"command":"echo hello-qp"}}',
            "It printed hello-qp.",
        ]
        body, events = self.agent("run echo hello-qp on the machine")
        actions = [e["action"] for e in events if "action" in e]
        self.assertEqual(len(actions), 1)
        self.assertTrue(actions[0]["ok"])
        self.assertEqual(actions[0]["result"]["output"], "hello-qp")
        self.assertFalse(actions[0]["result"]["timed_out"])
        self.assertIn("echo hello-qp\n", self.console.sent)

    def test_run_console_direct(self):
        r = self.app.run_console("echo direct-hit", timeout=5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["output"], "direct-hit")

    def test_run_console_rejects_multiline(self):
        rec = self.app.agent.execute(
            {"tool": "sys.run", "args": {"command": "ls\nrm x"}})
        self.assertFalse(rec["ok"])
        self.assertIn("one line", rec["error"])
        self.assertEqual(self.console.sent, [])

    def test_files_write_via_agent(self):
        self.seat.replies = [
            'ACTION {"tool":"files.write","args":'
            '{"path":"nb/agent-note.md","content":"agent was here"}}',
            "Saved.",
        ]
        body, events = self.agent("save a note")
        actions = [e["action"] for e in events if "action" in e]
        self.assertTrue(actions[0]["ok"])
        code, j = req("GET",
                      self.base + "/api/file?path=nb/agent-note.md")
        self.assertEqual(code, 200)
        self.assertEqual(j["content"], "agent was here")

    def test_unknown_tool_recovers(self):
        self.seat.replies = [
            'ACTION {"tool":"spotify.play","args":{}}',
            "That tool does not exist; nothing played.",
        ]
        body, events = self.agent("play some music")
        actions = [e["action"] for e in events if "action" in e]
        self.assertEqual(len(actions), 1)
        self.assertFalse(actions[0]["ok"])
        self.assertIn("unknown tool", actions[0]["error"])
        deltas = "".join(e.get("delta", "") for e in events)
        self.assertIn("does not exist", deltas)

    def test_action_budget_bounded(self):
        self.seat.replies = [
            lambda msgs: 'ACTION {"tool":"ui.list"}'] * 12
        body, events = self.agent("keep listing forever")
        actions = [e["action"] for e in events if "action" in e]
        self.assertEqual(len(actions), db.AgentCore.MAX_ACTIONS)
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertEqual(len(done[0]["actions"]),
                         db.AgentCore.MAX_ACTIONS)

    def test_parked_machine_honesty(self):
        self.console._up = False
        body, events = self.agent("close the terminal app")
        self.assertEqual(self.seat.calls, [])  # seat never consulted
        self.assertIn("parked", body.lower())
        done = [e for e in events if e.get("done")]
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["parked"])
        self.assertEqual(done[0]["actions"], [])


class ResolveSeatTest(unittest.TestCase):
    """'auto' seat resolution: Qwen4 preferred, qwen3.5-4b fallback."""

    def _resolve(self, ids):
        from unittest import mock

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(
                    {"data": [{"id": i} for i in ids]}).encode()

        settings = {"backend_url": "http://seat.invalid",
                    "model": "auto"}
        env = {k: v for k, v in os.environ.items()
               if k != "QWEN_FAMILY"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(db.urllib.request, "urlopen",
                                  lambda req, timeout=None: Resp()):
            return db.resolve_seat(settings)

    def test_prefers_qwen4(self):
        model, err = self._resolve(
            ["qwen3.5-4b-mlx", "qwen4-35b-a3b"])
        self.assertIsNone(err)
        self.assertEqual(model, "qwen4-35b-a3b")
        self.assertEqual(db.seat_family(model), "qwen4")

    def test_falls_back_to_qwen35(self):
        model, err = self._resolve(["qwen3.5-4b-mlx"])
        self.assertIsNone(err)
        self.assertEqual(model, "qwen3.5-4b-mlx")
        self.assertEqual(db.seat_family(model), "qwen3.5")

    def test_no_family_loaded_errors(self):
        model, err = self._resolve(["some-other-model"])
        self.assertIsNone(model)
        self.assertIn("qwen4", err)


class StoreUnitTest(unittest.TestCase):
    def test_resolve_root_and_child(self):
        with tempfile.TemporaryDirectory() as d:
            st = db.FileStore(d)
            self.assertEqual(st._resolve(""), db.Path(d).resolve())
            p = st._resolve("a/b.md")
            self.assertTrue(str(p).startswith(str(db.Path(d).resolve())))

    def test_write_root_refused(self):
        with tempfile.TemporaryDirectory() as d:
            st = db.FileStore(d)
            with self.assertRaises(db.StoreError):
                st.write("", "x")


if __name__ == "__main__":
    unittest.main(verbosity=2)
