# SPDX-License-Identifier: GPL-2.0-or-later
"""The page with example sessions, for looking at it and for driving it in a browser: no host, no login, no GitHub.

    .venv/bin/python tests/dev_page.py --port 19094 [--work PATH/work.sqlite] [--empty]

The app's own code answers, and behind it a real Hubd in a temporary folder, so the workflows, the checker and the rules are the
real ones. The sessions, what they say and what they ask are made up here. Every gh call is refused, so nothing leaves the
computer. --work serves a copy of a work store, so the issues and pull requests are real ones; without it there are a few of
its own. Never serve this to others: any password signs in.
"""
import argparse
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "app"), str(ROOT / "tests")]

import uvicorn  # noqa: E402

import dev_hubd  # noqa: E402
import example_storage  # noqa: E402
from hub import web  # noqa: E402
from hub.github import GitHub  # noqa: E402
from hub.hubd_client import GhError, Hubd, HubdError  # noqa: E402
from hub.workstore import WorkStore  # noqa: E402
from hubd import apps, interactions, machine, machinestore, triggers  # noqa: E402
from hubd.instances import Instance  # noqa: E402
from hubd.asks import AskError, Asks  # noqa: E402
from hubd.sessiontree import arrange  # noqa: E402

NOW = time.time()
MIN = 60
PEOPLE = {"repo-maintainer": ("Repo maintainer", "Ma", "organise"), "implementor": ("Implementor", "Im", "build"), "qa-engineer": ("QA engineer", "QA", "review"),
          "reviewer": ("Code reviewer", "Re", "review"), "engineer": ("Engineer", "En", "build"), "ci-fixer": ("CI fixer", "CI", "investigate"),
          "docs-writer": ("Docs writer", "Do", "write"), "archivist": ("Archivist", "AV", "organise"), "steward": ("Steward", "St", "organise")}


def session(name, persona, live, minutes, title, items=(), owner=None, entry=None, action="issue-implement"):
    who, initials, family = PEOPLE[persona]
    return {"name": name, "plain": False, "conversations": [name], "persona": {"id": persona, "name": who, "initials": initials, "family": family}, "model": "example",
            "title": title, "action": action, "object": items[0][0] if items else "project", "origin": None, "started_by": owner or "you", "owner": owner, "owner_sid": owner,
            "entry": entry, "child_round": None, "machine": {"workflow": persona, "state": "working", "one_state": persona != "implementor"}, "version": 1, "pending_to": None,
            "rounds": {}, "steward": persona == "steward", "maintainer": persona == "repo-maintainer", "live": live, "running": live != "ended", "cards": 0,
            "items": [{"kind": k, "repo": r, "number": n, "role": "covers"} for k, r, n in items], "started": NOW - minutes * MIN, "ended_at": None,
            "seconds": minutes * MIN, "cost": None, "_inst": None, "_entries": []}


SESSIONS = [
    session("steward", "steward", "idle", 300, "Steward", action="project-steward"),
    session("images-maintainer", "repo-maintainer", "working", 60, "images", [("repo", "images", None)]),
    session("images-147", "implementor", "waits", 44, "Board keys for the kernel hand-off", [("pr", "images", 147)], "images-maintainer", "implementor"),
    session("images-147-qa", "qa-engineer", "working", 11, "Test the hand-off", (), "images-147", "qa"),
    session("images-147-review", "reviewer", "idle", 62, "Review the hand-off", (), "images-147", "reviewer"),
    session("images-177", "ci-fixer", "working", 6, "Refresh the image locks", [("pr", "images", 177)], "images-maintainer", "fixer"),
    session("ui-96-review", "reviewer", "waits", 26, "Review the planner boards", [("pr", "ui", 96)], action="pr-review"),
    session("shell-118", "engineer", "waits", 38, "The revoked password test is flaky", [("issue", "shell", 118)]),
    session("installer-51", "docs-writer", "working", 2, "Bring the README up to date", [("issue", "installer", 51)], action="issue-docs"),
]
TALK = {
    "steward": [("assistant", "Three things wait for you. **ui#96** is the quickest: it's ready to merge."), ("assistant", "Nobody is on the kernel reproducibility work, and it blocks publishing kernels. I'd start there next.")],
    "shell-118": [("user", "Find out why shell#118 is flaky."), ("tools", ["Bash: pytest test/accounts -k revoked --count 200", "Read: test/accounts/test_sync.py"]),
                  ("assistant", "It fails when the sync takes longer than a second: the account still says `Syncing`. There are two ways to fix it.")],
    "images-147": [("user", "Take images#147 to a mergeable state."), ("tools", ["Bash: scripts/build noteair-base"]), ("assistant", "The build is ready. The test needs the Note Air for about 8 minutes, with two restarts.")],
}
ASKS = [
    ("shell-118", "AskUserQuestion", {"questions": [{"header": "Fix", "question": "Which fix do you want for the flaky test?", "multiSelect": False, "options": [
        {"label": "Wait for the state (Recommended)", "description": "The test waits until the account leaves Syncing, at most 10 seconds. Only the test changes.",
         "preview": "-    time.sleep(1)\n+    wait_for(lambda: account.state != \"syncing\", timeout=10)\n     assert account.state == \"signed-out\""},
        {"label": "Show it sooner", "description": "The shell shows the revoked password before the sync ends. A real improvement, but a larger change.",
         "preview": " def on_auth_error(account):\n-    account.pending_error = \"revoked\"\n+    account.state = \"signed-out\"\n+    account.emit(\"changed\")"}]}]}),
    ("images-147", "AskUserQuestion", {"questions": [
        {"header": "Device", "question": "May I use the Note Air for this test?", "multiSelect": False, "options": [{"label": "Yes, now", "description": "About 8 minutes, two restarts. Open apps close."}, {"label": "Not now", "description": "I go on with the review and ask again later."}]},
        {"header": "Checks", "question": "Which extra checks should run with it?", "multiSelect": True, "options": [{"label": "Cold boot"}, {"label": "Suspend and resume"}, {"label": "Pen after resume"}]}]}),
    ("ui-96-review", "Bash", {"command": "gh pr comment 96 -R GlassineOS/ui --body-file review.md", "description": "Posts the review on the pull request"}),
]


