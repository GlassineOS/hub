# SPDX-License-Identifier: GPL-2.0-or-later
"""Workflow definitions: parse, emit, checks, grants, exits, requires and the outline diff."""
import dataclasses
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hubd import feed, machine  # noqa: E402
from hubd.machine import (Change, DefinitionError, Exit, Grant, Requirement, Term, check, compare, effective,  # noqa: E402
                          emit, exits_of, outline_diff, parse, parse_requires)

IMPLEMENT = '''
schema = 1
name = "implement"
initial = "work"
judge = "default"

[state.work]
personas = ["implementor"]
initial = "implement"
[state.work.grant]
access = "locked"
tools = ["Read", "Grep"]
hub_tools = ["get_pr", "docs_search"]
checkout = "pr-branch"
github = ["pr.read", "issues.comment"]
[[state.work.exit]]
to = "escalated"
decided_by = "judge"
when = "The session seems stuck"
requires = ["time.work > 7200 or tokens.work > 600000", "pr.open"]
on = ["turn.end"]

[state.implement]
parent = "work"
instructions = "Implement the issue on your branch."
[state.implement.grant]
permission_mode = "acceptEdits"
tools = ["Edit", "Bash"]
github = ["push"]
[[state.implement.exit]]
to = "review"
decided_by = "judge"
when = "The change is complete"
requires = ["pr.open", "branch.pushed"]
on = ["turn.end", "feed:pr.checks"]

[state.review]
parent = "work"
context = "compact"
focus = "the open findings and what each needs"
[state.review.grant]
permission_mode = "plan"
[[state.review.exit]]
to = "fix"
decided_by = "facts"
requires = ["managed.reviewer.verdict == fail", "rounds.review < 3"]
on = ["hub:managed.return"]
[[state.review.exit]]
to = "merge-ready"
decided_by = "facts"
requires = ["managed.reviewer.verdict == pass", "pr.checks == pass"]
on = ["hub:managed.return", "feed:pr.checks"]
[[state.review.exit]]
to = "escalated"
decided_by = "counter"
requires = ["rounds.review >= 3"]
on = ["hub:managed.return"]
[[state.review.manages]]
name = "reviewer"
prompt = "Work as your owner's reviewer."
persona = "reviewer"
workflow = "pr-review"
reuse = "fresh"
with = ["pr", "diff.since_last_round", "owner.briefing", "owner.summary"]
returns = { verdict = ["pass", "fail"] }

[state.fix]
parent = "work"
[state.fix.grant]
permission_mode = "acceptEdits"
github = ["push"]
[[state.fix.exit]]
to = "review"
decided_by = "judge"
when = "Every finding has a fixup commit or a reply"
requires = ["pr.checks == pass", "pr.open"]
on = ["turn.end"]

[state.merge-ready]
[state.merge-ready.grant]
github = ["merge"]
[[state.merge-ready.exit]]
to = "merged"
decided_by = "facts"
requires = ["pr.merged"]
on = ["feed:pr.state"]
approve = "me"

[state.escalated]
[[state.escalated.exit]]
to = "work"
enter = "history"
decided_by = "facts"
requires = ["report.answered"]
on = ["hub:decision"]

[state.merged]
final = true
'''

ONE = '''
schema = 1
name = "pr-session"
initial = "session"
[state.session]
personas = ["engineer"]
final = true
[state.session.grant]
access = "full"
permission_mode = "auto"
checkout = false
all_repos = true
asks_first = ["merge_pr"]
'''


def _with(text: str, old: str, new: str) -> str:
    assert old in text
    return text.replace(old, new, 1)


def _problems(text: str) -> list[str]:
    return [f.where + ": " + f.text for f in check(parse(text)) if f.kind == "problem"]


@pytest.fixture
def impl():
    return parse(IMPLEMENT)


def _variants():
    d = parse(IMPLEMENT)
    tricky = "line\n[state.x.grant]\naccess = \"full\"\t\\ \x01 é \U0001f600"
    st = d.states["implement"]
    yield d
    yield parse(ONE)
    yield dataclasses.replace(d, judge=None, states={**d.states, "implement": dataclasses.replace(st, instructions=tricky)})
    yield dataclasses.replace(d, states={**d.states, "fix": dataclasses.replace(d.states["fix"], grant=Grant())})
    yield dataclasses.replace(d, status=True)


@pytest.mark.parametrize("d", list(_variants()))
def test_emit_round_trips(d):
    text = emit(d)
    assert parse(text) == d
    assert emit(parse(text)) == text


def test_emit_keeps_injected_text_as_text():
    d = list(_variants())[2]
    assert "\n[state.x.grant]" not in emit(d)
    assert parse(emit(d)).states["implement"].grant.access is None


def test_parse_reads_the_example(impl):
    assert impl.initial == "work" and impl.judge == "default"
    assert impl.states["implement"].parent == "work"
    assert impl.states["review"].manages[0].returns == {"verdict": ("pass", "fail")}
    assert impl.states["review"].manages[0].with_ == ("pr", "diff.since_last_round", "owner.briefing", "owner.summary")
    assert impl.states["escalated"].exits[0].enter == "history"
    assert impl.states["review"].focus == "the open findings and what each needs" and impl.states["work"].focus == ""
    assert parse(ONE).states["session"].grant.checkout is False


