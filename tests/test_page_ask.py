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
PURE = ("decisionWords", "approval", "valueOf", "answerOf", "answeredQ", "pickOption", "answerBody", "previewOf")


def run(body: str):
    functions = [re.search(rf"^export function {name}\(.*?^}}$", ASK, re.S | re.M).group(0).removeprefix("export ") for name in PURE]
    words = (STATIC / "page" / "flowdef.js").as_uri()
    script = f'import {{ eventWords, listWords }} from "{words}";\n' + "\n".join(functions) + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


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


def test_the_card_keeps_every_way_to_answer():
    for words in ("Allow once", "Always allow ${ask.always}", "disabled=${act.busy || ask.too_long}", "ask.always && !ask.too_long", "Deny and send",
                  "You can send it without a reason.", "Steward's pick", "Something else", "This closes the question without an answer.", "<${AskContent} ask=${ask} />"):
        assert words in ASK, words
    assert "answerAt(`a:${ask.id}`, body, where)" in ASK, "answers go through interaction.answer, saying where"
    assert "dangerouslySetInnerHTML" not in ASK and "innerHTML" not in ASK, "a session's words and previews are text"
    assert "useDraft(ask.id)" in ASK, "what you began survives closing the window"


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


def test_a_start_that_asks_first_says_what_happened_whose_it_is_and_why_it_asks():
    scope = {"workflow": "explain", "label": "Say why it failed", "repo": "images", "number": 4033, "event": "run.failed", "author": "someone",
             "reasons": ["it was opened by someone outside the organization", "it comes from a fork"]}
    card, unknown = (run(f"return decisionWords({json.dumps({'kind': 'workflow.trigger', 'scope': s})});") for s in (scope, {**scope, "author": None}))
    assert card["who"] == "explain" and card["title"] == "Start Say why it failed on images run 4033?" and card["yes"] == "Start it"
    assert card["because"] == "It asks you first because it was opened by someone outside the organization and it comes from a fork."
    assert card["facts"][0] == "What happened: a run fails. It is by someone."
    assert "can’t tell whose" in unknown["facts"][0]


def test_a_tool_calls_card_offers_always_only_where_the_hub_does():
    assert 'd.kind === "machine.ask" && d.scope.always && html`<button' in ASK and "send({ ...a.body, always: true })" in ASK
    fields = re.search(r"async def interaction_answer.*?fields = .*? in \((.*?)\)\}", (STATIC.parent / "web.py").read_text(), re.S)[1]
    assert '"always"' in fields, "and the web API hands it on"


@needs_node
def test_a_card_that_went_by_itself_says_why_and_one_you_answered_doesnt():
    source = re.search(r"^export (function wentWhy\(.*?^})$", ASK, re.S | re.M).group(1).replace("sent = SENT", "sent")
    row = {"id": "d-1", "kind": "decision", "status": "denied", "handled": None, "detail": {"why_ended": "withdrawn: the implementor is running."}}
    calls = [(row, []), (row, ["d-1"]), ({**row, "handled": {"by": "me"}}, []), ({**row, "status": "pending"}, []), (None, [])]
    script = source + "\nconsole.log(JSON.stringify([" + ", ".join(f"wentWhy({json.dumps(r)}, new Set({json.dumps(s)}))" for r, s in calls) + "]));"
    got = json.loads(subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert got == ["The implementor is running.", None, None, None, None]
