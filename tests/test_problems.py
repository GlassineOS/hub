# SPDX-License-Identifier: GPL-2.0-or-later
"""Problem reports (spec 010 FR-009 to FR-015): a real Agents, decision store and Hubd; the terminal and GitHub are fakes."""
import asyncio
import json
import shutil
import stat
import time
from pathlib import Path

import pytest

from hubd import agents as agents_module
from hubd import auth, decisions, grant_hook, problems as problemslib
from hubd.agents import ENDED_FILE, IDLE_FILE, OUTCOMES_FILE, Agents, Library
from hubd.decisions import Decisions
from hubd.server import Hubd
from test_managed import FakeShells

REPO = Path(__file__).resolve().parents[1]


class Gh:
    """GitHub's answer for whether a repository is public: boot is, secret isn't."""

    def available(self):
        return True

    async def run(self, argv, stdin=None, timeout=None, token=None):
        private = {"repos/GlassineOS/boot": False, "repos/GlassineOS/secret": True}.get(argv[1]) if argv[0] == "api" else None
        if private is None:
            return {"code": 1, "stdout": "", "stderr": "no"}
        return {"code": 0, "stdout": json.dumps({"private": private}), "stderr": ""}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(agents_module, "SANDBOX_TOOLS", ())
    root = tmp_path / "agents"
    shutil.copytree(REPO / "agents", root)
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    return World(tmp_path, root, claude)


class World:
    def __init__(self, tmp_path, root, claude):
        self.tmp, self.shells, self.gh = tmp_path, FakeShells(), Gh()
        self.a = Agents(Library(root), self.shells, tmp_path / "state", gh=self.gh, claude=str(claude), mcp_url="u",
                        agent_token="shared", workspace=tmp_path / "ws", socket=tmp_path / "hubd.sock",
                        environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "cc")})
        self.decisions = Decisions(tmp_path / "decisions")
        self.file = tmp_path / "problems.json"
        self.now = time.time()
        self.boot()

    def boot(self):
        self.hubd = Hubd(self.gh, self.shells, auth.Sessions(), "shared", agents=self.a, decision_store=self.decisions,
                         problems_file=self.file)
        self.p = self.hubd.problems
        self.p.clock = lambda: self.now

    async def start(self, action="issue-triage", repo="boot", number=5) -> str:
        return (await self.a.start(self.a.defaults(action, repo, number)))["name"]

    async def steward(self) -> str:
        return (await self.a.start(self.a.defaults("project-steward", None, None)))["name"]

    def token(self, name) -> str:
        return (self.a.sessions / name / "tool-token").read_text().strip()

    async def call(self, op, name, **kw):
        return await self.hubd.request({"op": op, "agent_token": self.token(name), **kw})

    async def report(self, name, **kw):
        return await self.call("problem.report", name, **{"kind": "permission", "title": "No comment tool", "tried": "comment_issue",
                                                           "said": "not granted\nsecond line", "needs": "the tool", **kw})

    async def login(self, op, **kw):
        return await self.hubd.request({"op": op, "token": self.hubd.sessions.create(), **kw})

    def told(self, name) -> str:
        path = self.a.sessions / name / OUTCOMES_FILE
        return path.read_text() if path.exists() else ""

    def cards(self) -> list[dict]:
        return [r for r in self.decisions.list() if r["kind"] == decisions.PROBLEM and r["state"] == "requested"]

    def events(self) -> str:
        return " ".join(e["text"] for e in self.hubd.steward_events.pending)


def run(coro):
    return asyncio.run(coro)


def test_every_session_but_the_steward_reports_and_only_the_steward_sorts_out(world):
    async def go():
        name, steward = await world.start(), await world.steward()
        assert "report_problem" in world.a.scope(world.token(name))["tools"]
        assert "report_problem" not in world.a.scope(world.token(steward))["tools"]
        assert {"list_problems", "answer_problem", "escalate_problem", "ask_workflow_author"} <= set(world.a.scope(world.token(steward))["tools"])
        assert (await world.report(steward))["refused"]
        for op in ("problem.list", "problem.answer", "problem.escalate", "problem.author"):
            assert (await world.call(op, name))["refused"], op
        # even with the tool on its list, a session that isn't the Steward isn't one
        world.a.scope(world.token(name))["tools"].append("list_problems")
        assert (await world.call("problem.list", name))["refused"]
        for token in ("shared", "nonsense", None):
            got = await world.hubd.request({"op": "problem.report", "agent_token": token, "kind": "bug"})
            assert got["refused"] and "token" in got["error"]
        world.a.scope(world.token(name))["instance"] = "an-earlier-conversation"
        assert "earlier conversation" in (await world.report(name))["error"]
    run(go())