@pytest.mark.parametrize("old,new,where", [
    ('name = "implement"', 'name = "implement"\ncolour = "red"', "workflow"),
    ('schema = 1', 'schema = true', "workflow.schema"),
    ('schema = 1', 'schema = 2', "workflow.schema"),
    ('initial = "work"\n', '', "workflow.initial"),
    ('initial = "work"\n', 'initial = "nowhere"\n', "workflow.initial"),
    ('judge = "default"', 'judge = "https://example.com/v1"', "workflow.judge"),
    ('[state.implement]\nparent = "work"', '[state.implement]\nparent = "nope"', "state.implement.parent"),
    ('to = "merged"', 'to = "gone"', "state.merge-ready.exit.1.to"),
    ('to = "merged"', 'to = 3', "state.merge-ready.exit.1.to"),
    ('approve = "me"', 'approve = "anyone"', "state.merge-ready.exit.1.approve"),
    ('on = ["hub:decision"]', 'on = ["whenever"]', "state.escalated.exit.1.on"),
    ('on = ["hub:decision"]', 'on = ["feed:issue.checks"]', "state.escalated.exit.1.on"),
    ('decided_by = "counter"\n', '', "state.review.exit.3.decided_by"),
    ('context = "compact"', 'context = "forget"', "state.review.context"),
    ('focus = "the open findings and what each needs"\n', '', "state.review.focus"),
    ('focus = "the open findings and what each needs"', 'focus = " "', "state.review.focus"),
    ('focus = "the open findings and what each needs"', 'focus = 3', "state.review.focus"),
    ('context = "compact"', 'context = "keep"', "state.review.focus"),
    ('final = true', 'final = "yes"', "state.merged.final"),
    ('access = "locked"', 'access = "root"', "state.work.grant.access"),
    ('permission_mode = "plan"', 'permission_mode = "yolo"', "state.review.grant.permission_mode"),
    ('checkout = "pr-branch"', 'checkout = true', "state.work.grant.checkout"),
    ('github = ["merge"]', 'github = ["admin"]', "state.merge-ready.grant.github"),
    ('tools = ["Edit", "Bash"]', 'tools = "Edit"', "state.implement.grant.tools"),
    ('tools = ["Edit", "Bash"]', 'tools = ["Edit", "Edit"]', "state.implement.grant.tools"),
    ('[state.fix.grant]', '[state.fix.grant]\nresult_tools = ["review_pr"]', "state.fix.grant"),
    ('reuse = "fresh"', 'reuse = "fresh"\nmax = 0', "state.review.manages.1.max"),
    ('reuse = "fresh"', 'reuse = "fresh"\nmax = true', "state.review.manages.1.max"),
    ('"owner.summary"]', '"the whole transcript"]', "state.review.manages.1.with"),
    ('returns = { verdict = ["pass", "fail"] }', 'returns = { verdict = "pass" }', "state.review.manages.1.returns"),
    ('returns = { verdict = ["pass", "fail"] }', 'returns = { verdict = ["true", "false"] }', "state.review.manages.1.returns"),
    ('returns = { verdict = ["pass", "fail"] }', 'returns = { verdict = ["3", "or"] }', "state.review.manages.1.returns"),
    ('to = "work"\nenter = "history"', 'to = "merged"\nenter = "history"', "state.escalated.exit.1.enter"),
    ('[state.work]\npersonas = ["implementor"]\ninitial = "implement"', '[state.work]\npersonas = ["implementor"]', "state.work.initial"),
    ('[state.work]\npersonas = ["implementor"]\ninitial = "implement"', '[state.work]\npersonas = ["implementor"]\ninitial = "merged"', "state.work.initial"),
    ('[state.merged]\nfinal = true', '[state.merged]\nfinal = true\ninitial = "work"', "state.merged.initial"),
    ('[state.merged]\nfinal = true', '[state.merged]\nfinal = true\n[[state.merged.exit]]\nto = "work"\ndecided_by = "hand"', "state.merged"),
    ('[state.merged]', '[state.Merged]', "state.Merged"),
])
def test_parse_refuses(old, new, where):
    with pytest.raises(DefinitionError) as e:
        parse(_with(IMPLEMENT, old, new))
    assert any(p.where == where or p.where.startswith(where + ".") for p in e.value.problems), e.value.problems


def test_parse_refuses_bad_toml_and_parent_loops():
    with pytest.raises(DefinitionError, match="not valid TOML"):
        parse("schema = = 1")
    loop = _with(IMPLEMENT, '[state.work]\n', '[state.work]\nparent = "implement"\n')
    with pytest.raises(DefinitionError, match="loop"):
        parse(loop)


def test_parse_collects_every_problem():
    with pytest.raises(DefinitionError) as e:
        parse(_with(_with(IMPLEMENT, 'approve = "me"', 'approve = "x"'), 'reuse = "fresh"', 'reuse = "y"'))
    assert len(e.value.problems) == 2


def test_check_passes_the_example(impl):
    assert _problems(IMPLEMENT) == []
    marks = {(f.where, f.text.split(":")[0]) for f in check(impl) if f.kind == "mark"}
    assert marks == {("state.merge-ready.grant.github", "merge")}


def test_check_marks_full_and_sensitive_hub_tools():
    marks = {f.where for f in check(parse(ONE)) if f.kind == "mark"}
    assert marks == {"state.session.grant.access", "state.session.grant.asks_first"}


@pytest.mark.parametrize("old,new,needle", [
    # unreachable: nothing goes to fix any more
    ('[[state.review.exit]]\nto = "fix"', '[[state.review.exit]]\nto = "escalated"', "state.fix: can't be reached"),
    # no exit
    ('[[state.escalated.exit]]\nto = "work"\nenter = "history"\ndecided_by = "facts"\nrequires = ["report.answered"]\non = ["hub:decision"]\n',
     '', "state.escalated: isn't final and has no exit"),
    ('requires = ["pr.open", "branch.pushed"]', 'requires = ["pr.open", "branch.pushed", "pr.lucky"]', "pr.lucky isn't a known fact"),
    ('requires = ["pr.open", "branch.pushed"]', 'requires = ["pr.checks == green"]', "pr.checks is one of"),
    ('requires = ["pr.open", "branch.pushed"]', 'requires = ["pr.open > 3"]', "true or false"),
    ('requires = ["pr.open", "branch.pushed"]', 'requires = ["rounds.nowhere < 3"]', "'nowhere' isn't a state"),
    ('requires = ["pr.open", "branch.pushed"]', 'requires = ["pr.open and branch.pushed"]', "expected"),
    ('"managed.reviewer.verdict == pass"', '"managed.qa.verdict == pass"', "no managed entry here returns qa.verdict"),
    ('"managed.reviewer.verdict == pass"', '"managed.reviewer.verdict == maybe"', "is one of pass, fail"),
    ('when = "The change is complete"\n', '', "needs a `when` question"),
    ('decided_by = "counter"\nrequires = ["rounds.review >= 3"]', 'decided_by = "counter"\nrequires = ["pr.open"]', "tests rounds."),
    ('on = ["feed:pr.state"]', 'on = []', "never tried"),
    # shadowed: an earlier facts exit whose requires are a subset of a later one's and whose signals cover it
    ('requires = ["managed.reviewer.verdict == pass", "pr.checks == pass"]\non = ["hub:managed.return", "feed:pr.checks"]',
     'requires = ["managed.reviewer.verdict == fail", "rounds.review < 3", "pr.checks == pass"]\non = ["hub:managed.return"]',
     "state.review.exit.2: it never moves: in review"),
])
def test_check_finds(old, new, needle):
    problems = _problems(_with(IMPLEMENT, old, new))
    assert any(needle in p for p in problems), problems


