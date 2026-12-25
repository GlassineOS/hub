// SPDX-License-Identifier: GPL-2.0-or-later
// A session's workflow told as a story: where it stands, how it got here, what happens next. Pure, from machine.get (v)
// and machine.history (hist, both lists oldest first). The words for requirements are flowdef.js's.
import { terms, say, destKind, wordFor, spoken, listWords, factsOf, holds, anyHolds } from "./flowdef.js";

// as flowruns.js says a span, which can't be imported here: it draws
const spanWords = (s) => (s < 60 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);

const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const low = (s) => (/^[A-Z]{2}/.test(s) ? s : s[0].toLowerCase() + s.slice(1));
export const whoWords = (id) => spoken(id || "session").replace(/\b(qa|ci)\b/g, (w) => w.toUpperCase());
export const nameOf = (id) => cap(whoWords(id));
const aan = (w) => `${/^[aeio]/i.test(w) ? "an" : "a"} ${w}`;

// One term as the middle of a sentence, as somebody would tell it: [as it is or would be, as it happened]. What has no
// words of its own here has say()'s.
const theWho = (id) => { const w = whoWords(id); return /^[A-Z]/.test(w) ? w : `the ${w}`; };
const TOLD = { "status == done": ["is done", "finished"], "status == blocked": ["can’t go on", "couldn’t go on"], "verdict == pass": ["passes it", "passed it"],
  "verdict == fail": ["finds something to fix", "found something to fix"] };
function phrase(t, past) {
  const p = t.fact.split("."), k = past ? 1 : 0;
  if (p[0] === "managed") {
    const told = TOLD[`${p[2]} ${t.op} ${t.value}`];
    return `${theWho(p[1])} ${told ? told[k] : `${past ? "answered" : "answers"} “${t.op === "!=" ? "not " : ""}${t.value}”`}`;
  }
  if (p[0] === "started" || p[0] === "when") return `${/^[A-Z]/.test(whoWords(p[1])) ? "" : "the "}${say(t).replace(p[1], whoWords(p[1]))}`;
  if (p[0] === "waived") return t.op === "not" ? `you don’t waive ${whoWords(p[1])}` : `you ${past ? "waived" : "waive"} ${whoWords(p[1])}`;
  if (p[0] === "rounds" && t.op === ">=") return `${whoWords(p[1])} ${past ? "had" : "has"} had ${t.value} rounds`;
  if (t.fact === "pr.checks" && t.op === "==" && past) return t.value === "pass" ? "the checks passed" : t.value === "fail" ? "the checks failed" : low(say(t));
  if (t.fact === "pr.merged" && !t.op && past) return "the pull request was merged";
  return low(say(t));
}
const reqWords = (r, past) => terms(r).map((t) => phrase(t, past)).join(" or ");
// Several requirements as one condition. What goes without saying beside another one is left to the Details.
function allWords(reqs) {
  if (reqs.includes("not pr.open") && reqs.includes("not pr.merged")) return allWords([...reqs.filter((r) => r !== "not pr.open" && r !== "not pr.merged"), "CLOSED"]);
  const plain = reqs.filter((r) => r === "pr.open" || r === "not pr.reviewed" || terms(r).some((t) => t.op === "not" && /^(started|when)\./.test(t.fact)));
  const said = plain.length < reqs.length ? reqs.filter((r) => !plain.includes(r)) : reqs;
  return listWords(said.map((r) => (r === "CLOSED" ? "the pull request is closed without merging" : reqWords(r))));
}

export function modelOf(v) {
  const states = v.states || [];
  return { byId: new Map(states.map((s) => [s.id, { id: s.id, obj: { final: s.final } }])), states: states.map((s) => ({ id: s.id })) };
}
const stateIn = (v, id) => (v.states || []).find((s) => s.id === id) || {};
const toneOf = (v, from, to) => destKind(modelOf(v), from, to);

