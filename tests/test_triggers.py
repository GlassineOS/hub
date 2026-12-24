# SPDX-License-Identifier: GPL-2.0-or-later
"""Workflow triggers (spec 012 FR-113 to FR-119, SC-006 and SC-007): a real Agents, feed, decision store and Hubd; the terminal and
GitHub are fakes. Workflows are created through the version store, so each has the time it was saved."""
import asyncio
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from hubd import agents as agents_module
from hubd import auth, decisions, triggers as triggerlib
from hubd.agents import ENDED_FILE, IDLE_FILE, Agents, Library
from hubd.decisions import Decisions
from hubd.feed import Feed
from hubd.server import Hubd
from starts_util import launch
from test_managed import HELPER, FakeShells

REPO = Path(__file__).resolve().parents[1]


class Gh:
    """GitHub's REST answers for the items the tests name."""

    def __init__(self):
        self.items, self.down, self.calls = {}, False, []

    def available(self):
        return True

    def put(self, path, *, state="open", labels=(), login="octo", association="MEMBER", head="GlassineOS/boot", **more):
        item = {"state": state, "labels": [{"name": x} for x in labels], "user": {"login": login}, "author_association": association, **more}
        if path.startswith("pulls/"):
            item["head"] = {"repo": {"full_name": head} if head else None}
        self.items[f"repos/GlassineOS/boot/{path.lstrip('/')}"] = item

    async def run(self, argv, stdin=None, timeout=None, token=None):
        self.calls.append(argv)
        item = None if self.down or argv[0] != "api" else self.items.get(argv[1])
        return {"code": 1, "stdout": "", "stderr": "no"} if item is None else {"code": 0, "stdout": json.dumps(item), "stderr": ""}


class Apps:
    def table(self):
        return {"triager": {"slug": "hub-triager"}}

    def posts_as(self, persona):
        return "hub-triager[bot]" if persona == "triager" else None

    async def token(self, *a, **k):
        return None


def workflow(name, on, trigger_on, *, tools='["get_issue", "notes_find"]', extra="", grant="", trigger_extra=""):
    text = HELPER.format(name=name, tools=tools)
    if grant:
        text = text.replace("checkout = false\n", "checkout = false\n" + grant)
    on_text = ", ".join(f'"{e}"' for e in trigger_on)
    return text + launch(name, on=on, label=name).replace("[launch]\n", "[launch]\nplan = false\n") + extra + f"\n[[trigger]]\non = [{on_text}]\n{trigger_extra}"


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
        self.a = Agents(Library(root), self.shells, tmp_path / "state", gh=self.gh, apps=Apps(), claude=str(claude), mcp_url="u",
                        agent_token="shared", workspace=tmp_path / "ws", socket=tmp_path / "hubd.sock",
                        environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "cc")})
        self.feed = Feed(tmp_path / "feed.sqlite")
        self.decisions = Decisions(tmp_path / "decisions")
        self.n = 0
        self.boot()
        for n in range(1, 12):
            self.gh.put(f"pulls/{n}")
            self.gh.put(f"issues/{n}")

    def boot(self):
        """hubd's own start: the triggers read their state again."""
        self.t = triggerlib.Triggers(self.a, self.feed, self.decisions, self.tmp)
        self.hubd = Hubd(self.gh, self.shells, auth.Sessions(), "shared", agents=self.a, decision_store=self.decisions,
                         change_feed=self.feed, triggers=self.t)
        self.t.kick = lambda: None  # the tests drain when they look

    def add(self, name, on, trigger_on, **kw):
        self.a.workflow_store.create(name, workflow(name, on, trigger_on, **kw), "me")
        self.a.library.saved()
        assert self.a.library.triggers()

    def event(self, number=5, what="opened", kind="pr", *, ahead=5, author="octo", ours=True, actor="octo", actor_ours=True,
              new=None, old="", repo="boot"):
        self.n += 1
        new = {"opened": "OPEN", "comments": "", "head": "", "labels": "1"}.get(what, "") if new is None else new
        return {"id": f"0123456789abcdef-{self.n}", "kind": kind, "repo": repo, "number": number, "what": what, "old": old, "new": new,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + ahead)), "author": author, "ours": ours,
                "actor": actor, "actor_ours": actor_ours}

    async def send(self, *events):
        got = self.hubd.feed_record({"events": list(events)})
        assert got["ok"] and not got["refused"], got
        await self.t.drain()

    def started(self) -> list[dict]:
        out = []
        for name, record in self.a._records():
            if (record.get("origin") or {}).get("kind") == "trigger":
                out.append({"name": name, **record})
        return out

    def cards(self) -> list[dict]:
        return [r for r in self.decisions.list() if r["kind"] == decisions.TRIGGER and r["state"] == "requested"]

    def end(self, name, at: float | None = None):
        marker = self.a.sessions / name / ENDED_FILE
        marker.touch()
        if at is not None:
            os.utime(marker, (at, at))

    def why(self) -> str:
        return " ".join(str(r["why"]) for r in self.t.state["recent"])