def test_a_report_takes_who_and_where_from_the_record_and_wakes_the_steward_with_the_hubs_words(world):
    async def go():
        name = await world.start()
        got = await world.report(name, session="steward", session_id="x", repo="secret", number=9, workflow="forged", persona="x",
                                 status="closed", title="SECRET-TITLE")
        assert got["ok"] and "isn't running" in got["words"] and "go on" in got["words"].lower()
        [p] = world.p.data["problems"]
        assert (p["id"], p["session"], p["repo"], p["number"], p["workflow"], p["persona"]) == (got["id"], name, "boot", 5, "issue-triage", "triager")
        assert p["session_id"] == world.a.session_id_of(name) and p["status"] == "open"
        [event] = world.hubd.steward_events.pending
        assert got["id"] in event["text"] and name in event["text"] and event["repo"] == "boot"
        assert "SECRET-TITLE" not in event["text"] and "comment_issue" not in event["text"]
        assert stat.S_IMODE(world.file.stat().st_mode) == 0o600
        await world.steward()
        other = await world.report(name, title="another")
        assert "was told" in other["words"]
    run(go())


@pytest.mark.parametrize("bad", [
    {"kind": "wish"}, {"title": ""}, {"title": "two\nlines"}, {"title": "a\tb"}, {"title": "x" * 121}, {"tool": "x" * 81},
    {"title": "hid\u200bden"}, {"tried": "\x1b[31m"}, {"said": "x" * 1501}, {"needs": ""}, {"needs": None}, {"blocking": "yes"},
])
def test_what_a_report_says_is_checked(world, bad):
    async def go():
        name = await world.start()
        got = await world.report(name, **bad)
        assert not got["ok"] and not world.p.data["problems"], got
    run(go())


def test_the_same_report_again_updates_it_and_there_are_limits(world):
    async def go():
        name = await world.start()
        first = await world.report(name)
        again = await world.report(name, said="now it says this", blocking=True)
        assert again["id"] == first["id"] and len(world.hubd.steward_events.pending) == 1
        [p] = world.p.data["problems"]
        assert p["said"] == "now it says this" and p["blocking"]
        for i in range(4):
            assert (await world.report(name, title=f"t{i}"))["ok"]
        got = await world.report(name, title="one too many")
        assert not got["ok"] and "go on" in got["error"] and "result" in got["error"]
        world.p.data["filed"] = [world.now] * 50
        other = await world.start(number=6)
        got = await world.report(other)
        assert not got["ok"] and "last day" in got["error"]
        world.now += 86401
        assert (await world.report(other))["ok"]
    run(go())


def test_old_closed_reports_are_forgotten_and_at_most_500_are_kept(world):
    async def go():
        name = await world.start()
        rid = (await world.report(name))["id"]
        assert (await world.login("problem.close", id=rid, note="no"))["ok"]
        base = world.p.data["problems"][0]
        world.p.data["problems"] = [{**base, "id": f"p-{i:08x}", "answered": world.now - 1000 + i} for i in range(500)]
        assert (await world.report(name, title="new"))["ok"]
        ids = [p["id"] for p in world.p.data["problems"]]
        assert len(ids) == 500 and "p-00000000" not in ids and "p-00000001" in ids
        world.now += 91 * 86400
        assert (await world.report(name, title="later"))["ok"]
        assert [p["title"] for p in world.p.data["problems"]] == ["new", "later"]
    run(go())