class PageHubd(Hubd):
    def __init__(self, real, empty: bool):
        super().__init__("/nonexistent")
        self.real, self.asks, self.said = real, Asks(), {}
        self.sessions = [] if empty else SESSIONS
        for name, tool, args in () if empty else ASKS:
            self.asks.add(name, "PermissionRequest" if tool == "Bash" else "PreToolUse", tool, args, [], self._agent(name), 3000 if tool == "Bash" else None)

    def _agent(self, name):
        s = next((x for x in self.sessions if x["name"] == name), None)
        if s is None:
            return None
        return {"title": s["title"], "persona": s["persona"]["id"], "persona_name": s["persona"]["name"], "initials": s["persona"]["initials"], "family": s["persona"]["family"],
                "action": s["action"], "object": s["object"], "model": s["model"], "ended": s["live"] == "ended", "waiting": s["live"] == "waits", "machine": s["machine"], "started_by": s["started_by"],
                "repo": s["items"][0]["repo"] if s["items"] else None, "number": s["items"][0]["number"] if s["items"] else None,
                "covers": [{"repo": i["repo"], "number": i["number"]} for i in s["items"] if i["number"]], "prs": [], "view": None}

    def _tree(self):
        waits = {a.session for a in self.asks._open.values()}
        nodes = {s["name"]: {**s, "cards": 1 if s["name"] in waits else 0, "live": "working" if s["live"] == "waits" and s["name"] not in waits else s["live"],
                             "items": [dict(i) for i in s["items"]]} for s in self.sessions}
        return arrange({"nodes": nodes, "events": {}, "now": time.time()})

    async def call(self, **req):
        op, name = req["op"], req.get("name")
        known = any(s["name"] == name for s in self.sessions)
        if op.startswith("gh"):
            raise GhError("this is the example page: it asks GitHub nothing")
        if op == "storage.view" and self.sessions:
            self.storage = getattr(self, "storage", None) or (json.loads(Path(os.environ["STORAGE"]).read_text()) if os.environ.get("STORAGE") else example_storage.view())
            return {"ok": True, **self.storage}
        if op == "storage.keep" and self.sessions:
            for x in self.storage["items"]:
                if x["id"] in req["ids"]:
                    x["kept"] = {"at": time.time(), "why": None} if req["keep"] else None
            return {"ok": True}
        if op == "storage.policy" and self.sessions:
            self.storage["policy"] = {k: req.get(k, v) for k, v in self.storage["policy"].items()}
            self.storage["next_run"] = time.time() + 60 if req.get("on") else None
            return {"ok": True}
        if op == "shell.tree":
            return {"ok": True, "tree": self._tree(), "sessions": await self._shells()}
        if op == "shell.list":
            return {"ok": True, "sessions": await self._shells()}
        if op == "interaction.list":
            listed = interactions.project(self.asks.list(), self.real.decisions.list() if self.real.decisions else [], [], {s["name"]: self._agent(s["name"]) for s in self.sessions}, {}, req.get("session"),
                                          results=self.real.results.all() if self.sessions else [])
            return {"ok": True, **listed, "holding": self.real.decisions.holding_view() if self.real.decisions else None}
        if op == "interaction.answer" and str(req.get("id")).startswith("a:"):
            try:
                view = self.asks.answer(str(req.get("id")).removeprefix("a:"), req.get("verdict"), req.get("reason"), req.get("answers"), req.get("notes"))
            except AskError as e:
                raise HubdError(str(e)) from e
            return {"ok": True, "item": interactions.from_ask(view, time.time())}
        if op == "agent.talk" and known:
            rows = [{"role": r, "lines": t} if r == "tools" else {"role": r, "text": t} for r, t in [*TALK.get(name, ()), *self.said.get(name, ())]]
            stamp = f"{name}:{len(rows)}"
            return {"ok": True, "stamp": stamp, "same": True} if req.get("since") == stamp else {"ok": True, "stamp": stamp, "messages": rows, "cut": 0}
        if op == "agent.say" and known:
            self.said.setdefault(name, []).append(("user", req.get("text")))
            return {"ok": True, "sent": True, "queued": 0}
        if op == "agent.state" and known:
            s = next(x for x in self.sessions if x["name"] == name)
            return {"ok": True, "state": {"waits": "Waiting for you", "working": "Working", "idle": "Idle"}[s["live"]], "queued": 0, "model": s["model"], "sees": [], "machine": s["machine"]}
        if op == "auth.login":  # any name and password: there is nothing here to protect
            req["user"] = self.real.sessions.own_user()
        reply = await self.real.request(req)
        if not reply.get("ok"):
            raise HubdError(reply.get("error", "failed"), reply.get("refused", False), reply.get("denied", False))
        return reply

    async def _shells(self):
        return [{"name": s["name"], "attached": 0, "cwd": "/example", "created": s["started"], "agent": self._agent(s["name"])} for s in self.sessions]


