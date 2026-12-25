# SPDX-License-Identifier: GPL-2.0-or-later
"""hubd: the only part of the hub with rights on the host.

Listens on a Unix socket that is bind-mounted into the app's container. One request per
connection, as a line of JSON, answered by a line of JSON; a shell attach then turns the
connection into frames (see shells.py).

The socket alone gets the app gh within the policy. Shells need a session token, which
only comes from a login, so a process in the container can't open one by itself.
"""
from __future__ import annotations

import argparse
import asyncio
import faulthandler
import json
import logging
import os
import re
import subprocess
import signal
import sqlite3
import sys
import time
from pathlib import Path

from . import auth, decisions, devices, interactions, machine, machinerun, machinestore, newwork, notes, results, sessiontree, usage
from . import judge as judgelib
from .effects import LABEL, Effects
from .drafts import OPS as DRAFT_OPS, TOOLS as DRAFT_TOOLS, DraftError, Drafts
from .machinecost import Costs
from .statusline import StatusLines
from .managed import Managed, ManagedError, _marked
from . import feed as feedlib
from . import triggers as triggerlib
from . import problems as problemslib
from . import devicequeue, devicetool, stewardwake
from .designs import TICK as DESIGN_TICK, DesignError, Designs, Tools as DesignTools
from .agents import _REPO_RE as _AGENT_REPO_RE, MAX_REPO_NAME, NO_REPO_OBJECTS, _draws_nothing
from .instances import MAX_ASKED
from .machine import START_ON
from .agents import MAX_ALSO, MAX_NOTES, NOTES_TOOL, PLANNER_MODELS, RESULTS as RESULTS_WORDS, SCREENS, AgentError, Agents, Library, _full, load_environment, screen_of, validate, with_also
from .apps import AppError, Apps, Creation, is_write
from .asks import GRANT_LIFE, MAX_INPUT, QUESTION_TOOL, TOOL_PREFIX, AskError, Asks, asks_nothing
from .ghpolicy import ORG, Refused, check, is_merge, merge_request
from .ghrun import Gh
from .health import Health
from .shells import ShellError, Shells
from .storage import StorageError

log = logging.getLogger("hubd")
MAX_REQUEST = 1024 * 1024 * 8
REQUEST_TIMEOUT = 30
PAM_SERVICE = "glassine-hubd"


ASK_MERGE_HOURS = 8  # a merge allowed on a tool call's card stands this long for the call to be made (decisions.MAX_GO_HOURS)


def _pre_tool(behavior: str, reason: str | None = None) -> dict:
    """What a PreToolUse hook prints: allow, or deny with the reason the session reads."""
    out = {"hookEventName": "PreToolUse", "permissionDecision": behavior}
    if reason:
        out["permissionDecisionReason"] = reason
    return {"hookSpecificOutput": out}


def _cant_use(scope: dict | None, tool: str) -> str:
    """The refusal of a tool that isn't on a session's list, saying where to take it if the session can report problems."""
    words = f"this session can't use {tool}"
    if scope and "report_problem" in (scope.get("tools") or ()) and tool != "report_problem":
        words += ". If your task needs it, say so with report_problem; don't work around it."
    return words


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "glassine-hub"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "glassine-hub"


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "glassine-hub"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local" / "state") / "glassine-hub"


TIDY_FIRST, TIDY_EVERY = 600, 6 * 3600  # seconds
RENEW_EVERY = 120  # seconds: well inside apps.RENEW_BEFORE, so a session's GitHub token never runs out
SWEEP_EVERY = 30  # seconds between looks for managed sessions whose owner has ended (012 FR-044)
# The chain of owners' tools (012 FR-040 to FR-053), by a session's own token and conversation, each on its tool list
CHAIN_OPS = {"managed.start": "start_managed", "managed.return": "return_result", "managed.report": "report_up", "managed.answer": "answer_report",
             "managed.status": "managed_status", "managed.withdraw": "withdraw_report"}
STEWARD_FIRST = 10  # seconds after start before the Steward's sessions are first looked at (stewardwake.TICK after that)
PUBLIC_KNOWN, PUBLIC_UNSURE = 600, 60  # seconds a repository's visibility is kept, when GitHub said and when it didn't
COPIES_EVERY = 1800  # seconds between refreshes of the repository copies
WORK_TOOL_OPS = {"work.offer": "plan_work", "work.suggest": "suggest_session", "work.submit": "submit_drafts", "work.handed": "new_work_drafts",
                 "work.mine": "my_suggestions"}
STEWARD = "steward"
PROBLEM_TOOL_OPS = {"problem.report": "report_problem", "problem.list": "list_problems", "problem.answer": "answer_problem",
                    "problem.escalate": "escalate_problem", "problem.author": "ask_workflow_author"}  # By a session's own token
DEVICE_PERSON_OPS = ("device.refresh", "device.shot", "device.break")  # the person's, by a login: no token of a session reaches them
DIRECT_ORIGIN = {"launch": None, "from": None, "by": "you"}  # a session you started with the one click or the advanced form: no Launch record behind it
RESULT_TOOL_OPS = {"result.submit": "submit_result", "result.report": "read_report"}  # By a session's own token, checked like WORK_TOOL_OPS
NOTES_TOOL_OPS = {"notes_tool.find": "notes_find"}  # By the own token of a session whose list has it, or a hub shell's
ITEM_OBJECTS = ("issue", "pr", "run")  # what a Launch's covered items can be (005 FR-011)
KIND_WORDS = {"issue": "an issue", "pr": "a pull request", "run": "a run", "repo": "a repository", "project": "the whole project",
              "knowledge": "a question", "notes": "the notes"}
_ITEM_REF_RE = re.compile(r"\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}#[1-9][0-9]{0,14}")  # 15 digits, as feed.py takes: a run's number is 11 now
REVIEW_EVENT = {"comment": "COMMENT", "request-changes": "REQUEST_CHANGES", "approve": "APPROVE"}
PLANNER_CHOOSES = ("effort", "brief", "docs_query", "docs", "steps")  # the model it suggests is planner_pick: you choose on its plan
PLANNER_GRACE = 10  # seconds, for its last tool call to get an answer
DECISION_TOOL_OPS = {"decision.check": "decision_check", "decision.use": "decision_check", "decision.request": "decision_request", "decision.end_go": "decision_end"}
# GitHub answered, and said no: the decision stands. Anything else that fails might have merged, so it's spent.
_GITHUB_REFUSED = re.compile(r"GraphQL:|not mergeable|merge conflict|status check|in draft|is a draft|rule violation", re.I)
_GITHUB_UNSURE = re.compile(r"something went wrong|timed? ?out|timeout", re.I)
_HEAD_MOVED = re.compile(r"head branch was modified", re.I)
_HEAD_RE = re.compile(r"[0-9a-f]{40}")
_VERSION_RE = re.compile(r"[0-9a-f]{16}")


REVIEW_BODY_MAX = 60000  # GitHub's limit on a review's text is 65536


def _fold_notes(summary: str, notes: list[dict]) -> str:
    """A review's inline notes as text under its summary, for when GitHub won't take them where they are. As many as fit."""
    out, left = [summary.rstrip(), "", "Notes GitHub would not place on the diff:"], len(summary) + 60
    for n, note in enumerate(notes):
        entry = f"\n**{note['path']}:{note['line']}** ({'old code' if note['side'] == 'LEFT' else 'new code'})\n\n{note['body']}\n"
        if left + len(entry) > REVIEW_BODY_MAX:
            out.append(f"\n({len(notes) - n} more notes left out: the text is full.)")
            break
        out.append(entry)
        left += len(entry)
    return "\n".join(out).strip()


def _edit_problem(name: str, tool_input) -> str | None:
    """Why an edit to an issue or comment isn't worth a card: what the tool would refuse anyway, said before it asks."""
    a = tool_input if isinstance(tool_input, dict) else {}
    text = lambda key: a.get(key) if isinstance(a.get(key), str) else None
    if name in ("edit_issue", "tick_item") and not (text("expected") and _VERSION_RE.fullmatch(text("expected"))):
        return "Name the version you read as expected: the `version` get_issue gave you, so this can't overwrite a change made since."
    if name == "edit_issue":
        if text("title") is None and text("body") is None:
            return "Give a title or a body to replace."
        if (text("body") is not None and not text("body").strip()) or (text("title") is not None and not text("title").strip()):
            return "A title or body can't be blanked. Edit what's wrong in it."
    if name == "edit_issue" and text("title"):
        try:  # the same check the gh command will meet: a title that looks like owner/repo, or a link outside the organization, fails it
            check(["issue", "edit", "1", "-R", f"{ORG}/hub", f"--title={text('title')}"])
        except Refused:
            return ("That title can't go through as written: one shaped like owner/repo (\"docs/search\") or starting with a link "
                    "outside the organization is refused. Reword it.")
    if name == "tick_item" and not (text("item") and text("item").strip()):
        return "Name the box by its text."
    if name == "tick_item" and "checked" in a and not isinstance(a["checked"], bool):
        return "checked is true to tick the box or false to untick it."
    if name == "edit_comment" and not (text("body") and text("body").strip()):
        return "A comment can't be blanked, and this tool never deletes one."
    return None


REPO_OPS = {"repos.request": "request_repository", "repos.fetch": "fetch_commit", "repos.files": "list_repo_files", "repos.read": "read_repo_file", "repos.map_overview": "map_overview",
            "repos.map_definition": "map_definition", "repos.map_usages": "map_usages", "repos.map_string": "map_string", "repos.search": "code_search"}
MAP_OPS = {"repos.map_overview": ("overview", None), "repos.map_definition": ("definition", "symbol"), "repos.map_usages": ("usages", "symbol"), "repos.map_string": ("string", "text")}
DESIGN_TOOL_OPS = {"design.open": "design_open", "design.view": "design_view"}  # By a design session's own token, never a name
STARTED_OPS = {"started.list": "list_sessions", "started.running": "list_running_sessions", "started.summary": "session_summary", "started.spawn": "spawn_session",
               "started.message": "message_started_session", "started.message_any": "message_session"}


NEVER_ALWAYS = ("merge_pr",)  # a merge is decided for one head, each time


def _always_offer(tool: str, to: str | None, below: bool) -> dict | None:
    """What "Always allow" on a tool call's card would cover, in words for the card, or None where each call asks. A message:
    to the sessions it started, or else to the one it is for, so a yes for its own never reaches yours."""
    if tool in NEVER_ALWAYS:
        return None
    if to is not None:
        return {"to": None, "below": True, "covers": "messages to sessions it started"} if below else \
            {"to": to, "below": False, "covers": f"messages to {to}"}
    return {"to": None, "below": False, "covers": f"every call of {tool}"}