def test_check_cycle_bound_by_a_parent_counter():
    # Without rounds on review, the cycle is still bounded: work's exit tests time.work, a parent of every state on it.
    text = _with(IMPLEMENT, '"rounds.review < 3"', '"pr.open"')
    text = _with(text, 'decided_by = "counter"\nrequires = ["rounds.review >= 3"]', 'decided_by = "facts"\nrequires = ["pr.merged"]')
    assert not any("cycle" in p for p in _problems(text))
    text = _with(text, 'requires = ["time.work > 7200 or tokens.work > 600000", "pr.open"]', 'requires = ["pr.open"]')
    assert any("cycle" in p for p in _problems(text))


def test_check_shadowing_needs_covered_signals_and_auto():
    base = ('requires = ["managed.reviewer.verdict == pass", "pr.checks == pass"]\non = ["hub:managed.return", "feed:pr.checks"]')
    sub = 'requires = ["managed.reviewer.verdict == fail", "rounds.review < 3", "pr.checks == pass"]\n'
    # the later exit listens to a signal the earlier doesn't: it can move then
    assert not any("never moves" in p for p in _problems(_with(IMPLEMENT, base, sub + 'on = ["hub:managed.return", "feed:pr.checks"]')))
    # the earlier exit waits for the agent's request: it doesn't always move first
    text = _with(IMPLEMENT, base, sub + 'on = ["hub:managed.return"]')
    text = _with(text, 'on = ["hub:managed.return"]\n[[state.review.exit]]', 'on = ["hub:managed.return"]\nmove = "on-request"\n[[state.review.exit]]')
    assert not any("never moves" in p for p in _problems(text))
    # order of terms in an `or` doesn't hide a shadow
    text = _with(IMPLEMENT, '"rounds.review < 3"]', '"rounds.review < 3 or pr.open"]')
    text = _with(text, '"pr.checks == pass"]\non = ["hub:managed.return", "feed:pr.checks"]',
                 '"pr.checks == pass", "managed.reviewer.verdict == fail", "pr.open or rounds.review < 3"]\non = ["hub:managed.return"]')
    assert any("exit.2: it never moves" in p for p in _problems(text))


def test_check_parent_exit_overridden_in_one_child_only():
    # implement moves to review on pr.open alone, which covers work's exit there, but work's exit still moves in fix
    text = _with(IMPLEMENT, 'requires = ["time.work > 7200 or tokens.work > 600000", "pr.open"]', 'requires = ["pr.open", "rounds.work < 9"]')
    text = _with(text, 'decided_by = "judge"\nwhen = "The change is complete"\nrequires = ["pr.open", "branch.pushed"]',
                 'decided_by = "facts"\nrequires = ["pr.open"]')
    assert not any("never moves" in p for p in _problems(text))
    # with fix and review covering it too, it never moves
    text = _with(text, 'decided_by = "judge"\nwhen = "Every finding has a fixup commit or a reply"\nrequires = ["pr.checks == pass", "pr.open"]',
                 'decided_by = "facts"\nrequires = ["pr.open"]')
    text = _with(text, 'requires = ["managed.reviewer.verdict == fail", "rounds.review < 3"]\non = ["hub:managed.return"]',
                 'requires = ["pr.open"]\non = ["turn.end"]')
    assert any("state.work.exit.1: it never moves" in p for p in _problems(text))


def test_check_cycle_through_history():
    # b → x → back to where it was (b) loops with no counter; without history, x would only re-enter a, which is bounded
    text = """
schema = 1
name = "h"
initial = "p"
[state.p]
initial = "a"
[state.a]
parent = "p"
[[state.a.exit]]
to = "b"
decided_by = "counter"
requires = ["rounds.a < 3"]
on = ["turn.end"]
[state.b]
parent = "p"
[[state.b.exit]]
to = "x"
decided_by = "facts"
requires = ["pr.open"]
on = ["turn.end"]
[state.x]
[[state.x.exit]]
to = "p"
enter = "%s"
decided_by = "facts"
requires = ["report.answered"]
on = ["hub:decision"]
"""
    assert any("the cycle b → x" in p for p in _problems(text % "history"))
    assert not any("cycle" in p for p in _problems(text % "first"))


def test_effective_unions_and_takes_the_widest(impl):
    g = effective(impl, "implement")
    assert g.tools == ("Read", "Grep", "Edit", "Bash")
    assert g.github == ("pr.read", "issues.comment", "push")
    assert (g.access, g.permission_mode, g.checkout, g.all_repos) == ("locked", "acceptEdits", "pr-branch", False)
    assert effective(impl, "review").permission_mode == "plan"
    assert effective(impl, "merged") == Grant(access="locked", permission_mode="dontAsk", checkout=False, all_repos=False)
    full = dataclasses.replace(impl.states["fix"], grant=Grant(access="full", permission_mode="dontAsk", checkout="new-branch"))
    g = effective(dataclasses.replace(impl, states={**impl.states, "fix": full}), "fix")
    assert (g.access, g.permission_mode, g.checkout) == ("full", "dontAsk", "new-branch")


