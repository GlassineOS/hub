# SPDX-License-Identifier: GPL-2.0-or-later
"""014: goals read from and written to an issue's text, and pieces of work arranged from items and sessions."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from hub import goals, pieces  # noqa: E402
from hub.workstore import part_of  # noqa: E402

BODY = """Kernel updates are paused:
there is no safe way to try one.

## Why this method

- not a sign that it's done

## Done when

- [x] A trial starts, and a broken
  one falls back.
- The docs say so.

```
## Plan
```

## Plan

When: next. After: hub#2, hub#8.

1. Design: hub#54
2. [x] Ask the vendor (after 1)
3. Test on the device (after 1, 2): hub#57, images#147

## Notes

keep me
"""


def test_a_goal_reads_from_its_issue():
    got = goals.read(BODY)
    assert got["why"] == "Kernel updates are paused: there is no safe way to try one."
    assert got["done"] == [{"text": "A trial starts, and a broken one falls back.", "met": True}, {"text": "The docs say so.", "met": False}]
    assert (got["when"], got["after"]) == ("next", ["hub#2", "hub#8"])
    assert got["steps"] == [{"title": "Design", "ticked": False, "after": [], "parts": ["hub#54"]},
                            {"title": "Ask the vendor", "ticked": True, "after": [1], "parts": []},
                            {"title": "Test on the device", "ticked": False, "after": [1, 2], "parts": ["hub#57", "images#147"]}]


def test_writing_changes_only_the_two_sections_and_reads_back():
    plan = goals.checked({"done": [{"text": "One", "met": True}], "when": "now", "after": [],
                          "steps": [{"title": "First: a part", "parts": ["epd#6"]}, {"title": "Then", "after": [1], "ticked": True}]})
    body = goals.written(BODY, plan)
    back = goals.read(body)
    assert back["done"] == [{"text": "One", "met": True}] and back["when"] == "now" and back["after"] == []
    assert [(s["title"], s["after"], s["parts"], s["ticked"]) for s in back["steps"]] == [("First: a part", [], ["epd#6"], False), ("Then", [1], [], True)]
    assert "- not a sign that it's done" in body and body.endswith("## Notes\n\nkeep me\n") and "```\n## Plan\n```" not in body.split("## Done when")[0]
    assert goals.written(body, plan) == body  # nothing to say: nothing written


def test_an_unchanged_section_keeps_its_own_words():
    now = goals.read(BODY)
    plan = goals.checked({**{k: now[k] for k in ("done", "after", "steps")}, "when": "later"})
    body = goals.written(BODY, plan)
    assert "- [x] A trial starts, and a broken\n  one falls back." in body and "When: later. After: hub#2, hub#8." in body


def test_a_body_without_sections_gets_them_at_its_end():
    body = goals.written("Just words.\n", goals.checked({"done": [{"text": "It works"}], "when": None, "steps": [{"title": "Go"}]}))
    assert body == "Just words.\n\n## Done when\n\n- [ ] It works\n\n## Plan\n\n1. Go\n"
    assert goals.written(body, goals.checked({"done": [], "steps": []})).strip() == "Just words."


@pytest.mark.parametrize("title", ["See epd#6", "Fix: epd#6", "Do it (after 1)", "A (after 2, 3)", "x: y"])
def test_a_title_never_reads_back_as_an_order_or_a_part(title):
    plan = goals.checked({"steps": [{"title": "a"}, {"title": title, "after": [1], "parts": ["hub#1"]}]})
    back = goals.read(goals.written("", plan))["steps"][1]
    assert back["after"] == [1] and back["parts"] == ["hub#1"]
    bare = goals.read(goals.written("", goals.checked({"steps": [{"title": title}]})))["steps"][0]
    assert bare["after"] == [] and bare["parts"] == []


@pytest.mark.parametrize("plan", [
    None, {"when": "soon"}, {"steps": [{"title": ""}]}, {"steps": [{"title": "a\n" * 200}]}, {"steps": [{"title": "a", "after": [1]}]},
    {"steps": [{"title": "a", "after": [True]}]}, {"steps": [{"title": "a", "after": [2]}, {"title": "b", "after": [1]}]},
    {"steps": [{"title": "a", "parts": ["not a ref"]}]}, {"steps": [{"title": "a", "file": "../x"}]}, {"after": ["x"]}, {"done": ["x"]}])
def test_a_plan_that_makes_no_sense_is_refused(plan):
    with pytest.raises(goals.GoalError):
        goals.checked(plan)


def row(repo, number, state="OPEN", **more):
    return {"repo": repo, "number": number, "title": f"{repo} {number}", "body": "", "state": state, "url": "u", "updatedAt": f"2026-12-{number % 28 + 1:02d}T00:00:00Z", **more}


def test_steps_come_from_what_belongs_to_a_goal_until_it_has_a_plan():
    issues = [row("hub", 53), row("hub", 54, "CLOSED", body="Part of hub#53"), row("hub", 57, body="Part of GlassineOS/hub#53")]
    prs = [row("images", 147, body="Fixes hub#57", checks="failing"), row("boot", 9, "CLOSED", body="Fixes hub#57")]
    got = goals.goal(issues[0], goals.Index(issues, prs, part_of))
    assert [(s["title"], s["done"], s["moving"], [p["ref"] for p in s["parts"]]) for s in got["steps"]] == [
        ("hub 54", True, False, ["hub#54"]), ("hub 57", False, True, ["hub#57", "images#147"])]
    assert got["steps"][1]["parts"][1]["state"] == "checks fail" and not got["planned"]


def test_a_plan_keeps_its_order_and_still_shows_what_it_forgot():
    issues = [row("hub", 1, body="## Plan\n\n1. Later: epd#6\n2. [x] Talk\n"), row("epd", 6, "CLOSED", stateReason="NOT_PLANNED"), row("epd", 7, body="Part of hub#1")]
    got = goals.goal(issues[0], goals.Index(issues, [], part_of))
    assert [(s["title"], s["done"], bool(s.get("derived"))) for s in got["steps"]] == [("Later", False, False), ("Talk", True, False), ("epd 7", False, True)]


def node(name, live="working", items=(), **more):
    return {"name": name, "live": live, "items": [{"kind": "pr", "repo": r, "number": n} for r, n in items], "started": 1, "title": f"{name}'s title", "cards": 0, **more}


def pr(repo, number, **more):
    return row(repo, number, author={"login": "me"}, isDraft=False, checks="none", mergeable="UNKNOWN", headRefName=f"b{number}", **more)


def arranged(prs=(), issues=(), nodes=()):
    return pieces.arrange(list(prs), list(issues), {n["name"]: n for n in nodes}, part_of)


def test_items_across_repositories_make_one_piece():
    got = arranged([pr("hub", 120, body="Fixes #7. Its other half: workspace#24") | {"headRefName": "x"}, pr("workspace", 24)], [row("hub", 7), row("hub", 8)],
                   [node("a", items=[("hub", 120)])])
    assert [(p["title"], [i["ref"] for i in p["items"]], p["group"]) for p in got["pieces"]] == [("hub 7", ["hub#7", "hub#120", "workspace#24"], "worked")]
    assert [i["ref"] for i in got["loose"]] == ["hub#8"]


def test_a_branch_name_joins_repositories_but_not_two_of_one():
    same = {"headRefName": "device-hub"}
    got = arranged([pr("hub", 1) | same, pr("workspace", 2) | same])
    assert len(got["pieces"]) == 1
    assert arranged([pr("hub", 1) | same, pr("hub", 2) | same, pr("ui", 3) | same])["pieces"] == []


def test_a_goal_doesnt_swallow_its_parts():
    got = arranged([], [row("hub", 53), row("hub", 57, body="Part of hub#53"), row("epd", 6, body="Part of hub#53")])
    assert len(got["loose"]) == 3 and {i["goal"] for i in got["loose"]} == {None, "hub#53"}


def test_sessions_belong_to_who_started_them_but_not_to_a_maintainer():
    nodes = [node("keeper", maintainer=True), node("lead", items=[("images", 147)], parent="keeper"), node("qa", parent="lead"),
             node("waits", "waits", items=[("shell", 1)]), node("gone", "ended"), node("steward", steward=True)]
    got = arranged([pr("images", 147), pr("shell", 1)], [], nodes)
    assert [(p["title"], p["sessions"], p["group"]) for p in got["pieces"]] == [
        ("shell 1", ["waits"], "worked"), ("images 147", ["lead", "qa"], "worked"), ("keeper's title", ["keeper"], "worked")]


def test_a_ready_pull_request_waits_for_you_and_bumps_are_one_decision():
    ready = {"checks": "passing", "mergeable": "MERGEABLE"}
    bump = {"author": {"login": "app/dependabot"}, "title": "build(deps): bump actions/checkout from 4 to 7", **ready}
    got = arranged([pr("ui", 96) | ready, pr("ui", 97) | ready | {"isDraft": True}, pr("loader", 47) | bump, pr("boot", 48) | bump])
    assert [(p["id"], p["group"], p["ready"]) for p in got["pieces"]] == [("ui#96", "ready", ["ui#96"])]
    assert [i["ref"] for i in got["loose"]] == ["ui#97"] and got["bumps"] == [{"bump": "actions/checkout to 7", "items": ["loader#47", "boot#48"]}]


# ---- through the store and the web form -----------------------------------------------------------------------------------

from test_workstore import CONFIG, FakeHubd  # noqa: E402
from hub.github import BadRequest, GitHub  # noqa: E402
from hub.workstore import WorkStore  # noqa: E402


class Sync:
    ready = True

    def status(self):
        return {"synced_at": "now"}


class Board(FakeHubd):
    def __init__(self, items=()):
        super().__init__()
        self.items, self.body, self.sent = list(items), BODY, []

    async def graphql(self, name, **v):
        if name == "org_projects":
            return {"organization": {"projectsV2": {"nodes": [{"id": "P", "title": "GlassineOS roadmap", "closed": False, "number": 1}]}}}
        if name == "project_items":
            return {"organization": {"projectV2": {"id": "P", "title": "GlassineOS roadmap", "url": "u", "fields": {"nodes": []}, "items": {"nodes": self.items}}}}
        self.sent.append((name, v))
        return {}

    async def gh_json(self, *argv, **_):
        assert argv[0] == "api"
        return {"title": "The goal", "body": self.body, "user": {"login": "me"}, "author_association": "OWNER", "html_url": "h", "updated_at": "t"}

    async def gh(self, *argv, stdin=None, timeout=None):
        self.sent.append((argv, stdin))
        return "https://github.com/GlassineOS/epd/issues/99\n" if argv[:2] == ("issue", "create") else ""


def goal_world(monkeypatch, items=()):
    h = Board(items)
    store = WorkStore(":memory:")
    g = GitHub(h, CONFIG, store=store)
    g.sync = Sync()
    monkeypatch.setattr(type(g), "_serving", lambda self: True)

    async def quiet(*_a):
        return None
    monkeypatch.setattr(g, "_wrote", quiet)
    rows = {"issue": [row("hub", 53, title="The goal", body=BODY), row("hub", 57, body="Part of hub#53"), row("hub", 5)], "pr": []}
    monkeypatch.setattr(store, "with_bodies", lambda kind, state: [r for r in rows[kind] if r["state"] == state])
    return g, h


def test_with_an_empty_board_the_strategy_issues_stand_in(monkeypatch):
    g, _ = goal_world(monkeypatch)
    got = asyncio.run(g.goals())
    assert [(x["ref"], x["item"], x["when"]) for x in got["goals"]] == [("hub#53", None, "next")]
    assert [x["ref"] for x in got["loose"]] == ["hub#5"]


def test_a_board_gives_the_goals_and_their_order(monkeypatch):
    item = {"id": "I", "fieldValues": {"nodes": []}, "content": {"__typename": "Issue", "number": 5, "title": "x", "repository": {"name": "hub"}}}
    g, h = goal_world(monkeypatch, [item, {**item, "id": "J", "content": {**item["content"], "number": 53}}])
    assert [(x["ref"], x["item"]) for x in asyncio.run(g.goals())["goals"]] == [("hub#5", "I"), ("hub#53", "J")]
    asyncio.run(g.order_goal("J", None))
    assert h.sent[-1] == ("project_place_item", {"projectId": "P", "itemId": "J", "afterId": None})
    for bad in (("X", None), ("I", "I"), ("I", "X")):
        with pytest.raises(BadRequest):
            asyncio.run(g.order_goal(*bad))


def test_saving_files_the_new_steps_first_and_then_writes_the_plan(monkeypatch):
    g, h = goal_world(monkeypatch)
    goal = asyncio.run(g.goals())["goals"][0]
    plan = {"done": goal["done"], "when": "now", "after": [], "steps": [{"title": "Design", "parts": ["hub#54"]}, {"title": "New", "file": "epd", "words": "why", "after": [1]}]}
    got = asyncio.run(g.save_goal("hub", 53, goal["version"], plan))
    (create, first), (edit, body) = h.sent[-2:]
    assert create[:2] == ("issue", "create") and first == "Part of GlassineOS/hub#53\n\nwhy\n"
    assert edit[:3] == ("issue", "edit", "53") and "2. New (after 1): epd#99" in body and got["filed"] == ["epd#99"]


def test_a_goal_somebody_changed_isnt_written_and_files_nothing(monkeypatch):
    g, h = goal_world(monkeypatch)
    goal = asyncio.run(g.goals())["goals"][0]
    h.body += "\nchanged"
    with pytest.raises(BadRequest, match="changed since"):
        asyncio.run(g.save_goal("hub", 53, goal["version"], {"steps": [{"title": "New", "file": "epd"}]}))
    assert h.sent == []


def test_adding_one_goal_to_the_board_doesnt_hide_the_others(monkeypatch):
    item = {"id": "I", "fieldValues": {"nodes": []}, "content": {"__typename": "Issue", "number": 5, "title": "x", "repository": {"name": "hub"}}}
    g, _ = goal_world(monkeypatch, [item])
    got = asyncio.run(g.goals())
    assert [(x["ref"], x["item"]) for x in got["goals"]] == [("hub#5", "I"), ("hub#53", None)]
    assert got["loose"] == []


def test_goals_keep_the_boards_order_across_its_stages(monkeypatch):
    def item(at, number, status):
        return {"id": at, "fieldValues": {"nodes": [{"optionId": status, "field": {"name": "Status"}}]}, "content": {"__typename": "Issue", "number": number, "title": "x", "repository": {"name": "hub"}}}
    g, h = goal_world(monkeypatch, [item("A", 53, "p"), item("B", 5, "t")])
    plain = h.graphql

    async def graphql(name, **v):
        reply = await plain(name, **v)
        if name == "project_items":
            reply["organization"]["projectV2"]["fields"] = {"nodes": [{"id": "F", "name": "Status", "options": [{"id": "t", "name": "Todo"}, {"id": "p", "name": "In progress"}]}]}
        return reply
    h.graphql = graphql
    assert [(x["ref"], x["stage"]) for x in asyncio.run(g.goals())["goals"]] == [("hub#53", "in_progress"), ("hub#5", "planned")]


HAND = """Why.