# Invented docs passages, so that Knowledge has pages to group: not what the docs say.
DOC_PAGES = [("devices/example-board/", "Example board", [("Example board", "An example board for this page."), ("Storage", "Storage is flash, verified 2026-09-27. An example section.")]),
             ("guides/boot/", "Booting an example", [("Booting an example", "Hold the button, then power on. Example text only, verified 2026-10-04.")]),
             ("architecture/storage/", "Storage", [("Storage", "How the example keeps its data."), ("Open questions", "Which layout an installed system gets is not decided in this example.")]),
             ("decisions/0001-example-choice/", "0001: An example choice", [("0001: An example choice", "Accepted, as an example.")]),
             ("dead-ends/", "Dead ends", [("A counter in firmware variables", "Tried in the example: the variables do not survive a reset.")])]


class NoDocs:
    cache = None

    def _rows(self):
        return [({"title": title, "heading": h, "url": url + ("" if h == title else "#" + h.lower().replace(" ", "-")), "text": text}, h == title)
                for url, title, sections in DOC_PAGES for h, text in sections]

    async def chunks(self):
        return "example0000000", [(c, "https://docs.glassine.org/" + c["url"]) for c, _ in self._rows()]

    async def search(self, query="", k=5):
        words = [w for w in query.lower().split() if len(w) > 2]
        hits = [{"title": c["title"], "heading": c["heading"], "text": c["text"], "url": "https://docs.glassine.org/" + c["url"], "meaning": 0.62}
                for c, _ in self._rows() if any(w in (c["title"] + " " + c["text"]).lower() for w in words)]
        return {"results": hits[:k]}

    async def exact(self, query, keep, k=8):
        return {"results": [r for r in (await self.search(query, 20))["results"] if keep(r)][:k]}

    async def status(self):
        return {"state": "current", "sections": 0, "chunks": 8, "searcher": "example"}

    async def reindex(self):
        return {"started": False}


# Invented notes in a workspace of their own, written by the host's real tools/notes where there is one (else the page shows
# "the notes tool isn't here"). HOME moves too, so the tool's search index never touches yours.
EXAMPLE_NOTES = [("noteair/storage", "--user", "Example: keep home on the shared partition until the layout is decided."),
                 ("noteair/storage", "--seen=base=example-1, cmd=read the bus settings", "Example: storage runs at the faster mode."),
                 ("noteair/storage", "--inferred=c2", "Example: writing a whole image should take less time."),
                 ("noteair/storage", "open", "Example: does the faster mode stay stable across suspend?"),
                 ("noteair/display", "--seen=base=example-1, cmd=resume ten times", "Example: no full refresh is needed after resume."),
                 ("noteair/display", "open", "Example: the faint ghost may come from the panel temperature."),
                 ("boot/recovery", "--user", "Example: there is one recovery for every example machine.")]


def example_notes(root: Path, home: Path) -> bool:
    real = Path(os.environ.get("HUBD_WORKSPACE") or Path.home() / "GlassineOS").expanduser()
    scan = Path(".glassine/org/scripts/safety-scan.sh")
    if not (real / "tools" / "notes").is_file() or not (real / scan).is_file():
        return False
    (root / "tools").mkdir()
    for name in ("notes", "noteslib.py", "notesindex.py", "wslib.py", "artstore.py"):
        shutil.copy2(real / "tools" / name, root / "tools" / name)
    (root / scan).parent.mkdir(parents=True)
    shutil.copy2(real / scan, root / scan)
    (root / "workspace.toml").write_text('[identity]\nname = "Example"\nemail = "example@example.org"\n')
    home.mkdir()
    os.environ["HOME"] = str(home)

    def run(*args):
        subprocess.run([sys.executable, "-I", str(root / "tools" / "notes"), *args], check=True, capture_output=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(home), "GLASSINE_WORKSPACE": str(root)})
    for topic, how, words in EXAMPLE_NOTES:
        if how == "open":
            run("add", "--open", "--guess", "--", topic, words)
        else:
            run("set", how, "--", topic, words)
    run("add", "--", "noteair/storage", "Example: tried the older kernel, same result.")
    run("set", "--retract=c3", "--by=c2", "--why=example: it was not measured", "--", "noteair/storage")
    return True