def test_compare(impl):
    c = compare(effective(impl, "review"), effective(impl, "implement"))
    assert c.adds == {"tools": ("Edit", "Bash"), "github": ("push",), "permission_mode": ("acceptEdits",)}
    assert c.removes == {} and c.widens
    assert c.keeps["tools"] == ("Read", "Grep") and c.keeps["checkout"] == ("pr-branch",)
    back = compare(effective(impl, "implement"), effective(impl, "review"))
    assert not back.widens and back.removes["permission_mode"] == ("acceptEdits",) and back.removes["github"] == ("push",)
    assert compare(Grant(), Grant()) == Change({}, {}, {"access": ("locked",), "permission_mode": ("dontAsk",),
                                                       "all_repos": (False,), "checkout": (False,)})
    assert compare(Grant(access="locked"), Grant(access="full")).adds == {"access": ("full",)}
    assert compare(Grant(all_repos=False), Grant(all_repos=True)).widens
    assert compare(Grant(checkout="pr"), Grant(checkout="new-branch")).adds == {"checkout": ("new-branch",)}
    assert not compare(Grant(checkout="pr"), Grant(checkout=False)).widens


WORKFLOWS = sorted((Path(__file__).resolve().parents[1] / "agents" / "workflows").glob("*.toml"))


@pytest.mark.parametrize("path", WORKFLOWS, ids=[p.stem for p in WORKFLOWS])
def test_every_workflow_file_round_trips_with_its_starts_and_launch(path):
    d = parse(path.read_text())
    assert d.launch is not None
    assert parse(emit(d)) == d
    assert [f for f in check(d) if f.kind == "problem"] == []


STARTED = """schema = 1
name = "w"
initial = "look"

[launch]
personas = ["reviewer"]
result = "none"
models = ["sonnet"]
efforts = ["low"]

[[start]]
on = "pr"
label = "Look"
prompt = '''
Look at #{number} in {repo}.
'''

[state.look]
personas = ["reviewer"]
final = true
"""


def _starts_text(extra: str = "", grant: str = "", second: str = "") -> str:
    text = STARTED.replace('label = "Look"', 'label = "Look"' + extra)
    if grant:
        text = text.replace("final = true", "final = true\n\n[state.look.grant]\n" + grant)
    return text + second


def test_starts_parse_and_round_trip():
    d = parse(_starts_text('\nlead = true\nwhen_held = "beside"', second='\n[[start]]\nid = "w-two"\non = "issue"\nlabel = "Two"\nwhen_held = "hide"\n'))
    one, two = d.starts
    assert (one.on, one.label, one.lead, one.when_held, one.prompt) == ("pr", "Look", True, "beside", "Look at #{number} in {repo}.\n")
    assert (two.id, two.on, two.when_held, two.lead) == ("w-two", "issue", "hide", False)
    assert d.launch.personas == ("reviewer",) and d.launch.models == ("sonnet",)
    assert parse(emit(d)) == d
    assert check(d) == [] or all(f.kind == "mark" for f in check(d))


def test_no_starts_named_differs_from_none():
    assert parse(STARTED).starts is not None
    head, _, _ = STARTED.partition("[launch]")
    launch = "[launch]" + STARTED.partition("[launch]")[2].split("[[start]]")[0]
    none = parse(head + "start = []\n\n" + launch + "[state.look]\npersonas = [\"reviewer\"]\nfinal = true\n")
    assert none.starts == ()
    assert "start = []" in emit(none) and parse(emit(none)) == none
    bare = dataclasses.replace(none, starts=None)
    assert parse(emit(bare)).starts is None


@pytest.mark.parametrize("extra, grant, second, needle", [
    ("", "", '\n[[start]]\nid = "w-2"\non = "pr"\nlabel = "look"\n', "has the label 'look' on a pr too"),
    ("", "", '\n[[start]]\non = "pr"\nlabel = "Other"\n', "has the id 'w' too"),
    ("\nlead = true", "", '\n[[start]]\nid = "w-2"\non = "pr"\nlabel = "Other"\nlead = true\n', "leads for a pr already"),
    ('\nstate = "gone"', "", "", "'gone' isn't a state"),
    # FR-104: beside is refused only where the workflow can build on the item; a comment, a label or a rerun isn't building
    ('\nwhen_held = "beside"', 'github = ["push"]', "", "can build on the item (look: GitHub push)"),
    ('\nwhen_held = "beside"', 'github = ["pr.write"]', "", "look: GitHub pr.write"),
    ('\nwhen_held = "beside"', 'checkout = "new-branch"', "", "look: checkout new-branch"),
    ('\nwhen_held = "beside"', 'checkout = "pr-branch"', "", "look: checkout pr-branch"),
    ('\nwhen_held = "beside"', 'access = "full"', "", "full access"),
    ('\nwhen_held = "beside"', 'hub_tools = ["mark_ready"]', "", "look: mark_ready"),
    ('\nwhen_held = "beside"', 'asks_first = ["mark_ready"]', "", "look: mark_ready"),
    ('\nwhen_held = "beside"', 'github = ["pr.comment", "issues.comment"]', "", None),
    ('\nwhen_held = "beside"', 'hub_tools = ["merge_pr", "comment_pr"]', "", "look: merge_pr"),
    ('\nwhen_held = "beside"', 'asks_first = ["close_pr"]', "", "look: close_pr"),
    ('\nwhen_held = "beside"', 'github = ["merge"]', "", "look: GitHub merge"),
    ('\nwhen_held = "beside"', 'hub_tools = ["comment_pr", "comment_issue", "label_issue", "rerun"]', "", None),
    ('\nwhen_held = "beside"', 'asks_first = ["comment_pr"]', "", None),
    ('\nwhen_held = "beside"', 'checkout = "pr"', "", None),
    ('\nwhen_held = "hide"\nask_move = "look"', "", "", "only a start that asks the owner"),
    ("", "", "", None),
])
def test_check_starts_refuses(extra, grant, second, needle):
    found = [f.text for f in check(parse(_starts_text(extra, grant, second))) if f.kind == "problem"]
    if needle is None:
        assert found == []
    else:
        assert any(needle in t for t in found), found


def test_beside_is_allowed_with_reads_and_hub_only_tools():
    text = _starts_text('\nwhen_held = "beside"', 'github = ["pr.read", "read"]\nhub_tools = ["read_workflow", "request_move"]')
    assert [f for f in check(parse(text)) if f.kind == "problem"] == []