def test_the_steward_lists_reads_and_answers_and_the_reporter_is_told(world):
    async def go():
        name, other = await world.start(), await world.start(number=6)
        steward = await world.steward()
        a = (await world.report(name, tool="comment_issue", blocking=True))["id"]
        world.now += 1
        b = (await world.report(other, tool="comment_issue"))["id"]
        got = await world.call("problem.list", steward)
        assert [p["id"] for p in got["problems"]] == [b, a] and got["problems"][1]["similar"] == [b] and "data" in got["note"]
        assert "said" not in got["problems"][0]
        assert all(p["read_at"] for p in world.p.data["problems"])
        assert (await world.call("problem.list", steward, id=a))["problem"]["said"].startswith("not granted")

        for bad in ({"outcome": "done"}, {"note": ""}, {"note": "x" * 1501}, {"outcome": "ticket"}, {"outcome": "ticket", "ref": "no"},
                    {"outcome": "same"}, {"outcome": "same", "ref": b}, {"outcome": "same", "ref": "p-00000000"}, {"id": "p-00000000"}):
            got = await world.call("problem.answer", steward, **{"id": b, "outcome": "fixed", "note": "ok", **bad})
            assert not got["ok"], bad
        (world.a.sessions / name / IDLE_FILE).touch()
        (world.a.sessions / other / IDLE_FILE).touch()
        assert (await world.call("problem.answer", steward, id=b, outcome="same", note="the same", ref=a))["ok"]
        got = await world.call("problem.answer", steward, id=a, outcome="ticket", note="Filed.", ref="GlassineOS/hub#12")
        assert got["ok"] and world.hubd.steward_events.watching("hub", 12)
        assert "from the Steward" in world.told(name) and "hub#12" in world.told(name) and "none of your rights" in world.told(name)
        assert f"closed as the same as {a}: that one is now answered" in world.told(other)
        assert not (await world.call("problem.answer", steward, id=a, outcome="fixed", note="again"))["ok"]
        closed = await world.call("problem.list", steward, closed=True)
        assert {p["id"] for p in closed["problems"]} == {a, b}
    run(go())


def test_an_ended_or_new_conversation_is_not_told(world):
    async def go():
        name, other = await world.start(), await world.start(number=6)
        steward = await world.steward()
        a, b = (await world.report(name))["id"], (await world.report(other))["id"]
        (world.a.sessions / name / ENDED_FILE).touch()
        record = world.a.sessions / other / "session.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "session_id": "another"}))
        for rid in (a, b):
            got = await world.call("problem.answer", steward, id=rid, outcome="fixed", note="ok")
            assert got["ok"] and "nobody was told" in got["words"]
        assert not world.told(name) and not world.told(other)
    run(go())


def test_a_steward_without_the_private_repositories_sees_public_ones_and_those_with_none(world):
    async def go():
        public, private, steward = await world.start(), await world.start(repo="secret"), await world.steward()
        a, b = (await world.report(public))["id"], (await world.report(private))["id"]
        assert len((await world.call("problem.list", steward))["problems"]) == 2
        world.a.scope(world.token(steward))["all_repos"] = False
        assert [p["id"] for p in (await world.call("problem.list", steward))["problems"]] == [a]
        for op, more in (("problem.list", {}), ("problem.answer", {"outcome": "fixed", "note": "n"}),
                         ("problem.escalate", {"question": "q", "proposal": "p"}),
                         ("problem.author", {"workflow": "issue-triage", "change": "c"})):
            got = await world.call(op, steward, id=b, **more)
            assert not got["ok"] and "no problem report" in got["error"], op
    run(go())


@pytest.mark.parametrize("yes", [True, False])
def test_an_escalated_report_waits_on_a_card_and_the_answer_goes_back_to_the_steward(world, yes):
    async def go():
        name, steward = await world.start(), await world.steward()
        rid = (await world.report(name, blocking=True))["id"]
        got = await world.call("problem.escalate", steward, id=rid, question="Grant it?", proposal="Add the tool.")
        assert got["ok"]
        [card] = world.cards()
        assert card["asked_by"] == "steward" and card["scope"] == {
            "problem": rid, "title": "No comment tool", "session": name, "repo": "boot", "number": 5, "blocking": True,
            "question": "Grant it?", "proposal": "Add the tool."}
        assert rid in card["says"] or "Grant it?" in card["says"]
        assert not (await world.call("problem.escalate", steward, id=rid, question="q", proposal="p"))["ok"]
        listed = await world.login("interaction.list")
        assert [r["detail"]["decision_kind"] for r in listed["items"] if r["id"] == card["id"]] == ["problem"]
        # only a login answers, and nothing else approves or ends it
        op = "decision.approve" if yes else "decision.deny"
        assert not (await world.call(op, steward, id=card["id"]))["ok"]
        assert not (await world.login("decision.end", id=card["id"]))["ok"]
        said = {"words": "Do it."} if yes else {"why": "Do it."}
        assert (await world.login(op, id=card["id"], **said))["ok"]
        [p] = world.p.data["problems"]
        assert p["status"] == "open" and p["maintainer"]["approved"] is yes and p["maintainer"]["words"] == "Do it."
        assert "Do it." in world.told(steward) and ("go ahead" in world.told(steward)) is yes
        assert f"card on problem report {rid}" in world.events() and not world.told(name)
        assert not (await world.login(op, id=card["id"]))["ok"]
    run(go())