// What is known now. The pull request's facts come from the last logged checks. What a session returned counts only if the
// hub has it now: a new round drops it, and the log still holds the old one.
export function knownFacts(v, hist) {
  const facts = { ...factsOf(v, hist).facts };
  for (const k of Object.keys(facts)) if (k.startsWith("managed.") && !((v.facts || {})[k] !== undefined)) delete facts[k];
  return facts;
}
const reqNow = (r, facts) => anyHolds(terms(r).map((t) => holds(t, facts)));
const isLimit = (r) => terms(r).every((t) => /^(rounds|time|tokens)\./.test(t.fact) && (t.op === "<" || t.op === "<="));
function limitWords(r, now) {
  return terms(r).map((t) => {
    const [kind, state] = t.fact.split(".");
    const what = kind === "rounds" ? `rounds of ${whoWords(state)} are` : kind === "time" ? `time in ${whoWords(state)} is` : `tokens used in ${whoWords(state)} are`;
    const under = `only while ${what} ${t.op === "<" ? "under" : "at most"} ${t.value}${kind === "time" ? " seconds" : ""}`;
    if (kind === "rounds" && now === false) return `not any more: its ${t.op === "<" ? t.value : Number(t.value) + 1} rounds of ${whoWords(state)} are used up`;
    return now === false ? `${under}: ${kind === "time" ? "it isn’t" : "they aren’t"}` : `${under}: not known yet`;
  }).join(" or ");
}

const movesOf = (hist) => ((hist && hist.moves) || []).filter((m) => m.by === "machine" || m.by === "hand" || m.by === "rollback")
  .slice().sort((a, b) => a.at - b.at || (a.seq || 0) - (b.seq || 0));
// the hub taking back a move that couldn't take effect
const takesBack = (back, m) => (back.by === "rollback" || back.by === "hand") && (back.who === "hub" || (back.by === "rollback" && !back.who))
  && back.from === m.to && back.to === m.from && back.at - m.at >= 0 && back.at - m.at <= 60;

const nearest = (list, at) => list.sort((a, b) => Math.abs(a.at - at) - Math.abs(b.at - at))[0];
function relaunchWhy(hist, state, at) {
  const found = nearest(((hist && hist.evaluations) || []).filter((e) => e.signal === "hub:relaunch" && e.state === state && Math.abs(e.at - at) <= 60), at);
  const rows = found && Array.isArray(found.checks) ? found.checks : [];
  return rows.map((c) => c && c.value).filter(Boolean).join("; ");
}

const RANK = (t) => (/^managed\./.test(t.fact) ? 0 : t.fact === "pr.open" ? 3 : /^pr\./.test(t.fact) ? 1 : 2);
function machineWhy(hist, m) {
  const took = (e) => e.checks && Array.isArray(e.checks.exits) && e.checks.exits.find((x) => x.to === m.to && x.holds);
  // the hub logs the evaluation as the move is made, a moment before or after it
  const near = ((hist && hist.evaluations) || []).filter((e) => e.state === m.from && took(e) && e.at - m.at <= 5 && m.at - e.at <= 60);
  const e = nearest(near, m.at);
  if (!e) return "The workflow moved it on.";
  const exit = took(e);
  const held = (exit.checks || []).filter((c) => c.holds).flatMap((c) => terms(c.requires).filter((_t, i) => !c.terms || (c.terms[i] && c.terms[i].holds)).slice(0, 1))
    .filter((t) => !(t.op === "not" && /^(started|when)\./.test(t.fact)));
  if (held.length) return `${cap(held.map((t, i) => [t, i]).sort((a, b) => RANK(a[0]) - RANK(b[0]) || a[1] - b[1]).slice(0, 2).map((x) => phrase(x[0], true)).join(" and "))}.`;
  return exit.decided_by === "judge" ? "The judge decided it." : "The workflow moved it on.";
}
function leftBecause(hist, m) {
  const asked = m.change && m.change.asked;
  if (asked) return { why: "It was asked for.", asked };
  if (m.by === "hand") return { why: m.who === "hub" ? "The hub moved it back." : m.who ? "You moved it." : "It was moved by hand.", asked: null };
  if (m.by === "rollback") return { why: m.who === "hub" || !m.who ? "The hub took it back." : "You rolled it back.", asked: null };
  return { why: machineWhy(hist, m), asked: null };
}