TWO_STEP = '''schema = 1
name = "w"
initial = "a"
[[start]]
on = "issue"
label = "Go"
when_held = "beside"
[state.a]
[state.a.grant]
hub_tools = ["get_issue"]
[[state.a.exit]]
to = "b"
decided_by = "hand"
[state.b]
final = true
[state.b.grant]
hub_tools = ["get_issue"%s]
'''


def test_beside_is_refused_when_any_state_of_its_workflow_builds_on_the_item():
    found = [f.text for f in check(parse(TWO_STEP % ', "mark_ready"')) if f.kind == "problem"]
    assert any("its workflow can build on the item (b: mark_ready)" in t for t in found), found
    assert [f for f in check(parse(TWO_STEP % ', "comment_issue"')) if f.kind == "problem"] == []
    assert [f for f in check(parse(TWO_STEP % "")) if f.kind == "problem"] == []


MANAGER = '''schema = 1
name = "%s"
initial = "a"
[state.a]
final = true
[state.a.grant]
hub_tools = ["get_issue"]
[[state.a.manages]]
name = "m"
prompt = "Hand back what you find."
persona = "triager"
workflow = "%s"
'''


def _leaf_workflow(name: str, grant: str) -> str:
    return f'schema = 1\nname = "{name}"\ninitial = "a"\n[state.a]\nfinal = true\n[state.a.grant]\n{grant}\n'


def test_a_workflow_builds_through_the_workflows_it_manages_however_deep():
    from hubd.machine import builds
    lib = {"top": parse(MANAGER % ("top", "mid")), "mid": parse(MANAGER % ("mid", "eng")),
           "eng": parse(_leaf_workflow("eng", 'checkout = "new-branch"')), "reader": parse(_leaf_workflow("reader", 'checkout = "pr"'))}
    assert builds(lib["eng"]) == ["a: checkout new-branch"]
    assert builds(lib["top"]) == []  # its own states only: the library resolves the rest
    assert builds(lib["top"], lib.get) == ["m (mid) › m (eng) › a: checkout new-branch"]
    lib["mid"] = parse(MANAGER % ("mid", "reader"))
    assert builds(lib["top"], lib.get) == []
    # a cycle ends; a workflow the hub doesn't know counts as building
    lib["mid"] = parse(MANAGER % ("mid", "top"))
    assert builds(lib["top"], lib.get) == []
    assert builds(parse(MANAGER % ("lone", "gone")), lib.get) == ["m (gone): a workflow the hub doesn't know"]


def test_a_start_on_a_named_final_state_is_refused_but_a_one_state_workflow_starts_in_its_only_state():
    assert [f for f in check(parse(STARTED)) if f.kind == "problem"] == []
    text = STARTED.replace('label = "Look"', 'label = "Look"\nstate = "look"')
    assert any("is final" in f.text for f in check(parse(text)))


def test_parse_refuses_a_bad_start():
    with pytest.raises(DefinitionError, match="when_held"):
        parse(_starts_text('\nwhen_held = "never"'))
    with pytest.raises(DefinitionError, match="on"):
        parse(STARTED.replace('on = "pr"', 'on = "galaxy"'))


def test_exits_of_child_first(impl):
    assert [e.to for e in exits_of(impl, "review")] == ["fix", "merge-ready", "escalated", "escalated"]
    assert exits_of(impl, "review")[-1].decided_by == "judge"
    assert exits_of(impl, "merged") == []


@pytest.mark.parametrize("expr,terms", [
    ("pr.open", [("pr.open", "==", True)]),
    ("not pr.open", [("pr.open", "==", False)]),
    ("pr.checks == pass", [("pr.checks", "==", "pass")]),
    ("rounds.merge-ready<3", [("rounds.merge-ready", "<", 3)]),
    ("time.work > 7200 or not branch.pushed", [("time.work", ">", 7200), ("branch.pushed", "==", False)]),
    ("managed.reviewer.verdict != fail", [("managed.reviewer.verdict", "!=", "fail")]),
    ("pr.open == false", [("pr.open", "==", False)]),
])
def test_parse_requires(expr, terms):
    assert parse_requires(expr) == Requirement(tuple(Term(*t) for t in terms))


@pytest.mark.parametrize("expr", ["", "or", "pr.open or", "not", "not not pr.open", "pr.open ==", "== pr.open",
                                  "pr.open == true == true", "pr.checks > pass", "rounds.review == many", "pr.nope",
                                  "pr.checks == pass and pr.open", "pr.checks == 'pass'", "rounds.a.b < 1"])
def test_parse_requires_refuses(expr):
    with pytest.raises(DefinitionError):
        parse_requires(expr)


def test_requirement_holds():
    r = parse_requires("rounds.review >= 3 or pr.checks == fail")
    assert r.holds({"rounds.review": 3}) and r.holds({"pr.checks": "fail", "rounds.review": 0})
    assert not r.holds({"rounds.review": 2}) and not r.holds({}) and not r.holds({"rounds.review": True})


def test_feed_signals_agree_with_the_feed():
    kinds = {s.split(":")[1].split(".")[1] for s in machine.SIGNALS if s.startswith("feed:")}
    assert kinds == set(feed.WHATS)
    assert "feed:run.run" in machine.SIGNALS and "feed:issue.run" not in machine.SIGNALS
    assert "feed:issue.checks" not in machine.SIGNALS and "feed:pr.labels" in machine.SIGNALS


def _kinds(rows):
    return [(r.kind, r.state, r.exit, r.to, r.fields) for r in rows]


def test_outline_diff_same(impl):
    rows = outline_diff(impl, impl)
    assert {r.kind for r in rows} == {"same"}
    assert [(r.state, r.exit) for r in rows][:3] == [("work", None), ("work", 1), ("implement", None)]


