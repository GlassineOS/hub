# SPDX-License-Identifier: GPL-2.0-or-later
"""Notes: `notes find` for a login and for a session that may search them, and the note operations a login applies, in the
words the tool answers.

The tool lives in the workspace and is run as a program, never imported: hubd stays standard
library, and the index stays the tool's own business, in its 0700 cache. Notes and the sources
behind the search never passed the safety scan, so server.py keeps the page's search behind the login check, and lets a
session's token have the tool only when its list has it, which the library gives an action that can't post, send or plan
work, and then without the archive's rows (SECURITY.md, Notes). Writing is a login's alone: a
closed list of operations, each one `notes add` or `notes set` built here from checked fields
(009 FR-006, 005 FR-021); a delete among them names the note that shows the other wrong (009 FR-008). Your own writes from
the page are a second closed list.

The page's list of topics and one topic's claims are read from the files (the tool has no command for either), by a small
strict parser of exactly what noteslib writes: a line it can't read is said to be one, never guessed at.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sys
from pathlib import Path

TOOL = Path("tools") / "notes"
FOLDER = "notes"
MAX_CHARS = 500
MAX_WORDS = 32
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_WARNINGS = 20
MAX_TEXT = 4000  # of one row. The tool cuts archive text itself, but a note's line is as long as it is
TIMEOUT = 60  # seconds. The first search builds the index, and how long that takes isn't measured
WRITE_TIMEOUT = 180  # seconds for one add or set: the tool edits, lints, runs the safety scan and commits under its lock
# The tool's own shapes (noteslib's _TOPIC and _ID): an operation names nothing else.
_TOPIC_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,59}/[A-Za-z0-9][A-Za-z0-9._+-]{0,59}")
_ID_RE = re.compile(r"c[0-9]{1,9}")
MAX_OPS = 30
MAX_IDS = 10
MAX_OP_WORDS = 2000
MAX_WHY = 500
# 009 FR-006: what a session may propose, each mapped to one invocation of the tool. merge and distil are a supersede by
# another name: the new text replaces the first note named and rests on the others, which stay in Current. It can't rest on
# the one it replaces, which goes to Log as it's written, so the tool's lint would refuse it; and with nothing else to rest
# on it would need seen or the person's word, which a session that only reads the notes has neither of. So each names at
# least two. An open item a session adds is its guess (the tool wants provenance for one). What's replaced,
# retracted or closed goes to the topic's Log, marked, as the tool keeps it; a delete leaves only the id, the date and why there,
# so a session proposes one only with the note that shows the other wrong (009 FR-008).
OPS = ("supersede", "merge", "distil", "retract", "delete", "answer", "add")
_REPLACING = ("supersede", "merge", "distil")
_OP_FIELDS = {"supersede": ({"op", "topic", "ids", "words"}, {"why"}), "merge": ({"op", "topic", "ids", "words"}, {"why"}),
              "distil": ({"op", "topic", "ids", "words"}, {"why"}), "retract": ({"op", "topic", "ids", "by", "why"}, set()),
              "delete": ({"op", "topic", "ids", "by", "why"}, set()),
              "answer": ({"op", "topic", "ids", "why"}, set()), "add": ({"op", "topic", "words"}, {"open", "why"})}
_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")
_TOTAL = re.compile(r"([0-9]+) rows? from (.+?)(?:, showing [0-9]+.*)?")
NO_STATE = "no state given"  # a row is never shown as if it were a fact
# What a session's search may show: the notes themselves. The archive's rows ("archive, unreviewed") are the old tree's docs, diaries,
# memory and transcripts, which never passed the scan and hold what tools were asked and answered. A state the tool doesn't name
# here is left out too, since hubd can't say what it is.
NOTE_STATES = ("current", "open", "history", "retracted")


# What the files may cost to read, and how much of them the page gets.
MAX_FILE = 256 * 1024
MAX_TOPICS = 300
MAX_UNREAD = 30
MAX_OPEN_SHOWN = 5
_PART_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,59}")
SECTIONS = ("Current", "Open", "Log")
KINDS = ("seen", "inferred", "guess", "user", "archive")
# What noteslib writes, in exactly this shape.
_DELETED_LINE = re.compile(r"(c[0-9]{1,9}) DELETED ([0-9]{4}-[0-9]{2}-[0-9]{2})(?: by (c[0-9]{1,9}))?: (\S.*)")
_MARKS = (("retracted", re.compile(r"(?<!\S)RETRACTED ([0-9]{4}-[0-9]{2}-[0-9]{2}) by (c[0-9]{1,9}): (.*)$")),
          ("replaced", re.compile(r"(?<!\S)REPLACED ([0-9]{4}-[0-9]{2}-[0-9]{2}) by (c[0-9]{1,9})\.()$")),
          ("closed", re.compile(r"(?<!\S)CLOSED ([0-9]{4}-[0-9]{2}-[0-9]{2}):() (.*)$")),
          ("out", re.compile(r"(?<!\S)OUT ([0-9]{4}-[0-9]{2}-[0-9]{2}): rested on (c[0-9]{1,9})\.()$")))


class NotesError(Exception):
    pass


class NotesUnknown(NotesError):
    """A write that was stopped before the tool answered: it may or may not have gone in."""


def words_of(value) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        raise NotesError("say what to look for")
    try:
        value.encode("utf-8")  # it goes on a command line
    except UnicodeEncodeError:
        raise NotesError("what to look for has a character that can't be searched for") from None
    if len(value) > MAX_CHARS or "\0" in value:
        raise NotesError(f"what to look for has to be text of at most {MAX_CHARS} characters")
    words = value.split()
    if len(words) > MAX_WORDS:
        raise NotesError(f"that's more than {MAX_WORDS} words")
    return words


def limit_of(value) -> int:
    if value is None:
        return DEFAULT_LIMIT
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_LIMIT:
        raise NotesError(f"the limit is a number from 1 to {MAX_LIMIT}")
    return value


def _capped(text: str) -> str:
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]} ..."


def _row(line: str) -> dict:
    """One row as the page shows it. The state is always words, and text stays text."""
    try:
        row = json.loads(line)
    except ValueError:
        row = None
    if not isinstance(row, dict):
        raise NotesError("the notes tool answered with something that isn't a row, so nothing is shown. Does the tool match this hub?")
    def word(key: str) -> str:
        return row[key] if isinstance(row.get(key), str) else ""
    where = word("where")
    # 009 FR-003: a note's topic is where it lives, before the line number; a date only when the tool gives one.
    topic = where.rsplit(":", 1)[0] if _TOPIC_RE.fullmatch(where.rsplit(":", 1)[0]) else ""
    return {"state": word("state").strip() or NO_STATE, "where": _capped(where), "label": _capped(word("label")), "text": _capped(word("text")),
            "topic": topic, "date": word("date")[:40]}


class OpError(Exception):
    pass


def _one_line(value, what: str, limit: int) -> str:
    from .agents import _draws_nothing  # here, not at the top: agents imports results, which imports this module
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise OpError(f"{what} is text of 1 to {limit} characters")
    # The card shows every op's words, and they go into the shared notes: nothing in them may be hidden from you. The same
    # test agents.py holds messages to, with the blanks no category gives away (U+2800, U+3164, variation selectors).
    if any(_draws_nothing(c) for c in value):
        raise OpError(f"{what} can't hold control characters or invisible ones")
    return " ".join(value.split())


def clean_op(op) -> dict:
    """One proposed operation, as the closed shape the hub shows and applies. A command isn't taken from it: hubd builds it."""
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise OpError(f"an operation is one of {', '.join(OPS)}")
    required, optional = _OP_FIELDS[op["op"]]
    keys = set(op)
    if keys - required - optional or required - keys:
        raise OpError(f"{op['op']} has {', '.join(sorted(required))}{' and may have ' + ', '.join(sorted(optional)) if optional else ''}, "
                      f"not {', '.join(sorted(keys - required - optional)) or 'without ' + ', '.join(sorted(required - keys))}")
    if not isinstance(op["topic"], str) or not _TOPIC_RE.fullmatch(op["topic"]):
        raise OpError("a topic is AREA/TOPIC, as the notes tool names it")
    out = {"op": op["op"], "topic": op["topic"]}
    if "ids" in required:
        ids = op["ids"]
        if not isinstance(ids, list) or not 0 < len(ids) <= MAX_IDS or not all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids) \
                or len(set(ids)) != len(ids):
            raise OpError(f"ids are 1 to {MAX_IDS} different note ids, as cN")
        if op["op"] in ("retract", "delete", "answer") and len(ids) != 1:
            raise OpError(f"{op['op']} is about one note")
        if op["op"] in _REPLACING and len(ids) < 2:
            raise OpError(f"{op['op']} names the note it replaces, then at least one current note the new words rest on: "
                          "a note can't rest on the one it replaces")
        out["ids"] = list(ids)
    if "by" in required:
        if not isinstance(op["by"], str) or not _ID_RE.fullmatch(op["by"]) or op["by"] in out["ids"]:
            raise OpError("by is the id of the note that shows it wrong")
        out["by"] = op["by"]
    if "words" in keys:
        out["words"] = _one_line(op["words"], "the words", MAX_OP_WORDS)
    if "why" in keys:
        out["why"] = _one_line(op["why"], "why", MAX_WHY)
    if "open" in keys:
        if not isinstance(op["open"], bool):
            raise OpError("open is true or false")
        out["open"] = op["open"]
    return out