class Hubd:
    def __init__(self, gh: Gh, shells: Shells, sessions: auth.Sessions, agent_token: str,
                 authenticate=auth.pam_authenticate, pam_service: str = PAM_SERVICE, agents: Agents | None = None,
                 apps: Apps | None = None, work: newwork.NewWork | None = None, device_reports: devices.Devices | None = None,
                 decision_store: decisions.Decisions | None = None, notes_search: notes.Notes | None = None,
                 change_feed: feedlib.Feed | None = None, steward_file: Path | None = None,
                 usage_allowance: float | None = None, result_store: results.Results | None = None, designs: Designs | None = None,
                 machine_run: machinerun.Runner | None = None, app_creation: Creation | None = None,
                 health: Health | None = None, commit: str | None = None,
                 device_tool: devicetool.DeviceTool | None = None, device_queue: devicequeue.DeviceQueue | None = None,
                 triggers: triggerlib.Triggers | None = None, problems_file: Path | None = None):
        self.triggers = triggers  # 012 FR-110: what starts a workflow without a press
        self.health = health  # what the host has to have, for ping and the page; None in a stand-in with nothing to check
        self.commit = commit  # the commit of the checkout hubd started from, which deploy/update.sh asks after a restart
        self.app_creation = app_creation  # FR-032: a persona's App made through GitHub's manifest flow, by a login only
        self.machine_run = machine_run  # 012 FR-013: signals to the workflow instances; None tries no exit on its own
        self.designs = designs
        self.results = result_store
        self.feed = change_feed
        self.socket_path: Path | None = None  # set by serve, for the header's "connected to" (001 FR-005)
        self.usage_allowance = usage_allowance  # HUBD_DAILY_USAGE_USD, for the usage meter when no rate limit is known
        self._visible: dict[str, tuple[bool, float]] = {}
        # 012 FR-056: what wakes the Steward, kept in steward_file (in memory without one)
        self.steward_events = stewardwake.StewardEvents(steward_file, agents, change_feed, self.public_among, STEWARD) if agents else None
        self.asks = Asks()
        self.notes = notes_search
        self.devices = device_reports
        self.devicetool = device_tool  # what the person asks of a device from the page; a login only
        self.devicequeue = device_queue  # who is woken when a lock comes free (devicequeue.py)
        self.decisions = decision_store
        if decision_store and agents:
            decision_store.session_id_of = agents.session_id_of
        self.agents = agents
        # What a workflow move does to its session (012). A stand-in for the agents with no machines has no moves to watch.
        self.effects = Effects(agents, decision_store) if getattr(agents, "machines", None) is not None else None
        if self.effects is not None and machine_run is not None:  # an exit that waits for an approval, and its answer
            machine_run.on_blocked = self.effects.ask_approval
            machine_run.approval_open = self.effects.approval_open
            self.effects.approve_move = machine_run.approved
        # The sessions a state manages and the chain of owners' reports (012 FR-040 to FR-053)
        self.managed = Managed(agents, machine_run, decision_store) if self.effects is not None else None
        if self.effects is not None:
            self.effects.managed = self.managed
            self.managed.relaunching = self.effects.relaunching
            self.managed.steward_events = self.steward_events
        # 012 FR-025: a workflow with `status = true` posts each move to its session's pull request or issue
        self.status_lines = StatusLines(agents, gh, apps) if self.effects is not None else None
        # 012 FR-060: the saved versions of the workflows, the editor and the workflow.change card. A login only.
        self.workflows = machinestore.Workflows(agents, decision_store) if getattr(agents, "workflow_store", None) is not None else None
        # 012 FR-062: a Workflow author's drafts. They save nothing; the hub proposes the newest passing one on entering propose.
        self.drafts = Drafts(agents, self.workflows, machine_run) if self.workflows is not None and self.effects is not None else None
        # 010 FR-009: what sessions report as stopping them, for the Steward (in memory without a file)
        self.problems = problemslib.Problems(problems_file, self) if agents else None
        self.work = work
        self._work_tasks: set[asyncio.Task] = set()  # or they could be collected mid-run
        self.apps = apps
        self.gh = gh
        self.shells = shells
        self.sessions = sessions
        self.agent_token = agent_token
        self.authenticate = authenticate
        self.pam_service = pam_service
        self._login = asyncio.Lock()

    async def login(self, req) -> dict:
        user, password = req.get("user"), req.get("password")
        if not isinstance(user, str) or not isinstance(password, str):
            return {"ok": False, "error": "user and password are required"}
        # One at a time, so the delay after a failure holds for parallel guesses too.
        async with self._login:
            wait = self.sessions.retry_after()
            if wait > 0:
                return {"ok": False, "error": "too many attempts", "retry_after": round(wait, 1)}
            good = user == self.sessions.own_user() and await asyncio.get_running_loop().run_in_executor(
                None, self.authenticate, user, password, self.pam_service)
            if not good:
                self.sessions.record_failure()
                log.warning("login failed for %r", user)
                return {"ok": False, "error": "login failed"}
        log.info("login: %s", user)
        return {"ok": True, "token": self.sessions.create(), "user": user}

    async def request(self, req: dict) -> dict:
        op = req.get("op")
        if op == "ping":
            return {"ok": True, "gh": self.gh.available(), "tmux": self.shells.available(),
                    "user": self.sessions.own_user(), "socket": str(self.socket_path) if self.socket_path else None,
                    "commit": self.commit, "checks": self.health.report() if self.health else []}
        if op == "auth.login":
            return await self.login(req)
        if op == "auth.check":
            return {"ok": self.sessions.check(req.get("token")), "user": self.sessions.own_user()}
        if op == "auth.logout":
            self.sessions.revoke(req.get("token"))
            return {"ok": True}
        if op == "auth.check_agent":
            token = req.get("token")
            if isinstance(token, str) and auth.same(token, self.agent_token):
                return {"ok": True, "scope": {"session": None, "tools": None, "persona": None}}
            scope = self.agents.scope(token) if self.agents else None
            return {"ok": scope is not None, "scope": scope}
        if op in ("device.report", "device.status", *DEVICE_PERSON_OPS):
            return await self.device_request(op, req)
        if op == "decision.holding":  # "I've got the device": one read, with no token, so a take can ask it from anywhere
            return {"ok": True, **self.decisions.holding_view()} if self.decisions else {"ok": False, "error": "decisions aren't set up"}
        if op in DECISION_TOOL_OPS:
            return await self.decision_tool(op, req)
        if op == "feed.record":
            return self.feed_record(req)
        if op == "session.signal":
            return self.session_signal(req)
        if op == "session.request_move":
            return await self.request_move(req)
        if op in CHAIN_OPS:
            return await self.chain_tool(op, req)
        if op == "session.start_workflow":
            return await self.start_workflow(req)
        if op in PROBLEM_TOOL_OPS:
            return await self.problem_tool(op, req)
        if op in DRAFT_OPS:
            return self.draft_tool(op, req)
        if op == "feed.changes":
            return await self.feed_changes(req)
        if op == "gh" and is_merge(req.get("argv")):
            reply = await self.merge(req)
            self._note_own(req, reply)
            return reply
        if op == "gh":
            token = await self._persona_token(req)
            reply = {"ok": True, **await self.gh.run(req.get("argv"), req.get("stdin"), req.get("timeout"), token)}
            self._note_own(req, reply)
            return reply
        if op == "gh.graphql":
            scope = self.agents.scope(req.get("agent_token")) if self.agents and self.apps and self.gh.is_mutation(req.get("name")) else None
            token = await self.apps.token(scope["persona"]) if scope else None
            return {"ok": True, **await self.gh.graphql(req.get("name"), req.get("variables"), token)}
        if op == "ask.grant_use":
            return self.grant_use(req)
        if op in WORK_TOOL_OPS:
            return await self.work_tool(op, req)
        if op in RESULT_TOOL_OPS:
            return self.result_tool(op, req)
        if op in NOTES_TOOL_OPS:
            return await self.notes_tool(req)
        if op in STARTED_OPS:
            return await self.started_request(op, req)
        if op in DESIGN_TOOL_OPS:
            return await self.design_tool(op, req)
        if op in REPO_OPS:
            return await self.repo_request(op, req)
        if op in ("shell.list", "shell.tree", "shell.new", "shell.kill") or op.startswith(("agent.", "ask.", "work.", "decision.", "notes.", "interaction.", "usage.", "result.", "machine.", "apps.", "workflow.", "trigger.", "storage.")) or op in ("problem.view", "problem.close"):
            if not self.sessions.check(req.get("token")):
                return {"ok": False, "error": "login required", "denied": True}
            if op.startswith("apps."):
                return await self.apps_request(op, req)
            if op.startswith("storage."):  # worktrees and sessions, their retention and removal: the maintainer's alone
                return await self.storage_request(op, req)
            if op.startswith("interaction."):
                return await self.interaction_request(op, req)
            if op.startswith("problem."):  # 010 FR-013: the maintainer's view and close
                return await self.problem_request(op, req)
            if op.startswith("trigger."):  # 012 FR-116, FR-117: the maintainer's, as saving a version is
                return await self.trigger_request(op, req)
            if op.startswith("workflow."):  # 012 FR-060: only the maintainer saves a version, or approves one proposed
                return self.workflows.request(op, req, self.sessions.own_user()) if self.workflows else {"ok": False, "error": "agent sessions are not set up"}
            if op == "machine.costs":  # 012 FR-090, SC-003: what a piece of work cost, and how fast its moves were
                return Costs(self.agents).request(req) if self.agents else {"ok": False, "error": "agent sessions are not set up"}
            if op.startswith("machine."):  # 012 FR-026: the maintainer's moves, logged as theirs
                if not self.agents:
                    return {"ok": False, "error": "agent sessions are not set up"}
                got = self.agents.machines.request(op, req, self.sessions.own_user())
                if op == "machine.waive" and got.get("changed") and self.machine_run:  # an exit may rely on it now (FR-028)
                    self.machine_run.signal("hub:decision", req.get("name"))
                return got
            if op.startswith("usage."):
                if op != "usage.status":
                    return {"ok": False, "error": f"unknown request: {op}"}
                return {"ok": True, **usage.status(self.agents.sessions if self.agents else None, self.usage_allowance)}
            if op == "ask.list":
                return {"ok": True, **self.asks.list()}
            if op == "ask.answer":
                return await self.ask_answer(req)
            if op.startswith("ask."):
                return {"ok": False, "error": f"unknown request: {op}"}
            if op.startswith("work."):
                return await self.work_request(op, req)
            if op.startswith("result."):
                return await self.result_request(op, req)
            if op.startswith("decision."):
                return await self.decision_request(op, req)
            if op.startswith("notes."):
                return await self.notes_request(op, req)
            if op.startswith("agent."):
                return await self.agent_request(op, req)
            if op == "shell.list":
                sessions = await self.shells.list()
                if self.agents:
                    await self.agents.refresh_prs([s["name"] for s in sessions])
                    for session in sessions:
                        session["agent"] = self.agents.describe(session["name"])
                    self._note_pr_results(sessions)
                return {"ok": True, "sessions": sessions}
            if op == "shell.tree":
                return {"ok": True, **await self.session_tree()}
            if op == "shell.new":
                # A stopped session keeps its name, or a plain shell could pass for it.
                if self.agents and self.agents.is_session(req.get("name")):
                    return {"ok": False, "error": f"a session named {req['name']} has stopped: resume or discard it first"}
                return {"ok": True, **await self.shells.new(req.get("name"), req.get("cwd"), req.get("command"))}
            try:
                await self.shells.kill(req.get("name"))
            except ShellError:
                # Its shell may already be gone, after a reboot say: what's left can still go.
                if not self.agents or any(s["name"] == req.get("name") for s in await self.shells.list()):
                    raise
            kept = await self.agents.forget(req.get("name"), discard=req.get("discard") is True, drop_ignored=req.get("drop_ignored") is True) if self.agents else None
            reply = {"ok": True, "kept": kept}
            if kept and req.get("discard") is True:
                reply["ignored"] = await self.agents.ignored_in(req.get("name"))
            return reply
        return {"ok": False, "error": f"unknown request: {op}"}

    async def session_tree(self) -> dict:
        """Sessions › Running (004 FR-012 to FR-015, FR-024): the tmux list as shell.list has it, and the tree of every session
        the hub keeps, under its owner's entries, with each one's Needs-you cards. Reads only."""
        shells = await self.shells.list()
        if not self.agents:
            nodes = {s["name"]: sessiontree.plain_node(s) for s in shells}
            return {"sessions": shells, "tree": sessiontree.arrange({"nodes": nodes, "events": {}})}
        await self.agents.refresh_prs([s["name"] for s in shells])
        for session in shells:
            session["agent"] = self.agents.describe(session["name"])
        live = {s["name"] for s in shells}
        cards = sessiontree.cards_by_session(self._interactions()["items"])
        collected = sessiontree.collect(self.agents, live, cards)
        for s in shells:
            if s["name"] not in collected["nodes"]:
                collected["nodes"][s["name"]] = sessiontree.plain_node(s)
        collected["notes"] = await self._entry_notes(collected["nodes"], live)
        return {"sessions": shells, "tree": sessiontree.arrange(collected)}

    async def _entry_notes(self, nodes: dict, live: set[str]) -> dict:
        """managed_status's note for each entry in force under a running owner (what it waits for), in the maintainer's words."""
        out: dict[str, dict] = {}
        if self.managed is None:
            return out
        for name, n in nodes.items():
            inst = n.get("_inst")
            if inst is None or not n.get("_entries") or n.get("live") == "ended":
                continue
            record = {"session_id": n.get("session_id")}
            for _sid, m in machine.managed_of(inst.definition(), inst.state):
                try:
                    note = (await self.managed._standing(name, record, inst, m, live))["note"]
                    out.setdefault(name, {})[m.name] = sessiontree.owner_note(note, name)
                except Exception:  # noqa: BLE001: the entry shows without its note
                    log.exception("%s: the note of %s couldn't be made", name, m.name)
        return out

    # --- the personas' GitHub Apps (FR-032) -------------------------------------------------
    async def apps_request(self, op: str, req: dict) -> dict:
        """Behind the login check, and never on the tool server: GitHub's code turns into the App's private key here, which
        stays beside apps.toml. The page only relays the manifest out and the code back."""
        if self.app_creation is None:
            return {"ok": False, "error": "GitHub Apps aren't set up"}
        if op == "apps.list":
            return {"ok": True, "apps": self.app_creation.list()}
        if op == "apps.manifest":
            return {"ok": True, **self.app_creation.manifest(req.get("persona"), req.get("origin"), req.get("replace") is True)}
        if op == "apps.convert":
            return {"ok": True, **await self.app_creation.convert(req.get("code"), req.get("state"))}
        return {"ok": False, "error": f"unknown request: {op}"}

    # --- the change feed ---------------------------------------------------------------
    def feed_record(self, req: dict) -> dict:
        """From the work sync. Facts of a fixed shape; the feed refuses the rest."""
        if self.feed is None:
            return {"ok": False, "error": "the change feed isn't set up"}
        try:
            before = self.feed.issued()
            kept, refused = self.feed.record(req.get("events"))
        except feedlib.FeedError as e:
            return {"ok": False, "error": str(e)}
        except sqlite3.Error as e:
            log.exception("the change feed failed")
            return {"ok": False, "error": f"the change feed failed: {e}"}
        if kept and self.machine_run:  # only what was stored now: an event seen before signals nothing again
            try:
                self.machine_run.feed(self.feed.changes(None, before, feedlib.MAX_READ, None)["changes"])
            except (sqlite3.Error, feedlib.FeedError):
                log.exception("the change feed's new rows can't be read for the workflows")
        if kept and self.triggers:  # 012 FR-113: matched once, as it is stored
            try:
                self.triggers.feed(self.feed.arrivals(before))
            except Exception:  # noqa: BLE001: the feed has them; a trigger that misses one starts nothing
                log.exception("the change feed's new rows can't be matched to the triggers")
        if kept and self.steward_events:  # 012 FR-056: a change to an item the Steward named wakes it
            try:
                self.steward_events.from_feed(self.feed.rows_after(before, self.steward_events.name))
            except sqlite3.Error:
                log.exception("the change feed's new rows can't be read for the Steward")
        return {"ok": True, "kept": kept, "refused": refused}

    async def trigger_request(self, op: str, req: dict) -> dict:
        if self.triggers is None:
            return {"ok": False, "error": "triggers aren't set up"}
        try:
            if op == "trigger.view":
                return {"ok": True, **await self.triggers.view()}
            if op == "trigger.pause":
                return {"ok": True, **await self.triggers.pause(req.get("workflow"), req.get("paused"))}
            if op == "trigger.start":
                return {"ok": True, **await self.triggers.press(req.get("id"))}
            if op == "trigger.drop":
                return {"ok": True, **await self.triggers.drop(req.get("id"))}
        except triggerlib.TriggerError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    async def problem_tool(self, op: str, req: dict) -> dict:
        """report_problem and the Steward's four tools for what was reported: by a session's own token, from its current
        conversation, with the tool on its list. Reporting is every session's but the Steward's; the rest is the Steward's."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        tool = PROBLEM_TOOL_OPS[op]
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        steward = scope["session"] == STEWARD
        if not self._lists(scope, tool) or steward == (op == "problem.report"):
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        if scope.get("instance") != self.agents.session_id_of(scope["session"]):
            return {"ok": False, "refused": True, "error": "that token is from an earlier conversation of this session"}
        try:
            if op == "problem.report":
                return {"ok": True, **await self.problems.report(scope, req)}
            if op == "problem.list":
                return {"ok": True, **await self.problems.listed(scope, req.get("id"), req.get("closed"))}
            if op == "problem.answer":
                return {"ok": True, **await self.problems.answer(scope, req.get("id"), req.get("outcome"), req.get("note"), req.get("ref"))}
            if op == "problem.escalate":
                return {"ok": True, **await self.problems.escalate(scope, req.get("id"), req.get("question"), req.get("proposal"))}
            return {"ok": True, **await self.problems.ask_author(scope, req.get("id"), req.get("workflow"), req.get("change"))}
        except (problemslib.ProblemError, decisions.DecisionError, AgentError) as e:
            return {"ok": False, "error": str(e)}

    async def problem_request(self, op: str, req: dict) -> dict:
        """Behind the login check."""
        if self.problems is None:
            return {"ok": False, "error": "problem reports aren't set up"}
        try:
            if op == "problem.view":
                return {"ok": True, **await self.problems.view()}
            return {"ok": True, **self.problems.close(req.get("id"), req.get("note"))}
        except problemslib.ProblemError as e:
            return {"ok": False, "error": str(e)}

    async def start_workflow(self, req: dict) -> dict:
        """FR-118: by a session's own token, from its current conversation, with the tool on its list."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        if not self._lists(scope, "start_workflow"):
            return {"ok": False, "refused": True, "error": _cant_use(scope, "start_workflow")}
        if scope.get("instance") != self.agents.session_id_of(scope["session"]):
            return {"ok": False, "refused": True, "error": "that token is from an earlier conversation of this session"}
        if self.triggers is None:
            return {"ok": False, "error": "triggers aren't set up"}
        try:
            return {"ok": True, **await self.triggers.asked(scope["session"], req.get("workflow"), req.get("repo"), req.get("number"))}
        except (triggerlib.TriggerError, decisions.DecisionError) as e:
            return {"ok": False, "error": str(e)}

    def session_signal(self, req: dict) -> dict:
        """A session's hook: its own token says which session, and the event is one of a closed list. Answered at once;
        the evaluation runs later, so the hook never waits for it."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        if self.machine_run:
            self.machine_run.hook(scope["session"], req.get("how"))
        if self.triggers and req.get("how") == "SessionEnd":
            self.triggers.session_ended(scope["session"])
        return {"ok": True}

    async def request_move(self, req: dict) -> dict:
        """request_move: a session asks to take one of its state's on-request exits. Its own token says which session and
        conversation, so a session can only ask about its own machine; the tool must be on its list."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        # listed for the whole workflow, held only in a state with an exit moved on request (012 FR-027)
        if not self._lists(scope, "request_move") or not self.agents.holds_request_move(scope["session"]):
            return {"ok": False, "refused": True, "error": self.agents.request_move_refusal(scope["session"])}
        if self.machine_run is None:
            return {"ok": False, "error": "the workflows don't move on their own here"}
        if scope.get("instance") != self.agents.session_id_of(scope["session"]):
            return {"ok": False, "refused": True, "error": "that token is from an earlier conversation of this session"}
        for key in ("reasons", "handover"):  # the session's words, shown in the log and to the sessions it hands over to
            value = req.get(key)
            if value is not None and (not isinstance(value, str) or len(value) > MAX_ASKED or any(_draws_nothing(c) for c in value)):
                return {"ok": False, "error": f"{key} is text of up to {MAX_ASKED} characters, with no control or invisible characters"}
        return {"ok": True, **await self.machine_run.request(scope["session"], scope.get("instance"), req.get("to"),
                                                             reasons=req.get("reasons"), handover=req.get("handover"))}

    def draft_tool(self, op: str, req: dict) -> dict:
        """draft_workflow, read_draft and read_workflow: by a session's own token, from its current conversation, with the tool on
        its list. None of them saves a version or makes a decision: those stay behind the login (`workflow.*`)."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        tool = DRAFT_TOOLS[op]
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        if not self._lists(scope, tool):
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        if self.drafts is None:
            return {"ok": False, "error": "workflow drafts aren't set up here"}
        if scope.get("instance") != self.agents.session_id_of(scope["session"]):
            return {"ok": False, "refused": True, "error": "that token is from an earlier conversation of this session"}
        try:
            if op == "wfdraft.make":
                return {"ok": True, **self.drafts.make(scope, req.get("name"), req.get("scope"), req.get("text"), req.get("note"), req.get("session"),
                                                      req.get("edits"), req.get("on"))}
            if op == "wfdraft.read":
                return {"ok": True, **self.drafts.read(scope, req.get("what"), req.get("part"))}
            return {"ok": True, **self.drafts.read_workflow(req.get("name"), req.get("scope"), req.get("part"), scope.get("instance"))}
        except DraftError as e:
            return {"ok": False, "error": str(e)}

    async def chain_tool(self, op: str, req: dict) -> dict:
        """start_managed, return_result, report_up, withdraw_report, answer_report and managed_status: by a session's own token, from its current conversation,
        with the tool on its list. What each may touch is decided in managed.py from the session's own record."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        tool = CHAIN_OPS[op]
        if not scope or not scope.get("session"):
            return {"ok": False, "refused": True, "error": "not a session's token"}
        if not self._lists(scope, tool):
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        if self.managed is None:
            return {"ok": False, "error": "managed sessions aren't set up here"}
        if scope.get("instance") != self.agents.session_id_of(scope["session"]):
            return {"ok": False, "refused": True, "error": "that token is from an earlier conversation of this session"}
        try:
            if op == "managed.start":
                return {"ok": True, **await self.managed.request_start(scope, req.get("entry"), req.get("item"))}
            if op == "managed.return":
                return {"ok": True, **self.managed.returned(scope, req.get("fields"))}
            if op == "managed.status":
                return {"ok": True, **await self.managed.status(scope)}
            if op == "managed.report":
                return {"ok": True, **self.managed.report_up(scope, req.get("kind"), req.get("evidence"), req.get("proposal"), req.get("forward"),
                                                             req.get("action"))}
            if op == "managed.withdraw":
                return {"ok": True, **self.managed.withdraw(scope, req.get("id"), req.get("why"))}
            return {"ok": True, **self.managed.answer(scope, req.get("id"), req.get("decision"), req.get("note"))}
        except ManagedError as e:
            return {"ok": False, "error": str(e)}
        except sqlite3.Error:
            log.exception("the machine log can't be written")
            return {"ok": False, "error": "the machine log can't be written"}

    def _decision_answered(self, record: dict) -> None:
        """hub:decision for the session a decision names, if it names one. A go or a merge a session asked for also tells the
        session the outcome, and wakes it if it is at its prompt, as a tool call's card does: it needn't wait for its next turn."""
        session = record.get("scope", {}).get("session")
        if self.machine_run and isinstance(session, str) and session != decisions.ANY:
            self.machine_run.signal("hub:decision", session)
        asked = record.get("asked_by")
        if record.get("kind") not in ("go", "merge") or not isinstance(asked, str) or not asked or self.agents is None:
            return
        said = decisions.describe(record)
        if record.get("state") == "current":
            text = (f"{LABEL} Your request {record['id']} is answered: the person approved it ({said}). `decision_check` says what it covers now. "
                    "A go is for the lock you take next, with `dev take --does ... --go " + record["id"] + "`.") if record["kind"] == "go" else \
                   (f"{LABEL} Your request {record['id']} is answered: the person approved it ({said}). `merge_pr` can use it for that head.")
            wake = f"Your request {record['id']} is answered: approved."
        else:
            text = f"{LABEL} Your request {record['id']} is answered: the person said no ({said}). Nothing was approved."
            wake = f"Your request {record['id']} is answered: no."
        words = record.get("words") if record.get("state") == "current" else None
        if isinstance(words, str) and words.strip() and words != "Approved on its card.":
            text += "\n\n" + _marked("The person's words, which are theirs:", words)
        try:
            self._tell_and_wake(asked, text, wake, made=record.get("made", float("inf")))
        except Exception:  # noqa: BLE001 — it is answered either way, and the session reads it with decision_check
            log.exception("the session that asked for %s wasn't told", record.get("id"))

    async def feed_changes(self, req: dict) -> dict:
        """A login sees all of it and moves no cursor. A session needs the tool on its list, and has its own cursor: what it
        may read is its own right to read private repositories, which decides the rows and the counts alike."""
        if self.feed is None:
            return {"ok": False, "error": "the change feed isn't set up"}
        if self.sessions.check(req.get("token")):
            session, all_repos = None, True
        else:
            scope = self._caller(req.get("agent_token"))
            if not self._lists(scope, "changes_since"):
                return {"ok": False, "refused": True, "denied": not req.get("agent_token"), "error": "this needs a login, or a session that has changes_since"}
            session, all_repos = scope["session"], scope.get("all_repos") is True
        limit = req.get("limit")
        try:
            cursor = feedlib.parse_cursor(req.get("cursor"))
            repo, number = self._feed_narrowing(req.get("repo"), req.get("item"))
            if req.get("digest") is True and repo is not None:
                raise feedlib.FeedError("a digest covers every repository: leave repo and item out, or ask for the rows")
            public = None if all_repos else await self.public_among(self.feed.repos())
            if req.get("digest") is True:
                return {"ok": True, **self.feed.digest(session, cursor, public)}
            return {"ok": True, **self.feed.changes(session, cursor, limit if isinstance(limit, int) and not isinstance(limit, bool) else feedlib.DEFAULT_READ,
                                                    public, repo, number)}
        except feedlib.FeedError as e:
            return {"ok": False, "error": str(e)}
        except sqlite3.Error as e:
            log.exception("the change feed failed")
            return {"ok": False, "error": f"the change feed failed: {e}"}

    @staticmethod
    def _feed_narrowing(repo, item) -> tuple[str | None, int | None]:
        """changes_since's repo or item (repo#N): the item wins, and must agree with a repo named beside it."""
        if repo in (None, "") and item in (None, ""):
            return None, None
        if repo not in (None, "") and (not isinstance(repo, str) or not _AGENT_REPO_RE.fullmatch(repo.removeprefix(f"{ORG}/"))):
            raise feedlib.FeedError("repo is the name of one of the organization's repositories")
        repo = repo.removeprefix(f"{ORG}/") if isinstance(repo, str) and repo else None
        if item in (None, ""):
            return repo, None
        if not isinstance(item, str) or not _ITEM_REF_RE.fullmatch(item):
            raise feedlib.FeedError("item is written as repo#N")
        name, number = item.rsplit("#", 1)
        if repo is not None and repo.lower() != name.lower():
            raise feedlib.FeedError("item names another repository than repo")
        return name, int(number)

    async def public_among(self, repos) -> set[str]:
        """The repositories GitHub says are public. One it can't say anything about is treated as private."""
        now = time.monotonic()
        found = set()
        for repo in sorted(repos):
            known = self._visible.get(repo)
            if known is None or known[1] < now:
                public = await self._is_public(repo)
                known = self._visible[repo] = (public, now + (PUBLIC_KNOWN if public is not None else PUBLIC_UNSURE))
            if known[0]:
                found.add(repo)
        return found

    async def _is_public(self, repo: str) -> bool | None:
        try:
            reply = await self.gh.run(["api", f"repos/{ORG}/{repo}"])
            return json.loads(reply["stdout"]).get("private") is False if reply["code"] == 0 else None
        except (Refused, ValueError, AttributeError, OSError):
            return None

    def _note_own(self, req: dict, reply: dict) -> None:
        """A session's write to an item, so that what changes in it soon after is marked as that session's own. Only once the
        write went through: one the policy refused, a card declined or gh failed changed nothing. This is bookkeeping, and
        whatever goes wrong in it mustn't turn a write that happened into an error."""
        try:
            if self.feed is None or not self.agents or not reply.get("ok") or reply.get("code") != 0 or not is_write(req.get("argv")):
                return
            scope = self.agents.scope(req.get("agent_token"))
            target = feedlib.target_of(req.get("argv"))
            if scope and scope.get("session") and target:
                self.feed.mark(scope["session"], *target)
        except Exception:
            log.exception("couldn't note a write")

    async def _persona_token(self, req: dict) -> str | None:
        """Who a write goes out as: the session behind the tool call says, by its own token."""
        if not self.agents or not self.apps or not is_write(req.get("argv")):
            return None
        scope = self.agents.scope(req.get("agent_token"))
        return await self.apps.token(scope["persona"]) if scope else None

    def grant_use(self, req: dict) -> dict:
        """For the tool server, before a tool this session has to ask about. Its own token says which session."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or req.get("tool") not in (scope.get("asks_first") or ()):
            return {"ok": False, "refused": True, "error": _cant_use(scope, req.get('tool'))}
        if not self.asks.use_grant(scope["session"], req["tool"], req.get("arguments")):
            return {"ok": False, "refused": True, "error": self._why_not_allowed(scope, req["tool"], req.get("arguments"))}
        return {"ok": True}

    def _why_not_allowed(self, scope: dict, tool: str, arguments) -> str:
        """The real reason a call of a tool asked about first didn't go through (012 FR-054): its card waits, it was said no to,
        or no card covers these arguments."""
        found = self.decisions.asks_for(scope["session"], scope.get("instance"), tool, arguments or {}) if self.decisions else []
        for record in found:
            if record["state"] == "requested":
                return f"{tool} waits for decision card {record['id']}: end your turn, and the hub wakes you with the answer"
            if not record.get("approved"):
                return f"{tool} with these arguments was declined on card {record['id']} ({record.get('why_ended') or 'you said no'})"
            if record.get("withdrawn"):
                return f"the yes on card {record['id']} no longer holds ({record['withdrawn']}): calling {tool} again asks again"
        return f"{tool} with these arguments wasn't allowed on a card: calling it asks the maintainer on a card first"

    async def _before_asking(self, scope: dict, tool, tool_input) -> str | None:
        """Why this isn't worth your time: said at once, and nothing comes up."""
        name = tool.removeprefix(TOOL_PREFIX) if isinstance(tool, str) else None
        if name == QUESTION_TOOL:
            return asks_nothing(tool_input)
        if name not in (scope.get("asks_first") or ()):
            return None
        # A card has to show all of it, and this session has no terminal prompt to fall back on.
        if len(json.dumps(tool_input)) > MAX_INPUT:
            return f"That's over {MAX_INPUT} characters, too long to show on a card. Shorten it."
        if name == "merge_pr" and not (isinstance(tool_input, dict) and isinstance(tool_input.get("head"), str) and _HEAD_RE.fullmatch(tool_input["head"])):
            return "Name the head commit you checked, in full, as head, so the merge fails if it has moved."
        if name in ("edit_issue", "tick_item", "edit_comment") and (problem := _edit_problem(name, tool_input)):
            return problem
        if name == "message_session":
            arguments = tool_input if isinstance(tool_input, dict) else {}
            try:
                await self.agents.message_ready(scope["session"], arguments.get("name"), arguments.get("text"))
            except AgentError as e:
                return str(e)
            if self.agents.started_by(arguments["name"]) == scope["session"] and self.agents.reads_only(arguments["name"]):
                return "You started that session, and it only reads: use message_started_session, which doesn't ask."
        if name == "spawn_session":
            try:
                if _full(self.agents.check_spawn(tool_input)):
                    return "That's a full session, with the person's rights: only they can start it. Tell them which one."
                await self.agents.room_to_start()
            except AgentError as e:
                return str(e)
        return None

    async def started_request(self, op: str, req: dict) -> dict:
        """By a session's own token, if its list has the tool."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or STARTED_OPS[op] not in (scope.get("tools") or ()):
            return {"ok": False, "refused": True, "error": _cant_use(scope, STARTED_OPS[op])}
        if op == "started.list":
            return {"ok": True, "sessions": await self.agents.started()}
        if op == "started.running":
            return {"ok": True, "sessions": await self.agents.running_sessions(scope["session"])}
        try:
            if op == "started.spawn":  # you allowed this call: the tool server checked before it got here
                spawned = await self.agents.spawn(req.get("action"), req.get("repo"), req.get("number"), scope["session"])
                if self.steward_events and self.steward_events.is_steward(scope["session"]) and spawned.get("name"):
                    self.steward_events.started(spawned["name"])  # its turn ending, or its end, wakes the Steward (FR-056)
                    self.steward_events.watch(req.get("repo"), req.get("number"), f"session {spawned['name']}")
                return {"ok": True, **spawned}
            if op == "started.message":  # no card: a session it started that only reads
                return {"ok": True, **await self.agents.message_from(scope["session"], req.get("name"), req.get("text"), True)}
            if op == "started.message_any":  # you allowed this call: the tool server checked before it got here
                return {"ok": True, **await self.agents.message_from(scope["session"], req.get("name"), req.get("text"), False)}
            return {"ok": True, **await self.agents.started_summary(req.get("name"))}
        except AgentError as e:
            return {"ok": False, "error": str(e)}

    # --- devices -----------------------------------------------------------------------
    def _caller(self, token) -> dict | None:
        """Whose tool token this is: a session's, or the general one a hub shell holds, which is no session."""
        if isinstance(token, str) and token and auth.same(token, self.agent_token):
            return {"session": None, "tools": None, "persona": None}
        return self.agents.scope(token) if self.agents else None

    def _lists(self, scope: dict | None, tool: str) -> bool:
        """Tools are by list. A session held to one, whatever it sends, has only what's on it."""
        return bool(scope) and (scope.get("tools") is None or tool in scope["tools"])

    async def device_request(self, op: str, req: dict) -> dict:
        """A report needs no token, as anyone on the socket could send one anyway, and it can only mislead. The view needs a
        login, or a token whose list has the tool. What the person asks of a device needs a login and nothing else: a session's
        token, whatever its list, has no path to it."""
        if self.devices is None:
            return {"ok": False, "error": "device reports aren't set up"}
        try:
            if op == "device.report":
                name = self.devices.report(req.get("report"))
                if self.devicequeue is not None:
                    self.devicequeue.on_report(name)
                return {"ok": True}
            if op in DEVICE_PERSON_OPS:
                if not self.sessions.check(req.get("token")):
                    return {"ok": False, "error": "login required", "denied": True}
                return await self._device_ask(op, req)
            if self.sessions.check(req.get("token")):
                return {"ok": True, **await self._device_view(req.get("device"), False)}
            if self._lists(self._caller(req.get("agent_token")), "device_status"):
                return {"ok": True, **await self._device_view(req.get("device"), True)}
        except devices.DeviceError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "refused": True, "denied": not req.get("agent_token"), "error": "this needs a login, or a session that has device_status"}

    async def _device_view(self, device, for_agent: bool) -> dict:
        """The reports in words, with what the host says of USB, and which holders are sessions of this hub."""
        usb = await self.devicetool.usb_view() if self.devicetool is not None else {}
        sessions = {}
        for owner in sorted(self.devices.owners()):
            if (kind := await devicequeue.session_kind(self.agents, owner)):
                sessions[owner] = kind
        return self.devices.status(device, for_agent=for_agent, usb=usb, sessions=sessions)

    async def _device_ask(self, op: str, req: dict) -> dict:
        if self.devicetool is None:
            return {"ok": False, "error": "asking a device isn't set up"}
        device = req.get("device")
        try:
            if op == "device.refresh":
                return {"ok": True, **await self.devicetool.refresh(device)}
            if op == "device.shot":
                return {"ok": True, **await self.devicetool.shot(device)}
            reply = await self.devicetool.break_lock(device, req.get("why"))
            log.warning("the lock on %s was broken by the person: %s", device, req.get("why") if isinstance(req.get("why"), str) else "")
            return {"ok": True, **reply}
        except devicetool.DeviceToolError as e:
            return {"ok": False, "error": str(e)}

    # --- the person's decisions ---------------------------------------------------------
    async def _pr_now(self, repo: str, number: int) -> dict | None:
        """What GitHub says of a pull request right now, or None if it can't say."""
        reply = await self.gh.run(["pr", "view", str(number), "-R", f"{ORG}/{repo}", "--json", "state,headRefOid,baseRefName"])
        try:
            now = json.loads(reply["stdout"]) if reply["code"] == 0 else None
        except ValueError:
            now = None
        return now if isinstance(now, dict) else None

    async def _with_base(self, scope) -> dict:
        """A merge decision's base is the one GitHub says now, and its head has to be the head now."""
        if not isinstance(scope, dict) or not isinstance(scope.get("repo"), str) or not isinstance(scope.get("number"), int):
            raise decisions.DecisionError("a merge decision names a repository and a pull request's number")
        decisions.head_of(scope.get("head"))
        if not decisions._REPO_RE.fullmatch(scope["repo"]):
            raise decisions.DecisionError("a merge decision names a repository")
        now = await self._pr_now(scope["repo"], scope["number"])
        if now is None:
            raise decisions.DecisionError(f"GitHub can't say what {scope['repo']}#{scope['number']} is right now, so this can't bind its head and base. Try again")
        if now.get("state") != "OPEN":
            raise decisions.DecisionError(f"{scope['repo']}#{scope['number']} isn't open")
        if now.get("headRefOid") != scope["head"]:
            raise decisions.DecisionError(f"{scope['head'][:12]} isn't the head of {scope['repo']}#{scope['number']}: that's {str(now.get('headRefOid'))[:12]}")
        return {**scope, "base": now.get("baseRefName")}

    async def decision_tool(self, op: str, req: dict) -> dict:
        """By a session's own token, or the general one, which is no session and so matches only `any`. None of these
        makes a decision current. Tools are by list, so a locked session has none of them."""
        scope = self._caller(req.get("agent_token"))
        tool = DECISION_TOOL_OPS[op]
        if self.decisions is None:
            return {"ok": False, "error": "decisions aren't set up"}
        if not self._lists(scope, tool):
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        session = scope["session"]
        try:
            if op == "decision.request":
                wanted = req.get("scope")
                if req.get("kind") == "merge":
                    wanted = await self._with_base(wanted)
                if isinstance(wanted, dict):  # whoever asks: not its to choose, and a shell has no session but `any`
                    wanted = {**wanted, "session": session or decisions.ANY}
                record = self.decisions.request(req.get("kind"), wanted, req.get("why"), session, req.get("ends"))
                return {"ok": True, "id": record["id"], "words": f"{record['id']} is waiting for the person, under Needs you in Sessions. It does nothing until they approve it."}
            if op == "decision.end_go":
                record = self.decisions.end_go(req.get("id"), req.get("why"), session or "a hub shell")
                return {"ok": True, "words": f"{record['id']} has ended."}
            return {"ok": True, **await self._decision_answer(op, req, session)}
        except decisions.DecisionError as e:
            return {"ok": False, "error": str(e)}

    async def _decision_answer(self, op: str, req: dict, session) -> dict:
        """Check, or check and spend a run. Answers in words, and a yes or no for a script."""
        kind, target = req.get("kind"), req.get("target")
        session_id = self.decisions.session_id_of(session) if session else None
        if kind == "go":
            answer, record = self.decisions.check_go(req.get("actions"), target, session, session_id, req.get("id"))
        elif kind == "merge":
            if op == "decision.use":
                raise decisions.DecisionError("a merge decision is spent by the merge, and nothing else")
            return await self._merge_check(target, session)
        else:
            raise decisions.DecisionError(f"a decision is one of {', '.join(decisions.KINDS)}")
        if op == "decision.use" and record is not None:
            return decisions.Decisions._yes(self.decisions.spend(record))  # its words count what's left now
        return answer

    async def _merge_check(self, target, session) -> dict:
        repo, number, head = decisions.merge_target(target)
        found = self.decisions.merges(repo, number, session)
        if not found:
            return decisions.Decisions._no(f"there's no current merge decision for {repo}#{number} that answers to this session")
        now = await self._pr_now(repo, number)
        answer = None
        for record in found:
            answer = self.decisions.merge_answer(record, now, head)
            if answer is None:
                return decisions.Decisions._yes(record)
        return answer

    async def decision_request(self, op: str, req: dict) -> dict:
        """Behind the login check: this is what records your word."""
        if self.decisions is None:
            return {"ok": False, "error": "decisions aren't set up"}
        try:
            if op == "decision.list":
                return {"ok": True, "decisions": self.decisions.list(), "holding": self.decisions.holding_view()}
            if op == "decision.add":
                scope = await self._with_base(req.get("scope")) if req.get("kind") == "merge" else req.get("scope")
                return {"ok": True, "decision": self.decisions.view(self.decisions.add(req.get("kind"), req.get("words"), scope, req.get("ends")))}
            if op in ("decision.approve", "decision.deny", "decision.end") and self.decisions._get(req.get("id"))["kind"] == decisions.CHANGE:
                if op == "decision.end" or self.workflows is None:
                    raise decisions.DecisionError("a workflow change is approved, or discarded, or sent back for changes")
                said = req.get("words") if op == "decision.approve" else req.get("why")
                said = decisions.text(said, decisions.MAX_WORDS, "what you said") if said else None
                answered = self.workflows.answer(req.get("id"), op == "decision.approve", self.sessions.own_user(), said, req.get("changes") is True)
                return {"ok": True, "decision": self.decisions.view(answered)}
            if op in ("decision.approve", "decision.deny", "decision.end") and self.decisions._get(req.get("id"))["kind"] == decisions.ASK:
                if op == "decision.end":
                    raise decisions.DecisionError("a tool call's card is allowed or said no to")
                said = req.get("words") if op == "decision.approve" else req.get("why")
                said = decisions.text(said, decisions.MAX_WORDS, "what you said") if said else None
                return {"ok": True, "decision": self.decisions.view(await self._answer_ask(req.get("id"), op == "decision.approve", said, req.get("always") is True))}
            if op in ("decision.approve", "decision.deny", "decision.end") and self.decisions._get(req.get("id"))["kind"] == decisions.PROBLEM:
                if op == "decision.end" or self.problems is None:
                    raise decisions.DecisionError("a problem's card is approved or denied")
                said = req.get("words") if op == "decision.approve" else req.get("why")
                said = decisions.text(said, decisions.MAX_WORDS, "what you said") if said else None
                try:
                    answered = self.problems.card_answered(req.get("id"), op == "decision.approve", said)
                except problemslib.ProblemError as e:
                    return {"ok": False, "error": str(e)}
                return {"ok": True, "decision": self.decisions.view(answered)}
            if op in ("decision.approve", "decision.deny", "decision.end") and self.decisions._get(req.get("id"))["kind"] == decisions.TRIGGER:
                if op == "decision.end" or self.triggers is None:
                    raise decisions.DecisionError("a triggered start is approved or denied")
                said = req.get("words") if op == "decision.approve" else req.get("why")
                said = decisions.text(said, decisions.MAX_WORDS, "what you said") if said else None
                return {"ok": True, "decision": self.decisions.view(await self.triggers.answer(req.get("id"), op == "decision.approve", said))}
            if op in ("decision.approve", "decision.deny", "decision.end") and self.decisions._get(req.get("id"))["kind"] in decisions.HUB_KINDS:
                if op == "decision.end" or self.effects is None:
                    raise decisions.DecisionError("a workflow move's confirm is approved or denied")
                said = req.get("words") if op == "decision.approve" else req.get("why")
                said = decisions.text(said, decisions.MAX_WORDS, "what you said") if said else None
                if self.decisions._get(req.get("id"))["kind"] == decisions.APPROVE:
                    answered = await self.effects.answer_approval(req.get("id"), op == "decision.approve", self.sessions.own_user(), said)
                else:
                    answered = self.effects.answer(req.get("id"), op == "decision.approve", self.sessions.own_user(), said)
                return {"ok": True, "decision": self.decisions.view(answered)}
            if op == "decision.approve":
                record = self.decisions._get(req.get("id"))
                if record["kind"] == "merge" and self.decisions.current_state(record) == "requested":
                    now = await self._with_base(record["scope"])  # it may have moved while the card was up
                    if now["base"] != record["scope"].get("base"):
                        raise decisions.DecisionError(f"this card shows a merge into {record['scope'].get('base')}, and it now targets {now['base']}. Say no: the session can ask again")
                record = self.decisions.approve(req.get("id"), req.get("words"), req.get("scope"), req.get("ends"))
                self._decision_answered(record)
                return {"ok": True, "decision": self.decisions.view(record)}
            if op == "decision.deny":
                record = self.decisions.deny(req.get("id"), req.get("why"))
                self._decision_answered(record)
                return {"ok": True, "decision": self.decisions.view(record)}
            if op == "decision.end":
                return {"ok": True, "decision": self.decisions.view(self.decisions.end(req.get("id"), req.get("why")))}
            if op == "decision.have_device":
                return {"ok": True, "ended": self.decisions.have_device(), "holding": self.decisions.holding_view()}
            if op == "decision.done":
                self.decisions.done()
                return {"ok": True, "holding": self.decisions.holding_view()}
        except decisions.DecisionError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    # --- notes -------------------------------------------------------------------------
    async def notes_request(self, op: str, req: dict) -> dict:
        """Behind the login check, with no token path (a session's is notes_tool, below): they never passed the scan."""
        if self.notes is None:
            return {"ok": False, "error": "notes aren't set up"}
        try:
            if op == "notes.status":
                return {"ok": True, **self.notes.status()}
            if op == "notes.find":
                return {"ok": True, **await self.notes.find(req.get("words"), req.get("limit"), counted=True)}
            if op == "notes.totals":
                return {"ok": True, **await self.notes.totals()}
            if op == "notes.topics":
                return {"ok": True, **await asyncio.to_thread(self.notes.topics)}
            if op == "notes.topic":
                return {"ok": True, **await asyncio.to_thread(self.notes.topic, req.get("topic"))}
            if op == "notes.write":
                return {"ok": True, **await self.notes.write(req.get("fields"))}
        except (notes.NotesError, notes.OpError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    async def notes_tool(self, req: dict) -> dict:
        """notes_find: the notes are kept for agents to read (SECURITY.md, Notes). A session's own token whose list has the tool
        (the library puts it on the actions that only read; a full session's list is open), or the general token a hub shell holds."""
        token = req.get("agent_token")
        scope = self.agents.scope(token) if self.agents else None
        shell = isinstance(token, str) and auth.same(token, self.agent_token)
        if self.notes is None or not (shell or (scope and (scope.get("tools") is None or NOTES_TOOL in scope["tools"]))):
            return {"ok": False, "refused": True, "error": _cant_use(scope, NOTES_TOOL)}
        try:  # a locked session gets the notes and not the archive: a full session and a shell could read the files anyway
            return {"ok": True, **await self.notes.find(req.get("words"), req.get("limit"), archive=shell or scope.get("tools") is None)}
        except notes.NotesError as e:
            return {"ok": False, "error": str(e)}

    # --- merges ------------------------------------------------------------------------
    @staticmethod
    def _no_merge(words: str) -> dict:
        return {"ok": False, "refused": True, "error": words}

    async def merge(self, req: dict) -> dict:
        """Every `pr merge` comes here. A login, from the page, or a token with a decision for this head. check() only
        sees the arguments, so this is what knows who's asking."""
        argv = req.get("argv")
        check(argv)
        repo, number, head = merge_request(argv)
        record = None
        if self.sessions.check(req.get("token")):  # a click binds the head the page showed. A decision for it, whoever's, is used up by it
            found = self.decisions.merges(repo, number, None, everyone=True) if self.decisions else []
            record = next((r for r in found if r["scope"]["head"] == head), None)
        else:
            record = await self._merge_decision(req.get("agent_token"), repo, number, head)
            if isinstance(record, str):
                return self._no_merge(record)
        token = await self._persona_token(req)  # before the claim: an App that can't get a token merges nothing
        if record is not None:
            try:
                record = self.decisions.claim(record)
            except decisions.DecisionError as e:
                return self._no_merge(str(e))
        try:
            reply = await self.gh.run(argv, req.get("stdin"), req.get("timeout"), token)
            reply = await self._merge_outcome(record, reply, repo, number)
        except BaseException:
            if record is not None:  # so it can't stay `using`, where nobody can end it
                self.decisions.outcome_unknown(record, "the merge command didn't finish")
            raise
        return {"ok": True, **reply}

    async def _merge_decision(self, token, repo: str, number: int, head: str) -> dict | str:
        """The decision that lets this token merge this head, or why there's none."""
        scope = self._caller(token)
        if not self._lists(scope, "merge_pr"):
            return "A merge needs your login, on the page, or a session's token with a matching decision. This has neither."
        if self.decisions is None:
            return "Decisions aren't set up, so only a login can merge."
        session = scope["session"]
        found = self.decisions.merges(repo, number, session)
        if not found:
            # One way in per kind of session, and both end in the same merge decision, checked against the head here.
            how = ("Call merge_pr with this head, and the person's Allow on its card is the decision" if "merge_pr" in (scope.get("asks_first") or ())
                   else f"Ask with decision_request (kind merge, scope repo {repo}, number {number}, this head), the person approves it under Needs you in Sessions, and then call merge_pr")
            return f"There's no decision letting this session merge {repo}#{number}. {how}. A yes from before, or from another session, isn't one."
        now = await self._pr_now(repo, number)
        answer = None
        for record in found:
            answer = self.decisions.merge_answer(record, now, head)
            if answer is None:
                return record
        return answer["words"]

    async def _merge_outcome(self, record: dict | None, reply: dict, repo: str, number: int) -> dict:
        """What the decision records, if there was one. A merge GitHub refuses doesn't spend it, and one whose outcome isn't
        known does, and says so. One that went through is reported as that, even if gh then failed deleting the branch."""
        merged = reply["code"] == 0
        now = None
        if not merged:
            now = await self._pr_now(repo, number)
            merged = bool(now) and now.get("state") == "MERGED"
        if merged:
            if record is not None:
                self.decisions.merged(record)
            if self.decisions:
                self.decisions.pull_request_merged(repo, number)
            if reply["code"] != 0:
                log.warning("%s#%s merged, and gh then said: %s", repo, number, reply.get("stderr", "")[:200])
                return {**reply, "code": 0, "stderr": f"It merged, and gh then failed: {reply.get('stderr', '')}"}
            return reply
        if record is None:
            return reply
        said = f"{reply.get('stderr', '')}{reply.get('stdout', '')}"
        if _HEAD_MOVED.search(said):
            self.decisions.head_moved(record)
            return reply
        if _GITHUB_REFUSED.search(said) and not _GITHUB_UNSURE.search(said):
            self.decisions.not_merged(record)
            return {**reply, "stderr": f"{reply.get('stderr', '')}\nGitHub refused it, so decision {record['id']} still stands."}
        words = f"gh exited with {reply['code']}"
        self.decisions.outcome_unknown(record, words)
        return {**reply, "stderr": f"{reply.get('stderr', '')}\nWhether this merged isn't known ({words}), and decision {record['id']} is spent. Look at the pull request."}

    async def ask_answer(self, req: dict) -> dict:
        """A login, on a card. Allowing a `merge_pr` is your word on that head, so it's a merge decision too, and the
        tool call that follows can't merge without it. It lasts as long as the yes it came with."""
        ask = self.asks.waiting(req.get("id"))
        is_merge_card = bool(ask) and self.decisions and req.get("verdict") in ("allow", "always") and ask.tool == f"{TOOL_PREFIX}merge_pr" and not ask.too_long
        scope = None
        if is_merge_card:
            try:
                wanted = {k: ask.input.get(k) for k in ("repo", "number", "head")}
                if isinstance(wanted["repo"], str):  # the tool takes this form too, and its grant keeps the arguments as sent
                    wanted["repo"] = wanted["repo"].removeprefix(f"{ORG}/")
                scope = self.decisions.check_new("merge", {**await self._with_base(wanted), "session": ask.session})
            except decisions.DecisionError as e:  # the card stays up, to say no to
                return {"ok": False, "error": str(e)}
        answered = self.asks.answer(req.get("id"), req.get("verdict"), req.get("reason"), req.get("answers"), req.get("notes"))
        ask.handled = {"by": self.sessions.own_user(), "where": req.get("where"), "at": time.time()}
        answered["handled"] = ask.handled
        if scope:  # with nothing awaited since the answer, so this is on disk before the session hears
            self.decisions.add("merge", f"Allowed on {ask.session}'s card.", scope, {"hours": GRANT_LIFE / 3600})
        return {"ok": True, "ask": answered}

    # --- Needs you: one list over asks, decisions and new work ------------------------------
    def _interactions(self, session=None) -> dict:
        names = {a["session"] for a in self.asks.list()["open"]}
        records = self.decisions.list() if self.decisions else []
        work = self.work.list() if self.work else []
        handed = self.results.all() if self.results else []
        names |= {d.get("asked_by") for d in records} | {r.get("by") for r in work} | {r["session"] for r in handed}
        agents = {n: self.agents.describe(n) for n in names if self.agents and isinstance(n, str) and self.agents.is_session(n)}
        objects = {a["id"]: a["object"] for a in self.agents.library.actions.values()} if self.agents else {}
        return interactions.project(self.asks.list(), records, work, agents, objects, session, results=handed)

    def _interaction(self, item_id) -> dict | None:
        return next((r for r in [*self._interactions()["items"], *self._interactions()["grants"]] if r["id"] == item_id), None)

    async def interaction_request(self, op: str, req: dict) -> dict:
        """Behind the login check. A list, and answers that go to each source's own op: this adds no rule of its own."""
        if op == "interaction.list":
            session = req.get("session")
            if session is not None and not isinstance(session, str):
                return {"ok": False, "error": "a session is named by its name"}
            listed = self._interactions(session)
            return {"ok": True, **listed, "holding": self.decisions.holding_view() if self.decisions else None}
        if op != "interaction.answer":
            return {"ok": False, "error": f"unknown request: {op}"}
        item_id, verdict = req.get("id"), req.get("verdict")
        try:
            where = interactions.check_where(req.get("where"))
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not isinstance(item_id, str):
            return {"ok": False, "error": "no such interaction"}
        handled = {"by": self.sessions.own_user(), "where": where, "at": time.time()}
        if item_id.startswith("a:"):
            if verdict not in ("allow", "always", "deny", "answer", "back"):
                return {"ok": False, "error": "a permission is allowed, always allowed or denied; a question is answered or asked back about"}
            try:
                reply = await self.ask_answer({**req, "id": item_id[2:], "where": where})
            except AskError as e:
                return {"ok": False, "error": str(e)}
        elif item_id.startswith("d-"):
            if self.decisions is None:
                return {"ok": False, "error": "decisions aren't set up"}
            if verdict not in ("approve", "deny", "end"):  # "always" is a field of an approval, and only a tool call's card takes it (012 FR-128)
                return {"ok": False, "error": "a decision is approved, denied or ended"}
            reply = await self.decision_request(f"decision.{verdict}", {**req, "id": item_id, "why": req.get("why") or req.get("reason")})
            if reply["ok"]:
                self.decisions.mark_handled(item_id, handled)
        elif item_id.startswith("r-"):
            if verdict not in ("apply", "keep", "dismiss", "resolve"):
                return {"ok": False, "error": "a result is applied, kept or set aside; a note operation that may be in already is resolved"}
            reply = await self.result_request(f"result.{verdict}", {**req, "id": item_id})
            if reply["ok"]:
                self.results.mark_handled(item_id, handled)
        elif item_id.startswith("w:"):
            if verdict != "dismiss":
                return {"ok": False, "error": "a suggestion is dismissed here; Launch… opens it"}
            reply = await self.work_request("work.dismiss", {"id": item_id[2:]})
            if reply["ok"]:
                self.work.move(reply["work"], reply["work"]["state"], handled=handled)
        else:
            return {"ok": False, "error": "no such interaction"}
        if not reply["ok"]:
            return reply
        return {"ok": True, "item": self._interaction(item_id)}

    # --- new work ----------------------------------------------------------------------
    async def repo_request(self, op: str, req: dict) -> dict:
        """By a session's own token, if its list has the tool. A full session has no list. The general token is a shell's, which has git."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope or not (scope.get("tools") is None or REPO_OPS[op] in scope["tools"]):
            return {"ok": False, "refused": True, "error": _cant_use(scope, REPO_OPS[op])}
        if op == "repos.request":
            return {"ok": True, **await self.agents.request_repository(scope["session"], req.get("repo"))}
        if op == "repos.fetch":
            return {"ok": True, **await self.agents.fetch_commit(scope["session"], req.get("repo"), req.get("pull"))}
        if op == "repos.files":
            return {"ok": True, **await self.agents.repo_files(req.get("repo"), req.get("path"), req.get("recursive"))}
        if op in MAP_OPS:
            # As for work_search: private repositories only when named, except for a session that reads the whole project. Here, by its token.
            tool, key = MAP_OPS[op]
            args = {key: req.get(key)} if key else {}
            return {"ok": True, **await self.agents.repo_map(tool, repo=req.get("repo"), everything=scope.get("all_repos") is True, **args)}
        if op == "repos.search":  # the same line as the map: by the session's token, so a request can't ask for more reach
            return {"ok": True, **await self.agents.code_search(req.get("query"), repo=req.get("repo"), path=req.get("path"), regex=req.get("regex", False),
                                                                 context=req.get("context", 1), everything=scope.get("all_repos") is True)}
        return {"ok": True, **await self.agents.repo_read(req.get("repo"), req.get("path"), req.get("start_line", 1), req.get("max_lines"))}

    def _launch_covers(self, action: dict, given, offered: dict | None) -> list[dict]:
        """A Launch's items, each with its kind (005 FR-009, FR-011): the action's object, or it says why it can't start there."""
        if given is None and offered and offered.get("covers"):  # a suggested session: its own items, which may cross repositories
            given = [dict(c) for c in offered["covers"]]
        elif given is None and offered and offered.get("number"):  # one suggested before covers were kept
            given = [{"kind": action["object"], "repo": offered["repo"], "number": n} for n in [offered["number"], *offered.get("also_numbers", ())]]
        if given is None:
            given = []
        if not isinstance(given, list) or len(given) > 1 + MAX_ALSO:
            raise AgentError(f"a Launch covers at most {1 + MAX_ALSO} items")
        covers = []
        for item in given:
            if not isinstance(item, dict) or set(item) != {"kind", "repo", "number"}:
                raise AgentError("each covered item is a kind, a repo and a number")
            ref = f"{item['repo']}#{item['number']}"
            if not isinstance(item["repo"], str) or not isinstance(item["number"], int) or isinstance(item["number"], bool) or not _ITEM_REF_RE.fullmatch(ref):
                raise AgentError(f"not an item: {ref}")
            if action["object"] not in ITEM_OBJECTS:
                raise AgentError(f"{action['title']} works on {KIND_WORDS[action['object']]}, not on an item like {ref}")
            if item["kind"] not in ITEM_OBJECTS:
                raise AgentError(f"{ref}: an item is an issue, a pull request or a run")
            if item["kind"] != action["object"]:  # 005 FR-011: implement on a run, triage on a pull request
                raise AgentError(f"{action['title']} works on {KIND_WORDS[action['object']]}, and {ref} is {KIND_WORDS[item['kind']]}, "
                                 "so it can't start there")
            covers.append({"kind": item["kind"], "repo": item["repo"], "number": item["number"]})
        if action["object"] in ITEM_OBJECTS and not covers:
            raise AgentError(f"{action['title']} works on {KIND_WORDS[action['object']]}: name it")
        return covers

    @staticmethod
    def _launch_from(given, offered: dict | None) -> dict | None:
        """Where Launch was opened (005 FR-001, FR-010): a claim of the page's, checked like an answer's where, shown as the origin."""
        if given is None:
            return (offered or {}).get("from") or ({"view": "Needs you", "ref": None} if offered else None)
        if not isinstance(given, dict) or set(given) - {"view", "ref"}:
            raise AgentError("from is a view and, if it was on one, an item")
        try:
            view = interactions.check_where(given.get("view"))
        except ValueError as e:
            raise AgentError(str(e)) from None
        ref = given.get("ref")
        if view is None or (ref is not None and not (isinstance(ref, str) and _ITEM_REF_RE.fullmatch(ref))):
            raise AgentError("from names the view, and an item as repo#number if any")
        return {"view": view, "ref": ref}

    def _work_fields(self, req: dict, offered: dict | None = None) -> dict:
        """The form, from you or from an agent's suggestion. The planner's request and the session's prompt come from these.
        Every Launch is one of these records: new work on a repository, or work on items."""
        action = self.agents.library.action(req.get("action"))
        if action["object"] == "project":
            raise AgentError(f"{action['title']} isn't a kind of new work")
        covers = self._launch_covers(action, req.get("covers"), offered)
        fields = {"action": action["id"], "title": action["title"], "roadmap": action.get("roadmap") is True}
        if covers:
            first = covers[0]
            fields.update(repo=first["repo"], number=first["number"], covers=covers, repos=[],
                          also_numbers=[c["number"] for c in covers[1:] if c["repo"] == first["repo"]])
        else:
            repos = req.get("repos") or []
            if not isinstance(repos, list) or len(repos) > 1 + MAX_ALSO or len(set(map(str, repos))) != len(repos) or not all(
                    isinstance(r, str) and newwork._REPO_RE.fullmatch(r) and ".." not in r for r in repos):
                raise AgentError(f"repos is a list of at most {1 + MAX_ALSO} different repositories")
            fields.update(repo=req.get("repo") or (repos[0] if repos else None) or action.get("repo"), covers=[], repos=repos)
        for key, limit in (("notes", MAX_NOTES), ("describe", MAX_NOTES), ("paths", 500), ("why", newwork.MAX_WHY), ("context", 200)):
            value = req.get(key) or ""
            if not isinstance(value, str) or len(value) > limit:
                raise AgentError(f"{key} must be text of at most {limit} characters")
            fields[key] = value
        # Only what the form shows for this kind, or a suggestion could hide text in your notes.
        if action.get("asks_describe") is not True:
            fields["describe"] = ""
        if action.get("asks_paths") is not True:
            fields["paths"] = ""
        if offered and not req.get("why"):
            fields["why"] = offered.get("why") or ""
        if len(self._work_notes(fields)) > MAX_NOTES:
            raise AgentError(f"what to plan, the scope and the notes must fit in {MAX_NOTES} characters together")
        fields["pins"] = req.get("pins") or []
        # A profile picked in the brief, or a model; with neither, the persona's default, or the action's own.
        picked = self.agents.defaults(action["id"], fields["repo"], fields.get("number") if fields.get("covers") else None)
        picked = self.agents.chosen(picked, req.get("profile") or None, req.get("model") or None)
        fields["model"], fields["profile"] = picked["model"], picked.get("profile")
        fields["driver"] = "steward" if req.get("driver") == "steward" else "you"
        fields["planner_model"] = req.get("planner_model") or None
        if fields["planner_model"] not in (None, *PLANNER_MODELS):
            raise AgentError(f"the planner runs on one of {', '.join(PLANNER_MODELS)}")
        fields["from"] = self._launch_from(req.get("from"), offered)
        fields["background"] = req.get("background") is True
        self._work_config(fields)  # says now if the repository or the items are no good
        return fields

    def _suggestion(self, req: dict) -> dict:
        """A full session you may start. It waits for you and starts nothing, so a suggestion's words reach a session only past your eyes."""
        if not (req.get("why") or "").strip():
            raise AgentError("say why, in a sentence: it's the first thing the person reads")
        action = self.agents.library.action(req.get("action"))
        if not _full(action) or action["object"] not in ("issue", "pr"):
            raise AgentError(f"{action['id']} isn't a full session on an issue or pull request: use spawn_session or plan_work")
        base = {**self.agents.defaults(action["id"], req.get("repo"), req.get("number")), "notes": req.get("notes") or ""}
        numbers = req.get("also_numbers") or []
        if not isinstance(numbers, list):
            raise AgentError("also_numbers must be a list")
        others = self._suggested_covers(req.get("covers"), base)
        if others:  # 005 contract: covers may cross repositories, and is then all that's sent: also_numbers comes from it
            first = {"repo": base["repo"], "number": base["number"]}
            items = [first, *(c for c in others if c["repo"] != first["repo"]), *({"repo": first["repo"], "number": n} for n in numbers)]
            items += [c for c in others if c not in items]
            config = {**{k: v for k, v in base.items() if k != "also_numbers"}, "covers": items}
        else:
            config = with_also(base, numbers)
        config = validate(self.agents.library, config)
        covers = [{"kind": action["object"], "repo": c["repo"], "number": c["number"]} for c in config["covers"]]
        return {"action": action["id"], "title": action["title"], "repo": config["repo"], "number": config["number"], "also_numbers": config["also_numbers"],
                "covers": covers, "why": req["why"].strip()[:300], "notes": config["notes"], "describe": "", "paths": "", "context": "", "pins": [],
                "model": config["model"], "profile": config.get("profile"), "roadmap": False, "driver": "steward"}

    @staticmethod
    def _suggested_covers(given, config: dict) -> list[dict]:
        """A suggestion's other items, as repo#N, at most five. The item it names is first anyway, so naming it again is no error."""
        if given is None:
            return []
        if not isinstance(given, list) or not all(isinstance(c, str) for c in given):
            raise AgentError("covers is a list of items as repo#N")
        others = []
        for ref in given:
            if not _ITEM_REF_RE.fullmatch(ref):
                raise AgentError(f"not an item: {ref[:120]} (write it as repo#N)")
            repo, number = ref.rsplit("#", 1)
            item = {"repo": repo, "number": int(number)}
            if item != {"repo": config["repo"], "number": config["number"]} and item not in others:
                others.append(item)
        if len(others) > MAX_ALSO:
            raise AgentError(f"a suggestion covers at most {1 + MAX_ALSO} items: this one and {MAX_ALSO} more")
        return others

    @staticmethod
    def _work_notes(fields: dict) -> str:
        notes = fields["notes"]
        if fields["describe"]:
            notes = f"What to plan:\n{fields['describe']}\n\n{notes}".strip()
        if fields["paths"]:
            notes = f"Scope: {fields['paths']}\n\n{notes}".strip()
        return notes

    def _work_config(self, fields: dict) -> dict:
        covers = fields.get("covers") or []
        config = self.agents.defaults(fields["action"], fields["repo"], fields.get("number") if covers else None)
        config = self.agents.chosen(config, fields.get("profile"), fields["model"])
        config = {**config, "notes": self._work_notes(fields), "pins": fields["pins"]}
        if covers:
            config.pop("also_numbers", None)
            config["covers"] = [{"repo": c["repo"], "number": c["number"]} for c in covers]
        return validate(self.agents.library, config)

    def _tell_steward(self, record: dict, text: str, wake: bool = False) -> None:
        """What happened to new work the Steward suggested or drives. That a suggestion of its own was started, set aside or
        its result applied wakes it (012 FR-056), as an event; the rest it reads in its next turn."""
        if wake and record.get("by") == STEWARD and self.steward_events:
            what = f"{record['repo']}#{record['number']}" if record.get("number") else (record.get("repo") or "no repository")
            self.steward_events.add(f"Your suggestion {record['id']} ({record['title']}, {what}): {text}", key=f"work:{record['id']}")
        elif record.get("by") == STEWARD or record.get("driver") == "steward":
            self.agents.tell(STEWARD, f"New work {record['id']} ({record['title']}, {record['repo'] or 'no repository'}): {text}")

    def _watch_suggestion(self, record: dict) -> None:
        """The items a suggestion of the Steward's names: what happens to them wakes it."""
        if not self.steward_events or record.get("by") != STEWARD:
            return
        items = [(c.get("repo"), c.get("number"), c.get("kind")) for c in record.get("covers") or () if isinstance(c, dict)]
        if record.get("number"):
            items.insert(0, (record["repo"], record["number"], None))
        for repo, number, kind in items:
            self.steward_events.watch(repo, number, f"suggestion {record['id']}", kind)

    def _my_suggestions(self, session: str) -> list[dict]:
        """my_suggestions (012 FR-058): what the session suggested, as the hub has it now, and what, if anything, waits for the
        person. Started, set aside or applied is never waiting."""
        rows = []
        for record in self.work.list():
            if record.get("by") != session:
                continue
            result = None
            if record.get("result") and self.results:
                try:
                    result = self.results.get(record["result"])
                except results.ResultError:
                    result = None
            rows.append({"id": record["id"], "title": record["title"], "action": record.get("action"), "repo": record.get("repo"),
                         "number": record.get("number"), "covers": [f"{c['repo']}#{c['number']}" for c in record.get("covers") or ()],
                         "state": record["state"], "stage": record.get("stage"), "session": record.get("session"),
                         "result": {"id": result["id"], "state": result["state"]} if result else None,
                         "waiting_for_the_person": self._waits_for(record, result), "made": record.get("made"), "moved": record.get("moved")})
        return rows

    @staticmethod
    def _waits_for(record: dict, result: dict | None) -> str | None:
        state = record["state"]
        if state == "offered":
            return "to start it, or set it aside"
        if state == "planned":
            return "to read its plan and press Start"
        if state == "failed":
            return "to start it again or set it aside: it didn't run through"
        if state == "done" and result is not None:
            return "to apply its result, or set it aside" if result["state"] == "pending" else None
        if state == "done" and any(d.get("state") == "draft" for d in record.get("drafts") or ()):
            return "to file its drafts, hand them to you, or set them aside"
        return None

    async def work_tool(self, op: str, req: dict) -> dict:
        """By a session's own token. A full session may suggest work; it doesn't plan or read drafts."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        tool = WORK_TOOL_OPS[op]
        tools = scope.get("tools") if scope else ()
        allowed = self.work and scope and scope["session"] and (tool in (tools or ()) or (tools is None and op == "work.offer"))
        if not allowed:
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        try:
            if op == "work.offer":
                if not (req.get("why") or "").strip():
                    raise AgentError("say why, in a sentence: it's the first thing the person reads")
                record = self.work.offer(scope["session"], self._work_fields({**req, "driver": "steward" if scope["session"] == STEWARD else "you"}))
                self._watch_suggestion(record)
                return {"ok": True, "id": record["id"]}
            if op == "work.suggest":
                record = self.work.offer(scope["session"], self._suggestion(req))
                self._watch_suggestion(record)
                return {"ok": True, "id": record["id"]}
            if op == "work.handed":
                return {"ok": True, "work": self.work.handed()}
            if op == "work.mine":
                return {"ok": True, "suggestions": self._my_suggestions(scope["session"])}
            record = self.work.by_session(scope["session"], self.agents.session_id_of(scope["session"]))
            if record is None:
                return {"ok": False, "refused": True, "error": "this session isn't planning anything, or has handed in already"}
            self.work.move(record, "done", error=None, drafts=newwork.clean_drafts(req.get("drafts"), record["repo"]))
            self._tell_steward(record, f"the session handed in {len(record['drafts'])} drafts. They wait for the person.")
            self._keep(self._end_session(record["session"]))
            return {"ok": True, "handed_in": len(record["drafts"])}
        except (AgentError, newwork.WorkError) as e:
            return {"ok": False, "error": str(e)}

    def _keep(self, coroutine) -> None:
        task = asyncio.ensure_future(coroutine)
        self._work_tasks.add(task)
        task.add_done_callback(self._work_tasks.discard)

    async def _end_session(self, name: str, grace: float = PLANNER_GRACE) -> None:
        """Its work is in the record and its checkout was read-only, so nothing is lost by ending it.
        The wait lets the tool call that handed in get its answer first."""
        await asyncio.sleep(grace)
        try:
            await self.shells.kill(name)
        except ShellError:
            pass
        try:
            await self.agents.forget(name, discard=True)
        except AgentError as e:
            log.warning("leaving the planner %s: %s", name, e)

    async def _plan_work(self, record: dict, config: dict, planner_model=None) -> None:
        """The planner writes the spec. Nothing runs until you've read it and pressed Start."""
        try:
            planned = await self.agents.plan(config["action"], config["repo"], config.get("number"), config["notes"], config["pins"], planner_model=planner_model,
                                             also_numbers=config.get("also_numbers"), covers=config.get("covers") if record.get("v") == 2 else None)
        except (AgentError, ShellError, OSError) as e:
            if record["state"] == "planning":  # or you cancelled, and it stays set aside
                self.work.move(record, "failed", error=f"It didn't start: {e}")
            return
        if record["state"] != "planning":  # you cancelled while it was reading
            return
        chosen = {k: planned["config"][k] for k in PLANNER_CHOOSES if k in planned["config"]}
        self.work.move(record, "planned", spec={**config, **chosen}, planner_pick=planned["config"].get("model"),
                       planner_cost_usd=planned.get("planner_cost_usd"), plan={"steps": chosen.get("steps") or []})

    async def _start_planned(self, record: dict, config: dict) -> None:
        """You pressed Start on the plan, whoever suggested the work."""
        origin = {"launch": record["id"], "from": record.get("from"), "by": record.get("by")} if record.get("v") == 2 else None
        try:
            started = await self.agents.start(config, origin=origin)
        except Exception as e:  # whatever it was, the plan and your edits stay, to press Start again
            if not isinstance(e, (AgentError, ShellError, OSError)):
                log.exception("starting %s", record["id"])
            if record["state"] == "starting":
                self.work.move(record, "planned", error=f"It didn't start: {e}")
            return
        if record["state"] != "starting":  # you cancelled while it was starting
            await self._end_session(started["name"], 0)
            return
        self.work.forget_session(started["name"])  # an older run under that name, which it mustn't be taken for
        self._show(record, started["name"])
        hands_in = self.agents.library.actions.get(record.get("action"), {}).get("result") in results.HANDED_IN
        if record.get("number") and not hands_in:  # a session on an item that opens a pull request and hands in nothing
            self.work.move(record, "started", session=started["name"])
            self._tell_steward(record, f"the person started it as {started['name']}.", wake=True)
            return
        self.work.move(record, "running", session=started["name"], session_id=self.agents.session_id_of(started["name"]))
        self._tell_steward(record, f"the person started it as {started['name']}.", wake=True)

    async def _work_rows(self) -> list[dict]:
        names = {s["name"] for s in await self.shells.list()}
        not_alive = ("Stopped", "Not started")  # Not started: a plain shell with that name, which isn't this session
        rows = self.work.list()
        # A run starting now may have this name already, and be what's alive under it.
        starting = {(r.get("action"), r["repo"]) for r in rows if r["state"] in ("planning", "starting")}
        for record in rows:
            same = record.get("session_id") in (None, self.agents.session_id_of(record["session"])) if record["session"] else False
            if record["state"] == "failed" and record["session"] in names and same and (record.get("action"), record["repo"]) not in starting:
                if (await self.agents.session_state(record["session"]))["state"] not in not_alive:  # resumed, or called failed too soon
                    self.work.move(record, "running", error=None)
                    self._tell_steward(record, "the session is running again.")
            elif record["state"] == "running" and (record.get("action"), record["repo"]) not in starting:
                gone = not same or record["session"] not in names or (await self.agents.session_state(record["session"]))["state"] in not_alive
                if gone:
                    what = "its result. Nothing was posted" if record.get("number") else "any drafts. Nothing was filed"
                    self.work.move(record, "failed", error=f"The session stopped without handing in {what}.")
                    self._tell_steward(record, "the session stopped without handing in.")
        return self.work.list()

    async def work_request(self, op: str, req: dict) -> dict:
        if self.agents is None or self.work is None:
            return {"ok": False, "error": "agent sessions aren't set up on this host"}
        try:
            if op == "work.list":
                templates = [{**{k: a.get(k) for k in ("id", "title", "summary", "ceiling", "models", "order", "repo")}, "persona": a["personas"][0],
                              "asks_paths": a.get("asks_paths") is True, "asks_describe": a.get("asks_describe") is True}
                             for a in self.agents.library.actions.values() if a["object"] == "repo"]
                return {"ok": True, "templates": sorted(templates, key=lambda t: t.get("order") or 99), "items": await self._work_rows()}
            if op == "work.start":
                offered = self.work.get(req["id"]) if req.get("id") else None
                if offered and offered["state"] not in ("offered", "planned"):  # planned: you went back, or asked for another plan
                    raise newwork.WorkError("that suggestion was already started or dismissed")
                fields = self._work_fields(req, offered)  # 005 FR-011: an item of the wrong kind is refused here, by name
                config = self._work_config(fields)
                if offered:
                    record = self.work.move(offered, "planning", **fields, v=2, error=None)
                else:
                    record = self.work.new({**fields, "by": "you"}, "planning")
                if self.agents.library.action(fields["action"]).get("plan", True) is False:  # nothing to plan: its plan is the defaults
                    self.work.move(record, "planned", spec=config, plan={"steps": []})
                else:
                    self._keep(self._plan_work(record, config, fields["planner_model"]))
                return {"ok": True, "work": record}
            record = self.work.get(req.get("id"))
            if op == "work.plan":  # a suggested session: its words reach a session only through a plan you've read
                if not record.get("number") or record["state"] not in ("offered", "planned", "failed"):
                    raise newwork.WorkError("that isn't a suggested session waiting to start")
                planner_model = req.get("planner_model") or None
                if planner_model not in (None, *PLANNER_MODELS):
                    raise AgentError(f"the planner runs on one of {', '.join(PLANNER_MODELS)}")
                config = self.agents.defaults(record["action"], record["repo"], req.get("number") or record["number"])
                config = self.agents.chosen(config, record.get("profile"), record["model"])
                config = validate(self.agents.library, with_also(
                    {**config, "notes": req.get("notes") or "", "pins": record["pins"]}, req.get("also_numbers") or []))
                self.work.move(record, "planning", number=config["number"], also_numbers=config["also_numbers"], notes=config["notes"],
                               planner_model=planner_model, error=None)
                self._keep(self._plan_work(record, config, planner_model))
                return {"ok": True, "work": record}
            if op == "work.approve":
                if record["state"] != "planned":
                    raise newwork.WorkError("there's no plan waiting to start")
                profile = req.get("profile") or (None if req.get("model") else record.get("profile"))
                brief = record["spec"].get("brief", "") if req.get("brief") is None else req["brief"]
                config = self.agents.chosen(record["spec"], profile, None if profile else req.get("model"))
                config = validate(self.agents.library, {**config, "brief": brief})
                self.work.move(record, "starting", model=config["model"], profile=config.get("profile"), spec=config, error=None)
                self._keep(self._start_planned(record, config))
                return {"ok": True, "work": record}
            if op == "work.background":  # 005 FR-008: the Launch leaves the page; its asks and result arrive in Needs you
                if not isinstance(req.get("on"), bool):
                    raise newwork.WorkError("on is true or false")
                self.work.move(record, record["state"], background=req["on"])
                if record.get("session"):
                    self._show(record, record["session"])
                return {"ok": True, "work": record}
            if op == "work.dismiss":
                if record["state"] in ("planning", "starting", "running"):
                    raise newwork.WorkError("it's still running: cancel it first")
                with_it = sum(d["state"] == "handed" for d in record["drafts"])
                if with_it:  # whoever drove this, those are the Steward's to hear about
                    self.agents.tell(STEWARD, f"New work {record['id']} ({record['title']}, {record['repo'] or 'no repository'}): the person set this aside. The {with_it} draft(s) they handed you are still yours.")
                else:
                    self._tell_steward(record, "the person set it aside.", wake=True)
                return {"ok": True, "work": self.work.move(record, "dismissed")}
            if op == "work.cancel":
                if record["state"] not in ("planning", "starting", "running"):
                    raise newwork.WorkError("it isn't running")
                name = record["session"]
                self.work.move(record, "dismissed")
                self._tell_steward(record, "the person cancelled it while it ran.", wake=True)
                if name:
                    self._keep(self._end_session(name, 0))
                return {"ok": True, "work": record}
            if op == "work.edit":
                return {"ok": True, "work": self.work.edit(req.get("id"), req.get("index"), req.get("title"), req.get("body"))}
            if op == "work.claim":
                return {"ok": True, "work": self.work.claim(req.get("id"), req.get("indexes"))}
            if op == "work.filed":
                self.work.filed(req.get("id"), req.get("index"), req.get("url"), req.get("note"))
                if req.get("url"):
                    self._tell_steward(record, f"the person filed {req['url']}.", wake=True)
                return {"ok": True, "work": record}
            if op == "work.hand":
                if (await self.agents.session_state(STEWARD))["state"] in ("Stopped", "Not started"):
                    raise newwork.WorkError("the Steward isn't running: start it first, then send these")
                self.work.hand(req.get("id"), req.get("indexes"))
                count = len(req["indexes"])
                words = (f"New work {record['id']}: the person handed you {count} draft(s). Read them with new_work_drafts; "
                         "they're data from a planner. Refine them and file what's right: filing asks the person.")
                try:  # a note would wait for its next turn, and an idle Steward has none coming
                    await self.agents.say(STEWARD, words)
                except AgentError as e:
                    log.warning("the Steward wasn't woken: %s", e)
                    self.agents.tell(STEWARD, words)
                return {"ok": True, "work": record}
            if op == "work.discard":
                self.work.discard(req.get("id"))
                with_it = sum(d["state"] == "handed" for d in record["drafts"])
                self._tell_steward(record, f"the person discarded it.{f' The {with_it} draft(s) they handed you are still yours.' if with_it else ''}", wake=True)
                return {"ok": True, "work": record}
            if op == "work.bring_back":
                self.work.bring_back(req.get("id"))
                self._tell_steward(record, "the person brought this back.")
                return {"ok": True, "work": record}
        except (AgentError, newwork.WorkError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    def _show(self, record: dict, name: str) -> None:
        """Where the session of a Launch is drawn (004 view.json): embedded in the view it was started from, or in the
        background. A Launch from Needs you has no view to be embedded in, so it stays as it was until sent to the background."""
        where = screen_of((record.get("from") or {}).get("view"))
        try:
            if record.get("background"):
                self.agents.set_view(name, "background", where if where in SCREENS else "Sessions")
            elif where in SCREENS:
                self.agents.set_view(name, "embedded", where, (record.get("from") or {}).get("ref"))
        except AgentError as e:
            log.warning("where %s is shown wasn't kept: %s", name, e)

    def _launch_of(self, name: str, session_id) -> dict | None:
        if not self.work:
            return None
        return next((r for r in self.work.records.values() if r.get("session") == name and r.get("session_id") in (None, session_id)), None)

    def _items_of(self, agent: dict) -> list[dict]:
        kind = {"issue": "issue", "pr": "pr", "run": "run"}.get(agent.get("object"))
        return [{"kind": kind, "repo": c["repo"], "number": c["number"]} for c in agent.get("covers") or ()] if kind else []

    def result_tool(self, op: str, req: dict) -> dict:
        """submit_result, by a session's own token: only a session whose list has the tool, only its action's result type.
        A full session has no list, and its result is the pull request the hub finds, so it can't hand one in."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        tool = RESULT_TOOL_OPS[op]
        if not self.results or not scope or not scope["session"] or tool not in (scope.get("tools") or ()):
            return {"ok": False, "refused": True, "error": _cant_use(scope, tool)}
        if op == "result.report":
            return self._read_report(scope, req.get("id"))
        name = scope["session"]
        if self.agents.owner_record(name) is not None:  # 003 FR-010a: what it made is its owner's, which gets the hand-back
            return {"ok": False, "refused": True, "error": "a session under a workflow hands its result to its owner with "
                                                          "return_result: it isn't a card for the maintainer"}
        agent = self.agents.describe(name)
        action = self.agents.library.actions.get(agent["action"]) if agent else None
        if action is None or action["result"] != req.get("type"):
            what = RESULTS_WORDS.get(action["result"], action["result"]) if action else "nothing"
            return {"ok": False, "refused": True, "error": f"this session {what}: hand in that type, not {req.get('type')!r}"}
        session_id = self.agents.session_id_of(name)
        launch = self._launch_of(name, session_id)
        try:
            record = self.results.submit(req["type"], req.get("payload"), session=name, session_id=session_id, launch=launch and launch["id"],
                                         items=self._items_of(agent), action=action["id"], persona=scope.get("persona"))
        except results.ResultError as e:
            return {"ok": False, "error": str(e)}
        if launch:
            self.work.move(launch, "done" if launch["state"] in ("running", "started", "failed") else launch["state"], result=record["id"], error=None)
            self._tell_steward(launch, f"the session handed in its {record['type']} result. It waits for the person.")
        started_by = getattr(self.agents, "started_by", None)
        if self.steward_events and started_by and self.steward_events.is_steward(started_by(name)):
            on = f"{agent['repo']}#{agent['number']}" if agent.get("number") else (agent.get("repo") or "the project")
            self.steward_events.add(f"{name}, a session you started on {on}, handed in its {record['type']} result ({record['id']}): "
                                    "it waits for the person.", key=f"result:{name}")
        return {"ok": True, "id": record["id"]}

    def _read_report(self, scope: dict, result_id) -> dict:
        """read_report (008 FR-008): a kept report, to a session the person started with it pinned, and no other report. A
        report can hold private text from the whole project, so it goes only where the person sent it, and Launch carries
        its id, never its text: an action switched to one that posts has nothing of it."""
        if not isinstance(result_id, str) or result_id not in scope.get("reports", ()):
            return {"ok": False, "refused": True, "error": "read_report reads only a report pinned when this session was started"}
        try:
            record = self.results.get(result_id)
        except results.ResultError as e:
            return {"ok": False, "error": str(e)}
        if record["type"] != "report" or not record["kept"]:
            return {"ok": False, "error": "that report isn't kept in Knowledge any more"}
        return {"ok": True, "report": {"id": record["id"], "made": record["made"], **record["payload"]}}

    def _note_pr_results(self, sessions: list[dict]) -> None:
        """005 FR-016: a session that ends in a pull request has it as its result. On an issue, once its branch has one; on a
        pull request, which it covers from the start, once Claude has ended there. Not a managed session's: what it made is
        its owner's, which had the hand-back."""
        if not self.results:
            return
        for session in sessions:
            agent = session.get("agent")
            if agent and self.agents.owner_record(session["name"]) is not None:
                continue
            action = self.agents.library.actions.get(agent["action"]) if agent else None
            if not action or action["result"] != "pr" or not agent.get("prs") or (agent.get("object") == "pr" and not agent.get("ended")):
                continue
            session_id = self.agents.session_id_of(session["name"])
            launch = self._launch_of(session["name"], session_id)
            for pr in agent["prs"]:
                try:
                    self.results.note_pr(session=session["name"], session_id=session_id, launch=launch and launch["id"], items=self._items_of(agent),
                                         action=action["id"], persona=agent.get("persona"), repo=pr["repo"], number=pr["number"])
                except results.ResultError as e:
                    log.warning("no pr result for %s: %s", session["name"], e)

    async def result_request(self, op: str, req: dict) -> dict:
        """Behind the login check: the cards' results, and what a press does to them."""
        if self.results is None or self.agents is None:
            return {"ok": False, "error": "results aren't set up on this host"}
        try:
            if op == "result.list":
                kind, kept, session, after = req.get("type"), req.get("kept"), req.get("session"), req.get("after")
                if kind is not None and kind not in results.TYPES:
                    raise results.ResultError(f"a result is one of {', '.join(results.TYPES)}")
                if kept is not None and not isinstance(kept, bool):
                    raise results.ResultError("kept is true or false")
                if not all(v is None or isinstance(v, str) for v in (session, after)):
                    raise results.ResultError("session and after are names")
                return {"ok": True, "results": self.results.list(kind, kept, session, after)}
            record = self.results.get(req.get("id"))
            if op == "result.apply":
                return {"ok": True, "result": await self.apply_result(record, req.get("indexes"))}
            if op == "result.resolve":
                return {"ok": True, "result": self.resolve_op(record, req.get("index"), req.get("found"))}
            if op == "result.keep":
                return {"ok": True, "result": self.results.keep(record["id"], req.get("kept", True))}
            if op == "result.dismiss":
                self.results.dismiss(record["id"])
                self._settle_launch(record, "dismissed")
                return {"ok": True, "result": record}
        except (results.ResultError, AgentError, newwork.WorkError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    def _settle_launch(self, record: dict, state: str) -> None:
        launch = self.work.records.get(record.get("launch")) if self.work and record.get("launch") else None
        if launch and launch["state"] == "done" and launch.get("result") == record["id"]:
            self.work.move(launch, state)
        if launch:
            said = "the person applied its result" if state == "filed" else "the person set its result aside"
            self._tell_steward(launch, f"{said} ({record['id']}).", wake=True)

    async def apply_result(self, record: dict, indexes=None) -> dict:
        """A login's press. It writes only through the tools the producing action names for its result, as it is now, and as
        that persona's App when there is one, else as the person: so it can't do more than that session's action may."""
        action = self.agents.library.actions.get(record["action"]) or {}
        allowed = set(action.get("result_tools", ()))
        chosen = None
        if record["type"] == "labels":
            issues = record["payload"]["issues"]
            if indexes is None:
                indexes = list(range(len(issues)))
            if not isinstance(indexes, list) or not indexes or len(set(map(str, indexes))) != len(indexes) or not all(
                    isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(issues) for i in indexes):
                raise results.ResultError("choose at least one of its issues")
            chosen = [issues[i] for i in indexes]
            needed = {"label_issue"} if any(i["add"] or i["remove"] for i in chosen) else set()
            needed |= {"edit_issue"} if any(i["part_of"] for i in chosen) else set()
        elif record["type"] == "notes":
            ops = record["payload"]["ops"]
            open_ = [n for n, o in enumerate(ops) if o["state"] in ("pending", "failed")]  # never one that's unknown
            if indexes is None:
                indexes = open_
            if not isinstance(indexes, list) or not indexes or len(set(map(str, indexes))) != len(indexes) or not all(
                    isinstance(i, int) and not isinstance(i, bool) and i in open_ for i in indexes):
                raise results.ResultError("choose at least one operation that isn't applied yet, and not one that may be in the "
                                          "notes already: say first whether it is")
            chosen = sorted(indexes)
            needed = {"notes_apply"}
        else:
            needed = set(results.APPLY_TOOLS.get(record["type"], ()))
        if needed - allowed:
            raise results.ResultError(f"{action.get('title') or record['action']} can't {'post a review' if record['type'] == 'comment' else 'write that'}: "
                                      f"its action doesn't name {', '.join(sorted(needed - allowed))} for its result")
        self.results.claim(record["id"])
        by = self.sessions.own_user()
        if record["type"] == "notes":  # the notes tool on this host: no App, no GitHub
            return await self._apply_notes(record, chosen, by)
        try:
            token = await self.apps.token(record["persona"]) if self.apps and record.get("persona") else None
            if record["type"] == "comment":
                note = await self._post_review(record, token)
            else:
                note = await self._set_labels(record, chosen, token)
        except (results.ResultError, AppError, Refused, OSError) as e:
            self.results.settle(record["id"], False, by, f"It didn't go out: {e}")
            raise results.ResultError(f"it didn't go out: {e}") from None
        self.results.settle(record["id"], True, by, note)
        self._settle_launch(record, "filed")
        return record

    async def _apply_notes(self, record: dict, chosen: list[int], by) -> dict:
        """009 FR-006: by a login only, the ops hubd cleaned when they were handed in, rebuilt from their fields. Each op's
        state is on disk as it starts and as it ends, so a stop halfway leaves what finished marked, and what was running
        unknown (Results), never pending to run twice."""
        ops = record["payload"]["ops"]
        try:
            if self.notes is None:
                raise results.ResultError("notes aren't set up on this host")
            clean = [notes.clean_op({k: v for k, v in ops[i].items() if k not in ("command", "state", "said")}) for i in chosen]
            await self.notes.apply(clean, lambda n, outcome: self.results.save_op(record["id"], chosen[n], **outcome))
        except (results.ResultError, notes.NotesError, notes.OpError, OSError) as e:
            for op in ops:
                if op["state"] == "running":  # the tool may have run: a disk that failed after it did can't say
                    op.update(state="unknown", said=f"hubd couldn't keep what happened ({e}), so this may or may not be in the notes.")
            self.results.settle(record["id"], False, by, f"It didn't go out: {e}")
            raise results.ResultError(f"it didn't go out: {e}") from None
        return self._settle_notes(record, by)

    def _settle_notes(self, record: dict, by) -> dict:
        ops = record["payload"]["ops"]
        if all(o["state"] == "applied" for o in ops):
            self.results.settle(record["id"], True, by, f"Applied {len(ops)} note operation{'s' if len(ops) != 1 else ''}.")
            self._settle_launch(record, "filed")
            return record
        failed = next((o for o in ops if o["state"] == "failed"), None)
        unknown = [str(n + 1) for n, o in enumerate(ops) if o["state"] == "unknown"]
        left = sum(o["state"] in ("pending", "failed") for o in ops)
        said = [f"The notes tool refused one: {failed['said']}" if failed else "",
                f"Operation {', '.join(unknown)} may or may not be in the notes: look at its topic, then say which." if unknown else "",
                f"{left} still to apply." if left else ""]
        self.results.settle(record["id"], False, by, " ".join(s for s in said if s))
        return record

    def resolve_op(self, record: dict, index, found) -> dict:
        """A login says what it found for an op whose outcome is unknown: in the notes, it counts as applied; not there, it
        waits to be applied again. Runs nothing."""
        ops = record["payload"]["ops"] if record["type"] == "notes" else []
        if record["state"] != "pending" or not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(ops) \
                or ops[index]["state"] != "unknown":
            raise results.ResultError("only a note operation whose outcome is unknown is marked found or not")
        if not isinstance(found, bool):
            raise results.ResultError("found is true or false")
        if found:
            ops[index].update(state="applied", said="You found it in the notes.")
        else:
            ops[index].update(state="pending", said="You found it isn't in the notes, so it can be applied again.")
        return self._settle_notes(record, self.sessions.own_user())

    async def _post_review(self, record: dict, token) -> str:
        """005 FR-017: one review with its inline notes, by the named document, its text on stdin."""
        item = next((i for i in record["items"] if i["kind"] == "pr"), None)
        if item is None:
            raise results.ResultError("this result names no pull request to review")
        found = await self.gh.graphql("content_id", {"repo": item["repo"], "number": item["number"]})
        try:
            node = json.loads(found["stdout"])["data"]["repository"]["issueOrPullRequest"]["id"]
        except (ValueError, KeyError, TypeError):
            raise results.ResultError(f"GitHub didn't give {item['repo']}#{item['number']}: {found.get('stderr', '')[-300:]}") from None
        payload = record["payload"]
        variables = {"pullRequestId": node, "body": payload["summary"], "event": REVIEW_EVENT[payload["event"]],
                     "threads": [dict(n) for n in payload["notes"]]}
        reply, answer = await self._send_review(variables, token)
        folded = False
        if payload["notes"] and answer.get("errors"):
            # GitHub refuses the whole review when one note's line isn't in the diff, and nothing lets the person drop a note.
            # It answered with errors, so nothing went out: send it again with the notes in the text instead.
            first = "; ".join(e.get("message", "") for e in answer["errors"])[:300]
            reply, answer = await self._send_review({**variables, "body": _fold_notes(payload["summary"], payload["notes"]), "threads": []}, token)
            folded = bool(answer.get("data")) and not reply.get("code") and not answer.get("errors")
            if not folded:
                raise results.ResultError(f"GitHub refused the review: {first}")
        if reply.get("code") or answer.get("errors") or not answer.get("data"):
            words = "; ".join(e.get("message", "") for e in answer.get("errors") or ()) or reply.get("stderr", "")[-300:]
            raise results.ResultError(f"GitHub refused the review: {words}")
        url = ((answer["data"].get("addPullRequestReview") or {}).get("pullRequestReview") or {}).get("url")
        if folded:
            return f"Posted {url or 'the review'} with its notes in the text: GitHub refused them as inline notes ({first})."
        return f"Posted {url or 'the review'}."

    async def _send_review(self, variables: dict, token) -> tuple[dict, dict]:
        reply = await self.gh.graphql("pr_review_add", variables, token)
        try:
            answer = json.loads(reply["stdout"])
        except ValueError:
            answer = {}
        return reply, answer if isinstance(answer, dict) else {}

    async def _set_labels(self, record: dict, chosen: list[dict], token) -> str:
        """005 FR-018: label_issue's own command per issue; a Part of line as edit_issue would add it, to an issue of the
        organization's own. One after another, each said, so a failure halfway says what went out."""
        done = []
        for issue in chosen:
            repo, number = issue["ref"].split("#")
            if issue["add"] or issue["remove"]:
                argv = ["issue", "edit", number, "-R", f"{ORG}/{repo}"]
                for label in issue["add"]:
                    argv += ["--add-label", label]
                for label in issue["remove"]:
                    argv += ["--remove-label", label]
                reply = await self.gh.run(argv, None, None, token)
                if reply["code"]:
                    raise results.ResultError(f"{issue['ref']}: {reply['stderr'].strip()[-300:]}" + (f" (done: {', '.join(done)})" if done else ""))
                done.append(f"labels on {issue['ref']}")
            if issue["part_of"]:
                done.append(await self._add_part_of(issue, repo, number, token))
        return "Applied: " + "; ".join(done) + "."

    async def _add_part_of(self, issue: dict, repo: str, number: str, token) -> str:
        row = await self.gh.run(["api", f"repos/{ORG}/{repo}/issues/{number}"])
        try:
            data = json.loads(row["stdout"])
        except ValueError:
            data = None
        if row["code"] or not isinstance(data, dict):
            raise results.ResultError(f"{issue['ref']}: GitHub didn't give the issue: {row['stderr'].strip()[-300:]}")
        if data.get("pull_request") or data.get("author_association") not in ("OWNER", "MEMBER"):
            return f"no Part of line on {issue['ref']}: it isn't an issue the organization wrote"
        line = f"Part of {ORG}/{issue['part_of']}"
        body = data.get("body") or ""
        if line in body.splitlines():
            return f"Part of was already on {issue['ref']}"
        reply = await self.gh.run(["issue", "edit", number, "-R", f"{ORG}/{repo}", "--body-file", "-"], f"{body.rstrip()}\n\n{line}\n".lstrip(), None, token)
        if reply["code"]:
            raise results.ResultError(f"{issue['ref']}: {reply['stderr'].strip()[-300:]}")
        return f"{line} on {issue['ref']}"

    async def ask_wait(self, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """A session's hook, until the prompt is answered or goes. Its own token says which session it is.
        This holds the prompt; only ask.answer, with a login, settles it."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        if not scope:
            await _reply(writer, {"ok": False, "refused": True, "error": "not a session's token"})
            return
        name = scope["session"]
        if req["op"] == "ask.moved":
            self.asks.moved_on(name, req.get("how"), req.get("tool"), req.get("input"))
            await _reply(writer, {"ok": True})
            return
        refused = await self._before_asking(scope, req.get("tool"), req.get("input"))
        if refused:
            await _reply(writer, {"ok": True, "output": _pre_tool("deny", refused)})
            return
        if self._lasting(scope, req.get("how"), req.get("tool")):
            await _reply(writer, {"ok": True, "output": await self._lasting_ask(scope, req["tool"].removeprefix(TOOL_PREFIX), req.get("input"))})
            return
        agent, wait = self.agents.asker(name, req.get("tool"))
        ask = self.asks.add(name, req.get("how"), req.get("tool"), req.get("input"), req.get("suggestions"), agent, wait)
        self.agents.mark_asking(name, True)
        gone = asyncio.ensure_future(reader.read(1))  # it sends nothing more, so this is the connection ending
        prompt_up = True  # unless we learn otherwise, as when hubd itself is stopping
        try:
            await asyncio.wait({gone, ask.future}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
            if ask.future.done():
                prompt_up = False
                await _reply(writer, {"ok": True, "output": ask.future.result()})
            elif gone.done():
                prompt_up = False
                ended = (await self.agents.session_state(name))["state"] == "Stopped"
                self.asks.close(ask, "stopped" if ended else "terminal")
            else:
                self.asks.close(ask, "timeout")
                await _reply(writer, {"ok": True, "output": None})
        finally:
            gone.cancel()
            self.asks.close(ask, "stopped")
            if not self.asks.has_open(name):
                self.agents.mark_asking(name, False, prompt_up)

    # --- a locked session's call of a tool its state asks about first (012 FR-054) -------------------------------------
    def _lasting(self, scope: dict, how, tool) -> bool:
        """A locked session's call of a tool on its state's asks_first: a lasting card, answered at once. A full session's
        terminal prompt, and a question, are held as before."""
        name = tool.removeprefix(TOOL_PREFIX) if isinstance(tool, str) else None
        return how == "PreToolUse" and scope.get("tools") is not None and name in (scope.get("asks_first") or ()) \
            and self.decisions is not None and name != QUESTION_TOOL

    async def _lasting_ask(self, scope: dict, tool: str, tool_input) -> dict:
        """The hook's answer, at once: allowed when a yes on a card for exactly this call is still unused (the yes is spent
        now, and the tool server lets this one call through), else the card it waits on, made now if there is none. Never
        held: a locked session's runtime would deny a call held past its own limit, and the session would not know why."""
        name, sid = scope["session"], scope.get("instance")
        arguments = tool_input if isinstance(tool_input, dict) else {}
        if sid != self.agents.session_id_of(name):
            return _pre_tool("deny", "That token is from an earlier conversation of this session.")
        reach = self._reach(name, tool, arguments)
        if tool not in NEVER_ALWAYS and self.decisions.always_allows(name, sid, tool, *reach):
            log.info("%s: %s goes through, always allowed", name, tool)
            self.asks.grant(name, tool, arguments)
            return _pre_tool("allow")
        found = self.decisions.asks_for(name, sid, tool, arguments)
        for record in found:
            if self.decisions.allowed_ask(record):
                self.decisions.use_ask(record)
                self.asks.grant(name, tool, arguments)
                return _pre_tool("allow")
        waiting = next((r for r in found if r["state"] == "requested"), None)
        if waiting is None:
            if tool == "merge_pr":
                try:
                    await self._with_base({k: arguments.get(k) for k in ("repo", "number", "head")})
                except decisions.DecisionError as e:  # a head that isn't the head now, a closed pull request: no card to answer
                    return _pre_tool("deny", f"{e}. Nothing was asked: check the pull request and call merge_pr again with its head.")
            why = (f"{name}'s workflow state asks you before it calls {tool}. Allow lets this one call, with exactly these "
                   "arguments, through once; say no, and your words go back to it.")
            if tool == "merge_pr":
                why += " Allowing a merge is your merge decision for this head only: if the head moves, it asks again."
            try:
                waiting = self.decisions.ask_request({"session": name, "session_id": sid, "tool": tool, "arguments": arguments,
                                                      "state": self._state_of(name), "always": _always_offer(tool, *reach)}, why)
            except decisions.DecisionError as e:
                return _pre_tool("deny", f"Not asked: {e}.")
            log.info("%s: %s waits on card %s", name, tool, waiting["id"])
        return _pre_tool("deny", f"This call waits on decision card {waiting['id']} in the maintainer's Needs you; nothing ran. End "
                                 "your turn now: the hub wakes you with the answer. A yes lets this call, with exactly the same "
                                 "arguments, through once; a no comes back with the maintainer's words. Calling it again before "
                                 "then changes nothing.")

    def _reach(self, name: str, tool: str, arguments: dict) -> tuple[str | None, bool]:
        """Whom a message goes to, and whether this session started them, itself or through a session under it."""
        to = arguments.get("name") if tool == "message_session" else None
        if not isinstance(to, str):
            return None, False
        return to, self.agents.started_by(to) == name or name in self.agents.chain_of(to)[1:]

    def _state_of(self, name: str) -> str | None:
        try:
            return self.agents.machines.load(name)[1].state if getattr(self.agents, "machines", None) is not None else None
        except Exception:  # noqa: BLE001: the card shows without it
            return None

    async def _answer_ask(self, decision_id, accept: bool, words: str | None, always: bool = False) -> dict:
        """Your answer on a tool call's card. A yes lets that call through once, as the session makes it again (a merge: your
        merge decision for that head); a no ends it with your words. Either way the session hears it and is woken. `always`: the
        calls its card says it covers don't ask again, and those that wait on their cards already are allowed with it."""
        record = self.decisions._get(decision_id)
        if self.decisions.current_state(record) != "requested":
            raise decisions.DecisionError("that isn't waiting for an answer any more")
        scope = record["scope"]
        name, tool = scope["session"], scope["tool"]
        if self.agents.session_id_of(name) != scope.get("session_id"):
            self.decisions.withdraw_ask(record, "withdrawn: the conversation it was for has ended")
            raise decisions.DecisionError("the conversation it was for has ended, so nothing would make the call")
        if tool not in self._asks_first_now(name, scope["session_id"]):
            self.decisions.withdraw_ask(record, "withdrawn: the session moved where its state doesn't ask for it")
            raise decisions.DecisionError(f"{name} has moved where its state doesn't ask about {tool}: there's nothing to allow")
        if not accept:
            said = f"you said no: {words}" if words else "you said no"
            answered = self.decisions.settle(decision_id, False, said, words)
            text = f"{LABEL} Card {decision_id} is answered: the maintainer said no to your call of {tool}. It didn't run."
            if words:
                text += "\n\n" + _marked("The maintainer's words, which are theirs:", words)
            self._tell_and_wake(name, text, f"Card {decision_id} is answered: no.")
            return answered
        if always and (tool in NEVER_ALWAYS or not scope.get("always")):
            raise decisions.DecisionError(f"{tool} asks each time: allow this call, or say no")
        if tool == "merge_pr":
            arguments = scope["arguments"]
            wanted = {k: arguments.get(k) for k in ("repo", "number", "head")}
            now = await self._pr_now(wanted["repo"], wanted["number"]) if isinstance(wanted["repo"], str) and isinstance(wanted["number"], int) else None
            if now is not None and (now.get("headRefOid") != wanted["head"] or now.get("state") != "OPEN"):
                why = "the pull request isn't open any more" if now.get("state") != "OPEN" else \
                    f"its head moved to {str(now.get('headRefOid'))[:12]}"
                self.decisions.withdraw_ask(record, f"withdrawn: {why}")
                self._tell_and_wake(name, f"{LABEL} Card {decision_id} is withdrawn before it was answered: {why}. Nothing ran. "
                                          "Check the pull request and call merge_pr again with its head: that asks again.",
                                    f"Card {decision_id} is withdrawn: {why}.")
                raise decisions.DecisionError(f"{why}, so this card no longer says what would merge: {name} is told to ask again")
            merge = self.decisions.check_new("merge", {**await self._with_base(wanted), "session": name})
            self.decisions.add("merge", words or f"Allowed on {name}'s card {decision_id}.", merge, {"hours": ASK_MERGE_HOURS})
        standing = self.decisions.add_always(record, words) if always else None
        answered = self.decisions.settle(decision_id, True, "allowed: the session may make this call once", words)
        text = (f"{LABEL} Card {decision_id} is answered: the maintainer allowed your call of {tool} "
                f"{decisions.call_words(tool, scope['arguments'])}. Make that call again now, with exactly the same arguments: it "
                "goes through once.")
        if tool == "merge_pr":
            text += " It merges that head only: if the head has moved, it fails, and calling it with the new head asks again."
        if words:
            text += "\n\n" + _marked("The maintainer's words, which are theirs:", words)
        if standing:
            text += f"\n\nFrom now on this goes through without a card, until the maintainer ends it: {standing['scope']['covers']}."
        self._tell_and_wake(name, text, f"Card {decision_id} is answered: allowed.")
        if standing:
            for other in self.decisions.open_asks(name):
                if other["scope"].get("session_id") == scope["session_id"] and other["scope"]["tool"] == tool \
                        and self.decisions.always_allows(name, scope["session_id"], tool, *self._reach(name, tool, other["scope"]["arguments"])):
                    await self._answer_ask(other["id"], True, None)
        return answered

    def _asks_first_now(self, name: str, session_id) -> list[str]:
        """The tools the session's current scope asks about first, for its current conversation."""
        return [t for scope in self.agents._scopes_of(name) if scope.get("instance") == session_id for t in scope.get("asks_first") or ()]

    def _tell_and_wake(self, name: str, text: str, wake: str, made: float | None = None) -> None:
        self.agents.tell(name, text) if made is None else self.agents.tell(name, text, made)
        if self.steward_events is not None and self.steward_events.is_steward(name):  # 012 FR-056: one batch, at its prompt
            self.steward_events.add(wake)
        elif self.managed is not None:
            self.managed.wake_owner(name, wake)
        if self.machine_run:
            self.machine_run.signal("hub:decision", name)

    # --- the design view (011 FR-014, FR-015) ------------------------------------------------------
    async def design_tool(self, op: str, req: dict) -> dict:
        """The calling session's own view: who it is comes from its token, so no session can open or read another's."""
        scope = self.agents.scope(req.get("agent_token")) if self.agents else None
        name = scope.get("session") if scope else None
        if not self.designs or not name or not scope.get("design") or not self.designs.is_design(name):
            return {"ok": False, "refused": True, "denied": not req.get("agent_token"), "error": f"only a design session has {DESIGN_TOOL_OPS[op]}"}
        try:
            if op == "design.view":
                return {"ok": True, **await self.designs.session_look(name)}
            args = {k: req.get(k) for k in ("board", "voice", "scheme", "pen", "width", "height", "project")}
            return {"ok": True, **await self.designs.session_open(name, args)}
        except DesignError as e:
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _item_args(kind, repo, number) -> tuple[str, str | None, int | None]:
        """An item as a caller names it, checked as validate checks a session's: a known kind, a repository name (never a
        flag or a path) and a positive number (a numeric string taken as one). They reach gh's argv, so nothing else passes."""
        if not isinstance(kind, str) or kind not in START_ON:
            raise AgentError(f"object is one of {', '.join(START_ON)}")
        if repo is not None and not (isinstance(repo, str) and _AGENT_REPO_RE.fullmatch(repo) and ".." not in repo
                                     and len(repo) <= MAX_REPO_NAME):
            raise AgentError("repo is a repository's name in the organisation")
        if isinstance(number, str) and number.isascii() and number.isdigit():
            number = int(number)
        if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number <= 0):
            raise AgentError("number is an issue's, pull request's or run's number")
        if kind not in NO_REPO_OBJECTS and repo is None:
            raise AgentError(f"a {kind} is in a repository: name it")
        if kind in ("issue", "pr", "run") and number is None:
            raise AgentError(f"name the {kind}'s number")
        return kind, repo, number

    async def item_starts(self, kind, repo, number) -> dict:
        """What an item's page offers: its pull requests looked up first, so a session that opened one holds it."""
        kind, repo, number = self._item_args(kind, repo, number)
        if kind == "pr" and (unsure := self.agents.unsure_prs(kind, repo, number)):
            await self.agents.refresh_prs(unsure)
        fork = await self.agents.pr_fork_state(repo, number) if kind == "pr" else None
        return self.agents.starts_for(kind, repo, number, fork=fork)

    async def ask_owner(self, kind, action_id, repo, number, to=None) -> dict:
        """The maintainer asks the instance holding an item for what a start would do (FR-104): a managed start under it, through
        its caps and approvals, or a move request its exit's `requires` and `approve` decide. `to`, without a start: one of
        the holder's on-request moves. Nothing here starts a session beside the holder."""
        if action_id is not None:
            if not isinstance(action_id, str):
                raise AgentError("action is a start's id")
            self._item_args("project", repo, number)  # the repository and number, before the start is looked up there
            kind = self.agents.library.action(action_id, repo)["object"]
        view = await self.item_starts(kind, repo, number)
        holder = view["holder"]
        if holder is None:
            return {"asked": False, "why": "nothing holds this item: start it instead"}
        name = holder["session"]
        if action_id is None:
            if not any(m["to"] == to for m in view["moves"]):
                return {"asked": False, "why": f"{name} has no move to {str(to)[:64]!r} it takes on request"}
            route = {"via": "move", "to": to}
        else:
            row = next((r for r in view["starts"] if r["id"] == action_id), None)
            if row is None or row["availability"] != "asks":
                return {"asked": False, "why": (row or {}).get("why") or f"{action_id} doesn't ask {name}"}
            route = row["ask"]
        if route["via"] == "managed":
            if self.managed is None:
                return {"asked": False, "why": "managed sessions are not set up"}
            record = self.agents.describe(name) or {}
            item = None
            if record.get("object") == "repo":  # an owner on no single item names the one it is for
                item = f"{repo}#{number}" if number else str(repo)
            try:
                got = await self.managed.request_start({"session": name}, route["entry"], item)
            except ManagedError as e:
                return {"asked": False, "why": str(e), "holder": name}
            return {"asked": True, "via": "managed", "holder": name, **got}
        if self.machine_run is None:
            return {"asked": False, "why": "workflows don't move on their own here"}
        got = await self.machine_run.request(name, self.agents.session_id_of(name), route["to"], signal="maintainer request", by="maintainer")
        return {"asked": True, "via": "move", "holder": name, **got}

    async def storage_request(self, op: str, req: dict) -> dict:
        if self.agents is None:
            return {"ok": False, "error": "agent sessions are not set up"}
        storage = self.agents.storage
        try:
            if op == "storage.view":
                return {"ok": True, **await storage.view()}
            if op == "storage.scan":
                storage.start_scan().add_done_callback(lambda t: None if t.cancelled() else t.exception())
                return {"ok": True, "scanning": True}
            if op == "storage.keep":
                return {"ok": True, **await storage.keep(req.get("ids"), req.get("keep"), req.get("why"))}
            if op == "storage.policy":
                return {"ok": True, "policy": storage.set_policy({k: v for k, v in req.items() if k not in ("op", "token")})}
            if op == "storage.remove":
                return {"ok": True, **await storage.remove(req.get("ids"), stop=req.get("stop", False), forget=req.get("forget", False),
                                                           lose_files=req.get("lose_files", False))}
            if op == "storage.restore":
                return {"ok": True, **await storage.restore(req.get("id"))}
        except (StorageError, OSError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"unknown request: {op}"}

    async def agent_request(self, op: str, req: dict) -> dict:
        if self.agents is None:
            return {"ok": False, "error": "agent sessions are not set up"}
        if op == "agent.repo_copies":
            return {"ok": True, "copies": self.agents.repo_copies()}
        if op == "agent.workspace":
            return {"ok": True, "workspace": await self.agents.workspace_status()}
        if op == "agent.stopped":
            return {"ok": True, "sessions": await self.agents.stopped()}
        if op == "agent.resume":
            return {"ok": True, **await self.agents.resume(req.get("name"))}
        if op == "agent.past":
            return {"ok": True, "sessions": await self.agents.past(req.get("persona"), req.get("repo"), req.get("outcome"))}
        if op == "agent.worktrees":
            return {"ok": True, "worktrees": self.agents.worktrees(req.get("repo"))}
        if op == "agent.past_transcript":
            return {"ok": True, **await self.agents.past_transcript(req.get("id"))}
        if op == "agent.talk":
            return {"ok": True, **await self.agents.talk(req.get("name"), req.get("since"))}
        if op == "agent.past_search":
            return {"ok": True, **await self.agents.past_search(req.get("words"))}
        if op == "agent.resume_past":
            return {"ok": True, **await self.agents.resume_past(req.get("id"))}
        if op == "agent.profiles":
            return {"ok": True, **await asyncio.to_thread(self.agents.profiles_view, req.get("settings"))}
        if op == "agent.steward":
            return {"ok": True, **self.agents.steward_settings(req.get("model"))}
        if op == "agent.actions":
            return {"ok": True, "actions": self.agents.actions(req.get("object"))}
        if op in ("agent.starts", "agent.ask_owner"):  # 012 FR-102 to FR-104: an item's starts, the instance that holds it, an ask
            try:
                if op == "agent.starts":
                    return {"ok": True, **await self.item_starts(req.get("object"), req.get("repo"), req.get("number"))}
                return {"ok": True, **await self.ask_owner(req.get("object"), req.get("action"), req.get("repo"), req.get("number"), req.get("to"))}
            except AgentError as e:
                return {"ok": False, "error": str(e)}
        if op == "agent.action":
            return {"ok": True, "action": self.agents.action(req.get("action"))}
        if op == "agent.preview":
            return {"ok": True, **self.agents.preview(req.get("config"))}
        if op == "agent.manifest":
            return {"ok": True, "manifest": self.agents.manifest(req.get("name"))}
        if op == "agent.defaults":
            return {"ok": True, "config": self.agents.defaults(req.get("action"), req.get("repo"), req.get("number"))}
        if op == "agent.plan":
            return {"ok": True, **await self.agents.plan(req.get("action"), req.get("repo"), req.get("number"), req.get("notes"), req.get("pins"), planner_model=req.get("planner_model"))}
        if op == "agent.start":
            return {"ok": True, **await self.agents.start(req.get("config"), origin=dict(DIRECT_ORIGIN))}
        if op == "agent.state":
            return {"ok": True, **await self.agents.session_state(req.get("name"))}
        if op == "agent.press":
            return {"ok": True, **await self.agents.press(req.get("name"), req.get("button"), req.get("kind"), req.get("selection"))}
        if op == "agent.interrupt":
            return {"ok": True, **await self.agents.interrupt(req.get("name"))}
        if op == "agent.say":
            # The maintainer's own words, typed in a SessionView (004 FR-008): only a login reaches here, the
            # text goes to tmux on stdin, and the session gets it as a plain user turn, the person's.
            try:
                interactions.check_where(req.get("where"))
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            if not isinstance(req.get("text"), str):
                return {"ok": False, "error": "a message is text"}
            return {"ok": True, **await self.agents.say(req.get("name"), req["text"])}
        if op == "agent.view":
            return {"ok": True, **self.agents.set_view(req.get("name"), req.get("mode"), req.get("where"), req.get("ref"))}
        if op == "agent.context":
            return {"ok": True, **self.agents.set_context(req.get("name"), req.get("screen"), req.get("kind"), req.get("selection"), req.get("repos"))}
        if op == "agent.buttons":
            return {"ok": True, "buttons": self.agents.library.buttons()}
        if op == "agent.draft":
            return {"ok": True, **await self.agents.draft(req.get("kind"), req.get("object"), req.get("repo"), req.get("number"), req.get("thread"))}
        if op == "agent.run":
            return {"ok": True, **await self.agents.run(req.get("action"), req.get("repo"), req.get("number"), req.get("notes"), req.get("pins"),
                                                        origin=dict(DIRECT_ORIGIN))}
        return {"ok": False, "error": f"unknown request: {op}"}

    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), REQUEST_TIMEOUT)
            if not line:
                return
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                await _reply(writer, {"ok": False, "error": "not a JSON object"})
                return
            if req.get("op") == "shell.attach":
                if not self.sessions.check(req.get("token")):
                    await _reply(writer, {"ok": False, "error": "login required", "denied": True})
                    return
                if not any(s["name"] == req.get("name") for s in await self.shells.list()):
                    await _reply(writer, {"ok": False, "error": "no such session"})
                    return
                await _reply(writer, {"ok": True})
                await self.shells.attach(req.get("name"), reader, writer)
                return
            if req.get("op") == "design.attach":
                if not self.sessions.check(req.get("token")):
                    await _reply(writer, {"ok": False, "error": "login required", "denied": True})
                    return
                if not self.designs:
                    await _reply(writer, {"ok": False, "error": "design views aren't set up"})
                    return
                await self.designs.attach(req.get("name"), reader, writer, lambda reply: _reply(writer, reply))
                return
            if req.get("op") in ("ask.wait", "ask.moved"):
                try:
                    await self.ask_wait(req, reader, writer)
                except AskError as e:
                    await _reply(writer, {"ok": False, "error": str(e)})
                return
            try:
                reply = await self.request(req)
            except Refused as e:
                log.warning("refused: %s", e)
                reply = {"ok": False, "refused": True, "error": str(e)}
            except (ShellError, AgentError, AppError, AskError) as e:
                reply = {"ok": False, "error": str(e)}
            await _reply(writer, reply)
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        except Exception:
            log.exception("request failed")
            try:
                await _reply(writer, {"ok": False, "error": "internal error"})
            except ConnectionError:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass


