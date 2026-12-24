"""What's left of a session after it ended: a small record, and Claude Code's own transcript.

Ending a session deletes its folder. The record here is what lets it be found and resumed later.
Transcripts are Claude Code's, and nothing in the hub deletes them.
"""
import json
import os
import re
import time
from pathlib import Path

MAX_RECORDS = 500
LAST_WORDS = 200
MAX_MESSAGES = 200
MAX_MESSAGE = 4000
MAX_SEARCH_BYTES = 200 * 1024 * 1024  # across all transcripts, so one search can't run for minutes
MAX_MATCHES = 50
MAX_TOOL_LINE = 160
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_ID_RE = re.compile(r"[0-9a-fA-F-]{8,64}")


def valid_id(session_id) -> bool:
    return isinstance(session_id, str) and _ID_RE.fullmatch(session_id) is not None


def _messages(path: Path):
    """(role, text) in order. A line that isn't a message, or is cut, is skipped."""
    with path.open("rb") as f:
        for line in f:
            try:
                row = json.loads(line)
                if row.get("type") not in ("user", "assistant"):
                    continue
                content = row["message"]["content"]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            parts = [content] if isinstance(content, str) else [
                b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            ] if isinstance(content, list) else []
            text = "\n".join(parts).strip()
            if text:
                yield row["type"], text


# What a tool call is about, in one line: the first of these its input has.
_FROM_SESSION = re.compile(r"From the ([A-Za-z0-9._ -]{1,100}) session, not from the person\.")
_ABOUT = ("description", "command", "file_path", "path", "pattern", "query", "url", "prompt", "title")


def _talk(path: Path):
    """("user"|"assistant", text) and ("tools", line) in order. What the harness adds to a person's turn isn't said by anyone."""
    with path.open("rb") as f:
        for line in f:
            try:
                row = json.loads(line)
                if row.get("type") not in ("user", "assistant") or row.get("isMeta") or row.get("isSidechain"):
                    continue
                content = row["message"]["content"]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            for block in [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    text = _REMINDER.sub("", block["text"]).strip()
                    if text:
                        yield row["type"], text
                elif block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                    args = block.get("input") if isinstance(block.get("input"), dict) else {}
                    about = next((args[k] for k in _ABOUT if isinstance(args.get(k), str) and args[k].strip()), "")
                    yield "tools", _clip(" ".join(f"{block['name'].removeprefix('mcp__glassine-hub__')}: {about}".split()).removesuffix(":"), MAX_TOOL_LINE)


def _sent_by(text: str) -> str | None:
    """Who a turn came from when it wasn't the person: "the hub", or a session's name."""
    if text.startswith(("From the hub, not from the person", "[From the hub, not from the person")):
        return "the hub"
    match = _FROM_SESSION.match(text)
    return match[1] if match else None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


class History:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.keeps = set  # () -> the names whose records are never pruned
        self._facts: dict[str, tuple] = {}  # transcript path -> (mtime, size, facts): listing reads every transcript

    def add(self, record: dict, how: str) -> None:
        """Called just before a session's folder goes."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        kept = {**record, "how": how, "ended": time.time()}
        path = self.folder / f"{record['session_id']}.json"
        scratch = path.with_suffix(".tmp")
        fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(kept, f)
        scratch.replace(path)
        self._prune()

    def _prune(self) -> None:
        records = sorted(self.folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
        over = len(records) - MAX_RECORDS
        if over <= 0:
            return
        kept = self.keeps()
        for path in records[:over]:
            try:
                if json.loads(path.read_text()).get("name") in kept:
                    continue
            except (OSError, ValueError, AttributeError):
                pass
            path.unlink(missing_ok=True)

    def records(self) -> list[dict]:
        found = []
        if self.folder.is_dir():
            for path in self.folder.glob("*.json"):
                try:
                    found.append(json.loads(path.read_text()))
                except (OSError, ValueError):
                    continue
        return found

    def get(self, session_id) -> dict | None:
        if not valid_id(session_id):
            return None
        try:
            return json.loads((self.folder / f"{session_id}.json").read_text())
        except (OSError, ValueError):
            return None

    def drop(self, session_id) -> None:
        if valid_id(session_id):
            (self.folder / f"{session_id}.json").unlink(missing_ok=True)

    def has_name(self, name: str) -> bool:
        return any(r.get("name") == name for r in self.records())

    def facts(self, path: Path | None) -> dict:
        """Its last words and how many turns you took. Empty if the transcript is gone."""
        if path is None:
            return {"last": None, "turns": 0, "transcript": False}
        try:
            stat = path.stat()
        except OSError:
            return {"last": None, "turns": 0, "transcript": False}
        cached = self._facts.get(str(path))
        if cached and cached[:2] == (stat.st_mtime, stat.st_size):
            return cached[2]
        last, turns = None, 0
        for role, text in _messages(path):
            if role == "assistant":
                last = text
            else:
                turns += 1
        facts = {"last": _clip(last, LAST_WORDS) if last else None, "turns": turns, "transcript": True}
        self._facts[str(path)] = (stat.st_mtime, stat.st_size, facts)
        return facts

    @staticmethod
    def read(path: Path) -> dict:
        messages = list(_messages(path))
        return {"cut": max(0, len(messages) - MAX_MESSAGES),
                "messages": [{"role": r, "text": _clip(t, MAX_MESSAGE)} for r, t in messages[-MAX_MESSAGES:]]}

    @staticmethod
    def talk(path: Path) -> dict:
        """014: a running session's conversation. Tool calls that follow each other are one entry with a line each. What the hub or
        another session typed for the person is marked `by`, from the words hubd puts before it: nobody else's text is theirs."""
        out: list[dict] = []
        for role, text in _talk(path):
            if role == "tools":
                if out and out[-1]["role"] == "tools":
                    out[-1]["lines"].append(text)
                else:
                    out.append({"role": "tools", "lines": [text]})
            else:
                by = _sent_by(text) if role == "user" else None
                out.append({"role": role, "text": _clip(text, MAX_MESSAGE), **({"by": by} if by else {})})
        return {"cut": max(0, len(out) - MAX_MESSAGES), "messages": out[-MAX_MESSAGES:]}

    @staticmethod
    def search(paths: dict[str, Path], words: str) -> dict:
        """Which transcripts hold these words, as you typed them, ignoring case. Reads newest first."""
        needle = words.casefold()
        matches, left, cut = {}, MAX_SEARCH_BYTES, False
        ordered = sorted(paths.items(), key=lambda kv: kv[1].stat().st_mtime if kv[1].exists() else 0, reverse=True)
        for session_id, path in ordered:
            if len(matches) >= MAX_MATCHES:
                cut = True
                break
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > left:  # this one is too long, the next may fit
                cut = True
                continue
            left -= size
            for _role, text in _messages(path):
                at = text.casefold().find(needle)
                if at >= 0:
                    matches[session_id] = _clip(text[max(0, at - 60):at + 140].replace("\n", " "), 200)
                    break
        return {"matches": matches, "cut": cut}