def test_closing_withdraws_the_card_and_a_card_that_ran_out_reopens_the_report(world):
    async def go():
        name, steward = await world.start(), await world.steward()
        rid = (await world.report(name))["id"]
        await world.call("problem.escalate", steward, id=rid, question="q", proposal="p")
        assert (await world.call("problem.answer", steward, id=rid, outcome="declined", note="no"))["ok"]
        assert not world.cards()
        other = (await world.report(name, title="two"))["id"]
        await world.call("problem.escalate", steward, id=other, question="q", proposal="p")
        world.decisions.clock = lambda: world.now + 2 * 86400
        await world.p.tick()
        assert world.p.data["problems"][-1]["status"] == "open" and not world.cards()
    run(go())


@pytest.mark.parametrize("yes, outcome", [(True, "fixed"), (False, "declined")])
def test_with_no_steward_a_blocking_report_nobody_read_gets_one_card(world, yes, outcome):
    async def go():
        name = await world.start()
        rid = (await world.report(name, blocking=True))["id"]
        await world.report(name, title="not holding it up")
        await world.p.tick()
        assert not world.cards()
        world.now += 16 * 60
        await world.p.tick()
        await world.p.tick()
        [card] = world.cards()
        assert card["asked_by"] is None and card["scope"]["problem"] == rid and card["scope"]["title"] == "No comment tool"
        assert "comment_issue" not in card["scope"]["question"] + card["scope"]["proposal"]
        op = "decision.approve" if yes else "decision.deny"
        assert (await world.login(op, id=card["id"], **({"words": "Here."} if yes else {"why": "Here."})))["ok"]
        p = world.p.data["problems"][0]
        assert (p["status"], p["outcome"], p["by"], p["note"]) == ("closed", outcome, "you", "Here.")
        assert "from the maintainer" in world.told(name) and "Here." in world.told(name)
        await world.p.tick()
        assert not world.cards()
    run(go())


def test_no_card_for_one_the_steward_read_or_while_one_runs(world):
    async def go():
        name = await world.start()
        await world.report(name, blocking=True)
        steward = await world.steward()
        world.now += 3600
        await world.p.tick()
        assert not world.cards()
        await world.call("problem.list", steward)
        (world.a.sessions / steward / ENDED_FILE).touch()
        await world.p.tick()
        assert not world.cards()
    run(go())


def test_the_maintainers_view_and_close_need_a_login(world):
    async def go():
        name = await world.start()
        rid = (await world.report(name))["id"]
        for op in ("problem.view", "problem.close"):
            for req in ({}, {"agent_token": world.token(name)}, {"token": "shared"}, {"agent_token": "shared"}):
                assert (await world.hubd.request({"op": op, "id": rid, "note": "n", **req}))["denied"], (op, req)
        view = await world.login("problem.view")
        assert view["steward"] is False and [p["id"] for p in view["open"]] == [rid] and view["closed"] == []
        assert {"id", "session", "workflow", "state", "repo", "number", "title", "tool", "tried", "said", "needs", "blocking", "at",
                "read_at", "status", "outcome", "note", "ref"} <= set(view["open"][0])
        assert not (await world.login("problem.close", id=rid, note=""))["ok"]
        assert (await world.login("problem.close", id=rid, note="Not this one."))["ok"]
        view = await world.login("problem.view")
        assert view["open"] == [] and view["closed"][0]["outcome"] == "declined" and view["closed"][0]["by"] == "you"
        assert "Not this one." in world.told(name)
    run(go())


def test_the_workflow_author_starts_with_no_card_one_at_a_time_and_three_a_day(world):
    async def go():
        name, steward = await world.start(), await world.steward()
        rid = (await world.report(name))["id"]
        ask = {"id": rid, "workflow": "issue-triage", "change": "Add comment_issue."}
        for bad in ({"workflow": "Not A Name"}, {"change": ""}, {"change": "x" * 3001}, {"change": "a\x00b"}):
            assert not (await world.call("problem.author", steward, **{**ask, **bad}))["ok"], bad
        for i in range(3):
            got = await world.call("problem.author", steward, **ask)
            assert got["ok"], got
            record = json.loads((world.a.sessions / got["session"] / "session.json").read_text())
            assert record["started_by"] == "steward" and record["config"]["action"] == "workflow-change" and not record["full"]
            notes = record["config"]["notes"]
            assert notes.startswith("The workflow: issue-triage") and rid in notes and "not from the maintainer" in notes
            assert "Add comment_issue." in notes and world.hubd.steward_events.seen[got["session"]]
            assert world.p.data["problems"][0]["status"] == "author" and not world.decisions.list()
            running = await world.call("problem.author", steward, **ask)
            assert not running["ok"] and "still at work" in running["error"]
            (world.a.sessions / got["session"] / ENDED_FILE).touch()
        got = await world.call("problem.author", steward, **ask)
        assert not got["ok"] and "last day" in got["error"]
        assert (await world.login("problem.view"))["open"][0]["status"] == "author"  # nothing closes by itself
    run(go())