def argv_of(op: dict) -> list[str]:
    """The tool's arguments for a clean op. Values follow `=` or `--`, so no text the session wrote can be read as a flag."""
    kind, topic = op["op"], op["topic"]
    if kind in _REPLACING:
        return ["set", f"--replaces={op['ids'][0]}", f"--inferred={','.join(op['ids'][1:])}", "--", topic, op["words"]]
    if kind in ("retract", "delete"):
        return ["set", f"--{kind}={op['ids'][0]}", f"--by={op['by']}", f"--why={op['why']}", "--", topic]
    if kind == "answer":
        return ["set", f"--close={op['ids'][0]}", f"--why={op['why']}", "--", topic]
    return ["add", *(["--open", "--guess"] if op.get("open") else []), "--", topic, op["words"]]


def command_of(op: dict) -> str:
    """What the card shows for an op: exactly what hubd runs, from the workspace."""
    return " ".join(["notes", *(_quote(a) for a in argv_of(op))])


def _quote(arg: str) -> str:
    return arg if re.fullmatch(r"[A-Za-z0-9_./=,:+-]+", arg) else "'" + arg.replace("'", "'\\''") + "'"


# --- reading a topic -----------------------------------------------------------------------------------------------
def _bracket_end(words: str) -> int | None:
    depth = 0
    for at, char in enumerate(words):
        depth += (char == "[") - (char == "]")
        if depth == 0:
            return at
    return None


