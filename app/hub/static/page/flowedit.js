// SPDX-License-Identifier: GPL-2.0-or-later
// What the editor does to a workflow's text: each takes the text and a row, and returns {text, sel} with only the touched
// bytes changed. A change that can't be made safely throws; the page says why and offers the TOML view. Pure.
import { setKey, removeSpans, insertBlock, swapSpans, disableSpan, enableRegion, blockOf, writeValue, parse, TomlError } from "./flowtoml.js";
import { load, findRow, rowId, terms, writeTerm, cleanReq, liveStates, exitsOf, childrenOf, ancestorsOf, lostReturn } from "./flowdef.js";

// the order the hub writes keys in (machine.py), so a new key lands where one expects it
export const ORDER = {
  wf: ["schema", "name", "initial", "judge", "status"],
  start: ["id", "on", "label", "summary", "ceiling", "state", "lead", "when_held", "ask_move", "order", "verb", "when", "needs", "asks_describe", "asks_paths", "models", "efforts", "prompt"],
  trigger: ["on", "start", "repos", "labels"],
  launch: ["personas", "result", "label", "summary", "ceiling", "models", "efforts"],
  state: ["parent", "initial", "final", "personas", "context", "focus", "instructions"],
  grant: ["access", "permission_mode", "tools", "hub_tools", "checkout", "all_repos", "github", "asks_first"],
  ses: ["name", "persona", "workflow", "on_pr", "start", "when", "max", "reuse", "on_exit", "with", "returns", "prompt"],
  exit: ["to", "decided_by", "enter", "when", "requires", "on", "move", "approve"],
};

function tableOf(item) {
  if (item.off) throw new TomlError("Enable it before changing it.");
  if (item.inline) throw new TomlError("This grant is written inside its state’s table.");
  return item.table;
}

// One key of one row. undefined, "" and [] take the key out.
export function setField(text, id, key, value) {
  const m = load(text);
  const v = value === "" || (Array.isArray(value) && !value.length) ? undefined : value;
  if (id === "wf" && key.startsWith("launch.")) return { text: setKey(text, ["launch"], 0, key.slice(7), v, ORDER.launch), sel: id };
  if (id === "wf") return { text: setKey(text, [], 0, key, v, ORDER.wf), sel: id };
  const f = findRow(m, id);
  if (!f) throw new TomlError("That row is gone.");
  if (f.kind === "grant") {
    if (f.off) throw new TomlError("Enable it before changing it.");
    return { text: setKey(text, ["state", f.state, "grant"], 0, key, v, ORDER.grant), sel: id };
  }
  const t = tableOf(f);
  return { text: setKey(text, t.path, t.index, key, v, ORDER[f.kind]), sel: id };
}

// The note is the comment lines straight above the row's header.
export function setNote(text, id, note) {
  const m = load(text), f = findRow(m, id);
  if (!f || f.missing) throw new TomlError("Write something in this row first.");
  const t = tableOf(f);
  const lines = note ? note.split("\n").map((l) => (l ? `# ${l}` : "#")).join("\n") + "\n" : "";
  return { text: text.slice(0, t.start) + lines + text.slice(t.head), sel: id };
}

const siblings = (m, f) => {
  if (f.kind === "start") return m.starts;
  if (f.kind === "trigger") return m.triggers;
  if (f.kind === "state") return m.states.filter((s) => s.obj.parent === f.obj.parent && !childrenOf(m, s.id).length);
  return m.byId.get(f.state)[f.kind === "exit" ? "exits" : "manages"];
};
// A state's tables must stand together before the whole of it can be moved, switched off or copied.
function stateSpan(m, s) {
  const inside = m.doc.tables.filter((t) => t.start >= s.span.start && t.start < s.span.end);
  if (inside.some((t) => t.path[0] !== "state" || t.path[1] !== s.id)) throw new TomlError(`The tables of ${s.id} aren’t written together.`);
  return s.span;
}
const spanOf = (m, f) => (f.kind === "state" ? stateSpan(m, f) : f.span);
export const canMove = (m, id, by) => { const f = findRow(m, id); if (!f || f.kind === "grant") return false; const list = siblings(m, f), at = list.indexOf(f) + by; return at >= 0 && at < list.length; };

export function move(text, id, by) {
  const m = load(text), f = findRow(m, id), list = siblings(m, f), at = list.indexOf(f), to = list[at + by];
  if (!to) throw new TomlError("It is at the end already.");
  const out = swapSpans(text, spanOf(m, f), spanOf(m, to));
  return { text: out, sel: f.kind === "state" ? id : rowId({ ...f, i: to.i }) };
}