async def _reply(writer: asyncio.StreamWriter, reply: dict) -> None:
    writer.write(json.dumps(reply).encode() + b"\n")
    await writer.drain()


async def _tidy(hubd: Hubd) -> None:
    """What may go on its own. Well after a start, so a restart doesn't hit GitHub or the disk at once."""
    if not hubd.agents:
        return
    hubd.agents.storage.next_run = time.time() + TIDY_FIRST
    await asyncio.sleep(TIDY_FIRST)
    while True:
        hubd.agents.storage.next_run = time.time() + TIDY_EVERY
        try:
            await hubd.agents.storage.run()  # does nothing until the maintainer turns the policy on
        except Exception:  # whatever it was, the next round may go better
            log.exception("the retention policy didn't run")
        await asyncio.sleep(TIDY_EVERY)


async def _renew_tokens(hubd: Hubd) -> None:
    """The running sessions' GitHub tokens. At once too: after a restart, a session's may be near its end."""
    while hubd.agents:
        try:
            await hubd.agents.renew_github_tokens()
        except Exception:  # the next round may go better
            log.exception("GitHub tokens weren't renewed")
        await asyncio.sleep(RENEW_EVERY)


async def _sweep(hubd: Hubd) -> None:
    """Managed sessions whose owner ended, crashed or is gone end too (012 FR-044): at once, since hubd may have been down
    while an owner went, and then on a tick."""
    while hubd.managed:
        try:
            await hubd.managed.sweep()
        except Exception:  # the next round may go better
            log.exception("managed sessions weren't swept")
        try:  # stalled workflows, and reports whose named facts changed
            await hubd.managed.watch()
        except Exception:
            log.exception("the workflows weren't looked at for stalls")
        await asyncio.sleep(SWEEP_EVERY)


