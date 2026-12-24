# SPDX-License-Identifier: GPL-2.0-or-later
"""The card a question or permission request is answered on (page/ask.js): its pure functions run in node, and what it
must keep offering checked in its source."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "app" / "hub" / "static"
ASK = (STATIC / "page" / "ask.js").read_text()
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node isn't installed")
PURE = ("decisionWords", "approval", "valueOf", "answerOf", "answeredQ", "pickOption", "answerBody", "previewOf", "simpleAsk")


def run(body: str):
    functions = [re.search(rf"^export function {name}\(.*?^}}$", ASK, re.S | re.M).group(0).removeprefix("export ") for name in PURE]
    script = "\n".join(functions) + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


@needs_node
def test_what_is_sent_and_when_it_can_be():
    got = run("""
        const one = { question: "Which?", options: [{ label: "A (Recommended)" }, { label: "B" }] };
        const many = { question: "Also?", multiSelect: true, options: [{ label: "x" }, { label: "y" }] };
        const draft = { values: { "Which?": pickOption(one, valueOf({}, one), "B"), "Also?": pickOption(many, pickOption(many, valueOf({}, many), "y"), "x") },
          notes: { "Which?": "  slowly ", "Also?": "  " } };
        return [answerBody([one, many], draft), answeredQ(valueOf({}, one)),
          answeredQ({ picked: ["x"], other: true, text: " " }), answeredQ({ picked: [], other: true, text: "mine" }),
          answerOf({ picked: ["x"], other: false, text: "left behind" })];""")
    assert got == [{"verdict": "answer", "answers": {"Which?": "B", "Also?": ["x", "y"]}, "notes": {"Which?": "slowly"}}, False, False, True, ["x"]]


@needs_node
def test_a_preview_is_shown_whole_and_only_a_change_is_coloured():
    got = run(r"""
        return ["-old\n+new\n same", "```diff\n+added\n```", "- one bullet\n- another", "+----+\n| ab |\n+----+", "```py\nx = 1\n```", "a\n```\nb\n```"].map(previewOf);""")
    assert [p["kind"] for p in got] == ["diff", "diff", "text", "text", "text", "text"]
    assert [(line["sign"], line["text"]) for line in got[0]["lines"]] == [("-", "old"), ("+", "new"), ("", "same")]
    assert got[2]["body"] == "- one bullet\n- another" and got[4]["body"] == "x = 1" and got[5]["body"] == "a\n```\nb\n```"


@needs_node
def test_only_a_bare_choice_is_answered_from_a_list():
    got = run("""
        const q = (over) => ({ question: "?", options: [{ label: "a" }, { label: "b" }], ...over });
        return [simpleAsk("question", [q()]), simpleAsk("permission", []), simpleAsk("question", [q(), q()]), simpleAsk("question", [q({ multiSelect: true })]),
          simpleAsk("question", [q({ options: [{ label: "a", description: "d" }] })]), simpleAsk("question", [q({ options: [{ label: "a", preview: "p" }] })])];""")
    assert got == [True, False, False, False, False, False]


def test_the_card_keeps_every_way_to_answer():
    for words in ("Allow once", "Always allow ${ask.always}", "disabled=${act.busy || ask.too_long}", "ask.always && !ask.too_long", "Deny and send",
                  "You can send it without a reason.", "Steward's pick", "Something else", "This closes the question without an answer.", "<${AskContent} ask=${ask} />"):
        assert words in ASK, words
    assert "answerAt(`a:${ask.id}`, body, where)" in ASK, "answers go through interaction.answer, saying where"
    assert "dangerouslySetInnerHTML" not in ASK and "innerHTML" not in ASK, "a session's words and previews are text"
    # one set of drafts for the card and for the one in the terminal view
    app = (STATIC / "app.js").read_text()
    assert "useDraft(ask.id)" in app and "useDraft(ask.id)" in ASK


def test_an_approval_says_only_what_you_changed():
    go = '{ kind: "go", scope: { actions: ["reboot", "eye-test"], device: "tablet", session: "any" }, ends: { runs: 2 } }'
    got = run(f"""const d = {go};
        return [approval(d, {{}}).body, approval(d, {{ off: ["reboot"], amount: "3", words: " ok " }}).body, approval(d, {{ off: ["reboot", "eye-test"] }}).ready, approval(d, {{ amount: "0" }}).ready,
          approval({{ kind: "merge", scope: {{}} }}, {{}}).body, approval({{ kind: "go", scope: {{ actions: ["reboot"] }}, for_hours: 1 }}, {{}}).body.ends];""")
    assert got[0] == {"verdict": "approve", "words": None, "scope": None, "ends": None}
    assert got[1] == {"verdict": "approve", "words": "ok", "scope": {"actions": ["eye-test"]}, "ends": {"runs": 3}}
    assert got[2:] == [False, False, got[0], None]


def test_a_decision_asks_in_words_and_names_its_commit():
    got = run("""return [decisionWords({ kind: "merge", scope: { repo: "ui", number: 96, head: "4be19a0c2d77aaaa" } }), decisionWords({ kind: "machine.ask", scope: { tool: "merge_pr" } }),
        decisionWords({ kind: "machine.widen", says: "Move on", scope: {} }).title];""")
    assert got[0]["title"] == "Merge ui#96?" and "4be19a0c2d77 only" in got[0]["facts"][0]
    assert "your decision to merge this commit only" in got[1]["facts"][0]
    assert got[2] == "Move on."