def test_the_author_never_starts_with_full_access_or_a_checkout(world):
    async def go():
        name, steward = await world.start(), await world.steward()
        rid = (await world.report(name))["id"]
        real = world.a.library.states_of
        for grant in (["access", "full"], ["checkout", "new-branch"]):
            def states_of(action, grant=grant):
                import dataclasses
                return [{**a, "grant": dataclasses.replace(a["grant"], **{grant[0]: grant[1]})} for a in real(action)][-1:]
            world.a.library.states_of = states_of
            got = await world.call("problem.author", steward, id=rid, workflow="issue-triage", change="c")
            assert not got["ok"] and "full access or a checkout" in got["error"] and not world.p.data["authors"]
    run(go())


def test_the_author_never_starts_with_a_tool_that_does_more_than_read_and_draft(world):
    async def go():
        import dataclasses
        name, steward = await world.start(), await world.steward()
        rid = (await world.report(name))["id"]
        real = world.a.library.states_of
        for more in ({"tools": ("Bash",)}, {"hub_tools": ("draft_workflow", "create_issue")}):
            world.a.library.states_of = lambda action, more=more: [{**a, "grant": dataclasses.replace(a["grant"], **more)} for a in real(action)]
            got = await world.call("problem.author", steward, id=rid, workflow="issue-triage", change="c")
            assert not got["ok"] and "more than read and draft" in got["error"] and not world.p.data["authors"]
    run(go())


def test_a_restart_keeps_the_reports_and_a_damaged_file_is_set_aside(world):
    async def go():
        name = await world.start()
        rid = (await world.report(name))["id"]
        world.boot()
        assert [p["id"] for p in world.p.data["problems"]] == [rid]
        for damaged in ("{not json", json.dumps({"problems": [{"id": "p-1"}], "filed": [], "authors": []})):
            world.file.write_text(damaged)
            world.now += 1
            world.boot()
            assert world.p.data["problems"] == [] and not world.file.exists()
            assert any(f.read_text() == damaged for f in world.tmp.glob("problems.json.damaged-*"))
        assert (await world.report(name))["ok"]
    run(go())


def test_a_refusal_says_to_report_it_only_to_a_session_that_can(world):
    grant = {"tools": [], "hub_tools": ["report_problem"], "server": "s"}
    for tool in ("Bash", "mcp__s__merge_pr"):
        assert "report_problem; don't work around it" in grant_hook.decide(grant, tool)
        assert "report_problem" not in grant_hook.decide({**grant, "hub_tools": []}, tool)

    async def go():
        name, steward = await world.start(), await world.steward()
        assert "report_problem" in (await world.call("session.start_workflow", name))["error"]
        assert "report_problem" not in (await world.call("session.start_workflow", steward))["error"]
    run(go())


def test_the_web_routes_relay_to_hubd():
    from starlette.testclient import TestClient

    from app.hub import web
    from test_app import ORIGIN, FakeDocs, FakeHubd, signed_in
    seen = []

    class Recording(FakeHubd):
        async def call(self, **request):
            if request["op"].startswith("problem."):
                seen.append(request)
                return {"ok": True, "open": []}
            return await super().call(**request)

    client = TestClient(web.build(Recording(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert client.get("/api/problems").status_code == 401
    signed_in(client)
    assert client.get("/api/problems").json() == {"open": []}
    assert client.post("/api/problems/p-1/close", json={"note": "n"}).status_code == 403  # same origin only
    assert client.post("/api/problems/p-1/close", json={"note": "n", "by": "x"}, headers=ORIGIN).status_code == 200
    assert [(r["op"], r.get("id"), r.get("note")) for r in seen] == [("problem.view", None, None), ("problem.close", "p-1", "n")]