const times = (n) => (n === 1 ? "once" : `${n} times`);
export const triesWords = (t) => `The hub tried to go on to ${nameOf(t.to)} ${times(t.count)} and took it back, as the session couldn’t be restarted there${t.why ? ` (“${t.why}”)` : ""}.`;

// One row a stay, oldest first; the last one is now.
export function pathOf(v, hist, now) {
  const inst = v.instance;
  const moves = movesOf(hist);
  const records = [...moves, ...((hist && hist.evaluations) || [])].map((r) => r.at);
  if (inst.created) records.push(inst.created);
  const first = moves.length ? moves[0].from : inst.state;
  let stay = { state: first, start: moves.length ? Math.min(...records) : inst.entered || Math.min(now, ...records), tries: [] };
  const stays = [stay];
  const leave = (to, at, because) => { Object.assign(stay, { end: at, next: to, ...because }); stay = { state: to, start: at, tries: [] }; stays.push(stay); };
  for (let i = 0; i < moves.length; i += 1) {
    const m = moves[i], back = moves[i + 1];
    if (back && takesBack(back, m)) {
      const why = relaunchWhy(hist, m.to, back.at);
      const tried = stay.tries.find((t) => t.to === m.to);
      if (tried) { tried.count += 1; tried.why = why || tried.why; } else stay.tries.push({ to: m.to, count: 1, why });
      i += 1;
      continue;
    }
    leave(m.to, m.at, leftBecause(hist, m));
  }
  if (stay.state !== inst.state) leave(inst.state, inst.entered || now, { why: "The log doesn’t say why.", asked: null });
  return stays.map((s, i) => {
    const last = i === stays.length - 1;
    const final = Boolean(stateIn(v, s.state).final);
    return { state: s.state, name: nameOf(s.state), took: spanWords(Math.max(0, (last ? now : s.end) - s.start)), why: last ? null : s.why, asked: last ? null : s.asked,
      tone: last ? (final ? toneOf(v, "", s.state) : "go") : toneOf(v, s.state, s.next), tries: s.tries, now: last };
  });
}

// the first exit that would take it on by its facts; one that needs a waiver you haven't given isn't waited for
const waitsOn = (v, facts) => (v.exits || []).find((e) => (e.move || "auto") === "auto" && e.decided_by === "facts" && (e.requires || []).length
  && !e.requires.some((r) => terms(r).every((t) => t.fact.startsWith("waived.") && holds(t, facts) === false)));
const unmet = (e, facts) => (e.requires || []).map((r) => ({ r, now: reqNow(r, facts) })).filter((x) => x.now !== true);