## Done when

1. Somebody numbered this
- [ ] It works

## Plan

First we talk about it. When: next summer, maybe.

1. Design
   with a wrapped line
   - a detail: epd#6
2. Build
   ```sh
   1. not a step
   ```

Words after the list.

## Notes

Mine.
"""


def _plan(body, **change):
    r = goals.read(body)
    return goals.checked({**{k: r[k] for k in ("done", "when", "after", "steps")}, **change})


def test_what_somebody_wrote_by_hand_stays_when_the_plan_changes():
    r = goals.read(HAND)
    assert [s["title"] for s in r["steps"]] == ["Design", "Build"] and r["when"] is None
    kept = ("Somebody numbered this", "When: next summer, maybe.", "with a wrapped line", "a detail: epd#6", "1. not a step", "Words after the list.", "Mine.")
    ticked = [{**r["steps"][0], "ticked": True}, r["steps"][1]]
    for change in ({"when": "now"}, {"steps": ticked}, {"steps": ticked[::-1]}, {"steps": [{**r["steps"][0], "title": "Think"}, r["steps"][1]]},
                   {"steps": [{**r["steps"][1], "title": "Other"}, {**r["steps"][0], "title": "New"}, ticked[0]]}, {"done": [*r["done"], {"text": "And fast", "met": False}]}):
        plan = _plan(HAND, **change)
        body = goals.written(HAND, plan)
        assert all(k in body for k in kept), (change, body)
        back = goals.read(body)
        assert (back["when"], [s["title"] for s in back["steps"]], back["done"]) == (plan["when"], [s["title"] for s in plan["steps"]], plan["done"])
        assert goals.written(body, plan) == body  # and saving it again changes nothing


def test_a_step_taken_away_takes_its_lines_and_when_isnt_said_twice():
    r = goals.read(HAND)
    assert "a wrapped line" not in goals.written(HAND, _plan(HAND, steps=[r["steps"][1]]))
    body = goals.written(goals.written(HAND, _plan(HAND, when="now")), _plan(HAND, when="later"))
    assert goals.read(body)["when"] == "later" and "When: now" not in body


def test_what_a_new_issue_says_keeps_its_lines():
    assert goals.checked({"steps": [{"title": "A", "file": "epd", "words": " one\n\n- two\n"}]})["steps"][0]["words"] == "one\n\n- two"