def example_results(results):
    """One proposal from an Archivist and one kept report, as sessions would have handed them in."""
    results.submit("notes", {"summary": "Example proposals.", "ops": [
        {"op": "answer", "topic": "noteair/display", "ids": ["c2"], "why": "example: a later run shows it is not the temperature"},
        {"op": "add", "topic": "noteair/storage", "words": "Example: compacted on request."}]},
        session="example-archivist", session_id="x1", launch=None, items=[], action="notes-compact", persona="archivist")
    report = results.submit("report", {"question": "Example: can the recovery be tried without writing its partition?",
                                       "answer": "Not yet, in this example.", "unsettled": [], "sources": [], "followups": []},
                            session="example-researcher", session_id="x2", launch=None, items=[], action="knowledge-research", persona="researcher")
    results.keep(report["id"], True)


def example_workflows(real, hubd):
    """A Workflow author with a draft to keep or undo, a session standing in its review, and one past run of the implementor."""
    a = real.agents
    for s in hubd.sessions:
        if s["name"] == "images-147":
            s["machine"] = {"workflow": "implementor", "state": "review", "one_state": False}
    hubd.sessions = [*hubd.sessions, {**session("wf-implementor", "archivist", "idle", 3, "Change the implementor", action="workflow-change"),
                                      "persona": {"id": "workflow-author", "name": "Workflow author", "initials": "Wa", "family": "author"}}]
    TALK["wf-implementor"] = [("user", "Ask me before a fix round starts."), ("assistant", "I drafted it: the exit from review to fix now waits for your approval. Nothing is saved until you save it.")]
    folder = a.sessions / "wf-implementor"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps({"session_id": "example-author", "config": {"action": "workflow-change", "notes": "The workflow: implementor, for the organisation."}}))
    text = (ROOT / "agents" / "workflows" / "implementor.toml").read_text()
    head, tail = text.split("[state.review]", 1)
    tail = tail.replace('to = "fix"\n', 'to = "fix"\napprove = "me"\n', 1)
    for part in range(1, real.drafts.read_workflow("implementor", sid="example-author")["parts"] + 1):
        real.drafts.read_workflow("implementor", part=part, sid="example-author")
    real.drafts.make({"session": "wf-implementor", "instance": "example-author"}, "implementor", None, head + "[state.review]" + tail, "A fix round waits for you.")
    version = next(iter(a.workflow_store.known_versions("implementor")))

    def ran(state, signal, exits, moved=None):
        a.machines.log.evaluation("example-run", "images-140", signal, state, version,
                                  checks={"exits": [{"exit": i, "to": to, "decided_by": "facts", "holds": held, "checks": [{"requires": r, "holds": held, "terms": []}]} for i, to, held, r in exits],
                                          **({"move": {"moved": True, "to": moved}} if moved else {})})
    ran("implement", "hub:managed.return", [(0, "review", True, "managed.engineer.status == done")], "review")
    ran("review", "hub:managed.return", [(0, "escalated", False, "rounds.fix >= 3"), (1, "fix", True, "managed.reviewer.verdict == fail or pr.checks == fail")], "fix")
    ran("fix", "turn.end", [(0, "review", True, "managed.engineer.status == done")], "review")


