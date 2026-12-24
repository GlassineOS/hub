# SPDX-License-Identifier: GPL-2.0-or-later
"""What a workflow's rights mean, in words for the person who is asked about them (012 FR-133).

A right without words here is named as it is, never left out: a card may read worse for it, but never says less than it asks."""
from . import machine

LOOKS = frozenset((
    "changes_since", "code_search", "device_status", "docs_index_status", "docs_search", "fetch_commit", "get_issue", "get_pr",
    "get_pr_diff", "get_pr_diff_summary", "get_pr_threads", "get_run", "get_run_log", "list_issues", "list_problems", "list_prs", "list_repo_files",
    "list_running_sessions", "list_runs", "list_sessions", "list_workflows", "map_definition", "map_overview", "map_string",
    "map_usages", "my_suggestions", "new_work_drafts", "notes_find", "open_work", "overview", "rate_limit", "read_draft",
    "read_repo_file", "read_report", "read_workflow", "request_repository", "roadmap", "run_history", "session_summary",
    "work_search", "work_status"))
DOES = {
    "answer_problem": "answer problems that sessions report", "ask_workflow_author": "have a change to a workflow drafted",
    "cancel_run": "cancel a check run", "close_issue": "close an issue", "close_pr": "close a pull request",
    "comment_issue": "comment on an issue", "comment_pr": "comment on a pull request", "create_issue": "open an issue",
    "dispatch_workflow": "start a GitHub workflow", "draft_workflow": "draft a change to a workflow", "edit_comment": "edit a comment",
    "edit_issue": "edit an issue", "escalate_problem": "bring a reported problem to you", "label_issue": "label an issue",
    "mark_ready": "mark a draft pull request as ready for review", "merge_pr": "merge a pull request",
    "message_session": "send a message to a session", "message_started_session": "send a message to a session it started",
    "reopen_issue": "reopen an issue", "rerun": "run checks again",
    "review_pr": "post a review", "roadmap_add": "add to the roadmap", "roadmap_move": "move things on the roadmap",
    "spawn_session": "start another session",
    "tick_item": "tick an item in an issue's list",
}
GITHUB = {
    "issues.write": "open and edit issues", "issues.comment": "comment on issues and pull requests", "issues.label": "label issues",
    "issues.delete": "delete issues", "pr.write": "open and update pull requests", "pr.comment": "comment on issues and pull requests",
    "pr.review": "review pull requests", "pr.label": "label pull requests", "merge": "merge pull requests",
    "runs.write": "start, repeat and cancel check runs", "runs.trigger": "start check runs", "runs.rerun": "run checks again",
    "runs.cancel": "cancel check runs", "runs.approve": "approve check runs of outsiders' code",
    "repo.public": "make a repository public", "repo.delete": "delete a repository",
}
LOOKS_GITHUB = frozenset(("read", "issues.read", "pr.read", "runs.read"))
CLAUDE = {"Read": "read the code", "Grep": "read the code", "Glob": "read the code", "Bash": "run commands in a sandbox",
          "Edit": "change files in its own copy of the code", "Write": "change files in its own copy of the code",
          "AskUserQuestion": None, "Skill": None}  # asking you, and written instructions: nothing to weigh
MERGES = ("merge_pr",)
QUIET = ("plan_work", "suggest_session", "submit_result", "submit_drafts")  # only ever reach you: one line for them all


def _push(g: machine.Grant) -> str:
    return {"new-branch": "push code to a new branch of its own", "pr-branch": "push code to the pull request's branch"}.get(g.checkout, "push code")


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:]


def in_words(g: machine.Grant) -> dict:
    """{may, asks, never}: what a session with this grant may do by itself, what it does only after your yes each time, and
    what a reader would want ruled out."""
    if g.access == "full":
        return {"may": ["Do anything your account on this computer can do: this session isn't limited"], "asks": [], "never": []}
    may, looks, reads, hands = [], False, False, False
    for t in g.tools:
        words = CLAUDE.get(t, f"use {t}")
        if words == CLAUDE["Read"]:
            reads = True
        elif words:
            may.append(words)
    for c in g.github:
        if c in LOOKS_GITHUB:
            looks = True
        else:
            may.append(_push(g) if c == "push" else GITHUB.get(c, f"use GitHub for {c}"))
    for t in g.hub_tools:
        if t in LOOKS:
            looks = True
        elif t in QUIET:
            hands = True
        elif t not in g.asks_first:
            may.append(DOES.get(t, f"use the hub's {t}"))
    if g.all_repos:
        may.append("do this in every repository")
    # what changes nothing comes last, as one line
    calm = [w for on, w in ((reads, "read the code"), (looks, "look up issues, pull requests and documentation"),
                            (hands, "hand you results and suggestions, which do nothing until you act on them")) if on]
    if calm:
        may.append(", ".join(calm[:-1]) + (" and " if len(calm) > 1 else "") + calm[-1])
    asks = [DOES.get(t, f"use the hub's {t}") for t in g.asks_first]
    never = []
    if "push" not in g.github and not {"Edit", "Write"} & set(g.tools):
        never.append("push code")
    if "merge" not in g.github and not any(t in (*g.hub_tools, *g.asks_first) for t in MERGES):
        never.append("merge")
    return {"may": [_sentence(w) for w in dict.fromkeys(may)], "asks": list(dict.fromkeys(asks)), "never": never}


def a(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def persona(name) -> str:
    """A persona as a word in a sentence: `qa-engineer` is a QA engineer."""
    return str(name or "agent").replace("-", " ").replace("qa ", "QA ")
