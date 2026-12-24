# SPDX-License-Identifier: GPL-2.0-or-later
"""What sessions reported, on the Steward's page (page/problems.js), and the card about one (page/ask.js)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def run(script: str):
    return json.loads(subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


def test_each_report_says_where_it_stands_and_only_open_ones_are_counted():
    source = (PAGE / "problems.js").read_text()
    pure = "\n".join(re.findall(r"^(?:export )?(const (?:OUTCOME|standsAt|problemsLabel) = .*)$", source, re.M))
    got = run(pure + """
      console.log(JSON.stringify([{status: "open"}, {status: "open", read_at: 1}, {status: "person"}, {status: "author"}, {status: "closed", outcome: "ticket"}, {status: "closed", outcome: "declined", by: "you"}, {status: "closed", outcome: "declined", by: "steward"}].map(standsAt)
        .concat([problemsLabel(null), problemsLabel({open: []}), problemsLabel({open: [1, 2]})])));""")
    assert got == ["Not read yet", "The Steward has read it", "Waits for your answer", "The Workflow author drafts a change", "Has an issue", "You closed it", "Stays as it is",
                   "Reported problems", "Reported problems", "Reported problems · 2"]


def test_the_card_says_who_asks_and_who_gets_the_answer():
    source = (PAGE / "ask.js").read_text()
    words = re.search(r"^export (function decisionWords\(.*?^})$", source, re.S | re.M).group(1)
    scope = {"problem": "p-1", "title": "It can't rerun", "session": "ci-1", "repo": "images", "number": 7, "blocking": True, "question": "May it?", "proposal": "Add it."}
    calls = ", ".join(f"decisionWords({json.dumps({'kind': 'problem', 'asked_by': by, 'scope': scope})})" for by in ("steward", None))
    steward, hub = run(f'import {{ eventWords, listWords }} from "{(PAGE / "flowdef.js").as_uri()}";\n{words}\nconsole.log(JSON.stringify([{calls}]));')
    assert steward["title"] == "May it?" and steward["because"] == "Add it." and steward["yes"] == "Do that"
    assert "ci-1 on images#7" in steward["facts"][0] and "holds the session up" in steward["facts"][0] and "Steward" in steward["facts"][1]
    assert "isn’t running" in hub["asks"] and "to the session" in hub["facts"][1]