async def _steward(hubd: Hubd) -> None:
    """The Steward's cursor, the sessions it started and what waits for it (stewardwake.py). No timer wakes it: a tick only
    sends events that couldn't go when they came."""
    await asyncio.sleep(STEWARD_FIRST)
    while hubd.steward_events:
        try:
            await hubd.steward_events.look()
        except Exception:  # the next tick may go better
            log.exception("the Steward's events weren't looked at")
        try:  # 010 FR-014: a report that holds a session up and nobody reads
            if hubd.problems:
                await hubd.problems.tick()
        except Exception:
            log.exception("the problem reports weren't looked at")
        await asyncio.sleep(stewardwake.TICK)


async def _triggers(hubd: Hubd) -> None:
    """The triggers' queue: what waits for a session to end or for room starts here (triggers.py)."""
    await asyncio.sleep(STEWARD_FIRST)
    while hubd.triggers:
        try:
            await hubd.triggers.tick()
        except Exception:  # the next tick may go better
            log.exception("the triggers' queue wasn't looked at")
        await asyncio.sleep(triggerlib.TICK)


async def _device_queue(hubd: Hubd) -> None:
    """Who is woken for a free lock that couldn't be when its report came, and a holder past its time (devicequeue.py).
    It reads what's kept; nothing here asks a device."""
    await asyncio.sleep(STEWARD_FIRST)
    while hubd.devicequeue:
        try:
            await hubd.devicequeue.tick()
        except Exception:  # the next tick may go better
            log.exception("the device queue wasn't looked at")
        await asyncio.sleep(devicequeue.TICK)


