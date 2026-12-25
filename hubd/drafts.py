# SPDX-License-Identifier: GPL-2.0-or-later
"""Workflow drafts: what a Workflow author makes in the workflow-change workflow (spec 012, FR-062).

- **A new workflow** (FR-126): a draft may name one there isn't yet. It starts from no version (v0), with nothing to diff
  against, and approving its card creates it.
- **A draft is no version.** `draft_workflow` checks a text as a save would (the definition's checks and the library's own,
  as `workflow.check` does), diffs it against the version it starts from, replays it over a past session when one is named,
  and keeps it in hubd's state folder under the conversation that made it. It saves nothing and makes no decision: the tool
  server has no op that saves or proposes, and `workflow.save` and `workflow.propose` stay behind the login.
- **A replay is part of the checks.** When sessions ran on the workflow, a draft is replayed over one: the one named, else
  the newest. A replay that can't be run fails the draft; what it found goes on the proposal card.
- **Facts.** The newest draft's `draft.ok` (it passes), `draft.sensitive` (it grants a sensitive item or full access, so a
  code reviewer reads it first) and `draft.reviewed` (it went to that reviewer already, so a re-review needs a new draft),
  and `drafts.failed`: the failed drafts since the last that passed, a refused call among them, in the current round of
  the state the session is in, so a round of asking starts again at none.
- **The hub proposes.** The action names its states (`drafting` in the action file, checked on load). When the session
  enters the `propose` one, the hub puts its newest passing draft in Needs you as a `workflow.change` card through the
  editor's own proposal (`Workflows._propose`), with the session named as who proposed it and the draft's note shown as the
  session's words; a sensitive draft only with the reviewer's pass on that very draft. The author never calls it. A draft
  made from a version that is no longer the newest isn't proposed: the session goes back to drafting, told why.
- **Reading.** `read_workflow` gives a workflow's text as it runs, its versions and the sessions that ran on it, for a
  replay; `read_draft` the session's newest draft, or for a managed session its owner's. Both give long texts in parts
  (PART_CHARS): an agent's client cuts a long answer in the middle, and what it cut was once rebuilt from memory (FR-141).
- **Edits.** A change to a workflow is drafted as edits, so what they don't name stays as it was, to the letter (FR-142). A
  whole text for a workflow there is already is taken only from a conversation that was given every part of it.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import asyncio
import hashlib
import time
from pathlib import Path

from . import machinestore
from .instances import MachineError

log = logging.getLogger("hubd.drafts")

PART_CHARS = 12_000  # of a text in one answer: well under what the agents' clients pass on whole
MAX_EDITS = 60
MAX_PAST = 20        # past sessions named for a replay, the newest
KEPT = 20            # drafts kept per conversation, the newest
OPS = ("wfdraft.make", "wfdraft.read", "wfdraft.workflow")
TOOLS = {"wfdraft.make": "draft_workflow", "wfdraft.read": "read_draft", "wfdraft.workflow": "read_workflow"}


def _more(part: int, parts: int) -> dict:
    return {"next": f"This is part {part} of {parts}. Read part {part + 1} too: the rest isn't here."} if part < parts else {}


class DraftError(Exception):
    """A request about a draft that can't be done; the message goes back to the caller."""


def parts_of(text: str) -> list[str]:
    """A text in parts of whole lines, none longer than PART_CHARS unless one line is: joined, they are the text."""
    out, now = [], ""
    for line in text.splitlines(keepends=True):
        if now and len(now) + len(line) > PART_CHARS:
            out.append(now)
            now = ""
        now += line
    return [*out, now] if now or not out else out


def part_of(text: str, part) -> tuple[str, int, int]:
    """One part of a text, its number and how many there are."""
    parts, part = parts_of(text), 1 if part is None else part
    if type(part) is not int or not 1 <= part <= len(parts):
        raise DraftError(f"part is a number from 1 to {len(parts)}")
    return parts[part - 1], part, len(parts)


def edited(text: str, edits) -> str:
    """A text with edits made in order: each replaces words that stand in it exactly once."""
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise DraftError(f"edits is a list of 1 to {MAX_EDITS}, each {{old, new}}")
    for n, e in enumerate(edits, 1):
        if not isinstance(e, dict) or set(e) != {"old", "new"} or not all(isinstance(v, str) for v in e.values()) or not e["old"]:
            raise DraftError(f"edit {n} is {{old, new}}: the exact words to replace, and what takes their place")
        if (found := text.count(e["old"])) != 1:
            raise DraftError(f"edit {n}: its old words are in the text {found} times, not once. " + (
                "Take more lines around them." if found else "Copy them from read_workflow (or read_draft, for an edit on your draft)."))
        text = text.replace(e["old"], e["new"])
        if len(text) > machinestore.MAX_TEXT:
            raise DraftError("the definition is at most 128 KiB")
    return text