def _evidence(value: str) -> dict:
    found: dict[str, list[str]] = {}
    for part in re.split(r",\s*(?=[A-Za-z]+=)", value):
        key, equals, said = part.partition("=")
        if equals and said.strip():
            found.setdefault(key.strip(), []).append(said.strip())
    return {k: ", ".join(found[k]) for k in ("base", "cmd", "art") if k in found}


def _claim(words: str, section: str, day: str | None) -> tuple[dict | None, str | None]:
    """One bullet: the claim or log line it is, or why it can't be read."""
    out = {"id": None, "section": section, "date": day, "kind": None, "value": "", "evidence": {}, "text": "",
           "state": {"Current": "current", "Open": "open", "Log": "log"}[section], "by": None, "why": None, "when": None, "rests": []}
    if not words:
        return None, "a bullet with nothing in it"
    if m := _DELETED_LINE.fullmatch(words):
        if section != "Log":
            return None, "what's left of a deleted claim belongs in Log"
        out.update(id=m[1], state="deleted", when=m[2], by=m[3], why=m[4])
        return out, None
    if m := re.match(r"(c[0-9]{1,9})\s+", words):
        if words[m.end():].startswith("[") or section != "Log":
            out["id"], words = m[1], words[m.end():]
    kind_word = words[1:].split("]")[0].partition(":")[0].strip() if words.startswith("[") else ""
    if not words.startswith("[") or (section == "Log" and not out["id"] and kind_word not in KINDS):
        if section != "Log" or out["id"]:
            return None, "no provenance: seen, inferred, guess, user or archive"
    else:
        end = _bracket_end(words)
        if end is None:
            return None, "the bracket opening the provenance never closes"
        kind, _, value = words[1:end].partition(":")
        kind, value = kind.strip(), value.strip()
        if kind not in KINDS:
            return None, "provenance that isn't seen, inferred, guess, user or archive"
        words = words[end + 1:].strip()
        out.update(kind=kind, value=value)
        if kind == "seen":
            out["evidence"] = _evidence(value)
        elif kind == "inferred":
            out["rests"] = [w.strip() for w in value.split(",") if _ID_RE.fullmatch(w.strip())]
    for state, mark in _MARKS:
        if found := mark.search(words):
            words = words[:found.start()].rstrip()
            out.update(state=state, when=found[1], by=found[2] or None, why=found[3] or None)
            break
    if not words:
        return None, "nothing is said after the provenance"
    out["text"] = words
    return out, None


