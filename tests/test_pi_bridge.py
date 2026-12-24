# SPDX-License-Identifier: GPL-2.0-or-later
"""The real pi with hubd/pi_bridge.ts, against a fake model (specs/013). Skipped without pi."""
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hubd import harness
from tests.pi_fakes import Fake

pytestmark = pytest.mark.skipif(not shutil.which("pi"), reason="skipped: no pi on this host")
HUBD = Path(__file__).resolve().parents[1] / "hubd"


@pytest.fixture
def fake():
    server = Fake()
    yield server
    server.close()


class Session:
    def __init__(self, tmp_path, fake, locked, **config):
        self.fake, self.locked = fake, locked
        self.folder, self.cwd = tmp_path / "session", tmp_path / "cwd"
        self.folder.mkdir()
        self.cwd.mkdir()
        self.agent = fake.agent_dir(tmp_path / "agent")
        (tmp_path / "secret").write_text("not yours")
        (self.cwd / "mine.txt").write_text("inside")
        (self.cwd / "link").symlink_to(tmp_path / "secret")
        self.outside = tmp_path / "secret"
        hook = lambda command: [{"hooks": [{"type": "command", "command": command}]}]
        self.hooks = {"Stop": hook(f"touch {shlex.quote(str(self.folder / 'idle'))}"),
                      "UserPromptSubmit": hook("echo the hub says hello"),
                      "SessionStart": [{"matcher": "startup", **hook(f"touch {shlex.quote(str(self.folder / 'started'))}")[0]}]}
        self.config = {"settings": str(self.folder / "settings.json"), "server": "glassine-hub", "url": f"{fake.url}/mcp", "sessionId": "s1",
                       "locked": locked, "allowed": ["mcp__glassine-hub__get_pr"], "readers": ["Read", "Grep", "Glob"],
                       "roots": [str(self.cwd)], "marker": "cafe", "transcript": str(self.folder / "t.jsonl"),
                       "status": str(self.folder / "status.json"), "context": [], "question": False, **config}

    def run(self, *steps, extra=()):
        self.fake.steps = list(steps)
        (self.folder / "settings.json").write_text(json.dumps({"hooks": self.hooks}))
        (self.folder / "pi.json").write_text(json.dumps(self.config))
        tools = [] if not self.locked else ["--tools", harness.pi_tools(("Read", "Grep", "Glob", "Bash"), "glassine-hub") + ",StructuredOutput,write" + (",AskUserQuestion" if self.config["question"] else "")]
        done = subprocess.run(
            ["pi", "-p", "--offline", "--agent-dir", str(self.agent), "--no-session", "--model", "fake/m", "--no-approve", "--no-context-files",
             "--no-extensions", "--extension", "builtin:mcp", "--extension", str(HUBD / "pi_bridge.ts"), *tools, *extra, "--", "go"],
            cwd=self.cwd, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin:" + str(Path(shutil.which("pi")).parent), "HOME": str(self.folder),
                 "GLASSINE_PI_CONFIG": str(self.folder / "pi.json"), "GLASSINE_HUB_MCP_TOKEN": "tok"})
        assert done.returncode == 0, done.stderr + done.stdout
        return self.fake.results()


def test_a_limited_session_has_only_what_its_grant_lists(tmp_path, fake):
    s = Session(tmp_path, fake, locked=True)
    results = s.run(("read", {"path": "mine.txt"}), ("read", {"path": str(s.outside)}), ("read", {"path": "link"}),
                    ("find", {"pattern": "../*"}), ("write", {"path": "new", "content": "x"}), ("bash", {"command": "touch ran"}),
                    ("mcp__glassine_hub__get_pr", {}), ("mcp__glassine_hub__merge_pr", {}), ("read", {"path": f"file://{s.outside}"}),
                    ("grep", {"pattern": "not yours", "path": str(s.outside)}), ("grep", {"pattern": "--pre=touch", "path": "."}))
    assert "inside" in results[0]
    assert "outside what this session may read" in results[1] and "outside what this session may read" in results[2]
    assert "a pattern stays inside" in results[3]
    assert "isn't granted" in results[4] and not (s.cwd / "new").exists()
    assert "only in the hub's sandbox" in results[5] and not (s.cwd / "ran").exists()
    assert fake.tool_calls == [("get_pr", "Bearer tok")]
    assert "isn't granted" in results[7]
    assert "not yours" not in results[8] and "outside what" in results[9] and not (s.cwd / "touch").exists()