export function nowOf(v, hist, now) {
  const inst = v.instance, at = inst.state;
  const rows = pathOf(v, hist, now);
  const moves = movesOf(hist).filter((m, i, all) => m.to === at && !(i && takesBack(m, all[i - 1])));
  const since = moves.length ? moves[moves.length - 1].at : inst.entered;
  const round = (v.facts || {})[`rounds.${at}`] || ((inst.counters || {}).rounds || {})[at] || 0;
  const where = `In ${nameOf(at)}${since ? ` for ${spanWords(Math.max(0, now - since))}` : rows.length ? ` for ${rows[rows.length - 1].took}` : ""}${round > 1 ? `, round ${round}` : ""}`;
  const out = (title, tone, more) => ({ title, tone, detail: more ? `${more} ${where}` : where });
  if (inst.pending) return out(`Waits for your yes to go ${inst.pending.kind === "rollback" ? "back" : "on"} to ${nameOf(inst.pending.to)}`, "back");
  if (inst.paused) return out("Paused: it won’t move until you resume", "back");
  if (stateIn(v, at).final) return out(`${toneOf(v, "", at) === "fail" ? "Ended" : "Finished"}: ${nameOf(at)}`, toneOf(v, "", at));
  const working = (v.managed || []).filter((c) => c.state === "Working").map((c) => whoWords(c.persona || c.entry));
  if (working.length) return out(`Its ${listWords(working)} ${working.length === 1 ? "is" : "are"} working`, "go");
  const facts = knownFacts(v, hist);
  const exit = waitsOn(v, facts);
  const missing = exit ? unmet(exit, facts) : [];
  const yours = missing.some((x) => /^(pr\.merged|design\.accepted|report\.answered)$/.test(x.r));
  if (v.stalled && !yours) return out(`Stuck in ${nameOf(at)}`, "fail", "Nothing that could move it on is under way.");
  if (!missing.length) return out(`In ${nameOf(at)}`, "go");
  const who = missing.flatMap((x) => terms(x.r)).filter((t) => t.fact.startsWith("managed.")).map((t) => whoWords(t.fact.split(".")[1]));
  if (who.length) return out(`Waiting for its ${listWords([...new Set(who)])}`, "go");
  const unknown = missing.filter((x) => x.now === null);
  return out(`Waiting until ${allWords(missing.map((x) => x.r))}`, "go", yours ? "That is your decision." : unknown.length ? `The hub doesn’t know yet whether ${allWords(unknown.map((x) => x.r))}.` : "");
}

const onRequest = (e) => e.move === "on-request";
function whenWords(e, facts) {
  const reqs = e.requires || [];
  const limits = reqs.filter(isLimit), rest = reqs.filter((r) => !isLimit(r));
  const needs = rest.length ? allWords(rest) : "";
  let words;
  if (e.decided_by === "hand") words = "only when you move it";
  else if (onRequest(e)) words = "when the session asks for it";
  else if (e.decided_by === "judge") words = `when the judge answers yes to “${e.when}”${needs ? ` and ${needs}` : ""}`;
  else words = needs ? `when ${needs}` : "at the next check";
  const out = limits.map((r) => [r, reqNow(r, facts)]).filter((x) => x[1] !== true).map(([r, now]) => limitWords(r, now));
  return `${words}${out.length ? ` (${out.join("; ")})` : ""}${e.enter === "history" ? ", back to where it was" : ""}`;
}
function waitsWords(exits, facts) {
  const auto = exits.filter((e) => !onRequest(e) && e.decided_by !== "hand");
  const from = (auto.length ? auto : exits).filter((e) => e.decided_by !== "hand");
  if (!from.length) return "";
  const best = from.map((e) => ({ e, missing: unmet(e, facts) })).sort((a, b) => a.missing.length - b.missing.length)[0];
  if (!best.missing.length) return best.e.decided_by === "judge" && !onRequest(best.e) ? "Waits for the judge’s answer." : "Everything it needs holds.";
  // said only where part of it holds: with nothing there yet, it would repeat the condition
  const words = allWords(best.missing.map((x) => x.r));
  return words === allWords((best.e.requires || []).filter((r) => !isLimit(r))) ? "" : `Still missing: ${words}.`;
}

// One row a place it can go on to, in the order the exits are tried.
export function nextOf(v, hist) {
  const at = v.instance.state;
  if (stateIn(v, at).final) return [];
  const facts = knownFacts(v, hist);
  const by = new Map();
  for (const e of v.exits || []) if (e.to !== at) by.set(e.to, [...(by.get(e.to) || []), e]);
  return [...by].map(([to, exits]) => {
    const tone = toneOf(v, at, to);
    return { to, name: nameOf(to), tone, word: wordFor(to, tone), when: [...new Set(exits.map((e) => whenWords(e, facts)))].join(", or "),
      waits: waitsWords(exits, facts), asked: exits.some(onRequest), final: Boolean(stateIn(v, to).final) };
  });
}