def parse_topic(text: str) -> tuple[list[dict], list[dict]]:
    """Claims and log lines, and the lines that can't be read (their numbers and why, never their words)."""
    claims: list[dict] = []
    unread: list[dict] = []
    raw: list[list] = []  # [line, section, day, words]
    section = day = None
    seen: list[str] = []
    current = None

    def bad(number: int, why: str) -> None:
        unread.append({"line": number, "why": why})

    for number, line in enumerate(text.split("\n"), 1):
        line = line.removesuffix("\r")
        if not line.strip():
            current = None
        elif line.startswith("## "):
            current, day, name = None, None, line[3:].strip()
            section = name if name in SECTIONS and name not in seen else None
            if section is None:
                bad(number, "a heading that isn't Current, Open or Log, once each")
            seen.append(name)
        elif line.startswith("### "):
            current, day = None, line[4:].strip()
            if section != "Log" or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                bad(number, "a dated heading belongs in Log, as YYYY-MM-DD")
                day = None
        elif line.startswith("# ") and not seen:
            current = None
        elif line.startswith("- "):
            if section is None:
                bad(number, "a bullet outside Current, Open and Log")
                current = None
            else:
                current = [number, section, day, line[2:].strip()]
                raw.append(current)
        elif line[0].isspace() and current:
            current[3] = f"{current[3]} {line.strip()}"
        else:
            bad(number, "neither a claim nor a heading")
            current = None
    for name in SECTIONS:
        if name not in seen:
            bad(0, f"the section {name} is missing")
    ids: set[str] = set()
    for number, where, when, words in raw:
        claim, why = _claim(words, where, when)
        if claim is None:
            bad(number, why)
            continue
        claim["line"] = number
        if claim["id"] in ids:
            bad(number, f"{claim['id']} is used twice")
            continue
        if claim["id"]:
            ids.add(claim["id"])
        if claim["section"] != "Log":
            if claim["state"] not in ("current", "open"):
                bad(number, f"{claim['id']} carries a mark that belongs in Log")
                continue
            if claim["section"] == "Current" and claim["kind"] in ("guess", "archive"):
                bad(number, f"{claim['id']} is a {claim['kind']}, which can't be in Current")
                continue
        claims.append(claim)
    return claims, sorted(unread, key=lambda u: u["line"])[:MAX_UNREAD]