def example_run(real, hubd):
    """The implementor of images#147 with the run its workflow panel tells: a review, a QA run that found something, three tries to go to fix
    that the hub took back, and now merge-ready. Moving it by hand to fix goes through, and an engineer starts; to review, the hub takes it back."""
    a, name, sid = real.agents, "images-147", "example-run-147"
    text = (ROOT / "agents" / "workflows" / "implementor.toml").read_text()
    folder = a.sessions / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps({"name": name, "session_id": sid, "object": "issue", "config": {"action": "implementor", "persona": "implementor"}}))
    inst = Instance.new(text, NOW - 44 * MIN)
    inst.state, inst.entered = "merge-ready", NOW - 12 * MIN
    inst.counters["rounds"] = {"work": 4, "implement": 1, "review": 1, "qa": 1, "fix": 3, "merge-ready": 1}
    inst.counters["time"] = {"work": 32 * MIN, "implement": 10 * MIN, "review": 5 * MIN, "qa": 17 * MIN}
    log, clock = a.machines.log, a.machines.log._clock

    def save():
        (folder / "machine.json").write_text(json.dumps(inst.to_json()))

    def at(minutes, what, *args, **kw):
        log._clock = lambda: NOW - minutes * MIN
        what(*args, **kw)

    def tried(minutes, signal, state, to, *held):
        rows = [{"requires": f"{f} == {v}", "holds": True, "terms": [{"fact": f, "op": "==", "want": v, "value": v, "holds": True}]} for f, v in held]
        at(minutes, log.evaluation, sid, name, signal, state, inst.version, proposal=f"exit 0 to {to}",
           checks={"exits": [{"exit": 0, "to": to, "decided_by": "facts", "holds": True, "checks": rows}], "move": {"moved": True, "to": to}})
        at(minutes, log.move, sid, name, state, to, "machine")

    def back(minutes, state, to):
        at(minutes, log.evaluation, sid, name, "hub:relaunch", state, inst.version,
           checks=[{"check": "the session can run under the new grant", "value": "a GitHub token is for a session with a shell", "holds": False}])
        at(minutes, log.move, sid, name, state, to, "rollback", who="hub")
    try:
        tried(34, "feed:pr.checks", "implement", "review", ("managed.engineer.status", "done"), ("pr.checks", "pass"))
        tried(29, "hub:managed.return", "review", "qa", ("managed.reviewer.verdict", "pass"), ("pr.checks", "pass"))
        for minutes in (28, 27, 24):
            tried(minutes, "hub:managed.return", "qa", "fix", ("managed.qa.verdict", "fail"))
            back(minutes - .05, "fix", "qa")
        tried(12, "hub:managed.return", "qa", "merge-ready", ("managed.qa.verdict", "pass"), ("pr.checks", "pass"))
        now = {"pr.open": True, "pr.merged": False, "pr.checks": "pass"}
        rows = [{"exit": i, "to": e.to, "decided_by": e.decided_by, "holds": False, "checks": [
            {"requires": q, "holds": False, "terms": [{"fact": t.name, "op": t.op, "want": t.value, "value": now.get(t.name), "holds": None} for t in machine.parse_requires(q).terms]}
            for q in e.requires]} for i, e in enumerate(inst.definition().states["merge-ready"].exits)]
        at(11, log.evaluation, sid, name, "turn.end", "merge-ready", inst.version, checks={"exits": rows})
    finally:
        log._clock = clock
    save()
    children, view, call = [], a.machines.children_of, hubd.call
    session_too = a.machines.is_session
    a.machines.is_session = lambda who: who == name or session_too(who)  # its record is only what the panel needs
    a.machines.children_of = lambda who, conversation: list(children) if who == name else view(who, conversation) if view else []

    async def moving(**req):
        if req.get("name") != name or req["op"] != "machine.move":
            return await call(**req)
        came, to = inst.state, req["to"]
        log.move(sid, name, came, to, "hand", who="you")
        inst.state, inst.entered = to, time.time()
        inst.counters["rounds"][to] = inst.counters["rounds"].get(to, 0) + 1
        save()

        def then():
            if to == "review":
                log.evaluation(sid, name, "hub:relaunch", to, inst.version,
                               checks=[{"check": "the session can run under the new grant", "value": "a GitHub token is for a session with a shell", "holds": False}])
                log.move(sid, name, to, came, "rollback", who="hub")
                inst.state = came
                save()
            elif to == "fix":
                children.append({"name": "images-147-engineer", "entry": "engineer", "persona": "engineer", "action": "issue-implement", "title": "Fix what QA found",
                                 "state": "Working", "machine": None})
        asyncio.get_running_loop().call_later(4, then)
        return {"ok": True, "moved": True, "to": to}
    hubd.call = moving


def example_triggers(real, hubd):
    """A workflow of the maintainer's own that starts by itself, one start that waits for room, one that asks, and what triggers did."""
    text = machinestore.blank("explain-failed-runs").replace('on = "issue"', 'on = "run"').replace('label = "explain-failed-runs"', 'label = "Say why it failed"') \
        .replace("Say what it does.", "Reads a failed run and says why it failed.").replace("Look at issue {number}", "Look at run {number}").replace('"get_issue"', '"get_run"')
    text = text.replace("[state.session]\n", '[[trigger]]\non = ["run.failed", "agent"]\n\n[state.session]\n', 1)
    real.workflows.create("explain-failed-runs", text, "you", "Example")
    real.triggers = triggers.Triggers(real.agents, None, real.decisions, real.agents.sessions.parent)
    for s in hubd.sessions:
        if s["name"] == "images-177":
            s["origin"] = {"kind": "trigger", "workflow": "explain-failed-runs", "event": "run.failed", "repo": "images", "number": 4007, "place": 1}
    said = {"workflow": "explain-failed-runs", "label": "Say why it failed", "event": "run.failed", "repo": "images"}
    real.triggers.state["waiting"] = [{**said, "id": "example-1", "number": 4021, "at": "2026-12-24T09:00:00Z", "why": "waits: 3 triggered sessions run at once"}]
    real.triggers.state["recent"] = [{**said, "at": NOW - 5 * 3600, "number": 3988, "outcome": "skipped", "session": None, "why": "a session of this workflow did it"},
                                     {**said, "at": NOW - 40 * MIN, "number": 4007, "outcome": "started", "session": "images-177", "why": None}]
    real.decisions.trigger_request({"type": "workflow.trigger", **said, "number": 4033, "kind": "run", "place": 1, "what": "run", "at": "2026-12-24T09:30:00Z", "new": "failure", "version": None, "asked_by": None, "author": "someone", "action": "explain-failed-runs", "reasons": [triggers.R_OUTSIDE, triggers.R_FORK],
                                    "says": "Start Say why it failed (explain-failed-runs) on images#4033?"}, "A trigger doesn't start this by itself.")