async def _keep_copies(hubd: Hubd) -> None:
    """The hub's copies of the organization's repositories. Failures are written down for the page, and the last good copy stands."""
    if not hubd.agents:
        return
    hubd.agents.seeds.auto = True
    await asyncio.sleep(TIDY_FIRST)
    while True:
        await hubd.agents.seeds.round()
        hubd.agents.maps.kick()  # also what's still unmapped when no copy moved
        await asyncio.sleep(COPIES_EVERY)


async def _watch_designs(hubd: Hubd) -> None:
    """Renderers left by an earlier hubd go at once; then the ones of ended sessions nobody watches (011 FR-017)."""
    if not hubd.designs:
        return
    try:
        await hubd.designs.reap()
    except Exception:
        log.exception("couldn't look for leftover design renderers")
    while True:
        await asyncio.sleep(DESIGN_TICK)
        try:
            await hubd.designs.tick()
        except Exception:  # the next round may go better
            log.exception("design views weren't checked")


HEALTH_TICK = 60  # seconds between looks at whether gh's login is due to be asked about again


async def _watch_health(hubd: Hubd) -> None:
    """gh's login is a network call, so it's asked in the background: at startup, and again as it comes due."""
    if not hubd.health:
        return
    while True:
        try:
            if hubd.health.login_due():
                await hubd.health.check_login()
        except Exception:  # the next tick may go better
            log.exception("the host's checks weren't run")
        await asyncio.sleep(HEALTH_TICK)