// ---- a move by hand ----------------------------------------------------------------------------------------------------
const chainOf = (v, id) => { const out = []; for (let k = id; k && !out.includes(k) && stateIn(v, k).id; k = stateIn(v, k).parent) out.push(k); return out; };
function leafOf(v, id, enter) {
  const history = enter === "history" && (v.instance.history || {})[id];
  if (history) return history;
  let at = id;
  for (let n = 0; n < 20 && stateIn(v, at).initial; n += 1) at = stateIn(v, at).initial;
  return at;
}
// The sessions a move by hand starts and stops (hubd/managed.py, on_move): one whose state stays entered runs on.
export function moveEffects(v, to, enter) {
  const here = chainOf(v, v.instance.state), there = chainOf(v, leafOf(v, to, enter));
  const entries = (chain) => new Map(chain.flatMap((s) => (stateIn(v, s).manages || []).map((m) => [m.name, { ...m, under: s }])).reverse());
  const before = entries(here), after = entries(there);
  const starts = [...after.values()].filter((m) => m.start === "auto" && !(before.has(m.name) && before.get(m.name).under === m.under))
    .map((m) => ({ entry: m.name, persona: m.persona }));
  const stops = (v.managed || []).filter((c) => {
    const m = before.get(c.entry), n = after.get(c.entry);
    return m && !(n && n.under === m.under) && m.on_exit !== "keep" && !(m.on_exit === "handover" && n);
  });
  return { starts, stops };
}
// What the confirmation says will happen.
export function confirmWords(v, to, enter) {
  const { starts, stops } = moveEffects(v, to, enter);
  const out = starts.map((m) => `${cap(aan(whoWords(m.persona || m.entry)))} starts by itself.`);
  if (stops.length) out.push(`Its ${listWords(stops.map((c) => whoWords(c.persona || c.entry)))} ${stops.length === 1 ? "stops" : "stop"}.`);
  if (stateIn(v, to).final) out.push(to === "merged" ? "This only marks the work as merged: it doesn’t merge anything." : to === "closed" ? "This only marks the work as closed: it doesn’t close anything."
    : `This only marks the work as ${whoWords(to)}: it changes nothing else.`);
  return out.length ? out : ["No session starts or stops."];
}

// What a roll back would undo: the last move still standing, if it led to where it is now.
export function backOf(v, hist) {
  const trail = [];
  for (const m of movesOf(hist)) if (m.by === "rollback") trail.pop(); else trail.push(m);
  const last = trail[trail.length - 1];
  return last && last.to === v.instance.state ? `Roll back: ${nameOf(last.to)} → ${nameOf(last.from)}` : "Roll back the last move";
}

// What became of a move made here. did: {kind: "move" | "rollback", to, from, at (seconds), seq (the log's last move
// before it), starts: [{entry, persona}]}. A line's state: done, pending or fail.
export function afterOf(v, hist, did, now) {
  const mine = movesOf(hist).filter((m) => (did.seq === undefined || m.seq === undefined ? m.at >= did.at - 5 : m.seq > did.seq));
  const back = mine.find((m) => m.from === did.to && (m.who === "hub" || (m.by === "rollback" && !m.who)));
  const lines = [{ text: did.kind === "rollback" ? `You rolled it back to ${nameOf(did.to)}` : `You moved it to ${nameOf(did.to)}`, state: "done" }];
  for (const s of did.starts || []) {
    const child = (v.managed || []).find((c) => c.entry === s.entry && c.state !== "Stopped");
    if (!back) lines.push({ text: `The ${whoWords(s.persona || s.entry)} ${child ? "started" : "starts"}`, state: child ? "done" : "pending", ...(child ? { session: child.name } : {}) });
  }
  if (back) {
    const why = relaunchWhy(hist, did.to, back.at);
    lines.push({ text: `The hub took the move back, as the session couldn’t be restarted there${why ? ` (“${why}”)` : ""}. It is in ${nameOf(back.to)} again.`, state: "fail" });
  }
  return { lines, failed: Boolean(back), settled: now - did.at > 60 };
}