def example_problems(real):
    """Three reports: one the Steward put to the maintainer, one with the Workflow author, one just in; and a closed one."""
    def one(n, title, tool, session, workflow, repo, number, tried, said, needs, minutes, **more):
        return {"id": f"p-{n:08x}", "session": session, "session_id": "example", "persona": "ci-fixer", "workflow": workflow, "state": "work", "repo": repo, "number": number,
                "kind": "permission", "title": title, "tool": tool, "tried": tried, "said": said, "needs": needs, "blocking": False, "at": NOW - minutes * MIN, "status": "open", "outcome": None,
                "note": None, "ref": None, "by": None, "answered": None, "card": None, "read_at": None, "maintainer": None, "carded": False, **more}
    rerun = one(1, "The CI fixer can't rerun the job it fixed", "rerun", "images-177", "pr-fix-checks", "images", 177, "Rerun the failed job of images run 4007 after the fix was pushed.",
                "this session can't use rerun", "To rerun failed jobs of the pull request it works on.", 9, blocking=True)
    card = real.decisions.problem_request({"problem": rerun["id"], "title": rerun["title"], "session": rerun["session"], "repo": "images", "number": 177, "blocking": True,
        "question": "May the CI fixer rerun failed jobs of the pull request it works on?",
        "proposal": "I'd ask the Workflow author to add that one right to pr-fix-checks. It reruns only what already ran, on its own pull request."}, "The Steward asks you about a reported problem.", "steward")
    rerun.update(status="person", card=card["id"], read_at=NOW - 8 * MIN)
    real.problems.data["problems"] = [rerun,
        one(2, "The QA step asks for a check this repository doesn't have", "request_move", "docs-61", "implementor", "docs", 61, "Move on to review with every check green.",
            "pr.checks is not known: the repository runs no checks", "A way on for repositories without checks.", 40, status="author", read_at=NOW - 30 * MIN),
        one(3, "The code search finds nothing in a repository made today", "code_search", "researcher-search", "research", None, None, "Search for the index format.", "No matches.", "New repositories in the index.", 3),
        one(4, "May not merge", "merge_pr", "ui-96-review", "pr-review", "ui", 96, "Merge the pull request.", "this session can't use merge_pr", "To merge.", 300,
            status="closed", outcome="declined", note="Merging waits for the maintainer. Say in your result that it is ready.", by="steward", answered=NOW - 280 * MIN, read_at=NOW - 290 * MIN)]


class Synced:
    def __init__(self, store=None):
        self.store = store

    def ready(self):
        return True

    async def search(self, query, **filters):  # by words only, as before the model is there
        return {"results": self.store.search(query, **filters)}

    def status(self):
        return {"synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ready": True, "error": None}

    def wake(self):
        pass