def test_outline_diff_kinds(impl):
    review = impl.states["review"]
    e1, e2, e3 = review.exits
    new_review = dataclasses.replace(
        review, exits=(e2, e1, dataclasses.replace(e3, approve="owner"), Exit("abandoned", "hand")), context="keep")
    states = {k: v for k, v in impl.states.items() if k != "fix"}
    states["review"] = new_review
    states["abandoned"] = machine.State("abandoned", final=True)
    b = dataclasses.replace(impl, states=states)
    rows = [r for r in outline_diff(impl, b) if r.kind != "same"]
    assert ("changed", "review", None, None, ("context",)) in _kinds(rows)
    review_exits = [k for k in _kinds(rows) if k[1] == "review" and k[2] is not None]
    # the two swapped exits: one kept its place relative to the rest, the other moved
    assert review_exits == [("moved", "review", 2, "fix", ()), ("changed", "review", 3, "escalated", ("approve",)),
                            ("added", "review", 4, "abandoned", ())]
    assert ("removed", "fix", None, None, ()) in _kinds(rows) and ("removed", "fix", 1, "review", ()) in _kinds(rows)
    assert ("added", "abandoned", None, None, ()) in _kinds(rows)
    order = [r.state for r in outline_diff(impl, b) if r.exit is None]
    assert order.index("fix") == order.index("review") + 1


def test_outline_diff_one_insert_moves_nothing(impl):
    review = impl.states["review"]
    b = dataclasses.replace(impl, states={**impl.states, "review": dataclasses.replace(
        review, exits=(Exit("merged", "hand"), *review.exits))})
    kinds = [r.kind for r in outline_diff(impl, b) if r.state == "review" and r.exit]
    assert kinds == ["added", "same", "same", "same"]


# ---- FR-012: implementing states are left only with a pull request ---------------------------------

PUSHING = '''
schema = 1
name = "p"
initial = "work"
[state.work]
initial = "make"
[state.work.grant]
tools = ["Read", "Bash"]
github = ["read"]
[state.make]
parent = "work"
[state.make.grant]
github = ["push"]
[[state.make.exit]]
to = "wait"
decided_by = "judge"
when = "It is done"
requires = ["pr.open"]
on = ["turn.end"]
[[state.make.exit]]
to = "gone"
decided_by = "counter"
requires = ["rounds.make > 5"]
on = ["turn.end"]
[[state.make.exit]]
to = "aside"
decided_by = "hand"
[state.wait]
parent = "work"
[[state.wait.exit]]
to = "make"
decided_by = "facts"
requires = ["pr.review == changes_requested", "rounds.make < 4"]
on = ["feed:pr.review"]
[state.aside]
[[state.aside.exit]]
to = "make"
decided_by = "hand"
[state.gone]
final = true
'''


def test_leaving_the_pushing_states_requires_an_open_pull_request():
    # to a state without push, to a final state, back into push, and by hand: all fine as written
    assert _problems(PUSHING) == []
    without = _with(PUSHING, 'requires = ["pr.open"]\non = ["turn.end"]', 'requires = ["pr.checks == pass"]\non = ["turn.end"]')
    assert _problems(without) == ["state.make.exit.1: leaves the states that may push without a pull request: it requires pr.open (FR-012)"]
    # one side of an `or` doesn't make sure of it, `pr.open != false` does
    assert _problems(_with(PUSHING, '["pr.open"]', '["pr.open or rounds.make > 1"]'))
    assert _problems(_with(PUSHING, '["pr.open"]', '["pr.open != false"]')) == []


def test_a_parents_exit_out_of_the_pushing_states_is_held_to_it_too():
    text = _with(PUSHING, '[state.make]', '[[state.work.exit]]\nto = "aside"\ndecided_by = "judge"\nwhen = "It is stuck"\n'
                                          'requires = ["rounds.wait > 1"]\non = ["turn.end"]\n[state.make]')
    assert _problems(text) == ["state.work.exit.1: leaves the states that may push without a pull request: it requires pr.open (FR-012)"]
    # a parent whose own grant holds push: moving among its states needs nothing, leaving them does
    moved = _with(_with(PUSHING, '[state.make.grant]\ngithub = ["push"]', ''), 'github = ["read"]', 'github = ["read", "push"]')
    assert _problems(_with(moved, 'requires = ["pr.open"]\non = ["turn.end"]', 'requires = ["branch.pushed"]\non = ["turn.end"]')) == []


def test_an_exit_on_request_needs_no_signal_and_isnt_shadowed():
    text = _with(PUSHING, '[state.wait]', '[[state.make.exit]]\nto = "wait"\ndecided_by = "facts"\nrequires = ["pr.open"]\n'
                                          'move = "on-request"\n[state.wait]')
    assert _problems(text) == []
    assert any("names no signal" in p for p in _problems(_with(text, 'move = "on-request"\n', '')))


def test_the_default_implement_workflow_passes_its_checks():
    from hubd.agents import Library
    library = Library(Path(__file__).resolve().parents[1] / "agents")
    d = library.workflows["implement"]
    assert [f for f in check(d) if f.kind == "problem"] == []
    # the review → fix → review round is bounded by review's counter on fix's rounds (SC-004)
    assert [e.to for e in d.states["review"].exits] == ["merge-ready", "escalated", "fix"]
    assert d.states["review"].exits[1].requires[0] == "rounds.fix >= 3"
    # one access and one checkout in every state a session can be in: a conversation keeps both
    leaves = [s for s in d.states if d.states[s].initial is None]
    assert {(machine.effective(d, s).access, machine.effective(d, s).checkout) for s in leaves} == {("locked", "new-branch")}
    # push only while implementing and fixing, never merge; merge-ready asks first, as merging is the maintainer's
    assert [s for s in leaves if "push" in machine.effective(d, s).github] == ["implement", "fix"]
    assert not any("merge" in machine.effective(d, s).github for s in leaves)
    assert machine.effective(d, "merge-ready").asks_first == ("merge_pr",)
    assert all(machine.effective(d, s).asks_first == ("merge_pr",) for s in leaves if s != "escalated")  # held before merge-ready: no confirm
    assert all(e.approve == "none" for s in d.states.values() for e in s.exits)
    # without the cycle's counter, the check refuses it
    text = library.workflow_texts["implement"].replace('requires = ["rounds.fix >= 3", "pr.review == changes_requested or managed.reviewer.verdict == fail"]',
                                                       'requires = ["pr.review == changes_requested", "pr.checks == fail"]')
    assert any("has no exit that tests a counter" in p for p in _problems(text))


