# SPDX-License-Identifier: GPL-2.0-or-later
"""A session's headline in lists."""
from hubd.titles import headline


def _of(action, repo=None, number=None, title="Maintain this repository"):
    return headline({"title": title, "config": {"action": action, "repo": repo, "number": number}})


def test_a_session_is_named_by_where_it_works_and_as_what():
    assert _of("repo-maintainer", "pim") == "pim maintainer"
    assert _of("implementor", "pim", 8) == "pim#8 implementor"
    assert _of("pr-review", "pim", 12) == "pim#12 reviewer"
    assert _of("workflow-change") == "Workflow author"


def test_a_workflow_without_a_role_keeps_its_label_after_where():
    assert _of("pr-explain", "pim", 12, "Explain the diff") == "pim#12: Explain the diff"
    assert _of("project-steward", title="Steward") == "Steward"
    assert headline({"config": {"repo": "pim"}}) == "pim" and headline({}) is None