def run(coro):
    return asyncio.run(coro)


# --- what starts ------------------------------------------------------------------------------------------------------------
def test_a_members_event_starts_the_workflow_once_and_says_where_it_came_from(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        event = world.event()
        await world.send(event)
        [one] = world.started()
        assert one["origin"] == {"kind": "trigger", "workflow": "watch", "event": "pr.opened", "repo": "boot", "number": 5, "place": 1}
        assert not world.cards()
        world.end(one["name"])
        await world.send(event)          # the same observation again
        world.boot()
        await world.send({**event, "id": "fedcba9876543210-1"})   # and the same change seen anew, after a restart
        assert len(world.started()) == 1
    run(go())


def test_nothing_before_the_version_was_saved_starts_nor_in_another_repository_or_without_the_label(world):
    world.add("watch", "pr", ["pr.opened"], trigger_extra='labels = ["bug"]\n')
    world.add("elsewhere", "pr", ["pr.opened"], trigger_extra='repos = ["hub"]\n')

    async def go():
        await world.send(world.event(ahead=-60))
        assert not world.started() and not world.cards()
        await world.send(world.event(6))
        assert not world.started() and "labels" in world.why()
        world.gh.put("pulls/7", labels=["bug"])
        await world.send(world.event(7))
        assert [s["config"]["number"] for s in world.started()] == [7]
    run(go())


def test_a_files_trigger_has_no_time_of_saving_so_nothing_is_after_it(world):
    text = workflow("filed", "pr", ["pr.opened"])
    (world.tmp / "agents" / "workflows" / "filed.toml").write_text(text)
    world.a.library.__init__(world.tmp / "agents")
    world.a.library.use_store(world.a.workflow_store)

    async def go():
        await world.send(world.event())
        assert not world.started() and not world.cards()
    run(go())


# --- SC-006: an outsider, a fork and the unknown never start without a yes ----------------------------------------------------
@pytest.mark.parametrize("facts, item, words", [
    ({"ours": False}, {}, "outside"), ({"ours": None}, {}, "can't be told"), ({"author": None, "ours": None}, {}, "can't be told"),
    ({"actor_ours": False, "what": "comments"}, {}, "caused the event"), ({"actor_ours": None, "actor": None, "what": "comments"}, {}, "can't be told"),
    ({}, {"head": "stranger/boot"}, "fork"), ({}, {"head": None}, "can't be told"),
    ({}, {"association": "CONTRIBUTOR"}, "outside"), ({}, {"association": None}, "can't be told"),
    ({"author": "stranger[bot]", "ours": False}, {}, "outside"),
])
def test_it_asks_instead_of_starting(world, facts, item, words):
    what = facts.pop("what", "opened")
    world.add("watch", "pr", ["pr.opened", "pr.commented"])
    world.gh.put("pulls/5", **item)

    async def go():
        await world.send(world.event(what=what, **facts))
        assert not world.started()
        [card] = world.cards()
        assert words in card["says"] and card["scope"]["workflow"] == "watch" and card["scope"]["number"] == 5
    run(go())


def test_old_senders_say_nothing_about_who_so_it_asks(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        event = world.event()
        for key in ("author", "ours", "actor_ours"):
            del event[key]
        await world.send(event)
        assert not world.started() and world.cards()
    run(go())


def test_the_hubs_own_apps_count_as_inside(world):
    world.add("watch", "pr", ["pr.opened"])
    world.gh.put("pulls/5", login="hub-triager[bot]", association="NONE")

    async def go():
        # an App of another persona than the workflow's own would do as well; here the opener is the workflow's own App
        world.a.apps.posts_as = lambda persona: None
        await world.send(world.event(author="hub-triager[bot]", actor="hub-triager[bot]", ours=False, actor_ours=False))
        assert len(world.started()) == 1
    run(go())


def test_full_access_always_asks(world):
    world.add("watch", "pr", ["pr.opened"])
    text = workflow("watch", "pr", ["pr.opened"]).replace(', "notes_find"', "").replace('tools = ["AskUserQuestion"]', 'access = "full"\npermission_mode = "auto"\ntools = ["AskUserQuestion"]')
    world.a.workflow_store.save("watch", "org", text, 1, "me")
    world.a.library.saved()

    async def go():
        await world.send(world.event(ahead=10))
        assert not world.started() and "full access" in world.cards()[0]["says"]
    run(go())


def test_a_yes_starts_it_a_no_drops_it_and_one_card_holds_the_newest_event(world):
    world.add("watch", "pr", ["pr.opened", "pr.commented"])

    async def go():
        login = world.hubd.sessions.create()
        await world.send(world.event(ours=False))
        await world.send(world.event(what="comments", ahead=8))  # a member's comment can't wash the outsider's opening away
        [card] = world.cards()
        assert card["scope"]["event"] == "pr.commented" and "outside" in card["says"] and not world.started()
        refused = await world.hubd.request({"op": "decision.approve", "agent_token": "shared", "id": card["id"]})
        assert not refused["ok"] and not world.started()
        got = await world.hubd.request({"op": "decision.approve", "token": login, "id": card["id"]})
        assert got["ok"] and len(world.started()) == 1
        assert not (await world.hubd.request({"op": "decision.approve", "token": login, "id": card["id"]}))["ok"]
        await world.send(world.event(6, ours=False))
        [card] = world.cards()
        assert (await world.hubd.request({"op": "decision.deny", "token": login, "id": card["id"]}))["ok"]
        assert len(world.started()) == 1 and not world.cards()
    run(go())


def test_cards_are_bounded(world):
    world.add("watch", "pr", ["pr.opened"])
    for n in range(1, 30):
        world.gh.put(f"pulls/{n}")

    async def go():
        await world.send(*[world.event(n, ours=False) for n in range(1, 25)])
        assert len(world.cards()) == triggerlib.MAX_CARDS
    run(go())


# --- SC-007: never itself ----------------------------------------------------------------------------------------------------
def test_what_a_session_of_the_workflow_wrote_starts_nothing(world):
    world.add("watch", "pr", ["pr.commented"])

    async def go():
        await world.send(world.event(what="comments"))
        [one] = world.started()
        world.end(one["name"])
        world.feed.mark(one["name"], "boot", 5)
        await world.send(world.event(what="comments", ahead=20))
        assert len(world.started()) == 1 and not world.cards() and "did it" in world.why()
    run(go())


def test_its_own_apps_comment_starts_nothing(world):
    world.add("watch", "pr", ["pr.commented"])

    async def go():
        await world.send(world.event(what="comments", actor="hub-triager[bot]", actor_ours=False))
        assert not world.started() and not world.cards()
    run(go())


def test_nothing_starts_while_a_session_of_the_workflow_works_on_the_item_and_it_looks_again_when_it_ends(world):
    world.add("watch", "pr", ["pr.opened", "pr.updated"])

    async def go():
        await world.send(world.event())
        [one] = world.started()
        await world.send(world.event(what="head", ahead=10))
        assert len(world.started()) == 1 and "to end" in (await world.t.view())["waiting"][0]["why"]
        world.end(one["name"])
        await world.t.drain()  # it can't push, so the new commits aren't its own
        assert len(world.started()) == 2
    run(go())


def test_a_change_the_ended_session_could_have_made_asks(world):
    world.add("watch", "pr", ["pr.opened", "pr.commented"], tools='["get_issue", "comment_pr"]')

    async def go():
        await world.send(world.event())
        [one] = world.started()
        await world.send(world.event(what="comments", ahead=10))  # unmarked, as a review thread posted over GraphQL is
        world.end(one["name"], time.time() + 20)
        await world.t.drain()
        assert len(world.started()) == 1 and "own doing" in world.cards()[0]["says"]
    run(go())


def test_an_idle_one_state_session_has_stopped_working(world):
    world.add("watch", "pr", ["pr.opened", "pr.updated"])

    async def go():
        await world.send(world.event())
        [one] = world.started()
        await world.send(world.event(what="head", ahead=10))
        (world.a.sessions / one["name"] / IDLE_FILE).touch()
        await world.t.drain()
        assert len(world.started()) == 2
    run(go())


def test_after_five_starts_in_a_day_on_one_item_it_asks(world):
    world.add("watch", "pr", ["pr.updated"])

    async def go():
        for i in range(triggerlib.MAX_PER_DAY + 1):
            await world.send(world.event(what="head", ahead=5 + i))
            for s in world.started():
                world.end(s["name"], time.time() - 1000)  # ended long before the next event
        assert len(world.started()) == triggerlib.MAX_PER_DAY and "5 times" in world.cards()[0]["says"]
    run(go())


def test_after_the_days_total_over_all_items_each_asks(world, monkeypatch):
    """What two workflows that set each other off on ever new items come to in the end."""
    monkeypatch.setattr(triggerlib, "MAX_ALL_PER_DAY", 4)
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        for n in range(1, 7):
            await world.send(world.event(n))
            for s in world.started():
                world.end(s["name"], time.time() - 1000)
        assert len(world.started()) == 4 and len(world.cards()) == 2
        assert triggerlib.R_ALL in world.cards()[0]["scope"]["reasons"]
    run(go())


# --- the queue, pausing, the state file --------------------------------------------------------------------------------------
def test_at_most_three_run_the_rest_wait_in_order_over_a_restart_and_drop_when_the_item_no_longer_fits(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        await world.send(*[world.event(n) for n in (1, 2, 3, 4, 5)])
        view = await world.t.view()
        assert view["running"] == 3 and [w["number"] for w in view["waiting"]] == [4, 5] and len(world.started()) == 3
        world.boot()
        world.gh.put("pulls/4", state="closed")
        world.end(world.started()[0]["name"])
        await world.t.drain()
        assert sorted(s["config"]["number"] for s in world.started()) == [1, 2, 3, 5] and not (await world.t.view())["waiting"]
        assert "closed" in world.why()
    run(go())


def test_pressing_and_dropping_what_waits_is_the_maintainers(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        await world.send(*[world.event(n) for n in (1, 2, 3, 4, 5)])
        first, second = (await world.t.view())["waiting"]
        for op in ({"op": "trigger.view"}, {"op": "trigger.start", "id": first["id"]}, {"op": "trigger.pause", "paused": True},
                   {"op": "trigger.drop", "id": first["id"]}):
            assert (await world.hubd.request({**op, "agent_token": "shared"}))["denied"]
        login = world.hubd.sessions.create()
        assert (await world.hubd.request({"op": "trigger.start", "token": login, "id": first["id"]}))["ok"]
        assert (await world.hubd.request({"op": "trigger.drop", "token": login, "id": second["id"]}))["waiting"] == []
        assert len(world.started()) == 4
    run(go())


def test_what_happens_while_paused_never_starts(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        await asyncio.sleep(1.1)  # past the second the version was saved in
        for workflow in (None, "watch"):
            await world.t.pause(workflow, True)
            event = world.event(5 if workflow is None else 6, ahead=0)
            await world.send(event)
            assert "paused" in world.why()
            await asyncio.sleep(1.1)
            await world.t.pause(workflow, False)
            await world.send({**event, "id": "fedcba9876543210-9", "number": event["number"] + 3})  # synced late
        assert not world.started() and not world.cards()
        await world.send(world.event(7))
        assert len(world.started()) == 1
    run(go())


def test_a_state_file_that_cant_be_read_pauses_everything_and_starts_nothing_twice(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        event = world.event(ahead=1)
        await world.send(event)
        world.end(world.started()[0]["name"])
        await asyncio.sleep(2.1)  # what GitHub says happened is in the past by the time the state is lost
        assert (world.tmp / triggerlib.FILE).stat().st_mode & 0o777 == 0o600
        (world.tmp / triggerlib.FILE).write_text("{not json")
        world.boot()
        assert world.t.state["paused"] and world.t.state["seen"] == world.feed.issued()
        await world.t.pause(None, False)
        await world.send({**event, "id": "fedcba9876543210-9", "number": 5})
        assert len(world.started()) == 1
    run(go())


def test_an_item_github_wont_show_is_tried_a_few_times_then_dropped(world):
    world.add("watch", "pr", ["pr.opened"])
    world.gh.down = True

    async def go():
        now = time.time()
        world.t._clock = lambda: now
        await world.send(world.event())
        for i in range(triggerlib.MAX_TRIES):
            world.t._clock = lambda i=i: now + (i + 1) * (triggerlib.RETRY + 1)
            await world.t.drain()
        assert not world.started() and not world.t.state["waiting"] and "didn't say" in world.why()
    run(go())


def test_a_refusal_is_noted_and_not_tried_again(world):
    world.add("watch", "pr", ["pr.opened"])

    async def go():
        async def refuse(*a, **k):
            raise agents_module.AgentError("another holds it")
        world.a.start = refuse
        await world.send(world.event())
        await world.t.drain()
        assert [r["outcome"] for r in world.t.state["recent"]] == ["refused"] and not world.t.state["waiting"]
    run(go())


def test_runs_of_forks_and_of_outsiders_ask_and_our_own_start(world):
    world.add("diag", "run", ["run.failed"])
    for n, repo in ((1, "GlassineOS/boot"), (2, "stranger/boot")):
        world.gh.items[f"repos/GlassineOS/boot/actions/runs/{n}"] = {"status": "completed", "conclusion": "failure", "event": "push",
                                                                  "head_repository": {"full_name": repo}, "actor": {"login": "octo", "type": "User"}}

    async def go():
        await world.send(world.event(1, "run", "run", new="failure", old="in_progress", actor=None, actor_ours=None))
        await world.send(world.event(2, "run", "run", new="failure", old="in_progress", actor=None, ours=False, actor_ours=None))
        assert [s["config"]["number"] for s in world.started()] == [1]
        assert [c["scope"]["number"] for c in world.cards()] == [2]
    run(go())


def test_an_event_that_arrives_while_github_is_asked_is_not_lost_in_the_start(world):
    world.add("watch", "pr", ["pr.opened", "pr.commented"])

    async def go():
        look = world.t._look

        async def slow(*a):
            world.t._look = look
            got = await look(*a)
            world.t.feed([{**world.event(what="comments", actor_ours=False, ahead=8), "id": 999, "own_by": []}])
            return got
        world.t._look = slow
        await world.send(world.event())
        await world.t.drain()
        assert not world.started() and "caused the event" in world.cards()[0]["says"]
    run(go())


# --- FR-118: a session asks --------------------------------------------------------------------------------------------------
def asker(world, tools='["get_issue", "notes_find"]'):
    world.a.workflow_store.create("asker", HELPER.format(name="asker", tools=tools) + launch("asker", on="issue", label="asker")
                                  .replace("[launch]\n", "[launch]\nplan = false\n"), "me")
    world.a.library.saved()

    async def start():
        return (await world.a.start(world.a.defaults("asker", "boot", 1)))["name"]
    return start


def ask(world, name, **kw):
    token = (world.a.sessions / name / "tool-token").read_text().strip()
    return world.hubd.request({"op": "session.start_workflow", "agent_token": token, "workflow": "helped", "repo": "boot", "number": 5, **kw})


def test_an_agent_starts_within_its_own_grant_and_otherwise_asks(world):
    world.add("helped", "issue", ["agent"])
    start = asker(world)

    async def go():
        name = await start()
        assert "start_workflow" in world.a.scope((world.a.sessions / name / "tool-token").read_text().strip())["tools"]
        got = await ask(world, name)
        await world.t.drain()
        assert got["ok"] and got["queued"], got
        [one] = world.started()
        assert one["started_by"] == name and one["origin"]["event"] == "agent"
        assert not (await ask(world, name, workflow="nothing"))["ok"]
        world.gh.put("issues/6", association="NONE")
        got = await ask(world, name, number=6)
        assert got["waits"] and "outside" in got["words"] and len(world.started()) == 1
    run(go())


def test_an_agent_asks_the_maintainer_for_more_than_it_holds_and_a_workflow_never_starts_itself(world):
    world.add("helped", "issue", ["agent"], tools='["get_issue", "comment_issue"]')
    start = asker(world)

    async def go():
        name = await start()
        got = await ask(world, name)
        assert got["waits"] and "more than" in got["words"] and not world.started()
        [card] = world.cards()
        login = world.hubd.sessions.create()
        assert (await world.hubd.request({"op": "decision.approve", "token": login, "id": card["id"]}))["ok"]
        [one] = world.started()
        refused = await ask(world, one["name"], number=7)
        assert not refused["ok"] and "itself" in refused["error"]
        await world.t.pause("helped", True)
        assert "paused" in (await ask(world, name, number=8))["error"]
    run(go())


def test_without_a_trigger_for_agents_no_session_has_the_tool(world):
    start = asker(world)

    async def go():
        name = await start()
        assert "start_workflow" not in world.a.scope((world.a.sessions / name / "tool-token").read_text().strip())["tools"]
        assert (await ask(world, name))["refused"]
    run(go())
