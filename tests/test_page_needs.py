# SPDX-License-Identifier: GPL-2.0-or-later
"""Needs you (003, 014): the one window for everything that waits. The pure parts run in node; the rest is read."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page"
NEEDS = (PAGE / "needs.js").read_text()
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")


def run(body: str):
    parts = [re.search(r"^export function order\(.*?^}$", NEEDS, re.S | re.M)[0], re.search(r"^export function current\(.*?^}$", NEEDS, re.S | re.M)[0],
             re.search(r"^export const inTerminal = .*?;$", NEEDS, re.S | re.M)[0]]
    script = "const waitingOf = (inter, name) => inter.items.filter((r) => r.session === name);\n" + "\n".join(p.removeprefix("export ") for p in parts)
    script += f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


@needs_node
def test_what_holds_up_a_session_comes_first_and_the_oldest_of_it():
    rows = [{"id": "r", "kind": "result", "made": 1}, {"id": "d", "kind": "decision", "made": 2}, {"id": "q2", "kind": "question", "made": 9, "blocking": True},
            {"id": "q1", "kind": "permission", "made": 5, "blocking": True}, {"id": "old", "kind": "question", "made": 0, "blocking": True, "status": "answered"}]
    rows = [{"status": "pending", **r} for r in rows]
    assert run(f"return order({json.dumps(rows)}).map((r) => r.id);") == ["q1", "q2", "d", "r"]


@needs_node
def test_the_next_one_takes_the_place_of_what_was_answered():
    pick = "const rows = [{ id: 'a' }, { id: 'c' }]; const id = (r) => r && r.id;"
    assert run(pick + "return [id(current(rows, 'c', 0)), id(current(rows, 'b', 1)), id(current(rows, 'z', 5)), current([], 'a', 0)];") == ["c", "c", "c", None]


@needs_node
def test_a_session_that_asks_in_its_terminal_is_listed_too():
    nodes = {"a": {"name": "a", "live": "waits"}, "b": {"name": "b", "live": "waits"}, "c": {"name": "c", "live": "working"}, "d": {"name": "d", "live": "waits", "cards": 1}}
    assert run(f"return inTerminal({json.dumps(nodes)}, {{ items: [{{ session: 'b' }}] }}).map((r) => r.id);") == ["t:a"]
    assert run("return inTerminal(null, { items: [] });") == []


def test_a_second_press_never_answers_the_next_one():
    assert "el.inert = true;" in NEEDS and "setTimeout(() => { el.inert = false; el.focus(); }, SETTLE)" in NEEDS
    assert int(re.search(r"const SETTLE = (\d+);", NEEDS)[1]) >= 500


def test_it_is_put_away_with_one_button_and_starts_on_its_heading():
    assert '${n ? "Later" : "Close"}' in NEEDS and 'getElementById("needs-h")' in NEEDS and "useModal(ref);" in NEEDS


def test_it_closes_when_the_last_thing_is_answered():
    assert "if (was > 0 && n === 0 && !past && !stay.current) close();" in NEEDS, "opened with nothing waiting, or on what is past, it stays"


def test_a_card_that_goes_while_you_look_at_it_says_why_until_you_have_read_it():
    """003 FR-029: one vanished after three seconds, and nothing said what had happened."""
    assert "const why = wentWhy(gone);" in NEEDS and "No longer needed." in NEEDS
    assert "const read = () => { stay.current = false; setLeft(null); if (!n) close(); };" in NEEDS