def test_the_status_line_is_a_top_level_boolean_written_only_when_set():
    """FR-025: off unless set; a text without it reads back byte for byte, so its version doesn't change."""
    assert parse(IMPLEMENT).status is False
    assert "status" not in emit(parse(IMPLEMENT))
    on = parse('status = true\n' + IMPLEMENT)
    assert on.status is True and "\nstatus = true\n" in emit(on)
    with pytest.raises(DefinitionError) as e:
        parse('status = "yes"\n' + IMPLEMENT)
    assert any(p.where == "workflow.status" for p in e.value.problems)


MERGING = '''schema = 1
name = "w"
initial = "work"
[state.work]
[state.work.grant]
hub_tools = ["get_pr", "mark_ready"]
asks_first = ["merge_pr"]
[[state.work.exit]]
to = "merge-ready"
decided_by = "hand"
[state.merge-ready]
final = true
instructions = """If it is still a draft, mark it ready with `mark_ready`. Then call `merge_pr`, which asks on a card. `gh pr view` shows it."""
[state.merge-ready.grant]
hub_tools = ["get_pr"%s]
%s
'''


def test_instructions_that_name_a_tool_the_state_doesnt_grant_are_refused():
    def problems(hub_tools, asks):
        return [f for f in check(parse(MERGING % (hub_tools, asks))) if f.kind == "problem"]
    assert problems(', "mark_ready"', 'asks_first = ["merge_pr"]') == []  # asked first is held: its card is the decision
    [missing] = problems("", 'asks_first = ["merge_pr"]')
    assert missing.where == "state.merge-ready.instructions" and "`mark_ready`, which merge-ready doesn't grant" in missing.text
    [missing] = problems(', "mark_ready"', "")
    assert "`merge_pr`" in missing.text  # named, and neither listed nor asked first
    # a parent's instructions reach every state under it: a holds no merge_pr, so work's naming it is refused for a
    nested = '''schema = 1
name = "w"
initial = "work"
[state.work]
initial = "a"
instructions = "Call `merge_pr` once it passes."
[state.a]
parent = "work"
[[state.a.exit]]
to = "b"
decided_by = "hand"
[state.b]
parent = "work"
final = true
[state.b.grant]
asks_first = ["merge_pr"]
'''
    found = [f for f in check(parse(nested)) if f.kind == "problem"]
    assert [(f.where, "`merge_pr`, which a doesn't grant" in f.text) for f in found] == [("state.work.instructions", True)], found


def test_every_hub_tool_a_shipped_workflow_grants_is_a_tool_of_the_tool_server():
    from app.hub import tools as tools_module
    names = set(tools_module.build(None, None)._tool_manager._tools)
    library = Path(__file__).resolve().parents[1] / "agents" / "workflows"
    for path in sorted(library.glob("*.toml")):
        d = parse(path.read_text())
        for s in d.states.values():
            for key in ("hub_tools", "asks_first"):
                assert set(getattr(s.grant, key)) <= names, (path.name, s.id, key, set(getattr(s.grant, key)) - names)


ENTRY = '''schema = 1
name = "x"
initial = "a"
[state.a]
final = true
[[state.a.manages]]
name = "reviewer"
persona = "reviewer"
workflow = "pr-review"
'''


def _entry_problems(prompt_line: str, need_prompt: bool = True) -> list[str]:
    from hubd.machine import check_entries, parse
    return [f.text for f in check_entries(parse(ENTRY + prompt_line), need_prompt) if f.kind == "problem"]


def test_an_entry_needs_a_prompt_with_known_slots_that_hands_back_by_no_persons_tool():
    """FR-046: the checks refuse a `manages` entry without a prompt, a slot the hub doesn't fill, and a prompt that tells
    the session to hand in by a tool a person-started session hands in with."""
    assert any("reviewer has no prompt" in t for t in _entry_problems(""))
    assert _entry_problems("", need_prompt=False) == []  # a version saved before prompts still loads
    assert _entry_problems('prompt = "Review #{number} of {repo} for {owner} at {head}: {checks}, in {checkout}. {{x}}"') == []
    assert any("{issue} isn't one of {repo}, {number}, {owner}, {head}, {checks}, {checkout}" in t
               for t in _entry_problems('prompt = "Review {issue}."'))
    assert any("isn't one of" in t for t in _entry_problems('prompt = "Review {repo.__class__}."'))
    assert any("names submit_result" in t for t in _entry_problems('prompt = "Hand in with submit_result."'))
    assert any("names submit_drafts" in t for t in _entry_problems('prompt = "Hand in with `submit_drafts`."'))
    assert _entry_problems('prompt = "Hand back with return_result."') == []


def test_an_entrys_prompt_reads_back_the_same_and_checks_is_a_named_reference():
    from hubd.machine import emit, parse
    d = parse(ENTRY + "with = [\"pr\", \"checks\", \"checks.failing\"]\nprompt = '''\nReview #{number}.\n\nRead the diff.\n'''\n")
    m = d.states["a"].manages[0]
    assert m.with_ == ("pr", "checks", "checks.failing") and m.prompt == "Review #{number}.\n\nRead the diff.\n"
    again = parse(emit(d))
    assert again == d and "prompt = '''" in emit(d)
    with pytest.raises(DefinitionError, match="isn't a named reference"):
        parse(ENTRY + 'with = ["brief:review"]\n')


def test_every_shipped_entry_has_its_own_prompt_that_passes_the_checks_and_none_is_a_starts():
    """Each `manages` entry of the shipped workflows says what its session is to do there, and none borrows a start's
    prompt: no shipped entry's prompt is one of the starts' or names a person's hand-in tool."""
    from hubd.agents import Library
    from hubd.machine import check_entries
    lib = Library(Path(__file__).resolve().parents[1] / "agents")
    starts = {st.prompt.strip() for d in lib.workflows.values() for st in d.starts or ()} | {
        d.launch.prompt.strip() for d in lib.workflows.values() if d.launch and d.launch.prompt}
    entries = [(name, s.id, m) for name, d in lib.workflows.items() for s in d.states.values() for m in s.manages]
    assert len(entries) >= 10
    for name, sid, m in entries:
        assert m.prompt.strip(), f"{name} {sid}.{m.name}"
        assert m.prompt.strip() not in starts and "submit_result" not in m.prompt, f"{name} {sid}.{m.name}"
    assert all(check_entries(d) == [] for d in lib.workflows.values())
    reviewer = next(m for name, sid, m in entries if (name, sid, m.name) == ("implementor", "review", "reviewer"))
    assert "{checks}" in reviewer.prompt and "checks" in reviewer.with_ and "don't run again" in reviewer.prompt


