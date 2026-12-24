# SPDX-License-Identifier: GPL-2.0-or-later
"""What starts a workflow without a person pressing a start (spec 012 FR-110 to FR-119).

A change the feed stores is matched against the triggers of the workflows as its repository has them. What matches waits in
a queue on disk, and at most MAX_RUNNING sessions started this way run at once. Before one starts, the item is read from
GitHub again, and it asks the maintainer on a card instead wherever the hub can't be sure it may go ahead: an outsider's
item or event, a fork, anything it can't tell, full access, what may be the workflow's own doing, or too many starts.

This starts paid sessions with nobody watching, so every unclear case fails closed: it asks, or it starts nothing. A state
file that can't be read pauses every trigger and counts everything up to now as seen, and a queue entry leaves the disk
before its session starts, so a crash loses a start and never makes a second one.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path

from . import decisions as decisionslib
from . import feed as feedlib
from . import machine
from .agents import ENDED_FILE, IDLE_FILE, ORG, AgentError, covers_of

log = logging.getLogger("hubd.triggers")

FILE = "triggers.json"
MAX_RUNNING = 3              # triggered sessions at once (FR-116)
MAX_ALL_PER_DAY = 30         # starts of all triggers together in a day, then each asks: workflows that set each other off end here
MAX_PER_DAY = 5              # starts of one trigger on one item in a day, then it asks (FR-115)
MAX_WAITING = 100            # queued at once: what comes past it starts nothing
MAX_CARDS = 20               # trigger cards open at once, so outsiders can't bury Needs you
MAX_RECENT = 50
MAX_TRIES = 5                # looks at an item GitHub wouldn't show, RETRY seconds apart, before it is dropped
RETRY = 60
TICK = 10.0
SLACK = 120                  # seconds GitHub's clock and ours may differ, when asking whether a session was at work
DONE_FOR = 30 * 86400        # longer than the feed keeps a row: an event older than the feed's keep starts nothing anyway
DAY = 86400
AGENT = "agent"
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_REPO_RE = re.compile(r"\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
_INSIDE = ("OWNER", "MEMBER")
# Events whose cause is one person or bot the feed names: that one has to be inside too (FR-114).
_CAUSED = ("opened", "comments", "review")
# Run events only someone who can write to the repository causes. Any other (an issue comment, a pull_request_target) can be an outsider's.
_WRITERS_RUNS = ("push", "pull_request", "schedule", "workflow_dispatch", "repository_dispatch", "release", "merge_group", "create", "delete")
_EXPECT = {"pr.checks_failed": ("checks", "failing"), "pr.checks_passed": ("checks", "passing"),
           "pr.approved": ("review", "APPROVED"), "pr.changes_requested": ("review", "CHANGES_REQUESTED")}
_CLOSED = {"issue.closed": ("CLOSED",), "pr.closed": ("CLOSED", "MERGED"), "pr.merged": ("MERGED",)}
_EVENT_WORDS = {"agent": "a session asks"}

_ENTRY = {"id", "workflow", "label", "action", "place", "event", "what", "kind", "repo", "number", "at", "new", "author", "reasons", "why",
          "tries", "next_try", "approved", "forced", "asked_by"}

R_OUTSIDE = "it was opened by someone outside the organization"
R_CAUSED = "someone outside the organization caused the event"
R_UNKNOWN = "who it was can't be told"
R_FORK = "it comes from a fork"
R_FULL = "the workflow has full access"
R_OWN = "a session of this workflow was at work then, so it may be its own doing"
R_MANY = f"it already started {MAX_PER_DAY} times on this item today"
R_ALL = f"triggers already started {MAX_ALL_PER_DAY} sessions today"
R_GRANT = "the workflow may do more than the asking session holds"


class TriggerError(Exception):
    """A request about the triggers that can't be done; the message goes back to the caller."""


def _epoch(stamp) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return None


def _may_cause(grant: machine.Grant, what: str) -> bool:
    """Whether a session holding this could have made such a change to an item itself."""
    if grant.access == "full":
        return True
    if what in ("head", "checks"):
        return bool({"push", "merge"} & set(grant.github))
    if what == "opened":
        return any(c not in machine.READ_GITHUB for c in grant.github) or "create_issue" in (*grant.hub_tools, *grant.asks_first)
    return bool(machine.writes_on_item(grant))


def _grants(text) -> list[machine.Grant]:
    d = machine.parse(text)
    return [machine.effective(d, sid) for sid in d.states]


