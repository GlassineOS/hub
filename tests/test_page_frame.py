# SPDX-License-Identifier: GPL-2.0-or-later
"""The frame and the Work page (specs/014): how sessions become threads and what is said about them, run in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")


def run(module: str, body: str):
    """A page module as it is, without its imports: what it takes from app.js and Preact is only used while drawing."""
    source = re.sub(r"^import .*?;\n", "", (PAGE / module).read_text(), flags=re.M | re.S)
    source = re.sub(r"^export (?=function|const)", "", source, flags=re.M)
    stubs = 'const STEWARD = "steward"; const count = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`; const hash = (p, q = {}) => `#/${p}${Object.keys(q).length ? "?" + new URLSearchParams(q) : ""}`;\n'
    out = subprocess.run(["node", "-e", f"{stubs}{source}\nconsole.log(JSON.stringify((() => {{ {body} }})()));"], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def node(name, live="idle", parent=None, **more):
    return {"name": name, "live": live, "parent": parent, "persona": {"id": "engineer", "name": "Engineer", "initials": "En", "family": "build"}, "items": [], "seconds": 60, "started": 1, "cards": 0, **more}


def tree(*nodes):
    return json.dumps({n["name"]: n for n in nodes})


def test_whoever_started_a_session_is_above_it_and_what_asks_comes_first():
    nodes = tree(node("quiet"), node("works", "working"), node("lead"), node("child", "waits", "lead"), node("grandchild", "working", "child"), node("steward", steward=True))
    got = run("frame.js", f"const t = (x) => [x.s.name, x.asks, x.works, x.n, x.kids.map(t)]; return threads({nodes}, () => false).map(t);")
    assert got == [["lead", 1, 1, 3, [["child", 1, 1, 2, [["grandchild", 0, 1, 1, []]]]]], ["works", 0, 1, 1, []], ["quiet", 0, 0, 1, []]]


def test_a_card_counts_before_the_tree_has_caught_up_and_a_loop_ends():
    nodes = tree(node("a", "working"), node("b", "idle"), node("gone", "ended"), node("kept", "ended", kept=True), node("orphan", parent="gone"))
    got = run("frame.js", f"return threads({nodes}, (n) => n === 'b').map((x) => [x.s.name, x.asks]);")
    assert got[0] == ["b", 1] and sorted(n for n, _ in got) == ["a", "b", "kept", "orphan"]
    assert run("frame.js", f"return threads({tree(node('x', parent='x'), node('y', parent='x'))}, () => false).length;") in (0, 1)


def test_the_bell_is_the_only_thing_that_calls_for_you():
    """014 FR-005: one yellow thing, the bell on the bar; a session that waits says so in plain words, and no page asks again."""
    frame = (PAGE / "frame.js").read_text()
    assert run("frame.js", f"return doing({json.dumps(node('a', 'waits'))});") == "Waiting for your answer"
    assert "<${Bell} n=${n} />" in frame and "aria-label=${words}" in frame
    yellow = {}
    for css in PAGE.glob("*.css"):
        rules = re.findall(r"([^{}]+)\{([^{}]*var\(--(?:highlight|ask-bg|ask-line)\)[^{}]*)\}", re.sub(r"/\*.*?\*/", "", css.read_text(), flags=re.S))
        yellow[css.name] = [sel.strip() for sel, _ in rules if ".fr-bell" not in sel and " mark" not in sel]
    assert not any(yellow.values()), yellow
    for js in PAGE.glob("*.js"):
        if js.name not in ("needs.js", "ask.js"):
            assert "<${AskCard}" not in js.read_text() and ">Needs you<" not in js.read_text(), js.name


def test_a_session_is_named_after_its_item_and_a_terminal_after_itself():
    nodes = [node("a", items=[{"role": "holds", "title": "Held"}, {"role": "covers", "title": "Covered"}]), node("b", title="Test the hand-off"), node("c", title="Engineer"), node("sh", persona=None)]
    assert run("frame.js", f"return {json.dumps(nodes)}.map(titleOf);") == ["Covered", "Test the hand-off", "Engineer", "sh"]
    assert run("frame.js", 'return [pieceHref("images#147"), pieceHref("session:a b"), sessionHref("steward")];') == ["#/piece/images%23147", "#/session/a%20b", "#/steward"]


@pytest.mark.parametrize("item,said", [
    ({"kind": "issue"}, ["soft", "Open"]), ({"kind": "pr", "conflicts": True, "checks": "failing"}, ["back", "Conflicts"]),
    ({"kind": "pr", "checks": "failing"}, ["fail", "Checks fail"]), ({"kind": "pr", "ready": True, "checks": "passing"}, ["pass", "Ready to merge"]),
    ({"kind": "pr", "review": "CHANGES_REQUESTED", "checks": "passing"}, ["back", "Changes asked for"]), ({"kind": "pr", "draft": True, "checks": "none"}, ["soft", "Draft"])])
def test_how_an_item_stands(item, said):
    assert run("work.js", f"return standing({json.dumps(item)});") == said


def test_tool_calls_are_one_line_that_says_what_they_were():
    assert run("work.js", 'return [toolWords(["Bash: a", "Bash: b", "Edit: x", "Read: y"]), toolWords(["hub_search: z"]), toolWords(["bash: a", "issue: b"])];') == [
        "Edited 1 file, read 1 file, ran 2 commands", "Used 1 tool", "Ran 1 command, used 1 other tool"]


def test_what_you_lend_is_kept_as_a_sentence():
    got = run("device.js", 'return [lendWords(["reboot", "close-apps"], ["flash-test"], LENGTHS[2], "tablet", "any"), lendWords(["suspend"], [], LENGTHS[0], "any", "hub-7")];')
    assert got == ["Any session may use tablet for an hour: restart it, close apps, flash-test.", "hub-7 may use any device for one run: put it to sleep."]
