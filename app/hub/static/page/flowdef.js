// SPDX-License-Identifier: GPL-2.0-or-later
// A workflow's text as the editor reads it (spec 012): its rows with their switched-off ones, what each means in plain words,
// what differs between two texts, and what an edit left broken. Pure, and hubd stays the judge of every text.
import { parse, tableValues, blockOf, removeSpans, insertBlock, swapSpans } from "./flowtoml.js";

export const plural = (n, one, many) => `${n} ${n === 1 ? one : many || `${one}s`}`;
export const listWords = (xs) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`);
export const spoken = (p) => String(p).replace(/-/g, " ");
const aan = (w) => (/^[aeiou]/.test(w) ? "an " : "a ") + w;

// ---- the model ---------------------------------------------------------------------------------------------------------
// Every item: {kind, state, i (place among its siblings, switched-off ones too), obj, off, note, span, table | region}.
export function load(text) {
  const doc = parse(text), data = doc.data;
  const starts = [], triggers = [], states = [], byId = new Map();
  const entries = [];
  for (const t of doc.tables.slice(1)) entries.push({ path: t.path, pos: t.start, obj: tableValues(t), note: t.note, off: false, span: blockOf(doc, t), table: t });
  for (const region of doc.off) {
    const [t] = region.tables;
    entries.push({ path: t.path, pos: region.start, obj: tableValues(t), note: region.note, off: true, span: { start: region.noteStart, end: region.end }, region });
  }
  entries.sort((a, b) => a.pos - b.pos);
  const stateOf = (id) => {
    if (!byId.has(id)) { const s = { kind: "state", id, obj: {}, off: false, note: "", grant: null, manages: [], exits: [], span: null }; byId.set(id, s); states.push(s); }
    return byId.get(id);
  };
  for (const e of entries) {
    const [head, id, sub] = e.path;
    if (head === "start" && e.path.length === 1) starts.push({ ...e, kind: "start", i: starts.length });
    if (head === "trigger" && e.path.length === 1) triggers.push({ ...e, kind: "trigger", i: triggers.length });
    if (head !== "state" || !id) continue;
    const s = stateOf(id);
    if (e.path.length === 2) Object.assign(s, { obj: e.obj, off: e.off, note: e.note, table: e.table, region: e.region });
    else if (sub === "grant" && e.path.length === 3) s.grant = { ...e, kind: "grant", state: id };
    else if ((sub === "exit" || sub === "manages") && e.path.length === 3) { const list = sub === "exit" ? s.exits : s.manages; list.push({ ...e, kind: sub === "exit" ? "exit" : "ses", state: id, i: list.length }); }
    s.span = s.span ? { start: Math.min(s.span.start, e.span.start), end: Math.max(s.span.end, e.span.end) } : { ...e.span };
  }
  // a grant written inside its state's table
  for (const s of states) if (!s.grant && data.state && data.state[s.id] && data.state[s.id].grant) s.grant = { kind: "grant", state: s.id, obj: data.state[s.id].grant, off: false, note: "", inline: true };
  return { text, doc, data, name: data.name || "", initial: data.initial || "", launch: data.launch || {}, starts, triggers, states, byId };
}

export function tryLoad(text) {
  try { return { model: load(text), error: null }; } catch (e) { return { model: null, error: e.message }; }
}

export function findRow(m, id) {
  if (!m || !id) return null;
  const [kind, a, b] = id.split(":");
  if (kind === "start") return m.starts[+a] || null;
  if (kind === "trigger") return m.triggers[+a] || null;
  const s = m.byId.get(a);
  if (!s) return null;
  if (kind === "state" || kind === "instr") return s;
  if (kind === "grant") return s.grant || { kind: "grant", state: a, obj: {}, off: false, note: "", missing: true };
  return (kind === "ses" ? s.manages : kind === "exit" ? s.exits : [])[+b] || null;
}
export const rowId = (item) => (item.kind === "start" || item.kind === "trigger" ? `${item.kind}:${item.i}` : item.kind === "state" ? `state:${item.id}` : item.kind === "grant" ? `grant:${item.state}` : `${item.kind}:${item.state}:${item.i}`);

export const liveStates = (m) => m.states.filter((s) => !s.off);
export const childrenOf = (m, id) => liveStates(m).filter((s) => s.obj.parent === id);
export const leaves = (m) => liveStates(m).filter((s) => !childrenOf(m, s.id).length);
export const exitsOf = (s) => s.exits.filter((e) => !e.off);
export const sessionsOf = (m) => { const out = new Map(); for (const s of liveStates(m)) for (const x of s.manages) if (!x.off && !out.has(x.obj.name)) out.set(x.obj.name, x); return out; };
export function ancestorsOf(m, id) {
  const out = [];
  for (let s = m.byId.get(id); s && !out.includes(s.id); s = m.byId.get(s.obj.parent)) out.push(s.id);
  return out;
}

// ---- where an exit leads: colour says good or bad, the word says which kind --------------------------------------------
export function destKind(m, from, to) {
  const t = m.byId.get(to);
  if (/escalat|stuck|stall|blocked|spent|closed|fail|stopped/.test(to)) return "fail";
  if (t && (t.obj.final || /^(merged|done)$/.test(to))) return "pass";
  const names = m.states.map((s) => s.id);
  if (/fix/.test(to) || (from && names.includes(to) && names.indexOf(to) < names.indexOf(from))) return "back";
  return "go";
}
export const wordFor = (to, dest) => (/closed/.test(to) ? "closed" : { go: "onward", back: "back", pass: "ends well", fail: "stuck" }[dest] || "");
export const stateKind = (m, s) => (s.obj.final || /^(merged|done)$/.test(s.id) ? destKind(m, "", s.id) : /escalat|stuck|stall/.test(s.id) ? "fail" : "go");

// ---- requirements -------------------------------------------------------------------------------------------------------
export const terms = (req) => String(req).split(/\s+or\s+/).map((raw) => {
  const t = raw.trim();
  const m = /^(\S+?)\s*(==|!=|<=|>=|<|>)\s*(\S+)$/.exec(t);
  if (m) return { raw: t, fact: m[1], op: m[2], value: m[3] };
  const n = /^not\s+(\S+)$/.exec(t);
  return n ? { raw: t, fact: n[1], op: "not", value: "" } : { raw: t, fact: t, op: "", value: "" };
});
export const writeTerm = (t) => (t.op === "not" ? `not ${t.fact}` : t.op ? `${t.fact} ${t.op} ${t.value}` : t.fact);
export const writeReq = (ts) => ts.map(writeTerm).join(" or ");

// true, false, or null: the hub has no value for the fact
export function holds(t, facts) {
  const x = facts[t.fact];
  if (x === undefined || x === null) return null;
  if (t.op === "" || t.op === "not") return typeof x === "boolean" ? (t.op === "" ? x : !x) : null;
  const v = typeof x === "number" ? Number(t.value) : typeof x === "boolean" ? t.value === "true" : t.value;
  return { "==": x === v, "!=": x !== v, "<": x < v, "<=": x <= v, ">": x > v, ">=": x >= v }[t.op];
}
export const anyHolds = (vs) => (vs.includes(true) ? true : vs.includes(null) ? null : false);

const BOOL = {
  "pr.open": ["The pull request is open", "The pull request isn’t open"], "pr.merged": ["The pull request is merged", "The pull request isn’t merged"],
  "pr.reviewed": ["The change is reviewed", "The change isn’t reviewed yet"], "branch.pushed": ["The branch is pushed", "The branch isn’t pushed"],
  "issue.linked": ["An issue is linked", "No issue is linked"], "design.accepted": ["The design is accepted", "The design isn’t accepted"],
  "report.answered": ["The report is answered", "The report isn’t answered"], "draft.ok": ["The draft passes the checks", "The draft doesn’t pass the checks"],
  "draft.sensitive": ["The draft allows something sensitive", "The draft allows nothing sensitive"], "draft.reviewed": ["The draft is reviewed", "The draft isn’t reviewed"],
};
const OPW = { "==": "is", "!=": "isn’t", "<": "is under", "<=": "is at most", ">": "is over", ">=": "is at least" };
export function say(t) {
  const not = t.op === "not", p = t.fact.split(".");
  if (BOOL[t.fact] && (not || !t.op)) return BOOL[t.fact][not ? 1 : 0];
  if (p[0] === "started") return `${p[1]}${not ? " wasn’t started" : " was started"}`;
  if (p[0] === "when") return `${p[1]}${not ? "’s “when” doesn’t apply" : "’s “when” applies"}`;
  if (p[0] === "waived") return `${not ? "You haven’t waived" : "You waived"} ${p[1]}`;
  if (p[0] === "rounds") return `Rounds of ${p[1]} ${t.op === ">=" ? "reached" : t.op === "<" ? "still under" : OPW[t.op] || t.op} ${t.value}`;
  if (p[0] === "managed") return `${p[1]} returned ${p[2]}${t.op === "!=" ? " other than" : ""} ${t.value}`;
  if (p[0] === "time") return `Time in ${p[1]} ${OPW[t.op] || t.op} ${t.value} seconds`;
  if (p[0] === "tokens") return `Tokens used in ${p[1]} ${OPW[t.op] || t.op} ${t.value}`;
  if (t.fact === "pr.checks") return t.value === "pending" ? `The checks are ${t.op === "!=" ? "not " : ""}pending` : t.op === "!=" ? `The checks don’t ${t.value}` : `The checks ${t.value}`;
  if (t.fact === "pr.review") return t.value === "approved" ? `A review ${t.op === "!=" ? "hasn’t approved" : "approved"} it` : t.value === "changes_requested" ? `A review ${t.op === "!=" ? "asks for no changes" : "asks for changes"}` : t.op === "!=" ? "Somebody has reviewed it" : "Nobody has reviewed it";
  return t.fact + (not ? " is false" : t.op ? ` ${OPW[t.op] || t.op} ${t.value}` : " is true");
}

// The kind of a fact's value: "bool", "int", a list of values, "text" (a session's own, undeclared), or null: not a fact.
const PARAM = { started: "bool", when: "bool", waived: "bool", rounds: "int", time: "int", tokens: "int" };
export function factType(m, facts, fact) {
  const p = fact.split(".");
  if (p[0] === "managed") { const x = sessionsOf(m).get(p[1]); const t = x && x.obj.returns && x.obj.returns[p[2]]; return Array.isArray(t) ? t : x && !x.obj.returns ? "text" : null; }
  if (PARAM[p[0]]) return (p[0] === "started" || p[0] === "when" ? sessionsOf(m).has(p[1]) : m.byId.has(p[1])) ? PARAM[p[0]] : null;
  return facts[fact] || null;
}
export function factList(m, facts) {
  const out = Object.keys(facts).filter((f) => !f.includes("<"));
  for (const [n, x] of sessionsOf(m)) { for (const [f, v] of Object.entries(x.obj.returns || {})) if (Array.isArray(v)) out.push(`managed.${n}.${f}`); out.push(`started.${n}`, `when.${n}`); }
  for (const p of ["rounds", "waived", "time", "tokens"]) for (const s of liveStates(m)) out.push(`${p}.${s.id}`);
  return out;
}

// ---- what differs between two texts, row by row ------------------------------------------------------------------------
// A unit is one row's block: {key, row, span, what (to compare), after (the list it sits in)}.
export function units(m) {
  const out = new Map(), root = m.doc.tables[0];
  const add = (key, row, item, obj, extra) => out.set(key, { key, row, span: item.span, what: JSON.stringify([obj, !!item.off, item.note || ""]), ...extra });
  add("wf", "wf", { span: { start: 0, end: root.end }, note: "" }, { ...tableValues(root), launch: m.data.launch }, { group: "wf" });
  const seen = new Map();
  const nth = (k) => { seen.set(k, (seen.get(k) || 0) + 1); return `${k}/${seen.get(k)}`; };
  for (const s of m.starts) add(nth(`start/${s.obj.id || `${s.obj.on}:${s.obj.label}`}`), rowId(s), s, s.obj, { group: "start" });
  for (const t of m.triggers) add(nth(`trigger/${[].concat(t.obj.on || []).join("+")}`), rowId(t), t, t.obj, { group: "trigger" });
  for (const s of m.states) {
    if (s.table || s.region) add(`state/${s.id}`, `state:${s.id}`, { ...s, span: s.region ? s.span : blockOf(m.doc, s.table) }, s.obj, { group: "state", state: s.id });
    if (s.grant && s.grant.span) add(`grant/${s.id}`, `grant:${s.id}`, s.grant, s.grant.obj, { group: "grant", state: s.id });
    for (const x of s.manages) add(nth(`ses/${s.id}/${x.obj.name}`), rowId(x), x, x.obj, { group: `ses/${s.id}`, state: s.id });
    for (const x of s.exits) add(nth(`exit/${s.id}/${x.obj.to}`), rowId(x), x, x.obj, { group: `exit/${s.id}`, state: s.id });
  }
  return out;
}

// The rows that differ: [{key, row, word: Added | Changed | Removed | Moved, state, title}]. A state added or taken away
// whole counts once.
export function changes(base, cur) {
  const a = units(base), b = units(cur), out = [];
  const whole = (key, u) => u.state && key !== `state/${u.state}` && a.has(`state/${u.state}`) !== b.has(`state/${u.state}`);
  for (const [key, u] of b) {
    if (whole(key, u)) continue;
    const was = a.get(key);
    if (!was) out.push({ key, row: u.row, word: "Added", state: u.state });
    else if (was.what !== u.what) out.push({ key, row: u.row, word: "Changed", state: u.state });
  }
  for (const [key, u] of a) if (!b.has(key) && !whole(key, u)) out.push({ key, row: null, word: "Removed", state: u.state, group: u.group });
  const order = (map) => { const g = new Map(); for (const u of map.values()) if (u.group !== "wf") g.set(u.group, [...(g.get(u.group) || []), u.key]); return g; };
  const ga = order(a), gb = order(b);
  for (const [g, keys] of gb) {
    const before = (ga.get(g) || []).filter((k) => keys.includes(k)), now = keys.filter((k) => before.includes(k));
    if (before.join() !== now.join()) out.push({ key: `order/${g}`, row: null, word: "Moved", group: g, state: g.split("/")[1] });
  }
  return out;
}
export const unitWords = (key) => {
  const p = key.split("/");
  if (p[0] === "wf") return "the workflow’s own settings";
  if (p[0] === "start") return `the start ${p[1].replace(/^[a-z]+:/, "")}`;
  if (p[0] === "trigger") return `the trigger ${eventsWords(p[1].split("+"))}`;
  if (p[0] === "state") return `the state ${p[1]}`;
  if (p[0] === "grant") return `what ${p[1]} may do`;
  if (p[0] === "ses") return `the session ${p[2]} in ${p[1]}`;
  if (p[0] === "exit") return `the exit from ${p[1]} to ${p[2]}`;
  return `the order of the ${p[1] === "exit" ? `exits of ${p[2]}` : p[1] === "ses" ? `sessions of ${p[2]}` : `${p[1]}s`}`;
};

// Takes one row back to what it is in `base`, in `cur`'s text. Returns the new text.
export function revertUnit(cur, base, key) {
  const a = units(base), b = units(cur), was = a.get(key), now = b.get(key);
  if (key.startsWith("order/")) {
    const group = key.slice(6);
    let text = cur.text;
    for (let guard = 0; guard < 200; guard++) {
      const mine = [...units(load(text)).values()].filter((u) => u.group === group);
      const rank = [...a.values()].filter((u) => u.group === group).map((u) => u.key);
      const known = mine.filter((u) => rank.includes(u.key));
      const at = known.findIndex((u, n) => n + 1 < known.length && rank.indexOf(u.key) > rank.indexOf(known[n + 1].key));
      if (at < 0) return text;
      text = swapSpans(text, known[at].span, known[at + 1].span);
    }
    return text;
  }
  const block = was && base.text.slice(was.span.start, was.span.end);
  // a whole state: all its tables
  const wholeSpan = (m, u) => (u.group === "state" ? m.byId.get(u.state).span : u.span);
  if (was && now) return cur.text.slice(0, now.span.start) + (block.endsWith("\n") ? block : `${block}\n`) + cur.text.slice(now.span.end);
  if (now) return removeSpans(cur.text, [wholeSpan(cur, now)]);
  if (!was) return cur.text;
  // gone: back after the nearest row before it that is still here
  const span = wholeSpan(base, was), keys = [...a.keys()];
  let pos = null;
  for (let n = keys.indexOf(key) - 1; n >= 0 && pos === null; n--) {
    const prev = b.get(keys[n]);
    if (!prev) continue;
    if (was.group === "state") { if (prev.state && prev.state !== was.state) pos = cur.byId.get(prev.state).span.end; }
    else if (prev.group === was.group || (was.state && prev.state === was.state) || ((was.group === "start" || was.group === "trigger") && prev.group === "wf")) pos = prev.group === "wf" ? cur.doc.tables.filter((t) => t.path[0] === "launch").reduce((e, t) => Math.max(e, t.end), prev.span.end) : prev.span.end;
  }
  return insertBlock(cur.text, pos === null ? cur.text.length : pos, base.text.slice(span.start, span.end));
}

// ---- what an edit left broken, with what would repair it ---------------------------------------------------------------
function dangling(m, t) {
  const p = t.fact.split(".");
  if (["managed", "started", "when"].includes(p[0])) return sessionsOf(m).has(p[1]) ? null : { kind: "session", name: p[1] };
  if (["rounds", "waived", "time", "tokens"].includes(p[0])) { const s = m.byId.get(p[1]); return s && !s.off ? null : { kind: "state", name: p[1] }; }
  return null;
}
export function orphans(m) {
  const out = new Map();
  for (const s of liveStates(m)) for (const e of exitsOf(s)) for (const r of e.obj.requires || []) {
    for (const t of terms(r)) {
      const x = dangling(m, t);
      if (!x) continue;
      const k = `${x.kind}:${x.name}`, o = out.get(k) || { ...x, n: 0, states: new Set() };
      o.n++; o.states.add(s.id); out.set(k, o);
    }
  }
  return [...out.values()];
}
export const lostReturn = (m, ref) => ref.startsWith("returns.") && !sessionsOf(m).has(ref.slice(8));
// A requirement without what it asks about. null: nothing left to check.
export function cleanReq(m, r) {
  const ts = terms(r), bad = ts.filter((t) => dangling(m, t));
  if (!bad.length) return r;
  // "not started.x" with x gone always holds, and so does the whole requirement
  if (bad.some((t) => t.op === "not")) return null;
  const rest = ts.filter((t) => !dangling(m, t));
  return rest.length ? writeReq(rest) : null;
}

// [{text, fix: {kind, ...}, label}] from the text itself; flowedit's applyFix does what `fix` names.
export function notices(m) {
  const out = [], live = liveStates(m), names = new Set(live.map((s) => s.id));
  for (const o of orphans(m).slice(0, 2)) out.push({ text: `${plural(o.n, "requirement")} on exits of ${listWords([...o.states])} still ${o.n === 1 ? "asks" : "ask"} about the ${o.kind} ${o.name}, which isn’t there.`, label: "Clean them up", fix: { kind: "clean" } });
  if (!orphans(m).length) for (const s of live) for (const x of s.manages) for (const w of x.obj.with || []) if (!x.off && lostReturn(m, w) && !out.length) out.push({ text: `${x.obj.name} in ${s.id} is handed what ${w.slice(8)} returned, and there is no such session.`, label: "Clean them up", fix: { kind: "clean" } });
  const gone = [...new Set(live.flatMap((s) => exitsOf(s).map((e) => e.obj.to)))].filter((to) => !names.has(to));
  for (const to of gone.slice(0, 1)) {
    const n = live.reduce((k, s) => k + exitsOf(s).filter((e) => e.obj.to === to).length, 0);
    out.push({ text: `There is no state ${to}. ${plural(n, "exit")} still ${n === 1 ? "leads" : "lead"} there.`, label: n === 1 ? "Turn that exit off" : "Turn those exits off", fix: { kind: "off", to } });
  }
  if (!names.has(m.initial) && leaves(m).length) out.push({ text: `The work has nowhere to start: ${m.initial} is gone.`, label: `Start in ${leaves(m)[0].id}`, fix: { kind: "initial", to: leaves(m)[0].id } });
  for (const s of live) if (s.obj.initial && !names.has(s.obj.initial) && childrenOf(m, s.id).length) {
    const to = childrenOf(m, s.id)[0].id;
    out.push({ text: `${s.id} has nowhere to start: ${s.obj.initial} is gone.`, label: `Start ${s.id} in ${to}`, fix: { kind: "child", state: s.id, to } });
    break;
  }
  const lost = m.starts.find((s) => !s.off && s.obj.state && !names.has(s.obj.state));
  if (lost) out.push({ text: `Start ${lost.i + 1} goes to ${lost.obj.state}, which is gone.`, label: "Start at the beginning instead", fix: { kind: "start", i: lost.i } });
  return out;
}

// ---- what the selected row does --------------------------------------------------------------------------------------------
const ON = { issue: "an issue", pr: "a pull request", run: "a run", repo: "a repository", project: "the whole project", knowledge: "knowledge", notes: "notes" };
export const onWords = (on) => ON[on] || on;

// what each event is called, as the end of "When …"
const EVENT = { "issue.opened": "an issue is opened", "issue.closed": "an issue is closed", "issue.labelled": "an issue gets a label", "issue.commented": "someone comments on an issue",
  "pr.opened": "a pull request is opened", "pr.updated": "a pull request gets new commits", "pr.labelled": "a pull request gets a label", "pr.commented": "someone comments on a pull request",
  "pr.approved": "a pull request is approved", "pr.changes_requested": "a pull request is sent back", "pr.merged": "a pull request is merged", "pr.closed": "a pull request is closed without merging",
  "pr.checks_failed": "a pull request’s checks fail", "pr.checks_passed": "a pull request’s checks pass", "run.failed": "a run fails", "run.succeeded": "a run succeeds", agent: "an agent asks" };
export const eventWords = (e) => EVENT[e] || e;
export const eventsWords = (list) => (list.length > 1 ? `${list.slice(0, -1).map(eventWords).join(", ")} or ${eventWords(list[list.length - 1])}` : list.length ? eventWords(list[0]) : "nothing yet");
// the start a trigger uses: the one it names, else the only one whose kind of item fits every event (hubd decides the same way)
export function startOf(m, t, events) {
  const on = m.starts.filter((s) => !s.off), id = (s) => s.obj.id || m.name;
  if (t.start) return on.find((s) => id(s) === t.start) || null;
  const fits = on.filter((s) => [].concat(t.on || []).every((e) => fitsStart(e, s.obj.on, events)));
  return fits.length === 1 ? fits[0] : null;
}
export const fitsStart = (event, on, events) => (event === "agent" ? ["issue", "pr", "run"].includes(on) : ((events || []).find((e) => e.id === event) || { kind: event.split(".")[0] }).kind === on);
export const limitWords = (t) => [(t.repos || []).length ? `in ${listWords(t.repos)}` : "in every repository", (t.labels || []).length ? `labelled ${t.labels.join(" or ")}` : ""].filter(Boolean).join(", ");

export function looking(m, id, sensitive = {}) {
  const f = findRow(m, id);
  if (!f) {
    const ends = leaves(m).filter((s) => s.obj.final).map((s) => s.id), on = m.starts.filter((s) => !s.off);
    return { name: "the whole workflow", text: `${m.name} starts in ${m.initial}. It has ${plural(liveStates(m).length, "state")}${ends.length ? `, and ends in ${listWords(ends)}` : ""}. ${m.triggers.some((t) => !t.off) ? `It starts by itself when ${eventsWords([...new Set(m.triggers.filter((t) => !t.off).flatMap((t) => t.obj.on || []))])}. ` : ""}${on.length ? `It is offered on ${listWords([...new Set(on.map((s) => onWords(s.obj.on)))])}.` : "Nothing offers it on an item: it runs under another session."}` };
  }
  if (f.kind === "start") {
    const s = f.obj;
    return { name: `start ${f.i + 1}`, text: `A button on ${onWords(s.on)}, “${s.label || "no label"}”. It puts the work in ${s.state || m.initial}${s.lead ? " and leads it." : "."}${s.when ? ` Offered only when ${s.when}.` : ""}` };
  }
  if (f.kind === "trigger") {
    const s = startOf(m, f.obj);
    return { name: `trigger ${f.i + 1}`, text: `When ${eventsWords(f.obj.on || [])}, ${limitWords(f.obj)}, ${s ? `the hub does what the button “${s.obj.label}” does` : "nothing fits yet: choose which button it presses"}. Someone outside the organization causes nothing by themselves: it asks you first.` };
  }
  const n = f.kind === "state" ? f.id : f.state, st = m.byId.get(n);
  if (id.startsWith("instr:")) return { name: `the instructions of ${n}`, text: f.obj.instructions ? `What a session is told on entering ${n}.` : `A session is told nothing extra on entering ${n}.` };
  if (f.kind === "state") {
    const from = liveStates(m).filter((s) => exitsOf(s).some((e) => e.obj.to === n)).map((s) => s.id), to = [...new Set(exitsOf(f).map((e) => e.obj.to))];
    const kids = childrenOf(m, n).map((s) => s.id);
    if (kids.length) return { name: `state ${n}`, text: `${n} wraps ${listWords(kids)}: what it grants applies in all of them. Work starts in ${f.obj.initial || kids[0]}.` };
    return { name: `state ${n}`, text: `${f.obj.final ? `The work ends in ${n}.` : `${plural(f.manages.filter((x) => !x.off).length, "session")} and ${plural(exitsOf(f).length, "exit")}.`} ${m.initial === n ? "The work starts here. " : ""}${from.length ? `Reached from ${listWords(from)}.` : ""}${to.length ? ` Leads to ${listWords(to)}.` : ""}` };
  }
  if (f.kind === "grant") {
    const g = f.obj, risky = [...(g.github || []), ...(g.asks_first || []), ...(g.hub_tools || [])].filter((x) => sensitive[x]);
    return { name: `what ${n} may do`, text: `This is what a session in ${n} may use${st.obj.parent ? `, on top of what it gets from ${st.obj.parent}` : ""}.${risky.length ? ` Sensitive: ${listWords([...new Set(risky)].map((x) => `${x} (${sensitive[x]})`))}.` : " Nothing sensitive is added here."}${(g.asks_first || []).length ? ` It asks you before ${listWords(g.asks_first)}.` : ""}` };
  }
  if (f.kind === "ses") {
    const s = f.obj, read = [];
    for (const k of liveStates(m)) for (const e of exitsOf(k)) if ((e.obj.requires || []).some((r) => terms(r).some((t) => t.fact.split(".")[1] === s.name && /^(managed|started|when)\./.test(t.fact)))) read.push(k.id);
    return { name: `step ${s.name} in ${n}`, text: `${f.off ? "Disabled. " : ""}${(s.start || "auto") === "auto" ? `Runs ${s.workflow || "a session"}${s.persona ? `, by ${aan(spoken(s.persona))},` : ""} on entering ${n}${s.when ? ", if the judge agrees" : ""}` : `Runs ${s.workflow || "a session"}${s.persona ? `, by ${aan(spoken(s.persona))},` : ""} only when asked for`}${s.max > 1 ? `, at most ${s.max} at once` : ""}. ${read.length ? `${plural(read.length, "exit")} of ${listWords([...new Set(read)])} ${read.length === 1 ? "depends" : "depend"} on it.` : "No exit waits for what it returns."}` };
  }
  const e = f.obj, reqs = e.requires || [];
  const deps = [...new Set(reqs.flatMap((r) => terms(r).filter((t) => /^(managed|started|when)\./.test(t.fact)).map((t) => t.fact.split(".")[1])))];
  const words = reqs.map((r) => terms(r).map(say).join(" or "));
  return { name: `exit ${f.i + 1} of ${n}`, text: `${f.off ? "Disabled. " : ""}Moves from ${n} to ${e.to} (${wordFor(e.to, destKind(m, n, e.to))})${e.move === "on-request" ? " when asked" : ""}. ${reqs.length ? `${reqs.length === 1 ? "Needs: " : `All ${reqs.length} must hold: `}${words.join("; ")}.` : e.when ? "The judge decides." : "It has no requirement."}${f.i ? ` Tried after exit${f.i > 1 ? `s 1 to ${f.i}` : " 1"}.` : " Tried first."}${deps.length ? ` Depends on ${deps.length === 1 ? "session" : "sessions"} ${listWords(deps)}.` : ""}` };
}

// ---- conditions of a chosen session: what hubd says now, and what its last check saw -------------------------------------
export function factsOf(view, history) {
  const facts = {};
  let at = null;
  for (const ev of (history && history.evaluations) || []) {
    for (const row of (ev.checks && ev.checks.exits) || []) for (const c of row.checks || []) for (const t of c.terms || []) if (t.value !== null && t.value !== undefined) { facts[t.fact] = t.value; at = ev.at; }
  }
  return { facts: { ...facts, ...((view && view.facts) || {}) }, at };
}

// Where a hubd finding's `where` ("state.review.exit.2", "start.1.on") is among the rows.
export function rowOfWhere(m, where) {
  const p = String(where || "").split(".");
  if (p[0] === "start") { const s = m.starts.filter((x) => !x.off)[+p[1] - 1]; return s ? rowId(s) : null; }
  if (p[0] === "trigger") { const t = m.triggers.filter((x) => !x.off)[+p[1] - 1]; return t ? rowId(t) : null; }
  if (p[0] !== "state" || !m.byId.has(p[1])) return null;
  if (p[2] === "grant") return `grant:${p[1]}`;
  if (p[2] === "exit" || p[2] === "manages") { const list = m.byId.get(p[1])[p[2] === "exit" ? "exits" : "manages"].filter((x) => !x.off); const x = list[+p[3] - 1]; return x ? rowId(x) : `state:${p[1]}`; }
  return `state:${p[1]}`;
}
