# SPDX-License-Identifier: GPL-2.0-or-later
"""A session's headline: where it works, then as what (004). "pim maintainer", "pim#12 reviewer". A workflow's own label is
written for its start button ("Maintain this repository"), and says nothing in a list of sessions."""

ROLES = {"repo-maintainer": "maintainer", "implementor": "implementor", "implementor-pr": "implementor", "engineer": "engineer",
         "pr-engineer": "engineer", "pr-review": "reviewer", "qa-audit": "QA", "workflow-change": "Workflow author",
         "workflow-review": "Workflow reviewer"}


def headline(record: dict) -> str | None:
    """Worked out from what the session was started as, so sessions that run already have it too."""
    config, label = record.get("config") or {}, record.get("title")
    repo, number = config.get("repo"), config.get("number")
    where = f"{repo}#{number}" if repo and number else repo
    role = ROLES.get(config.get("action"))
    if not where:
        return role or label
    if role:
        return f"{where} {role}"
    return f"{where}: {label}" if label else where