class Triggers:
    def __init__(self, agents, feed, decisions, root: Path, clock=time.time):
        self.agents = agents
        self.changes = feed
        self.decisions = decisions
        self.path = Path(root) / FILE
        self._clock = clock
        self._lock = asyncio.Lock()   # one check-then-start at a time: what is counted and held stays true until it has started
        self._task: asyncio.Task | None = None
        self._again = False
        self._load()

    # --- on disk ------------------------------------------------------------------------------
    def _issued(self) -> int:
        return self.changes.issued() if self.changes is not None else 0

    def _fresh(self) -> dict:
        return {"seen": self._issued(), "floor": {}, "paused": False, "paused_workflows": [], "waiting": [], "done": {}, "starts": {},
                "recent": [], "cards": {}}

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            fresh = self._fresh()
            if not isinstance(data, dict) or any(not isinstance(data.get(k), type(v)) for k, v in fresh.items()) \
                    or not all(isinstance(e, dict) and _ENTRY <= e.keys() and isinstance(e["next_try"], (int, float)) for e in data["waiting"]):
                raise ValueError("not the shape it was saved in")
            self.state = {k: data[k] for k in fresh}
            # A feed made anew counts from 1 again: what was seen then says nothing about it.
            self.state["seen"] = min(self.state["seen"], self._issued())
        except FileNotFoundError:
            self.state = self._fresh()
            self._save()
        except (OSError, ValueError, TypeError):
            # What was paused, queued or already started is lost with it: nothing may start on a guess.
            log.exception("the triggers' state can't be read: every trigger is paused, and what came before now starts nothing")
            self.state = self._fresh()
            self.state["paused"] = True
            self.state["floor"] = {"*": self._clock()}
            self._note(None, "paused", "the triggers' state couldn't be read, so they are all paused")
            self._save()

    def _save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            scratch = self.path.with_suffix(".tmp")
            fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self.state, f)
                f.flush()
                os.fsync(f.fileno())
            scratch.replace(self.path)
            return True
        except OSError:
            log.exception("the triggers' state wasn't saved")
            return False

    def _note(self, entry: dict | None, outcome: str, why: str | None = None, session: str | None = None) -> None:
        entry = entry or {}
        self.state["recent"] = [*self.state["recent"], {"at": self._clock(), "workflow": entry.get("workflow"), "event": entry.get("event"),
                                                        "repo": entry.get("repo"), "number": entry.get("number"), "outcome": outcome,
                                                        "session": session, "why": why}][-MAX_RECENT:]

    # --- pause ----------------------------------------------------------------------------------
    def paused(self, workflow: str) -> bool:
        return self.state["paused"] or workflow in self.state["paused_workflows"]

    async def pause(self, workflow, paused) -> dict:
        """FR-117. What happens while paused starts nothing later: unpausing draws a line at now."""
        if not isinstance(paused, bool) or (workflow is not None and not (isinstance(workflow, str) and _NAME_RE.fullmatch(workflow))):
            raise TriggerError("pause a workflow by its name, or all with none, as true or false")
        if not paused and (self.state["paused"] if workflow is None else workflow in self.state["paused_workflows"]):
            self.state["floor"][workflow or "*"] = self._clock()
        if workflow is None:
            self.state["paused"] = paused
        else:
            others = [w for w in self.state["paused_workflows"] if w != workflow]
            self.state["paused_workflows"] = sorted([*others, workflow]) if paused else others
        if not self._save():
            raise TriggerError("the pause couldn't be saved: it holds until the hub restarts")
        if not paused:
            self.kick()
        return await self.view()

    # --- who did it -------------------------------------------------------------------------------
    def _app_logins(self) -> set[str]:
        apps = getattr(self.agents, "apps", None)
        try:
            return {f"{e['slug']}[bot]" for e in apps.table().values()} if apps is not None else set()
        except Exception:  # noqa: BLE001: then none counts as inside
            log.warning("the hub's Apps can't be read")
            return set()

    def _inside(self, login, ours) -> bool | None:
        return True if login is not None and login in self._app_logins() else ours

    def _why_from_row(self, row: dict) -> list[str]:
        """FR-114 as far as the feed's facts say: unknown is never inside."""
        if row["kind"] == "run":
            return [] if row.get("ours") is True else [R_FORK if row.get("ours") is False else R_UNKNOWN]
        out = []
        author = self._inside(row.get("author"), row.get("ours"))
        if author is not True:
            out.append(R_OUTSIDE if author is False else R_UNKNOWN)
        if row.get("what") in _CAUSED:
            actor = self._inside(row.get("actor"), row.get("actor_ours"))
            if actor is not True:
                out.append(R_CAUSED if actor is False else R_UNKNOWN)
        return list(dict.fromkeys(out))

    # --- the sessions of a workflow -----------------------------------------------------------------
    def _records(self) -> dict[str, dict]:
        return dict(self.agents._records())

    def _workflow_of(self, name: str, record: dict) -> str | None:
        try:
            inst = self.agents.machines.peek(name)
        except machine.DefinitionError:
            inst = None
        except Exception:  # noqa: BLE001: the record still says
            inst = None
        if inst is not None:
            return inst.workflow
        action = self.agents.library.actions.get(record.get("config", {}).get("action"))
        return action.get("workflow") if action else None

    def _chain_runs(self, name: str, records: dict) -> set:
        """The workflows the session and those above it run: what one of them did is that workflow's doing (FR-115)."""
        return {self._workflow_of(n, records[n]) if n in records else None for n in self.agents.chain_of(name)}

    def _ended_at(self, name: str, record: dict, live: set[str]) -> float | None:
        """When the session stopped working, or None while it works. A one-state workflow's whose turn ended waits for a
        person's word alone, so it has stopped; one of more states may be waiting for checks, and has only in a final state."""
        directory = self.agents.sessions / name

        def written(marker: str) -> float | None:
            try:
                return (directory / marker).stat().st_mtime
            except OSError:
                return None

        if (ended := written(ENDED_FILE)) is not None:
            return ended
        try:
            inst = self.agents.machines.peek(name)
            one = inst is not None and len(inst.definition().states) == 1
            final = inst is not None and not one and inst.definition().states[inst.state].final
        except Exception:  # noqa: BLE001: can't tell, so it still works
            one, final = False, False
        if name in live:
            if final:
                return written(IDLE_FILE) or float(record.get("created") or 0)
            return written(IDLE_FILE) if one else None
        try:  # its terminal is gone and nothing says when: the last thing written about it
            return max(p.stat().st_mtime for p in (directory, *directory.iterdir()))
        except (OSError, ValueError):
            return self._clock()

    def _on_item(self, name: str, record: dict, kind: str, repo: str, number: int) -> bool:
        """Carries it, or might: a pull request not looked up yet counts."""
        if self.agents._carries(name, record, kind, repo, number) is not False:
            return True
        return record.get("object") == kind and any(str(c.get("repo")).lower() == repo.lower() and c.get("number") == number
                                                    for c in covers_of(record["config"]))

    async def _sessions_of(self, workflow: str, kind: str, repo: str, number: int) -> list[tuple[str, dict, float | None]]:
        records = self._records()
        mine = [n for n in records if workflow in self._chain_runs(n, records)]
        if kind == "pr" and mine:
            await self.agents.refresh_prs(mine)
        live = {s["name"] for s in await self.agents.shells.list()}
        return [(n, records[n], self._ended_at(n, records[n], live)) for n in mine]

    def _may_be_own(self, entry: dict, sessions: list) -> bool:
        """An ended session of the workflow that was at work when the event happened, and could have made such a change. A new
        item (opened) can be any of its sessions' doing, wherever they worked."""
        at, what = _epoch(entry.get("at")), entry.get("what")
        if at is None or entry["event"] == AGENT:
            return False
        for name, record, ended in sessions:
            if ended is None or at > ended + SLACK or at < float(record.get("created") or 0) - SLACK:
                continue
            if what != "opened" and not self._on_item(name, record, entry["kind"], entry["repo"], entry["number"]):
                continue
            action = self.agents.library.actions.get(record["config"].get("action"))
            try:
                grants = _grants(action["definition"])
            except (TypeError, KeyError, machine.DefinitionError):
                return True
            if any(_may_cause(g, what) for g in grants):
                return True
        return False

    async def _running(self) -> int:
        records = {n: r for n, r in self._records().items() if (r.get("origin") or {}).get("kind") == "trigger"}
        live = {s["name"] for s in await self.agents.shells.list()}
        return sum(self._ended_at(n, r, live) is None for n, r in records.items())

    # --- what matches -----------------------------------------------------------------------------
    def _matching(self, repo: str, event: str) -> list[dict]:
        out = []
        for t in self.agents.library.triggers(repo):
            only = [r.lower() for r in t["trigger"].repos]
            if event in t["trigger"].on and (not only or repo.lower() in only):
                out.append(t)
        return out

    def feed(self, rows: list[dict]) -> int:
        """Rows just stored, in the order stored (Feed.arrivals). What matches a trigger is queued; how many."""
        queued = 0
        now = self._clock()
        for row in rows:
            if row["id"] <= self.state["seen"]:
                continue
            self.state["seen"] = row["id"]
            try:
                queued += self._take(row, now)
            except Exception:  # noqa: BLE001: one row's loss, and the others still go
                log.exception("a change to %s#%s couldn't be matched to the triggers", row.get("repo"), row.get("number"))
        keep = {k: at for k, at in self.state["done"].items() if at > now - DONE_FOR}
        self.state["done"] = keep
        if not self._save():
            self.state["waiting"] = []  # what isn't on disk could start twice after a restart
            return 0
        if queued:
            self.kick()
        return queued

    def _take(self, row: dict, now: float) -> int:
        events = machine.events_of(row)
        at = _epoch(row.get("at"))
        if not events or at is None or at < now - feedlib.KEEP_SECONDS:
            return 0
        repo, kind, number = row["repo"], row["kind"], row["number"]
        queued, seen_workflows, records = 0, set(), None
        for event in events:
            for t in self._matching(repo, event):
                workflow, action, saved = t["workflow"], t["action"], t.get("saved_at")
                # A version with no time of saving was never confirmed by anyone, so no event is after it.
                if workflow in seen_workflows or action.get("object") != kind or saved is None or at <= saved:
                    continue
                if at <= max(self.state["floor"].get("*", 0), self.state["floor"].get(workflow, 0)):
                    continue
                seen_workflows.add(workflow)
                key = "|".join((workflow, kind, repo.lower(), str(number), row["what"], row["at"], row.get("new") or "", row.get("new_head") or ""))
                if key in self.state["done"]:
                    continue
                self.state["done"][key] = now
                entry = {"id": f"t-{secrets.token_hex(6)}", "workflow": workflow, "label": action.get("title") or workflow, "action": action["id"],
                         "place": t["place"], "event": event, "what": row["what"], "kind": kind, "repo": repo, "number": number,
                         "at": row["at"], "new": row.get("new"), "author": row.get("author"), "reasons": self._why_from_row(row),
                         "why": None, "tries": 0, "next_try": 0, "approved": False, "forced": False, "asked_by": None}
                if self.paused(workflow):
                    self._note(entry, "skipped", "triggers were paused")
                    continue
                records = self._records() if records is None else records
                own = row.get("own_by") or []
                chains = [self._chain_runs(s, records) for s in own]
                if any(workflow in c for c in chains):
                    self._note(entry, "skipped", "a session of this workflow did it")
                    continue
                if any(s not in records for s in own):
                    entry["reasons"].append(R_UNKNOWN)
                if row["what"] in _CAUSED and row.get("actor") in self._mine_logins(action):
                    self._note(entry, "skipped", "this workflow's own App did it")
                    continue
                queued += self._enqueue(entry)
        return queued

    def _mine_logins(self, action: dict) -> set:
        apps = getattr(self.agents, "apps", None)
        return {login for p in action.get("personas") or () if apps is not None and (login := apps.posts_as(p))}

    def _enqueue(self, entry: dict) -> int:
        """One entry per workflow, start and item: a newer event takes the older's place in line, and keeps every reason to ask
        the older had, so a member's event can't wash an outsider's."""
        for i, old in enumerate(self.state["waiting"]):
            if self._item(old) == self._item(entry) and not old["approved"] and not old["forced"]:
                self.state["waiting"][i] = {**entry, "id": old["id"], "reasons": list(dict.fromkeys([*old["reasons"], *entry["reasons"]]))}
                return 1
        if len(self.state["waiting"]) >= MAX_WAITING:
            self._note(entry, "dropped", f"{MAX_WAITING} already wait")
            return 0
        self.state["waiting"].append(entry)
        return 1

    @staticmethod
    def _item(entry: dict) -> str:
        return "|".join((entry["workflow"], entry["action"], entry["kind"], entry["repo"].lower(), str(entry["number"])))

    # --- the item, as GitHub has it now ---------------------------------------------------------------
    async def _look(self, kind: str, repo: str, number: int) -> dict | None:
        """{state, labels, author, inside, fork, head, conclusion}, or None if GitHub didn't say. Labels aren't in the feed."""
        path = {"issue": "issues", "pr": "pulls", "run": "actions/runs"}[kind]
        try:
            reply = await asyncio.wait_for(self.agents.gh.run(["api", f"repos/{ORG}/{repo}/{path}/{int(number)}"]), 30)
            got = json.loads(reply["stdout"]) if reply["code"] == 0 else None
            if not isinstance(got, dict):
                return None
            full = f"{ORG}/{repo}".lower()
            if kind == "run":
                head = (got.get("head_repository") or {}).get("full_name")
                actor = got.get("actor") or {}
                login = actor.get("login")
                inside = None
                if got.get("event") in _WRITERS_RUNS and (actor.get("type") != "Bot" or login in self._app_logins()):
                    inside = True
                return {"state": got["status"], "conclusion": got.get("conclusion"), "labels": set(), "author": login, "inside": inside,
                        "fork": None if not isinstance(head, str) else head.lower() != full}
            if kind == "issue" and "pull_request" in got:
                return None
            user = got.get("user") or {}
            association = got.get("author_association")
            inside = self._inside(user.get("login"), None if not isinstance(association, str) else association in _INSIDE)
            fork = False
            if kind == "pr":
                head = ((got.get("head") or {}).get("repo") or {}).get("full_name")
                fork = None if not isinstance(head, str) else head.lower() != full
            state = "MERGED" if got.get("merged") is True else {"open": "OPEN", "closed": "CLOSED"}[got["state"]]
            return {"state": state, "labels": {x["name"] for x in got["labels"]}, "author": user.get("login"), "inside": inside, "fork": fork}
        except Exception:  # noqa: BLE001: not told, so not sure of anything
            log.info("%s#%s couldn't be read", repo, number)
            return None

    def _no_longer(self, entry: dict, trigger, look: dict) -> str | None:
        """Why the item no longer fits the trigger (FR-116), or None."""
        event, kind = entry["event"], entry["kind"]
        if kind == "run":
            if event != AGENT and (look["state"] != "completed" or look["conclusion"] != entry.get("new")):
                return "the run changed"
        elif event in _CLOSED:
            if look["state"] not in _CLOSED[event]:
                return "it was opened again"
        elif look["state"] != "OPEN":
            return "it was closed or merged"
        if trigger is not None and trigger.labels and not set(trigger.labels) & look["labels"]:
            return "it has none of the trigger's labels"
        if event in _EXPECT and self.changes is not None:
            field, value = _EXPECT[event]
            if self.changes.latest(kind, entry["repo"], entry["number"]).get(field) != value:
                return f"its {field} changed"
        return None

    def _current(self, entry: dict) -> dict | None:
        """The trigger in force now that the entry came through, or None."""
        return next((t for t in self._matching(entry["repo"], entry["event"])
                     if t["workflow"] == entry["workflow"] and t["action"]["id"] == entry["action"]), None)

    def _open_card(self, key: str) -> dict | None:
        record = self.decisions._get_or_none(self.state["cards"].get(key))
        return record if record is not None and self.decisions.current_state(record) == "requested" else None

    def _asks_because(self, entry: dict, action: dict, look: dict) -> list[str]:
        card = self._open_card(self._item(entry))  # what already waits for a yes is not started past it by a later event
        reasons = [*(card["scope"]["reasons"] if card else ()), *entry["reasons"]]
        if look["fork"] is not False:
            reasons.append(R_FORK if look["fork"] else R_UNKNOWN)
        if look["inside"] is not True:
            reasons.append(R_UNKNOWN if look["inside"] is None else R_OUTSIDE)
        if self._full(action):
            reasons.append(R_FULL)
        since = self._clock() - DAY
        if len([t for t in self.state["starts"].get(self._item(entry), []) if t > since]) >= MAX_PER_DAY:
            reasons.append(R_MANY)
        if sum(t > since for times in self.state["starts"].values() for t in times) >= MAX_ALL_PER_DAY:
            reasons.append(R_ALL)
        return list(dict.fromkeys(reasons))

    @staticmethod
    def _full(action: dict) -> bool:
        try:
            return action["grant"].access == "full" or any(g.access == "full" for g in _grants(action["definition"]))
        except (KeyError, AttributeError, TypeError, machine.DefinitionError):
            return True

    # --- the queue ----------------------------------------------------------------------------------------
    def kick(self) -> None:
        """Looks at the queue soon. With no loop running, the tick does."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._drain_until_quiet())
        else:
            self._again = True

    async def _drain_until_quiet(self) -> None:
        self._again = True
        while self._again:
            self._again = False
            try:
                await self.drain()
            except Exception:  # noqa: BLE001: the next tick may go better
                log.exception("the triggers' queue wasn't looked at")

    def session_ended(self, name: str) -> None:
        self.kick()

    async def tick(self) -> None:
        await self.drain()

    async def drain(self) -> None:
        """Every waiting entry, in order: dropped, turned into a card, started, or left to wait."""
        async with self._lock:
            for queued in [e["id"] for e in self.state["waiting"]]:
                entry = next((e for e in self.state["waiting"] if e["id"] == queued), None)
                if entry is None or entry["next_try"] > self._clock():
                    continue
                try:
                    await self._consider(entry)
                except Exception:  # noqa: BLE001: it goes, rather than being tried for ever or started half checked
                    log.exception("%s on %s#%s", entry["workflow"], entry["repo"], entry["number"])
                    self._drop(entry, "failed", "it couldn't be checked: see the hub's log")

    def _replace(self, entry: dict, **changes) -> dict:
        new = {**entry, **changes}
        self.state["waiting"] = [new if e["id"] == entry["id"] else e for e in self.state["waiting"]]
        self._save()
        return new

    def _remove(self, entry: dict) -> None:
        self.state["waiting"] = [e for e in self.state["waiting"] if e["id"] != entry["id"]]

    def _drop(self, entry: dict, outcome: str, why: str) -> None:
        self._remove(entry)
        self._note(entry, outcome, why)
        self._save()

    async def _consider(self, entry: dict) -> None:
        pressed, yes = entry["forced"], entry["approved"]  # the maintainer's press, or their yes on its card
        if not pressed and not yes and self.paused(entry["workflow"]):
            return
        current = self._current(entry)
        if current is None:
            return self._drop(entry, "dropped", "the workflow has no such trigger any more")
        action = current["action"]
        sessions = []
        if not pressed:
            sessions = await self._sessions_of(entry["workflow"], entry["kind"], entry["repo"], entry["number"])
            running = await self._running()
            if self._moved(entry):
                return
            busy = next((n for n, record, ended in sessions
                         if ended is None and self._on_item(n, record, entry["kind"], entry["repo"], entry["number"])), None)
            if busy:
                return self._wait(entry, f"waits for {busy}, a session of this workflow, to end")
            # Before GitHub is asked, so a full queue costs none of its rate limit. One with a reason to ask needs no room.
            if (yes or not entry["reasons"]) and running >= MAX_RUNNING:
                return self._wait(entry, f"waits: {MAX_RUNNING} triggered sessions run at once")
        look = await self._look(entry["kind"], entry["repo"], entry["number"])
        if self._moved(entry):
            return
        if look is None:
            if entry["tries"] + 1 >= MAX_TRIES:
                return self._drop(entry, "dropped", "GitHub didn't say what the item is")
            self._replace(entry, tries=entry["tries"] + 1, next_try=self._clock() + RETRY, why="waits: GitHub didn't say what the item is")
            return
        if not pressed and (why := self._no_longer(entry, current["trigger"], look)):
            return self._drop(entry, "dropped", why)
        if yes and self._full(action) and R_FULL not in entry["reasons"]:  # the card they said yes to didn't say this
            yes = False
            entry = self._replace(entry, approved=False)
        if not pressed and not yes:
            reasons = self._asks_because(entry, action, look)
            if self._may_be_own(entry, sessions):
                reasons = list(dict.fromkeys([*reasons, R_OWN]))
            if reasons:
                self._remove(entry)
                self._card(entry, reasons, look)
                self._save()
                return
            if self.paused(entry["workflow"]):  # paused while GitHub was asked
                return
        await self._start(entry, action)

    def _moved(self, entry: dict) -> bool:
        """Whether a newer event, or the maintainer, changed or took the entry while something was awaited. What was read for
        the old one says nothing about the new: it is looked at again from the start."""
        if any(e is entry for e in self.state["waiting"]):
            return False
        self._again = True
        return True

    def _wait(self, entry: dict, why: str) -> None:
        if entry.get("why") != why:
            self._replace(entry, why=why)

    async def _start(self, entry: dict, action: dict) -> None:
        """Off the queue and counted on disk first: a crash from here on loses this start, and never repeats it."""
        key, since = self._item(entry), self._clock() - DAY
        self._remove(entry)
        self.state["starts"] = {k: kept for k, v in self.state["starts"].items() if (kept := [t for t in v if t > since])}
        self.state["starts"].setdefault(key, []).append(self._clock())
        if not self._save():
            return self._note(entry, "failed", "the hub couldn't save what it starts, so it started nothing")
        origin = {"kind": "trigger", "workflow": entry["workflow"], "event": entry["event"], "repo": entry["repo"],
                  "number": entry["number"], "place": entry["place"]}
        by = entry.get("asked_by")
        try:
            if action.get("plan", True):
                planned = await self.agents.plan(action["id"], entry["repo"], entry["number"])
                if not entry["forced"] and not entry["approved"] and self.paused(entry["workflow"]):  # paused while the planner ran
                    self._note(entry, "skipped", "triggers were paused")
                    self._save()
                    return
                config = planned["config"]
            else:
                config = self.agents.defaults(action["id"], entry["repo"], entry["number"])
            started = await self.agents.start(config, started_by=by, origin=origin)
        except AgentError as e:
            self._note(entry, "refused", str(e))
        except Exception:  # noqa: BLE001
            log.exception("%s on %s#%s didn't start", entry["workflow"], entry["repo"], entry["number"])
            self._note(entry, "failed", "it didn't start: see the hub's log")
        else:
            self._note(entry, "started", "it already ran" if started.get("existing") else None, started.get("name"))
        self._save()

    # --- asking -------------------------------------------------------------------------------------
    def _card(self, entry: dict, reasons: list[str], look: dict) -> str | None:
        """One open card per trigger and item: a newer event changes what it says."""
        key = self._item(entry)
        record = self._open_card(key)
        if record is not None:
            reasons = list(dict.fromkeys([*record["scope"]["reasons"], *reasons]))
        event = _EVENT_WORDS.get(entry["event"], entry["event"])
        author = entry.get("author") or look.get("author")
        whose = f"by {author}" if author else "author unknown"
        version = self._version(entry)
        scope = {"type": decisionslib.TRIGGER, "workflow": entry["workflow"], "label": entry["label"], "event": entry["event"],
                 "repo": entry["repo"], "number": entry["number"], "kind": entry["kind"], "action": entry["action"], "place": entry["place"],
                 "what": entry["what"], "at": entry["at"], "new": entry["new"], "author": author, "version": version,
                 "asked_by": entry.get("asked_by"), "reasons": reasons,
                 "says": f"Start {entry['label']} ({entry['workflow']}) on {entry['repo']}#{entry['number']}, {whose}, after {event}? "
                         f"It asks because {'; '.join(reasons)}."}
        why = "A trigger doesn't start this by itself."
        if record is not None:
            self.decisions.update_trigger(record, scope)
            self._note(entry, "asks", "the card was updated")
            return record["id"]
        self.state["cards"] = {k: v for k, v in self.state["cards"].items() if self._open_card(k)}
        if len(self.state["cards"]) >= MAX_CARDS:
            self._note(entry, "dropped", f"{MAX_CARDS} cards already wait for you")
            return None
        record = self.decisions.trigger_request(scope, why)
        self.state["cards"][key] = record["id"]
        self._note(entry, "asks", "; ".join(reasons))
        return record["id"]

    def _version(self, entry: dict):
        current = self._current(entry)
        return current.get("version") if current else None

    async def answer(self, decision_id, approve: bool, words: str | None = None) -> dict:
        """The maintainer's yes or no on a card. Yes puts it in the queue as approved, so it starts under the same rules."""
        record = self.decisions._get(decision_id)
        if record["kind"] != decisionslib.TRIGGER or self.decisions.current_state(record) != "requested":
            raise decisionslib.DecisionError("that isn't waiting for an answer any more")
        scope = record["scope"]
        record = self.decisions.settle(decision_id, approve, "you said yes" if approve else "you said no", words)
        entry = {"id": f"t-{secrets.token_hex(6)}", "workflow": scope["workflow"], "label": scope["label"], "action": scope["action"],
                 "place": scope["place"], "event": scope["event"], "what": scope["what"], "kind": scope["kind"], "repo": scope["repo"],
                 "number": scope["number"], "at": scope["at"], "new": scope["new"], "author": scope["author"], "reasons": scope["reasons"],
                 "why": None, "tries": 0, "next_try": 0, "approved": True, "forced": False, "asked_by": scope.get("asked_by")}
        self.state["cards"].pop(self._item(entry), None)
        if approve:
            self.state["waiting"].append(entry)
        else:
            self._note(entry, "dropped", "you said no")
        self._save()
        if approve:
            await self.drain()
        return record

    async def press(self, entry_id) -> dict:
        """trigger.start: the maintainer starts what waits, now, whatever it waits for; the rules of a press still hold."""
        entry = next((e for e in self.state["waiting"] if e["id"] == entry_id), None)
        if entry is None:
            raise TriggerError("that isn't waiting any more")
        self._replace(entry, forced=True, next_try=0, tries=0)
        await self.drain()
        return await self.view()

    async def drop(self, entry_id) -> dict:
        entry = next((e for e in self.state["waiting"] if e["id"] == entry_id), None)
        if entry is None:
            raise TriggerError("that isn't waiting any more")
        self._drop(entry, "dropped", "you dropped it")
        return await self.view()

    async def asked(self, session: str, workflow, repo, number) -> dict:
        """FR-118: a session starts a workflow that lets an agent ask. By itself only within its own grant and where FR-114
        holds nothing back; otherwise the maintainer is asked."""
        if not (isinstance(workflow, str) and _NAME_RE.fullmatch(workflow)):
            raise TriggerError("name the workflow")
        if not (isinstance(repo, str) and _REPO_RE.fullmatch(repo)) or ".." in repo:
            raise TriggerError("name one of the organization's repositories")
        if not isinstance(number, int) or isinstance(number, bool) or not 0 < number <= feedlib.MAX_NUMBER:
            raise TriggerError("name the issue, pull request or run by its number")
        found = [t for t in self._matching(repo, AGENT) if t["workflow"] == workflow]
        if not found:
            raise TriggerError(f"{workflow} doesn't let an agent start it on {repo}")
        if self.paused(workflow):
            raise TriggerError("its triggers are paused")
        records = self._records()
        if workflow in self._chain_runs(session, records):
            raise TriggerError("a workflow doesn't start itself, from its own session or one under it")
        look, chosen = None, None
        for t in found:
            kind = t["action"]["object"]
            if kind in ("issue", "pr", "run") and (look := await self._look(kind, repo, number)) is not None:
                chosen = t
                break
        if chosen is None:
            raise TriggerError(f"{repo}#{number} isn't an item {workflow} starts on, or GitHub didn't say")
        action = chosen["action"]
        entry = {"id": f"t-{secrets.token_hex(6)}", "workflow": workflow, "label": action.get("title") or workflow, "action": action["id"],
                 "place": chosen["place"], "event": AGENT, "what": AGENT, "kind": action["object"], "repo": repo, "number": number,
                 "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock())), "new": None, "author": look["author"],
                 "reasons": [], "why": None, "tries": 0, "next_try": 0, "approved": False, "forced": False, "asked_by": session}
        if (why := self._no_longer(entry, chosen["trigger"], look)):
            raise TriggerError(f"{repo}#{number}: {why}")
        try:
            holds = self.agents.in_force_grant(session)
            over = any(machine.beyond(g, holds) for g in _grants(action["definition"]))
        except Exception:  # noqa: BLE001: can't tell, so it asks
            log.exception("%s: its grant couldn't be worked out", session)
            over = True
        if over:
            entry["reasons"].append(R_GRANT)
        # Nothing is awaited from here, so the queue's lock, which a planner's run can hold for minutes, isn't needed.
        reasons = self._asks_because(entry, action, look)
        if reasons:
            card = self._card(entry, reasons, look)
            self._save()
            if card is None:
                raise TriggerError("too many cards wait for the maintainer already")
            return {"started": False, "waits": True, "card": card,
                    "words": f"It waits for the maintainer's yes on card {card}: {'; '.join(reasons)}."}
        if not self._enqueue(entry) or not self._save():
            raise TriggerError("it couldn't be queued")
        self.kick()
        return {"started": False, "queued": True, "words": f"{workflow} is queued on {repo}#{number} and starts when there's room for it."}

    # --- the page -------------------------------------------------------------------------------------
    async def view(self) -> dict:
        keys = ("id", "workflow", "label", "event", "repo", "number", "at", "why")
        return {"paused": self.state["paused"], "paused_workflows": list(self.state["paused_workflows"]), "running": await self._running(),
                "limit": MAX_RUNNING, "waiting": [{k: e.get(k) for k in keys} for e in self.state["waiting"]],
                "recent": self.state["recent"][::-1]}