def few_items(store):
    def add(kind, repo, number, title, body="", **more):
        store.upsert({"__typename": kind, "id": f"{repo}{number}", "number": number, "title": title, "body": body, "state": "OPEN", "url": f"https://github.com/GlassineOS/{repo}/issues/{number}",
                      "createdAt": "2026-12-20T00:00:00Z", "updatedAt": "2026-12-22T00:00:00Z", "author": {"login": "someone"}, "repository": {"name": repo}, **more})
    pr = {"isDraft": False, "headRefOid": "a" * 40, "mergeable": "MERGEABLE", "baseRefName": "main", "reviewDecision": None}
    add("Issue", "hub", 53, "Kernel hand-off", "Try a kernel safely.\n\n## Done when\n\n- A broken kernel falls back\n- [x] The docs say so\n")
    add("Issue", "hub", 57, "Test with a broken kernel", "Part of hub#53")
    add("PullRequest", "images", 147, "Board keys for the hand-off", "Fixes hub#57", headRefName="handoff", **pr)
    add("PullRequest", "images", 177, "Locks: refresh", headRefName="locks", **pr)
    add("PullRequest", "ui", 96, "Planner boards", headRefName="boards", **pr, commits={"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]})
    add("Issue", "shell", 118, "A revoked password is flaky")
    add("Issue", "installer", 51, "README is out of date")


def example_board(store):
    """A project board in github._board's shape over real issues. Its writes are refused like every other GitHub call."""
    rows = {f"{r['repo']}#{r['number']}": (kind, r) for kind in ("pr", "issue") for state in ("OPEN", "CLOSED", "MERGED") for r in store.with_bodies(kind, state)}
    refs = {"planned": ["hub#3", "hub#107", "hub#2"], "in_progress": ["hub#53", "hub#7", "hub#8", "images#147"], "in_review": ["hub#52"], "done": []}
    at, columns = 0, []
    for key, name in (("planned", "Planned"), ("in_progress", "In progress"), ("in_review", "In review"), ("done", "Done")):
        items = []
        for ref in refs[key]:
            if ref not in rows:
                continue
            kind, r = rows[ref]
            items.append({"id": f"item-{ref}", "at": at, "kind": "Issue" if kind == "issue" else "PullRequest", "title": r["title"], "number": r["number"], "url": r.get("url"), "state": r["state"],
                          "repo": r["repo"], "labels": [], "assignees": [], "sub_issues": [], "subs": [], "status": name})
            at += 1
        columns.append({"key": key, "name": name, "options": [{"id": f"opt-{key}", "name": name, "mapped": True}], "items": items})
    return {"id": "example", "title": "GlassineOS roadmap", "url": "https://github.com/orgs/GlassineOS/projects/1", "status_field": "status", "columns": columns, "unmapped": ["Icebox"]}


def build(work: Path | None, empty: bool, port: int, with_board: str = "", folder: Path | None = None):
    folder = folder or Path(tempfile.mkdtemp(prefix="hub-page-"))
    (folder / "ws").mkdir()
    real = dev_hubd.build(folder / "hubd.sock", {"DEV_PASSWORD": "example", "DEV_STATE": str(folder / "state"), "DEV_CLAUDE": "false", "DEV_WORKSPACE": str(folder / "ws")})
    real.authenticate = lambda *_a: True
    hubd = PageHubd(real, empty)
    real.app_creation = apps.Creation(apps.Apps(folder / "apps.toml"), real.agents.library)
    if not empty:  # what the Agents page shows: three Apps, whose keys don't exist, and a few models
        (folder / "apps.toml").write_text("".join(f'[{p}]\napp_id = 1\nslug = "glassine-{p}"\nkey = "/nonexistent"\n\n' for p in ("reviewer", "steward", "repo-maintainer")))
        real.agents.profiles.save({"profiles": [{"name": n, "harness": "claude", "model": m, "effort": e, "level": level}
                                                for n, m, e, level in (("deep", "opus", "high", "deep"), ("usual", "sonnet", "medium", "standard"), ("quick", "haiku", "low", "light"))],
                                   "personas": {"reviewer": "usual"}, "levels": {"deep": "deep", "standard": "usual"}})
    if os.environ.get("ARCHIVIST") and not empty:  # a running Archivist, for the field that then sends to it
        hubd.sessions = [*hubd.sessions, session("example-archivist", "archivist", "idle", 4, "Keeps the notes", action="notes-compact")]
    if os.environ.get("WORKFLOWS") and not empty:  # an author with a draft and a past run, for the workflow pages
        example_workflows(real, hubd)
    if not empty:
        example_run(real, hubd)
    if os.environ.get("TRIGGERS") and not empty:
        example_triggers(real, hubd)
    if os.environ.get("PROBLEMS") and not empty:
        example_problems(real)
    if os.environ.get("TOOLCARD"):  # a session's message that waits for you, with "Always allow"; answering it works here too
        real.agents.session_id_of = lambda _n: "example"
        real._asks_first_now = lambda *_a: ["message_session"]
        real._tell_and_wake = lambda *_a, **_k: None
        real.decisions.ask_request({"session": "steward", "session_id": "example", "tool": "message_session", "state": None,
                                    "arguments": {"name": "repo-maintainer-pim", "text": "Please take pim#8 to the point where the person can merge it."},
                                    "always": {"to": None, "below": True, "covers": "messages to sessions it started"}},
                                   "steward's workflow state asks you before it calls message_session. Allow lets this one call through once.")
    if os.environ.get("STARTCARD"):  # a start that waits for you, as the hub words it, and a report sent up
        from hubd import rights
        from hubd.machine import Grant
        grant = Grant(tools=("Read", "Grep", "Glob", "Skill", "Bash"), hub_tools=("get_issue", "code_search", "plan_work", "submit_result", "mark_ready"),
                      asks_first=("merge_pr",), checkout="new-branch", github=("read", "issues.comment", "pr.write", "push"))
        real.decisions.approve_request({"type": "managed", "session": "repo-maintainer-pim", "session_id": "example", "report": "rp-1", "entry": "implementor", "item": "pim#8",
            "says": "Start an implementor for pim#8", "chain": ["repo-maintainer-pim"], "start": {"says": "Start an implementor for pim#8",
                "why": "An implementor can do more than the repo maintainer that wants to start it, so the hub asks you first.", "asker": "repo maintainer", "who": "implementor", "repo": "pim", "number": 8,
                "summary": "An implementor that has an engineer make the change, a code reviewer read it and, if it is user-facing, a QA engineer run it; it asks you to merge once all pass.",
                "covers": "Your yes covers pim#8 only.", "waits_for": None, **rights.in_words(grant)},
            "reports": [{"from": "repo-maintainer-pim", "kind": "approval", "proposal": "", "evidence": "implementor on implementor holds more: tools Read, Grep, Glob, Skill, Bash; github push, pr.write"}]},
            "An implementor can do more than the repo maintainer that wants to start it, so the hub asks you first.")
        said = {"from": "repo-maintainer-pim", "kind": "blocker", "evidence": "1 open issue, 0 open pull requests, no implementor running.", "proposal": "Start the implementor for pim#8, so the fix can begin."}
        real.decisions.approve_request({"type": "report", "session": "repo-maintainer-pim", "session_id": "example", "report": "rp-2", "says": "Report from repo-maintainer-pim", "chain": ["repo-maintainer-pim", "steward"],
            "reports": [said, said], "does": "start repo-maintainer-pim's implementor on pim#8", "proposal_type": "begin", "target": "repo-maintainer-pim"}, "The reporters' own words.")
        if os.environ.get("WITHDRAW"):  # after so many seconds the hub takes the start's card back, as when it is no longer needed
            card = next(c for c in real.decisions.open_approvals("repo-maintainer-pim") if c["scope"].get("report") == "rp-1")
            asyncio.get_running_loop().call_later(float(os.environ["WITHDRAW"]), real.decisions.settle, card["id"], False, "withdrawn: the implementor for pim#8 is running")
    if os.environ.get("DECISIONS") and not empty:
        real.decisions.request("merge", {"repo": "ui", "number": 96, "head": "4be19a0c2d77" + "0" * 28}, "All checks pass, and the review found nothing open.", "ui-96-review")
        real.decisions.request("go", {"actions": ["reboot", "eye-test"], "session": "any", "device": "tablet"}, "Cold boot with a kernel that can't start, then a normal boot. About 8 minutes.", "images-147", {"runs": 2})
    if not empty:
        if example_notes(folder / "ws", folder / "home"):
            example_results(real.results)
    copy = folder / "work.sqlite"
    if work:
        shutil.copy(work, copy)
    store = WorkStore(copy)
    if not work and not empty:
        few_items(store)
    github = GitHub(hubd, ROOT / "config" / "repos.toml", store=store)
    github.sync = Synced(store)

    # what the page would ask GitHub for on every load, from the store
    async def overview(fresh=False):
        rows = {}
        for kind in ("issue", "pr"):
            for r in store.with_bodies(kind, "OPEN"):
                rows.setdefault(r["repo"], {"issue": 0, "pr": 0})[kind] += 1
        nodes = [{"name": n, "description": "", "url": f"https://github.com/GlassineOS/{n}", "isPrivate": False, "isArchived": False, "pushedAt": "2026-12-23T00:00:00Z",
                  "issues": {"totalCount": c["issue"]}, "pullRequests": {"totalCount": c["pr"]}, "defaultBranchRef": None} for n, c in rows.items()]
        return github._arrange(nodes)

    async def board():
        if with_board == "scope":
            return {"needs_scope": True, "command": "gh auth refresh -h github.com -s project"}
        if with_board:
            return example_board(store)
        return {"missing": True, "title": "GlassineOS roadmap", "projects": []}
    github.overview, github._board = overview, board
    return web.build(hubd, github, NoDocs(), secure_cookie=False, allowed_hosts={f"127.0.0.1:{port}", f"localhost:{port}"})


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--port", type=int, default=19094)
    a.add_argument("--work", type=Path)
    a.add_argument("--empty", action="store_true")
    a.add_argument("--board", nargs="?", const="yes", default=os.environ.get("BOARD", ""), help="an example project board ('scope': a login that can't see it)")
    o = a.parse_args()

    folder = Path(tempfile.mkdtemp(prefix="hub-page-"))
    os.environ["TMUX_TMPDIR"] = str(folder)  # a terminal server of its own: what the page starts never lands in the real hub

    async def run():  # a question waits on the running loop, so the page is built inside it
        await uvicorn.Server(uvicorn.Config(build(o.work, o.empty, o.port, o.board, folder), host="127.0.0.1", port=o.port, log_level="warning")).serve()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # uvicorn hands the signal on once it has closed
    try:
        asyncio.run(run())
    finally:  # it holds a copy of the whole work store
        subprocess.run(["tmux", "-L", "glassine-hub", "kill-server"], capture_output=True, check=False)  # that server, by TMUX_TMPDIR
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