def test_no_persona_assumes_how_it_was_started():
    """FR-069: a persona, and what the hub appends to one, says who the session is and how it works. Who reads the result,
    how it is handed in and what has run already belong to the start's or the entry's prompt."""
    agents = Path(__file__).resolve().parents[1] / "agents"
    texts = {p.name: p.read_text() for p in [*(agents / "personas").glob("*.md"), *(agents / n for n in (
        "sandbox.md", "github-token.md", "repositories.md", "private.md", "asking.md", "advisor.md"))]}
    for name, text in texts.items():
        assert "submit_result" not in text and "return_result" not in text, name
        assert not re.search(r"the person (reads|posts)|(checks|CI) (already )?(passed|ran)", text), name
    assert "run the tests" not in texts["reviewer.md"] + texts["sandbox.md"] + texts["qa-engineer.md"]


# ---- triggers (FR-110 to FR-112) ----

TRIGGERED = '''
schema = 1
name = "t"
initial = "s"

[launch]
personas = ["researcher"]
result = "none"

[[start]]
id = "on-pr"
on = "pr"
label = "Look at the pull request"

[[start]]
id = "on-issue"
on = "issue"
label = "Look at the issue"

[[trigger]]
on = ["pr.opened", "pr.updated"]
repos = ["hub"]
labels = ["needs review"]

[[trigger]]
on = ["agent"]
start = "on-issue"

[state.s]
final = true
'''


def trigger_problems(text):
    return [f"{f.where}: {f.text}" for f in check(parse(text)) if f.kind == "problem" and f.where.startswith("trigger")]


def test_triggers_round_trip_and_are_never_inherited():
    d = parse(TRIGGERED)
    assert d.triggers == (machine.Trigger(on=("pr.opened", "pr.updated"), repos=("hub",), labels=("needs review",)),
                          machine.Trigger(on=("agent",), start="on-issue"))
    assert parse(emit(d)) == d and not trigger_problems(TRIGGERED)
    assert machine.trigger_start(d, d.triggers[0], d.starts).id == "on-pr"
    assert machine.trigger_start(d, d.triggers[1], d.starts).id == "on-issue"


@pytest.mark.parametrize("trigger, why", [
    ('on = ["pr.exploded"]', "isn't an event"),
    ('on = []', "at least one event"),
    ('start = "on-pr"', "at least one event"),
    ('on = ["run.failed"]', "no start fits"),
    ('on = ["pr.opened", "issue.opened"]', "no start fits"),
    ('on = ["agent"]', "more than one start fits"),
    ('on = ["pr.opened"]\nstart = "nowhere"', "there is no start"),
    ('on = ["issue.opened"]\nstart = "on-pr"', "another kind of item"),
    ('on = ["pr.opened", "pr.updated"]\nrepos = ["hub"]\nlabels = ["needs review"]', "the same as trigger 1"),
])
def test_what_the_checks_refuse_of_a_trigger(trigger, why):
    got = trigger_problems(TRIGGERED.replace('[state.s]', f'[[trigger]]\n{trigger}\n\n[state.s]'))
    assert any(why in p for p in got), got


def test_an_agent_trigger_needs_an_item_and_a_singleton_has_no_trigger():
    on_repo = TRIGGERED.replace('on = "issue"', 'on = "repo"')
    assert any("needs a start on an issue" in p for p in trigger_problems(on_repo))
    singleton = TRIGGERED.replace('result = "none"', 'result = "none"\nsingleton = "one"')
    assert any("one session of its own" in p for p in trigger_problems(singleton))


def test_no_workflow_the_hub_ships_has_an_event_trigger():
    for path in (Path(__file__).resolve().parents[1] / "agents" / "workflows").glob("*.toml"):
        assert all(t.on == ("agent",) for t in parse(path.read_text()).triggers), path.name


@pytest.mark.parametrize("kind, what, old, new, events", [
    ("issue", "opened", None, "OPEN", ("issue.opened",)),
    ("issue", "state", "OPEN", "CLOSED", ("issue.closed",)),
    ("issue", "state", "CLOSED", "OPEN", ()),
    ("issue", "labels", "0", "1", ("issue.labelled",)),
    ("issue", "labels", "2", "1", ()),
    ("pr", "head", None, None, ("pr.updated",)),
    ("pr", "state", "OPEN", "MERGED", ("pr.merged",)),
    ("pr", "review", "REVIEW_REQUIRED", "CHANGES_REQUESTED", ("pr.changes_requested",)),
    ("pr", "checks", "pending", "failing", ("pr.checks_failed",)),
    ("pr", "checks", "failing", "passing", ("pr.checks_passed",)),
    ("pr", "comments", None, None, ("pr.commented",)),
    ("run", "run", "completed", "timed_out", ("run.failed",)),
    ("run", "run", "completed", "success", ("run.succeeded",)),
    ("run", "run", "in_progress", None, ()),
])
def test_which_events_a_change_of_the_feed_is(kind, what, old, new, events):
    assert machine.events_of({"kind": kind, "what": what, "old": old, "new": new}) == events
    assert what in feed.WHATS


def test_an_entry_needs_no_persona():
    text = '''
schema = 1
name = "o"
initial = "s"
[state.s]
[[state.s.manages]]
name = "helper"
workflow = "h"
prompt = "Help."
[[state.s.exit]]
to = "d"
decided_by = "hand"
[state.d]
final = true
'''
    d = parse(text)
    m = d.states["s"].manages[0]
    assert m.persona == "" and parse(emit(d)) == d and "persona" not in emit(d)
    assert machine.persona_of(m, {"h": {"personas": ["triager", "reviewer"]}}.get) == "triager"
    assert machine.persona_of(dataclasses.replace(m, persona="reviewer"), lambda _n: None) == "reviewer"