export function moveTo(text, id, target) {
  let cur = { text, sel: id };
  for (let guard = 0; guard < 100 && cur.sel !== target; guard++) {
    const m = load(cur.text), a = findRow(m, cur.sel), b = findRow(m, target);
    if (!a || !b || a.kind !== b.kind || a.state !== b.state) break;
    const list = siblings(m, a), by = list.indexOf(b) > list.indexOf(a) ? 1 : -1;
    const next = move(cur.text, cur.sel, by);
    // two states swapped keep their ids: stop once it has passed the target
    if (a.kind === "state" && list[list.indexOf(a) + by] === b) return next;
    cur = next;
  }
  return cur;
}

export function remove(text, id) {
  const m = load(text), f = findRow(m, id);
  if (!f || f.missing) throw new TomlError("There is nothing written to delete.");
  if (f.inline) throw new TomlError("This grant is written inside its state’s table.");
  return { text: removeSpans(text, [spanOf(m, f)]), sel: "" };
}

export function toggle(text, id) {
  const m = load(text), f = findRow(m, id);
  if (f.off) {
    // a note stands above the marker and stays where it is
    if (!f.region) throw new TomlError("It was disabled with the state around it.");
    return { text: enableRegion(text, f.region), sel: id };
  }
  const span = spanOf(m, f);
  // the note stays above the marker, so it isn't commented twice
  const head = f.kind === "state" ? f.table.head : f.table.head;
  return { text: disableSpan(text, { start: head, end: span.end }), sel: id };
}

// ---- adding --------------------------------------------------------------------------------------------------------------
const fresh = (taken, base) => { let name = base, n = 2; while (taken.includes(name)) name = `${base}-${n++}`; return name; };
const table = (header, values, order) => [header, ...order.filter((k) => values[k] !== undefined).map((k) => `${k} = ${writeValue(values[k])}`)].join("\n") + "\n";
// where a new entry of a list goes: after the last of its kind, else after what stands before the list in its state
function listEnd(m, state, kind) {
  const s = m.byId.get(state), list = kind === "exit" ? s.exits : s.manages;
  if (list.length) return list[list.length - 1].span.end;
  if (kind === "exit") return s.span.end;
  const before = s.grant && s.grant.span ? s.grant.span : s.table;
  return before.end;
}

export function addSession(text, state, persona, workflow) {
  const m = load(text), s = m.byId.get(state);
  const name = fresh(s.manages.map((x) => x.obj.name), persona || workflow); // none named: the workflow's own
  const out = insertBlock(text, listEnd(m, state, "manages"), table(`[[state.${state}.manages]]`, { name, persona, workflow }, ORDER.ses));
  return { text: out, sel: `ses:${state}:${s.manages.length}` };
}
export function addExit(text, state, to, more = {}) {
  const m = load(text), s = m.byId.get(state);
  const out = insertBlock(text, listEnd(m, state, "exit"), table(`[[state.${state}.exit]]`, { to, decided_by: "hand", ...more }, ORDER.exit));
  return { text: out, sel: `exit:${state}:${s.exits.length}` };
}
export function addState(text) {
  const m = load(text);
  const id = fresh(m.states.map((s) => s.id), "new-state");
  const first = m.byId.get(m.initial);
  const parent = first && childrenOf(m, first.id).length ? first.id : first && first.obj.parent;
  const at = m.states.length ? Math.max(...m.states.map((s) => s.span.end)) : text.length;
  return { text: insertBlock(text, at, table(`[state.${id}]`, { parent: parent || undefined }, ORDER.state)), sel: `state:${id}` };
}
export function addStart(text) {
  const m = load(text);
  const id = fresh(m.starts.map((s) => s.obj.id), `${m.name}-start`);
  const launch = m.doc.tables.filter((t) => t.path[0] === "launch");
  const at = m.starts.length ? m.starts[m.starts.length - 1].span.end : launch.length ? launch[launch.length - 1].end : m.doc.tables[0].end;
  return { text: insertBlock(text, at, table("[[start]]", { id, on: "issue", label: "A new start" }, ORDER.start)), sel: `start:${m.starts.length}` };
}
export function addTrigger(text, on, start) {
  const m = load(text);
  const launch = m.doc.tables.filter((t) => t.path[0] === "launch");
  const before = m.triggers.length ? m.triggers : m.starts;
  const at = before.length ? before[before.length - 1].span.end : launch.length ? launch[launch.length - 1].end : m.doc.tables[0].end;
  return { text: insertBlock(text, at, table("[[trigger]]", { on: [on], start }, ORDER.trigger)), sel: `trigger:${m.triggers.length}` };
}
// A version that names no starts has the file's in force: written out, they can be changed.
export function writeStarts(text, starts) {
  const m = load(text);
  if (m.starts.length) return { text, sel: "start:0" };
  const launch = m.doc.tables.filter((t) => t.path[0] === "launch");
  const at = launch.length ? launch[launch.length - 1].end : m.doc.tables[0].end;
  const block = starts.map((s) => table("[[start]]", Object.fromEntries(ORDER.start.filter((k) => s[k] !== undefined && s[k] !== null && s[k] !== "" && s[k] !== false && !(Array.isArray(s[k]) && !s[k].length)).map((k) => [k, s[k]])), ORDER.start)).join("\n");
  return { text: insertBlock(text, at, block), sel: "start:0" };
}