def _consequences(claims: list[dict]) -> None:
    """What goes with each claim, as the tool's own rules have it: what rests on it leaves Current (noteslib._dependents),
    and a claim that showed another wrong can't be deleted."""
    current = [c for c in claims if c["section"] == "Current" and c["id"]]
    for claim in claims:
        falls: list[str] = []
        grew = bool(claim["id"])
        while grew:
            grew = False
            for other in current:
                if other["id"] != claim["id"] and other["id"] not in falls and set(other["rests"]) & {claim["id"], *falls}:
                    falls.append(other["id"])
                    grew = True
        claim["falls"] = falls
        shown = [c["id"] for c in claims if claim["id"] and c["id"] != claim["id"] and c["state"] in ("retracted", "deleted")
                 and c["by"] == claim["id"]]
        claim["delete_blocked"] = (f"It is what showed {', '.join(shown)} wrong, so the tool won't delete it: retract it instead."
                                   if shown else None)


def _read_nofollow(name: str, dir_fd: int) -> tuple[str | None, str | None]:
    """A topic file's text, or why not. Never through a link, never a pipe, never more than MAX_FILE."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except OSError as e:
        return None, f"it can't be opened: {e.strerror}"
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return None, "it isn't a file"
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        return None, f"it is larger than {MAX_FILE // 1024} KiB"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "it isn't UTF-8 text"


class _Area:
    """notes/<area>, opened without following a link."""

    def __init__(self, root: Path, area: str):
        self.root, self.area = root, area

    def __enter__(self) -> int:
        top = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            self.fd = os.open(self.area, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=top)
        finally:
            os.close(top)
        return self.fd

    def __exit__(self, *_):
        os.close(self.fd)


# --- your own writes -------------------------------------------------------------------------------------------------
# What the page may write for you, each one tool run built from checked fields. The tool lints, scans and commits, so what it
# wouldn't take from a terminal it doesn't take from here.
_BASE_RE = re.compile(r"[A-Za-z0-9._+-]{1,80}")
_ART_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,119}")
MAX_CMD = 300
_WRITE_FIELDS = {"add": ({"topic", "words", "how", "open"}, {"base", "cmd", "art", "rests"}),
                 "correct": ({"topic", "words", "id", "open"}, set()), "retract": ({"topic", "id", "by", "why"}, set()),
                 "close": ({"topic", "id", "why"}, set()), "delete": ({"topic", "id", "why"}, {"by"})}


def write_argv(fields) -> list[str]:
    """The tool's arguments for one write of yours. Values follow `=` or `--`, as argv_of's do."""
    action = fields.get("action") if isinstance(fields, dict) else None
    if action not in _WRITE_FIELDS:
        raise OpError(f"a write is one of {', '.join(_WRITE_FIELDS)}")
    required, optional = _WRITE_FIELDS[action]
    given = {k for k, v in fields.items() if k != "action" and v not in (None, "", [])}
    if "open" in required and fields.get("open") is False:
        given.add("open")
    if given - required - optional or required - given:
        raise OpError(f"{action} takes {', '.join(sorted(required | optional))}: "
                      f"{', '.join(sorted(given - required - optional)) or 'missing ' + ', '.join(sorted(required - given))}")
    topic = fields["topic"]
    if not isinstance(topic, str) or not _TOPIC_RE.fullmatch(topic) or topic.endswith(".md"):
        raise OpError("a topic is AREA/TOPIC, as the notes tool names it")

    def claim_id(key: str) -> str:
        if not isinstance(fields.get(key), str) or not _ID_RE.fullmatch(fields[key]):
            raise OpError(f"{key} is a note's id, as cN")
        return fields[key]

    if "open" in required and not isinstance(fields["open"], bool):
        raise OpError("open is true or false")
    if action == "correct":
        return ["set", f"--replaces={claim_id('id')}", "--user", *(["--open"] if fields["open"] else []), "--", topic,
                _one_line(fields["words"], "the words", MAX_OP_WORDS)]
    if action in ("retract", "close", "delete"):
        why = _one_line(fields["why"], "the reason", MAX_WHY)
        claim = claim_id("id")
        if action == "close":
            return ["set", f"--close={claim}", f"--why={why}", "--", topic]
        by = [f"--by={claim_id('by')}"] if fields.get("by") else []
        if by and fields["by"] == claim:
            raise OpError("a note can't show itself wrong")
        return ["set", f"--{action}={claim}", *by, f"--why={why}", "--", topic]
    words = _one_line(fields["words"], "the words", MAX_OP_WORDS)
    how = fields["how"]
    allowed = {"seen": {"base", "cmd", "art"}, "inferred": {"rests"}, "user": set(), "guess": set()}
    if how not in allowed:
        raise OpError("how you know it is seen, inferred, user or guess")
    if (given & {"base", "cmd", "art", "rests"}) - allowed[how]:
        raise OpError(f"{how} takes no {', '.join(sorted((given & {'base', 'cmd', 'art', 'rests'}) - allowed[how]))}")
    if how == "guess" and not fields["open"]:
        raise OpError("a guess can't be filed as known: put it under open questions")
    if how == "seen":
        base = fields.get("base")
        if not isinstance(base, str) or not _BASE_RE.fullmatch(base):
            raise OpError("seen names the system version it was seen on: letters, digits, dots and dashes")
        parts = [f"base={base}"]
        if fields.get("cmd"):
            parts.append(f"cmd={_one_line(fields['cmd'], 'the command', MAX_CMD)}")
        if fields.get("art"):
            if not isinstance(fields["art"], str) or not _ART_RE.fullmatch(fields["art"]):
                raise OpError("a saved result is named as art names it")
            parts.append(f"art={fields['art']}")
        if len(parts) == 1:
            raise OpError("seen needs a command or a saved result that shows it")
        tag = f"--seen={', '.join(parts)}"
    elif how == "inferred":
        rests = fields.get("rests")
        if not isinstance(rests, list) or not 0 < len(rests) <= MAX_IDS or not all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in rests):
            raise OpError(f"inferred names 1 to {MAX_IDS} notes it follows from")
        tag = f"--inferred={','.join(rests)}"
    else:
        tag = f"--{how}"
    return ["add", "--open", tag, "--", topic, words] if fields["open"] else ["set", tag, "--", topic, words]


class Notes:
    def __init__(self, workspace: Path, timeout: float = TIMEOUT, write_timeout: float = WRITE_TIMEOUT):
        self.workspace = Path(workspace)
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.finding = 0  # searches under way: each brings the tool's index up to date first (009 FR-004)
        self.last: dict | None = None  # totals of a login's last search's rows, counts only (009 FR-005); never a session's

    def missing(self, then: str = "Nothing was searched.") -> str | None:
        """Words for what isn't there yet, as neither has to be, and this creates neither."""
        tool, folder = self.workspace / TOOL, self.workspace / FOLDER
        if not tool.is_file():
            return f"The notes tool isn't in this workspace yet: there's no {tool}. {then}"
        if not folder.is_dir():
            return f"There are no notes yet: there's no {folder}. {then}"
        return None

    # --- the files: what topics there are, and one of them ----------------------------------------------------------
    def _list(self) -> tuple[list[tuple[str, str]], bool]:
        root = self.workspace / FOLDER
        found: list[tuple[str, str]] = []
        with os.scandir(root) as areas:
            names = sorted(a.name for a in areas if _PART_RE.fullmatch(a.name) and a.is_dir(follow_symlinks=False))
        for area in names:
            try:
                with _Area(root, area) as fd:
                    files = sorted(os.listdir(fd))
                    for file in files:
                        name = file.removesuffix(".md")
                        if file.endswith(".md") and _PART_RE.fullmatch(name) and stat.S_ISREG(os.stat(file, dir_fd=fd, follow_symlinks=False).st_mode):
                            found.append((area, name))
            except OSError:
                continue
            if len(found) > MAX_TOPICS:
                return found[:MAX_TOPICS], True
        return found, False

    def _read(self, area: str, name: str) -> tuple[list[dict], list[dict]]:
        try:
            with _Area(self.workspace / FOLDER, area) as fd:
                text, why = _read_nofollow(f"{name}.md", fd)
        except OSError as e:
            text, why = None, f"it can't be opened: {e.strerror}"
        if text is None:
            return [], [{"line": 0, "why": why}]
        claims, unread = parse_topic(text)
        _consequences(claims)
        return claims, unread

    def topics(self) -> dict:
        """Every topic with its counts, and its first open questions."""
        if not (self.workspace / FOLDER).is_dir() or not (self.workspace / TOOL).is_file():
            return {"here": False, "says": self.missing("Nothing was read."), "topics": [], "cut": False}
        try:
            names, cut = self._list()
        except OSError as e:
            raise NotesError(f"the notes folder can't be read: {e.strerror}") from None
        rows = []
        for area, name in names:
            claims, unread = self._read(area, name)
            opened = [c for c in claims if c["state"] == "open"]
            known = [c for c in claims if c["state"] == "current"]
            days = [d for c in claims for d in (c["date"], c["when"]) if d]
            rows.append({"topic": f"{area}/{name}", "area": area, "name": name,
                         "counts": {"known": len(known), "open": len(opened), "history": len(claims) - len(known) - len(opened)},
                         "open": [{"id": c["id"], "text": _capped(c["text"])} for c in opened[:MAX_OPEN_SHOWN]],
                         "updated": max(days) if days else None, "unread": len(unread)})
        return {"here": True, "says": None, "topics": rows, "cut": cut}

    def topic(self, topic) -> dict:
        """One topic's claims, with what each rests on and what would go with it."""
        if not isinstance(topic, str) or not _TOPIC_RE.fullmatch(topic):
            raise NotesError("a topic is AREA/TOPIC, as the notes tool names it")
        area, name = topic.split("/")
        if not (self.workspace / FOLDER).is_dir() or not (self.workspace / TOOL).is_file():
            return {"here": False, "says": self.missing("Nothing was read."), "topic": topic, "claims": [], "unread": []}
        try:
            names, _ = self._list()
        except OSError as e:
            raise NotesError(f"the notes folder can't be read: {e.strerror}") from None
        if (area, name) not in names:
            raise NotesError("there's no such topic")
        claims, unread = self._read(area, name)
        for claim in claims:
            claim["text"] = _capped(claim["text"])
        return {"here": True, "says": None, "topic": topic, "claims": claims, "unread": unread}

    async def write(self, fields) -> dict:
        """A login's press: one write, in the tool's words."""
        if missing := self.missing("Nothing was written."):
            raise NotesError(missing)
        out, err = await self._run(write_argv(fields), self.write_timeout)
        return {"said": (out.strip() or err.strip())[-600:]}

    def status(self) -> dict:
        missing = self.missing()
        return {"here": missing is None, "says": missing, "indexing": self.finding > 0}

    async def find(self, words, limit=None, counted: bool = False, archive: bool = True) -> dict:
        """`counted` is for a login's search: its counts become the totals. A session's search leaves them as they are, so the
        flyout never counts what an Archivist looked for. `archive=False` is for a locked session: it gets the notes' rows and
        none of the archive's, and nothing of the sources the tool names, which are paths on this host (SECURITY.md, Notes)."""
        words, limit = words_of(words), limit_of(limit)
        if missing := self.missing():
            return {"here": False, "says": missing, "rows": [], "total": 0, "warnings": []}
        self.finding += 1
        try:
            out, err = await self._run(["find", "--json", "--limit", str(limit), "--", *words], self.timeout)
        finally:
            self.finding -= 1
        said = err.split("\n")
        # Only on a newline: JSON can hold U+2028 and the like unescaped, and splitlines() would break a row on them.
        rows = [_row(line) for line in out.split("\n") if line.strip()]
        summary = next((m for m in map(_TOTAL.fullmatch, said) if m), None)
        if not archive:
            # The tool ranks the archive after every note, so cutting its rows from the first `limit` leaves every note it found.
            kept = [row for row in rows if row["state"] in NOTE_STATES][:limit]
            everything = len(kept) < len(rows) or not summary or int(summary[1]) <= len(rows)  # no more notes beyond these rows
            if everything:
                return {"here": True, "says": f"{count(len(kept))} in the notes", "rows": kept, "total": len(kept), "warnings": []}
            return {"here": True, "says": f"{count(len(kept))} shown, and more match: ask for a larger limit", "rows": kept,
                    "total": int(summary[1]), "warnings": []}
        by_label: dict[str, int] = {}
        by_topic: dict[str, int] = {}
        for row in rows[:limit]:
            by_label[row["state"]] = by_label.get(row["state"], 0) + 1
            if row["topic"]:
                by_topic[row["topic"]] = by_topic.get(row["topic"], 0) + 1
        if counted:
            self.last = {"by_label": by_label, "by_topic": by_topic, "rows": len(rows[:limit])}
        return {"here": True, "says": f"{count(int(summary[1]))} from {summary[2]}" if summary else f"{count(len(rows))}",
                "rows": rows[:limit], "total": int(summary[1]) if summary else len(rows),
                "warnings": [_capped(line.removeprefix("notes: ")) for line in said if line.startswith("notes: ")][:MAX_WARNINGS]}

    async def totals(self) -> dict:
        """009 FR-005: totals per label and per topic. The tool has no stats command yet, so they're counted from your last
        search's rows here, and `source` says so."""
        if missing := self.missing():
            return {"here": False, "says": missing, "by_label": {}, "by_topic": {}, "source": None, "rows": 0}
        last = self.last or {"by_label": {}, "by_topic": {}, "rows": 0}
        return {"here": True, "says": None, "source": "last-search" if self.last else None, **last}

    async def apply(self, ops: list[dict], progress=None) -> list[dict]:
        """A login's press: each op in order, one tool run each. `progress(n, outcome)` hears each op as it starts (running)
        and as it ends, so whoever keeps the record has it on disk before the next one runs. The first that fails stops the
        rest, which stay to retry, since a later op may rest on an earlier one; so does one whose outcome is unknown."""
        if missing := self.missing():
            raise NotesError(missing)
        done = []
        for n, op in enumerate(ops):
            if progress:
                progress(n, {"state": "running", "said": None})
            try:
                out, err = await self._run(argv_of(op), self.write_timeout)
            except NotesUnknown as e:
                outcome = {"state": "unknown", "said": str(e)[-600:]}
            except NotesError as e:
                outcome = {"state": "failed", "said": str(e)[-600:]}
            else:
                outcome = {"state": "applied", "said": (out.strip() or err.strip())[-600:]}
            if progress:
                progress(n, outcome)
            done.append(outcome)
            if outcome["state"] != "applied":
                break
        return done

    async def _run(self, args: list[str], timeout: float) -> tuple[str, str]:
        env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
        env["GLASSINE_WORKSPACE"] = str(self.workspace)  # the tool's own way of finding its workspace
        try:
            # -I: nothing from hubd's environment or user site. "--": what you typed is only ever words.
            proc = await asyncio.create_subprocess_exec(
                sys.executable or "python3", "-I", str(self.workspace / TOOL), *args,
                cwd=self.workspace, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            raise NotesError(f"the notes tool didn't start: {e}") from None
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            if args[0] != "find":  # it may have committed just before: only a look at the topic tells
                raise NotesUnknown(f"the notes tool gave no answer in {timeout:g} seconds and was stopped, so this may or may "
                                   "not be in the notes: look at its topic, then say which") from None
            raise NotesError(f"the search gave no answer in {timeout:g} seconds and was stopped. "
                             "The first one builds the index: `notes find` in a terminal has no limit.") from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        said = err.decode(errors="replace").strip()
        if proc.returncode != 0:
            raise NotesError(said.removeprefix("notes: ")[-600:] or f"the notes tool stopped with status {proc.returncode}")
        return out.decode(errors="replace"), said


def count(n: int) -> str:
    return f"{n} row" if n == 1 else f"{n} rows"
