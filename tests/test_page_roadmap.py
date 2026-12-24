# SPDX-License-Identifier: GPL-2.0-or-later
"""The Roadmap page's own logic, run in node from the shipped module: what goes into an issue, and what never does."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page" / "roadmap.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def run(body: str):
    functions = [m.group(0).removeprefix("export ") for m in re.finditer(r"^export function \w+\(.*?^}$", PAGE.read_text(), re.S | re.M)]
    script = "\n".join(functions) + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


def step(title, parts=(), after=(), derived=False, ticked=False):
    return {"title": title, "ticked": ticked, "after": list(after), "parts": [{"ref": p} for p in parts], **({"derived": True} if derived else {})}


GOAL = {"version": "v1", "done": [{"text": "It works", "met": False}], "when": None, "after": [], "steps": [step("Design", ["hub#1"]), step("Build", [], [1]), step("Test it", ["hub#9"], derived=True)]}


def test_ticking_a_sign_doesnt_write_derived_steps_into_the_plan():
    got = run(f"""const o = planOf({json.dumps(GOAL)}), p = structuredClone(o); p.done[0].met = true; return [toSend(o, p), stepsChanged(o, p)];""")
    assert got[1] is False and [s["title"] for s in got[0]["steps"]] == ["Design", "Build"]
    assert got[0]["steps"][1]["after"] == [1] and got[0]["done"] == [{"text": "It works", "met": True}]


def test_moving_and_removing_steps_keeps_who_comes_after_whom():
    got = run(f"""const o = planOf({json.dumps(GOAL)}), p = structuredClone(o);
        p.steps.reverse(); const moved = toSend(o, p).steps.map((s) => [s.title, s.after]);
        p.steps = p.steps.filter((s) => s.key !== "s1"); return [moved, toSend(o, p).steps.map((s) => [s.title, s.after])];""")
    assert got == [[["Test it", []], ["Build", [3]], ["Design", []]], [["Test it", []], ["Build", []]]]


def test_only_a_step_without_parts_asks_for_an_issue():
    got = run(f"""const o = planOf({json.dumps(GOAL)}), p = structuredClone(o);
        p.steps[0].file = "epd"; p.steps[1].file = "epd"; p.steps[1].words = "why"; return toSend(o, p).steps.map((s) => [s.file || null, s.words || null]);""")
    assert got[:2] == [[None, None], ["epd", "why"]]


def test_a_draft_follows_the_issue_unless_its_own_sections_changed():
    other = {**GOAL, "version": "v2"}
    theirs = {**GOAL, "version": "v3", "done": [{"text": "Something else", "met": False}]}
    got = run(f"""const o = planOf({json.dumps(GOAL)}), d = {{ base: "v1", orig: o, plan: structuredClone(o) }}; d.plan.done[0].met = true;
        const a = settle(d, {json.dumps(other)}), b = settle(d, {json.dumps(theirs)});
        return [a.base, a.plan.done[0].met, b.base, b.plan.done[0].text];""")
    assert got == ["v2", True, "v1", "It works"]


def test_an_issue_filed_by_a_save_that_failed_isnt_filed_again():
    after = {**GOAL, "version": "v2", "steps": [*GOAL["steps"], step("Ship", ["epd#99"], derived=True)]}
    got = run(f"""const o = planOf({json.dumps(GOAL)}), plan = structuredClone(o);
        plan.steps.push({{ key: "n1", title: "Ship", ticked: false, after: [], parts: [], derived: false, file: "epd", words: "" }});
        const next = settle({{ base: "v1", orig: o, plan }}, {json.dumps(after)});
        return [next.base, toSend(next.orig, next.plan).steps.at(-1)];""")
    assert got[0] == "v2" and got[1]["parts"] == ["epd#99"] and "file" not in got[1]


def test_long_runs_of_done_steps_fold():
    got = run("""const out = runs([1, 1, 1, 1, 0, 1, 1, 0].map((done, i) => ({ done, i })), (s) => s.done, 4);
        return out.map((r) => (r.run ? [r.run.length, r.at] : r.step.i));""")
    assert got == [[4, 0], 4, 5, 6, 7]


def test_one_place_earlier_or_later_within_a_group():
    got = run("""const all = ["a", "x", "b", "y", "c"], group = ["a", "b", "c"];
        return [orderAfter(all, group, "a", -1) === undefined, orderAfter(all, group, "c", 1) === undefined,
          orderAfter(all, group, "b", -1), orderAfter(all, group, "c", -1), orderAfter(all, group, "a", 1)];""")
    assert got == [True, True, None, "x", "b"]


def test_a_goals_word():
    got = run("""const g = (x) => goalStatus({ closed: false, stage: "planned", steps: 2, done: 0, unmet: 0, waits: false, working: 0, moving: false, written: true, ...x })[0];
        return [g({ done: 2 }), g({ done: 2, unmet: 1 }), g({ done: 2, closed: true }), g({ waits: true }), g({ steps: 0 }), g({ working: 2 }), g({}), g({ done: 2, written: false })];""")
    assert got == ["Looks finished", "Needs a look", "Finished", "Waiting for you", "No plan yet", "2 working", "Nobody on it", "Needs a plan"]


def test_an_issues_words_are_text_apart_from_code_and_bold():
    assert run("""return marks("a `b` and **c** <i>d</i>");""") == [["", "a "], ["code", "b"], ["", " and "], ["strong", "c"], ["", " <i>d</i>"]]


def test_a_step_filed_before_a_failure_isnt_filed_again_though_the_goal_is_the_same():
    after = {**GOAL, "steps": [*GOAL["steps"], step("Ship", ["epd#99"], derived=True)]}
    got = run(f"""const o = planOf({json.dumps(GOAL)}), plan = structuredClone(o);
        plan.steps.push({{ key: "n1", title: "Ship", ticked: false, after: [], parts: [], derived: false, file: "epd", words: "" }});
        const d = settle({{ base: "v1", orig: o, plan }}, {json.dumps(after)}); return toSend(d.orig, d.plan).steps.map((s) => [s.title, s.parts, s.file || null]);""")
    assert ["Ship", ["epd#99"], None] in got


def test_what_was_typed_while_a_save_ran_stays_a_draft_of_the_saved_goal():
    saved = {**GOAL, "version": "v2", "done": [{"text": "It works", "met": True}]}
    got = run(f"""const o = planOf({json.dumps(GOAL)}), plan = structuredClone(o); plan.done[0] = {{ text: "It works well", met: true }};
        const d = settle({{ base: "v1", orig: o, plan, savedAs: "v2" }}, {json.dumps(saved)}); return [d.base, d.orig.done, d.plan.done, "savedAs" in d];""")
    assert got == ["v2", saved["done"], [{"text": "It works well", "met": True}], False]