class Drafts:
    def __init__(self, agents, workflows, runner=None):
        self.agents = agents
        self.workflows = workflows  # machinestore.Workflows, whose checks, diff, replay and proposal these are
        workflows.drafts = self
        self.root = Path(agents.sessions).parent / "workflow-drafts"
        self.machines = agents.machines
        self.machines.on_move(self.on_move)
        self._tasks: set[asyncio.Task] = set()
        self._given: dict[tuple, set[int]] = {}  # (conversation, workflow, scope, digest of its text) -> the parts it was given
        if runner is not None:
            before = runner.more_facts

            def more(name, record):
                return {**(before(name, record) if before else {}), **self.facts(name, record)}
            runner.more_facts = more

    # --- the store ---------------------------------------------------------------------------
    def _file(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not session_id.replace("-", "").isalnum() or len(session_id) > 64:
            raise DraftError("not a conversation")
        return self.root / f"{session_id}.json"

    def drafts(self, session_id) -> list[dict]:
        try:
            rows = json.loads(self._file(session_id).read_text())
        except (OSError, ValueError, DraftError):
            return []
        return rows if isinstance(rows, list) else []

    def _keep(self, session_id: str, draft: dict) -> None:
        self._write(session_id, [*self.drafts(session_id), draft][-KEPT:])

    def _write(self, session_id: str, rows: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self._file(session_id).with_suffix(f".{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(rows))
        os.replace(tmp, self._file(session_id))

    # --- the tools ---------------------------------------------------------------------------
    def make(self, scope: dict, name, wscope, text, note, session=None, edits=None, on=None) -> dict:
        """draft_workflow: check, diff and replay a text, and keep it as the conversation's newest draft. A call refused before
        the checks is kept too, as a failed draft, so refusals count toward the failures in a row."""
        try:
            return self._make(scope, name, wscope, text, note, session, edits, on)
        except DraftError as e:
            state, round_ = self._where(scope.get("session"))
            try:
                self._keep(scope.get("instance"), {"id": f"wd-{secrets.token_hex(6)}", "at": time.time(), "by": scope.get("session"),
                                                   "refused": True, "ok": False, "sensitive": False, "problems": [{"kind": "problem", "where": "call", "text": str(e)}],
                                                   "state": state, "round": round_})
            except DraftError:
                pass
            raise

    def _whole(self, sid, name: str, wscope: str, base: int, before: str | None, text, edits, on) -> str:
        """The draft's whole text: the edits made on the version or on the conversation's newest draft of it, or the text given."""
        if (text is None) == (edits is None):
            raise DraftError("give edits, or for a new workflow its whole text: one of the two")
        if edits is not None:
            if on not in (None, "version", "draft"):
                raise DraftError("on is version (the workflow as it is) or draft (your newest draft of it)")
            if on == "draft":
                rows = [r for r in self.drafts(sid) if not r.get("refused")]
                if not rows or (rows[-1]["workflow"], rows[-1]["scope"], rows[-1]["base_version"]) != (name, wscope, base):
                    raise DraftError("you have no draft of this workflow's newest version to edit: leave `on` out")
                return edited(rows[-1]["text"], edits)
            if before is None:
                raise DraftError("there is no such workflow to edit: give a new one's whole text")
            return edited(before, edits)
        if not isinstance(text, str) or len(text) > machinestore.MAX_TEXT:
            raise DraftError("text is the whole definition, at most 128 KiB")
        if before is not None:
            missing = set(range(1, len(parts_of(before)) + 1)) - self._given.get(self._seen_key(sid, name, wscope, before), set())
            if missing:
                raise DraftError("this workflow exists, so draft the change as edits: what they don't name stays as it is. A whole text "
                                 f"is only taken once you have read all of it with read_workflow (not yet: part {', '.join(map(str, sorted(missing)))})")
        return text

    @staticmethod
    def _seen_key(sid, name: str, wscope: str, text: str) -> tuple:
        return sid, name, wscope, hashlib.sha256(text.encode()).hexdigest()

    def _make(self, scope: dict, name, wscope, text, note, session=None, edits=None, on=None) -> dict:
        who, sid = scope.get("session"), scope.get("instance")
        if not isinstance(note, str) or not note.strip() or len(note) > machinestore.MAX_NOTE:
            raise DraftError("say what the draft changes and why, in at most 2000 characters")
        wscope = wscope or machinestore.ORG
        try:
            new = not self.workflows.store.has(machinestore._name(name))
            name = self.workflows._editable(name)
            repo = machinestore.repo_of(wscope)
            if new and repo is not None:
                raise machinestore.StoreError("a new workflow is the organisation's: scope is org")
            base = self.workflows.store.latest_number(name, wscope)
            before = None if new else self.workflows._from_text(name, wscope, base)
            text = self._whole(sid, name, wscope, base, before, text, edits, on)
            found = self.workflows._checked(name, wscope, text)
        except machinestore.StoreError as e:
            raise DraftError(str(e)) from None
        problems = machinestore.problems_of(found["findings"])
        if before == text:
            problems = [*problems, {"kind": "problem", "where": "text", "text": "it's the same as the version it starts from"}]
        changed = machinestore.diff(before, text, machinestore._file_starts(self.workflows.library, name))
        marks = machinestore.sensitive_marks(before if new else self.workflows._in_force(name, wscope), found["findings"], text,
                                             machinestore._file_starts(self.workflows.library, name), repo)
        replay = None
        if session is None:  # FR-062: replayed over the newest session that ran on it, when there is one
            past = self.workflows._sessions(name)
            session = past[0].get("session_id") if past else None
        if session is not None:
            try:
                replay = self.workflows._replay({"name": name, "text": text, "session": session}, None)
                replay = {k: replay[k] for k in ("session", "differs", "cant_tell", "first_difference", "end", "logged_end", "unknown_facts")}
            except machinestore.StoreError as e:
                replay = {"error": str(e)}
                problems = [*problems, {"kind": "problem", "where": "replay", "text": f"the replay couldn't run: {e}"}]
        state, round_ = self._where(who)
        draft = {"id": f"wd-{secrets.token_hex(6)}", "at": time.time(), "by": who, "workflow": name, "scope": wscope, "base_version": base, "new": new,
                 "text": text, "note": note.strip(), "ok": not problems, "problems": problems[:20], "sensitive": bool(marks),
                 "marks": marks, "stat": changed["stat"], "replay": replay, "replay_session": session, "state": state, "round": round_}
        self._keep(sid, draft)
        failed = self._failed(self.drafts(sid), state, round_)
        # `passes`, not `ok`: the op's own `ok` says whether the call worked, and a failing draft is a call that worked
        return {"id": draft["id"], "passes": draft["ok"], "problems": draft["problems"], "sensitive": [m["text"] for m in marks],
                "stat": changed["stat"], "starts": [r for r in changed["starts"] or () if r["kind"] != "same"],
                "replay": replay, "failed_in_a_row": failed, "saved": False,
                "next": ("It passes. Ask to move on: to review, as it grants a sensitive item." if draft["ok"] and marks else
                         "It passes. Ask to move on to propose." if draft["ok"] else "Fix what the checks found and draft again.")}

    def read(self, scope: dict, what=None, part=None) -> dict:
        """read_draft: the conversation's newest draft, or for a managed session its owner's (a reviewer reads what it reviews):
        its diff against the version it starts from, or its text, a part at a time."""
        name, sid = scope.get("session"), scope.get("instance")
        owner = self.agents.owner_record(name) if isinstance(name, str) else None
        if owner:
            sid = owner.get("session_id")
        rows = [r for r in self.drafts(sid) if not r.get("refused")]
        if not rows:
            raise DraftError("there is no draft yet")
        d = rows[-1]
        try:
            base = self.workflows._from_text(d["workflow"], d["scope"], d["base_version"])
        except machinestore.StoreError:
            base = None
        if what not in (None, "diff", "text"):
            raise DraftError("what is diff (what changes) or text (the whole draft)")
        what = what or ("diff" if base is not None else "text")
        if what == "diff":
            sign = {"add": "+", "del": "-", "ctx": " "}
            whole = "\n".join(sign.get(x["kind"], "") + x["text"] for x in machinestore.diff(base, d["text"])["text"])
        else:
            whole = d["text"]
        piece, part, parts = part_of(whole, part)
        about = ("id", "workflow", "scope", "base_version", "note", "problems", "sensitive", "marks", "stat", "replay") if part == 1 else ("id",)
        return {k: d[k] for k in about} | {"passes": d["ok"], what: piece, "part": part, "parts": parts} | _more(part, parts)

    def read_workflow(self, name, wscope=None, part=None, sid=None) -> dict:
        """read_workflow: a workflow's text as it runs for a scope, a part at a time, and with the first its versions and the
        sessions that ran on it. Which parts a conversation (`sid`) was given is kept, for a draft of a whole text."""
        try:
            got = self.workflows._get({"name": name, "scope": wscope or machinestore.ORG}, None)
        except machinestore.StoreError as e:
            raise DraftError(str(e)) from None
        piece, part, parts = part_of(got["text"], part)
        self._given.setdefault(self._seen_key(sid, got["name"], got["scope"], got["text"]), set()).add(part)
        out = {k: got[k] for k in ("name", "scope", "shown", "latest")} | {"text": piece, "part": part, "parts": parts} | _more(part, parts)
        return out if part > 1 else out | {k: got[k] for k in ("in_use", "versions", "findings")} | {
            "sessions": [{"session": s.get("session_id"), "name": s.get("name"), "versions": s.get("versions")} for s in got["sessions"][:MAX_PAST]]}

    # --- facts -------------------------------------------------------------------------------
    def _where(self, name) -> tuple[str | None, int]:
        try:
            inst = self.machines.peek(name) if isinstance(name, str) else None
        except MachineError:
            inst = None
        if inst is None:
            return None, 0
        return inst.state, int(inst.counters["rounds"].get(inst.state, 0))

    @staticmethod
    def _failed(rows: list[dict], state, round_) -> int:
        count = 0
        for d in reversed(rows):
            if d.get("state") != state or d.get("round") != round_ or d.get("ok"):
                break
            count += 1
        return count

    def facts(self, name: str, record: dict) -> dict:
        rows = self.drafts(record.get("session_id"))
        if not rows:
            return {}
        state, round_ = self._where(name)
        return {"draft.ok": bool(rows[-1]["ok"]), "draft.sensitive": bool(rows[-1]["sensitive"]),
                "draft.reviewed": bool(rows[-1].get("reviewed")), "drafts.failed": self._failed(rows, state, round_)}

    # --- the hub proposes --------------------------------------------------------------------
    def _drafting(self, record: dict) -> dict | None:
        action = self.agents.library.actions.get((record.get("config") or {}).get("action"))
        got = (action or {}).get("drafting")
        return got if isinstance(got, dict) else None

    def on_move(self, name: str, result: dict) -> None:
        if not result.get("moved"):
            return
        try:
            record = json.loads((self.agents.sessions / name / "session.json").read_text())
        except (OSError, ValueError):
            return
        drafting = self._drafting(record)
        if drafting is None:
            return
        if result.get("to") == drafting["review"]:
            self._mark_reviewed(record)
        elif result.get("to") == drafting["propose"]:
            self._spawn(self._propose_or_back(name, record, drafting))

    def _mark_reviewed(self, record: dict) -> None:
        """The draft the reviewer reads is the newest when review is entered; the author can't draft while it reads."""
        rows = self.drafts(record.get("session_id"))
        if rows:
            rows[-1]["reviewed"] = True
            self._write(record["session_id"], rows)

    async def _propose_or_back(self, name: str, record: dict, drafting: dict) -> None:
        try:
            self.propose(name, record, drafting)
            return
        except (DraftError, machinestore.StoreError) as e:
            why = str(e)
        log.info("%s: its draft wasn't proposed: %s", name, why)
        rows = self.drafts(record.get("session_id"))
        if rows and rows[-1].get("ok"):  # it no longer passes: the next proposal is of a new draft
            rows[-1]["ok"] = False
            rows[-1]["problems"] = [*rows[-1].get("problems", []), {"kind": "problem", "where": "proposal", "text": why}]
            self._write(record["session_id"], rows)
        self.agents.tell(name, f"[From the hub] Your draft wasn't proposed: {why}. You are back to drafting: draft again.")
        try:
            self.machines.move(name, drafting["draft"], "machine")
        except MachineError as e:
            log.warning("%s: it couldn't go back to drafting: %s", name, e)

    def propose(self, name: str, record: dict, drafting: dict | None = None) -> dict:
        """The newest draft, if it passes and starts from the newest version, as a workflow.change card. A sensitive one only
        after the reviewer passed that very draft."""
        drafting = drafting or self._drafting(record) or {}
        rows = self.drafts(record.get("session_id"))
        if not rows or not rows[-1]["ok"]:
            raise DraftError("the newest draft doesn't pass the checks")
        d = rows[-1]
        latest = self.workflows.store.latest_number(d["workflow"], d["scope"])
        if d.get("new") and self.workflows.store.has(d["workflow"]):
            raise DraftError(f"there is a workflow {d['workflow']} now, which it was drafted without")
        if latest != d["base_version"]:
            raise DraftError(f"it was drafted from v{d['base_version']}, and v{latest} was saved since")
        if d["sensitive"]:
            try:
                inst = self.machines.peek(name)
            except MachineError:
                inst = None
            verdict = (inst.managed.get(drafting.get("reviewer", "")) or {}).get("returns", {}).get("verdict") if inst is not None else None
            if not (d.get("reviewed") and verdict == "pass"):
                raise DraftError("it grants a sensitive item and no reviewer passed this draft")
        req = {"name": d["workflow"], "scope": d["scope"], "text": d["text"], "note": d["note"]}
        if d.get("replay_session"):
            req["session"] = d["replay_session"]
        return self.workflows._propose(req, name)

    def _spawn(self, coroutine) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coroutine.close()
            return
        task = loop.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)  # a finished task leaves the set in its done callback, which runs only once the loop turns