// ---- duplicate, copy, paste, TOML of one row -------------------------------------------------------------------------------
export function clip(text, id) {
  const m = load(text), f = findRow(m, id);
  if (!f || f.missing || f.inline) throw new TomlError("There is nothing written to copy.");
  if (f.off) throw new TomlError("Enable it before copying it.");
  const span = spanOf(m, f);
  return { kind: f.kind, state: f.state, id: f.id, src: text.slice(span.start, span.end) };
}

const rekey = (src, key, value) => {
  const doc = parse(src), t = doc.tables[1];
  return setKey(src, t.path, t.index, key, value);
};
export function paste(text, id, held) {
  const m = load(text), f = findRow(m, id);
  if (!f || held.kind !== f.kind) throw new TomlError("That can’t be pasted here.");
  let src = held.src, sel;
  if (f.kind === "state") {
    const name = fresh(m.states.map((s) => s.id), held.id);
    src = src.replace(/^(\[\[?state\.)([A-Za-z0-9_-]+)/gm, (_all, a) => a + name);
    sel = `state:${name}`;
  } else if (f.kind === "start") {
    const t = parse(src).data.start[0];
    if (t.id) src = rekey(src, "id", fresh(m.starts.map((s) => s.obj.id), t.id));
    sel = `start:${f.i + 1}`;
  } else if (f.kind === "trigger") {
    sel = `trigger:${f.i + 1}`;
  } else {
    const t = parse(src).tables[1];
    src = src.replace(/^\[\[state\.[A-Za-z0-9_-]+\./m, `[[state.${f.state}.`);
    if (f.kind === "ses") {
      const name = parse(src).data.state[f.state].manages[0].name, taken = m.byId.get(f.state).manages.map((x) => x.obj.name);
      if (taken.includes(name) && t) src = rekey(src, "name", fresh(taken, name));
    }
    sel = `${f.kind}:${f.state}:${f.i + 1}`;
  }
  return { text: insertBlock(text, spanOf(m, f).end, src), sel };
}
export function duplicate(text, id) {
  return paste(text, id, clip(text, id));
}

export function rowSource(m, id) {
  const f = findRow(m, id);
  if (!f || f.missing || f.inline || f.off) return "";
  const span = f.kind === "state" ? blockOf(m.doc, f.table) : f.span;
  return m.text.slice(span.start, span.end);
}
// "Edit as TOML": the row's own block, replaced. It has to stay the same row.
export function setSource(text, id, src) {
  const m = load(text), f = findRow(m, id);
  const span = f.kind === "state" ? blockOf(m.doc, f.table) : f.span;
  const made = parse(src);
  if (made.tables[0].keys.length || made.tables.length !== 2 || made.tables[1].path.join(".") !== f.table.path.join(".") || made.tables[1].array !== f.table.array) {
    throw new TomlError(`Keep it one ${f.table.array ? "[[" : "["}${f.table.path.join(".")}${f.table.array ? "]]" : "]"} table.`);
  }
  const block = src.replace(/\n*$/, "\n");
  const out = text.slice(0, span.start) + block + text.slice(span.end);
  parse(out);
  return { text: out, sel: id };
}

// ---- renaming: the name and everything that says it ------------------------------------------------------------------------
const NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/;
function renameInRequires(text, match, rename, within = () => true) {
  let out = text;
  const m = load(text);
  for (const s of m.states) if (within(m, s)) for (const e of s.exits) {
    if (e.off || !(e.obj.requires || []).some((r) => terms(r).some((t) => match(t.fact.split("."))))) continue;
    const next = e.obj.requires.map((r) => terms(r).map((t) => { const p = t.fact.split("."); return match(p) ? writeTerm({ ...t, fact: rename(p).join(".") }) : t.raw; }).join(" or "));
    out = setField(out, rowId(e), "requires", next).text;
  }
  return out;
}
export function renameState(text, from, to) {
  let m = load(text);
  if (!NAME.test(to) || m.byId.has(to)) throw new TomlError("A state’s id is lower-case letters, digits, - and _, and no two share one.");
  let out = renameInRequires(text, (p) => ["rounds", "waived", "time", "tokens"].includes(p[0]) && p[1] === from, (p) => [p[0], to]);
  const set = (id, key, value) => { out = setField(out, id, key, value).text; };
  m = load(out);
  if (m.initial === from) set("wf", "initial", to);
  for (const s of m.starts) if (!s.off) { if (s.obj.state === from) set(rowId(s), "state", to); if (s.obj.ask_move === from) set(rowId(s), "ask_move", to); }
  for (const s of m.states) {
    if (s.off) continue;
    if (s.obj.parent === from) set(`state:${s.id}`, "parent", to);
    if (s.obj.initial === from) set(`state:${s.id}`, "initial", to);
    for (const e of s.exits) if (!e.off && e.obj.to === from) set(rowId(e), "to", to);
  }
  for (const [k, v] of Object.entries((m.launch.drafting) || {})) if (v === from && k !== "reviewer") out = setKey(out, ["launch", "drafting"], 0, k, to);
  // the headers last, from the end, so their places stay right; switched-off blocks too
  m = load(out);
  for (const t of [...m.doc.tables].reverse()) if (t.path[0] === "state" && t.path[1] === from) {
    const head = out.slice(t.head, t.headEnd).replace(new RegExp(`(state\\s*\\.\\s*)["']?${from}["']?`), `$1${to}`);
    out = out.slice(0, t.head) + head + out.slice(t.headEnd);
  }
  out = out.replace(new RegExp(`^(# \\[\\[?state\\.)${from}(?=[.\\]])`, "gm"), `$1${to}`);
  parse(out);
  return { text: out, sel: `state:${to}` };
}
export function renameSession(text, id, to) {
  const m = load(text), f = findRow(m, id), from = f.obj.name;
  if (!NAME.test(to) || m.byId.get(f.state).manages.some((x) => x !== f && x.obj.name === to)) throw new TomlError("A session’s name is lower-case letters, digits, - and _, once in its state.");
  let out = setField(text, id, "name", to).text;
  // a state that sees another session of the same name (its own, or a parent's) keeps what it says about that one
  const theirs = (at, s) => { const near = ancestorsOf(at, s.id).find((k) => at.byId.get(k).manages.some((x) => !x.off && (x.obj.name === from || x.obj.name === to))); return near ? at.byId.get(near).manages.some((x) => x.obj.name === to) && near === f.state : true; };
  out = renameInRequires(out, (p) => ["managed", "started", "when"].includes(p[0]) && p[1] === from, (p) => [p[0], to, ...p.slice(2)], theirs);
  for (const s of load(out).states) for (const x of s.manages) if (!x.off && (x.obj.with || []).includes(`returns.${from}`) && theirs(load(out), s)) {
    out = setField(out, rowId(x), "with", x.obj.with.map((w) => (w === `returns.${from}` ? `returns.${to}` : w))).text;
  }
  if ((m.launch.drafting || {}).reviewer === from) out = setKey(out, ["launch", "drafting"], 0, "reviewer", to);
  return { text: out, sel: id };
}

// ---- the repairs notices() names -----------------------------------------------------------------------------------------------
export function applyFix(text, fix) {
  let out = text;
  if (fix.kind === "clean") {
    const m = load(text);
    for (const s of liveStates(m)) for (const e of exitsOf(s)) {
      const reqs = e.obj.requires || [], next = reqs.map((r) => cleanReq(m, r)).filter((r) => r !== null);
      if (next.join("\n") !== reqs.join("\n")) out = setField(out, rowId(e), "requires", next).text;
    }
    // and what a session was to be handed from one that isn't there
    for (const s of liveStates(m)) for (const x of s.manages) {
      const had = x.obj.with || [], next = had.filter((w) => !lostReturn(m, w));
      if (!x.off && next.length !== had.length) out = setField(out, rowId(x), "with", next).text;
    }
  }
  if (fix.kind === "off") for (;;) {
    const m = load(out);
    const e = liveStates(m).flatMap(exitsOf).find((x) => x.obj.to === fix.to);
    if (!e) break;
    out = toggle(out, rowId(e)).text;
  }
  if (fix.kind === "initial") out = setField(out, "wf", "initial", fix.to).text;
  if (fix.kind === "child") out = setField(out, `state:${fix.state}`, "initial", fix.to).text;
  if (fix.kind === "start") out = setField(out, `start:${fix.i}`, "state", undefined).text;
  return { text: out, sel: "" };
}