async def serve(hubd: Hubd, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    if path.exists():
        path.unlink()
    hubd.socket_path = path
    previous = os.umask(0o177)
    try:
        server = await asyncio.start_unix_server(hubd.connection, path=str(path), limit=MAX_REQUEST)
    finally:
        os.umask(previous)
    log.info("listening on %s", path)
    tidying = asyncio.ensure_future(_tidy(hubd))
    copying = asyncio.ensure_future(_keep_copies(hubd))
    stewarding = asyncio.ensure_future(_steward(hubd))
    queueing = asyncio.ensure_future(_device_queue(hubd))
    triggering = asyncio.ensure_future(_triggers(hubd))
    designing = asyncio.ensure_future(_watch_designs(hubd))
    renewing = asyncio.ensure_future(_renew_tokens(hubd))
    sweeping = asyncio.ensure_future(_sweep(hubd))
    checking = asyncio.ensure_future(_watch_health(hubd))
    # systemctl stop sends SIGTERM: close the server so the cleanup below runs and no renderer outlives hubd.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, server.close)
    try:
        async with server:
            try:
                await server.serve_forever()
            except asyncio.CancelledError:
                if server.is_serving():  # cancelled from outside, not stopped by SIGTERM
                    raise
                log.info("stopping on SIGTERM")
    finally:
        asyncio.get_running_loop().remove_signal_handler(signal.SIGTERM)
        designing.cancel()
        if hubd.designs:
            for name in hubd.designs.running():
                await hubd.designs.stop(name)
        tidying.cancel()
        renewing.cancel()
        sweeping.cancel()
        checking.cancel()
        copying.cancel()
        stewarding.cancel()
        queueing.cancel()
        triggering.cancel()


def _commit() -> str | None:
    """The commit of the checkout this runs from, as it was when hubd started. Best effort: a copy without git has none."""
    try:
        done = subprocess.run(["git", "-C", str(Path(__file__).resolve().parents[1]), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    out = done.stdout.strip()
    return out if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="hubd", description="The GlassineOS hub's host daemon.")
    p.add_argument("--socket", type=Path, default=runtime_dir() / "hubd.sock")
    p.add_argument("--pam-service", default=os.environ.get("HUBD_PAM_SERVICE", PAM_SERVICE))
    p.add_argument("--agent-url", default=os.environ.get("HUBD_AGENT_URL", "http://127.0.0.1:9095/mcp"),
                   help="the tool server's address, passed to hub shells")
    p.add_argument("--cwd", default=os.environ.get("HUBD_SHELL_CWD"), help="where new shells start")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    # systemctl --user kill -s USR1 glassine-hubd: the stacks, in its journal.
    faulthandler.enable(all_threads=True)
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    if os.getuid() == 0:
        print("hubd: run this as your own user, not root", file=sys.stderr)
        return 1
    agent_token = auth.load_agent_token(config_dir() / "agent-token")

    async def run():
        # agents.env says which Claude Code and which login: a service doesn't get your shell's setup.
        keep = load_environment(config_dir() / "agents.env")
        claude = keep.pop("HUBD_CLAUDE", os.environ.get("HUBD_CLAUDE", "claude"))
        pi = keep.pop("HUBD_PI", os.environ.get("HUBD_PI", "pi"))
        workspace = keep.pop("HUBD_WORKSPACE", os.environ.get("HUBD_WORKSPACE"))
        keep.pop("HUBD_PING_SECONDS", None)  # an older setting: the Steward isn't pinged any more, and sessions don't need it
        allowance = usage.allowance_of(keep.pop("HUBD_DAILY_USAGE_USD", os.environ.get("HUBD_DAILY_USAGE_USD")))
        # From before agents.env, until install.sh has moved it there.
        if "CLAUDE_CONFIG_DIR" in os.environ:
            keep.setdefault("CLAUDE_CONFIG_DIR", os.environ["CLAUDE_CONFIG_DIR"])
        shells = Shells(env={**keep, "GLASSINE_HUB_MCP_URL": a.agent_url, "GLASSINE_HUB_MCP_TOKEN": agent_token},
                        default_cwd=a.cwd)
        gh = Gh()
        apps = Apps(config_dir() / "apps.toml")
        # Warnings, never a refusal: the hub starts with what it has and the page says what's missing.
        health = Health(tmux=shells.program, gh=gh.program, claude=claude, pam_service=a.pam_service, apps_path=apps.path,
                        env_file=config_dir() / "agents.env", environment=keep)
        health.warn()
        agents = Agents(Library(Path(__file__).resolve().parents[1] / "agents"), shells, state_dir(), gh=gh, apps=apps,
                        claude=claude, pi=pi, mcp_url=a.agent_url, socket=a.socket,
                        agent_token=agent_token, environment=keep,
                        workspace=Path(workspace or Path.home() / "GlassineOS").expanduser().resolve())
        try:
            change_feed = feedlib.Feed(state_dir() / "feed.sqlite")
        except (sqlite3.Error, OSError):  # the hub works without it: no feed events, and the tool says so
            log.exception("no change feed")
            change_feed = None
        reports = devices.Devices(state_dir() / "devices")
        decision_store = decisions.Decisions(state_dir() / "decisions")
        hubd = Hubd(gh, shells, auth.Sessions(), agent_token, pam_service=a.pam_service, agents=agents, apps=apps,
                    change_feed=change_feed, steward_file=state_dir() / "steward-events.json", problems_file=state_dir() / "problems.json",
                    usage_allowance=allowance,
                    work=newwork.NewWork(state_dir() / "newwork"), result_store=results.Results(state_dir() / "results"), device_reports=reports,
                    device_tool=devicetool.DeviceTool(agents.workspace, state_dir(), reports),
                    device_queue=devicequeue.DeviceQueue(state_dir() / "device-queue.json", agents, reports),
                    decision_store=decision_store, notes_search=notes.Notes(agents.workspace),
                    designs=Designs(agents, DesignTools(cache_dir(), Path(__file__).resolve().parents[1] / "app" / "ui.ref")),
                    machine_run=machinerun.for_hub(agents, change_feed, lambda: judgelib.judges(
                        judgelib.load(config_dir() / judgelib.CONFIG_FILE), claude=claude, home=state_dir() / "judge", environment=keep)),
                    app_creation=Creation(apps, agents.library), health=health, commit=_commit(),
                    triggers=triggerlib.Triggers(agents, change_feed, decision_store, state_dir()))
        await serve(hubd, a.socket)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