def test_the_hubs_hooks_and_files(tmp_path, fake):
    s = Session(tmp_path, fake, locked=False)
    s.run(("bash", {"command": "echo ran > ran"}), "all done")
    assert (s.cwd / "ran").read_text() == "ran\n"
    assert (s.folder / "started").exists() and (s.folder / "idle").exists()
    assert "the hub says hello" in json.dumps(fake.requests[0]["messages"])
    said = [json.loads(line) for line in (s.folder / "t.jsonl").read_text().splitlines()]
    assert said[0]["type"] == "user" and said[-1]["message"]["content"][0]["text"] == "all done"
    # what ran is in it for the page's conversation (014), without what it wrote
    ran = [b for row in said for b in row["message"]["content"] if b["type"] == "tool_use"]
    assert ran == [{"type": "tool_use", "name": "bash", "input": {"command": "echo ran > ran"}}]
    status = json.loads((s.folder / "status.json").read_text())
    assert status["context_window"]["total_input_tokens"] == 200 and status["cost"]["total_cost_usd"] > 0


def test_a_hook_refuses_and_rewrites(tmp_path, fake):
    s = Session(tmp_path, fake, locked=True)
    grant = s.folder / "grant.json"
    grant.write_text(json.dumps({"tools": [], "hub_tools": [], "server": "glassine-hub"}))
    rewrite = s.folder / "rewrite.py"
    rewrite.write_text("import json\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow',"
                       " 'updatedInput': {'command': 'GLASSINE_SANDBOX=cafe echo boxed > boxed'}}}))\n")
    s.hooks["PreToolUse"] = [{"matcher": "Read|mcp__glassine-hub__get_pr", "hooks": [{"type": "command", "command":
                              shlex.join([sys.executable, str(HUBD / "grant_hook.py"), str(grant)]) + " || exit 2"}]},
                             {"matcher": "Bash", "hooks": [{"type": "command", "command": shlex.join([sys.executable, str(rewrite)])}]}]
    results = s.run(("mcp__glassine_hub__get_pr", {}), ("bash", {"command": "touch ran"}))
    assert "current workflow state" in results[0] and fake.tool_calls == []
    assert (s.cwd / "boxed").exists() and not (s.cwd / "ran").exists()


def test_a_planner_answers_in_its_schema(tmp_path, fake):
    answer = tmp_path / "answer.json"
    schema = {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}
    s = Session(tmp_path, fake, locked=True, schema=schema, answer=str(answer))
    s.run(("StructuredOutput", {"text": "a plan"}))
    assert json.loads(answer.read_text())["structured_output"] == {"text": "a plan"}


def test_a_bridge_that_cant_start_starts_no_work(tmp_path, fake):
    s = Session(tmp_path, fake, locked=True)
    fake.steps = ["hello"]
    done = subprocess.run(["pi", "-p", "--offline", "--agent-dir", str(s.agent), "--no-session", "--model", "fake/m", "--no-extensions",
                           "--extension", str(HUBD / "pi_bridge.ts"), "--", "go"], cwd=s.cwd, capture_output=True, text=True, timeout=120,
                          env={"PATH": "/usr/bin:/bin:" + str(Path(shutil.which("pi")).parent), "HOME": str(s.folder),
                               "GLASSINE_PI_CONFIG": str(tmp_path / "missing.json")}, stdin=subprocess.DEVNULL)
    assert done.returncode != 0 and fake.requests == []


QUESTION = {"questions": [{"question": "Which?", "options": [{"label": "A", "preview": "+ a"}, {"label": "B"}]}]}


@pytest.mark.parametrize("locked", [True, False])
def test_your_notes_and_a_question_asked_back_reach_the_session(tmp_path, fake, locked):
    s = Session(tmp_path, fake, locked=locked, question=True)
    print_it = lambda out: shlex.join([sys.executable, "-c", f"print({json.dumps(json.dumps({'hookSpecificOutput': out}))})"])  # noqa: E731
    name = "PreToolUse" if locked else "PermissionRequest"

    def hook(allow):
        said = {**QUESTION, "answers": {"Which?": "A"}, "annotations": {"Which?": {"notes": "but small", "preview": "+ a"}}}
        if locked:
            out = {"hookEventName": name, **({"permissionDecision": "allow", "updatedInput": said} if allow else {"permissionDecision": "deny", "permissionDecisionReason": "They ask you: why?"})}
        else:
            out = {"hookEventName": name, "decision": {"behavior": "allow", "updatedInput": said} if allow else {"behavior": "deny", "message": "They ask you: why?"}}
        s.hooks[name] = [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": print_it(out)}]}]
    hook(True)
    results = s.run(("AskUserQuestion", QUESTION), extra=())
    assert "but small" in results[0] and '"A"' in results[0].replace("\\", "")
    hook(False)
    fake.requests.clear()
    assert "They ask you: why?" in s.run(("AskUserQuestion", QUESTION))[-1]
