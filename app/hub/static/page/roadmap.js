// SPDX-License-Identifier: GPL-2.0-or-later
// Roadmap (spec 014): the goals and the way to them, and the same as a board by stage. A goal is an issue in hub; its
// "Done when" and "Plan" sections are edited here and saved into the issue's text.
import { html, useState, useEffect, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { api, count, hash, launch, post, useLoad, STEWARD } from "../app.js";
import { Face, WAITING, doing, liveOf, pieceHref, sessionHref, waitingOf, whoOf } from "./frame.js";
import { itemHref, standing } from "./work.js";

const FROM = { from: { view: "Roadmap" } };
const WHENS = [["now", "Now"], ["next", "Next"], ["later", "Later"]];
const GROUPS = [["now", "Now", "Being worked on"], ["finished", "Looks finished", "Every step is done. You decide if the goal is"], ["next", "Next", "Ready to be planned or started"],
  ["later", "Later", "Decided, but not yet"], ["none", "No time set", "Not sorted into now, next or later"], ["done", "Finished", ""]];
const REF = /^\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}#[1-9][0-9]{0,9}$/;
const TONES = { merged: "pass", closed: "pass", "checks fail": "fail", draft: "soft", open: "soft" };
const LONG_RUN = 4; // this many done steps in a row fold into one
const SHOWN_LOOSE = 6;

// --- the plan as the page edits it ------------------------------------------------------------------------------------
// Steps carry a key of their own and name what they come after by it, so moving or removing one keeps the order right.
export function planOf(goal) {
  const steps = goal.steps.map((s, i) => ({ key: `s${i + 1}`, title: s.title, ticked: !!s.ticked, after: (s.after || []).map((n) => `s${n}`), parts: s.parts.map((p) => p.ref), derived: !!s.derived, file: null, words: "" }));
  return { done: goal.done.map((d) => ({ text: d.text, met: !!d.met })), when: goal.when || null, after: [...goal.after], steps };
}
export function stepShape(s) {
  return JSON.stringify([s.title, s.ticked, s.after, s.parts, s.file]);
}
// What the issue's two sections say. Steps taken from the issues that belong to the goal aren't written there.
export function sections(plan) {
  return JSON.stringify([plan.done, plan.when, plan.after, plan.steps.filter((s) => !s.derived).map(stepShape)]);
}
export function stepsChanged(orig, plan) {
  return JSON.stringify(orig.steps.map(stepShape)) !== JSON.stringify(plan.steps.map(stepShape));
}
// What goes to the hub. Untouched steps go as the issue had them, so ticking a sign doesn't write derived steps into it.
export function toSend(orig, plan) {
  const list = stepsChanged(orig, plan) ? plan.steps : orig.steps.filter((s) => !s.derived);
  const num = new Map(list.map((s, i) => [s.key, i + 1]));
  return { done: plan.done, when: plan.when, after: plan.after,
    steps: list.map((s) => ({ title: s.title.trim(), ticked: s.ticked, after: s.after.map((k) => num.get(k)).filter(Boolean), parts: s.parts, ...(s.file && !s.parts.length ? { file: s.file, words: s.words } : {}) })) };
}
// A step that asked for an issue and has one now (filed, but the save didn't finish) takes it, so saving again files no second one.
export function adopt(plan, theirs) {
  const have = new Set(plan.steps.flatMap((s) => s.parts));
  return { ...plan, steps: plan.steps.map((s) => {
    if (!s.file || s.parts.length) return s;
    const made = theirs.steps.find((t) => t.title === s.title.trim() && t.parts[0] && t.parts[0].startsWith(`${s.file}#`) && !have.has(t.parts[0]));
    if (!made) return s;
    have.add(made.parts[0]);
    return { ...s, parts: [made.parts[0]], file: null, derived: false };
  }) };
}
// A draft against the goal as it is now: if the issue changed elsewhere than in its two sections, the draft carries over.
export function settle(draft, goal) {
  const theirs = planOf(goal), plan = adopt(draft.plan, theirs);
  // typed while a save ran: what was saved is what it now differs from
  if (draft.savedAs && draft.savedAs === goal.version) return { base: goal.version, orig: theirs, plan, title: draft.title };
  if (goal.version === draft.base) return plan.steps.every((s, i) => s === draft.plan.steps[i]) ? draft : { ...draft, plan };
  if (sections(theirs) === sections(draft.orig)) return { ...draft, base: goal.version, plan };
  return { ...draft, plan };
}
export function runs(steps, isDone, min) {
  const out = [];
  for (let i = 0; i < steps.length;) {
    let j = i;
    while (j < steps.length && isDone(steps[j])) j++;
    if (j - i >= min) { out.push({ run: steps.slice(i, j), at: i }); i = j; } else { const end = Math.max(j, i + 1); for (; i < end; i++) out.push({ step: steps[i], at: i }); }
  }
  return out;
}
// The item to put `item` after so it lands one place earlier or later among `group` (items of one group, in board order).
export function orderAfter(all, group, item, dir) {
  const at = group.indexOf(item), other = group[at + dir];
  if (other === undefined) return undefined;
  if (dir > 0) return other;
  const rest = all.filter((x) => x !== item), before = rest.indexOf(other) - 1;
  return before >= 0 ? rest[before] : null;
}
// Steps taken from issues that name the goal are what's known of it, not a plan: when they're all closed, more may be missing.
export function planWritten(steps) {
  return steps.some((s) => !s.derived);
}
export function goalStatus(g) {
  if (g.closed || g.stage === "done") return ["Finished", "pass"];
  if (g.steps > 0 && g.done === g.steps && !g.written) return ["Needs a plan", "back"]; // all we know of is closed, which isn't all there is
  if (g.steps > 0 && g.done === g.steps) return g.unmet ? ["Needs a look", "back"] : ["Looks finished", "pass"];
  if (g.waits) return ["Waiting for you", "ask"];
  if (!g.steps) return ["No plan yet", "back"];
  if (g.working) return [`${g.working} working`, "run"];
  return g.moving ? ["In work", "run"] : ["Nobody on it", "soft"];
}

// Drafts outlive the page: leaving for a conversation and coming back keeps what was typed.
const KEPT = { drafts: {}, hist: [], view: "goals", open: "", step: "", serial: 0 };
window.addEventListener("beforeunload", (e) => { if (Object.keys(KEPT.drafts).length) e.preventDefault(); });

// --- who is on what -----------------------------------------------------------------------------------------------------
function crew(home, inter) {
  const nodes = (home && home.tree && home.tree.nodes) || {}, pieces = (home && home.pieces) || [];
  const live = Object.values(nodes).filter((n) => n.live !== "ended" && !n.steward);
  const covers = (n) => (n.items || []).filter((i) => i.number).map((i) => `${i.repo}#${i.number}`.toLowerCase());
  const ready = new Set(pieces.filter((p) => p.group === "needs").flatMap((p) => p.ready || []).map((r) => r.toLowerCase()));
  const info = new Map([...pieces.flatMap((p) => p.items), ...((home && home.loose) || [])].map((i) => [i.ref.toLowerCase(), i]));
  // the sessions that cover one of `refs`, and the helpers they started that cover nothing of their own
  const on = (refs) => {
    const want = new Set(refs.map((r) => r.toLowerCase()));
    const mine = live.filter((n) => covers(n).some((r) => want.has(r)));
    for (let i = 0; i < mine.length; i++) mine.push(...live.filter((k) => k.parent === mine[i].name && !covers(k).length && !mine.includes(k)));
    return mine;
  };
  const asks = (n) => waitingOf(inter, n.name).length > 0 || liveOf(n) === "waits";
  const piece = (refs) => pieces.find((p) => p.items.some((i) => refs.some((r) => r.toLowerCase() === i.ref.toLowerCase())));
  return { nodes, on, asks, ready, info, piece, words: (n) => (asks(n) ? WAITING : doing(n)) };
}

// A goal as it reads now: the server's, with the draft's plan over it, and who is on each step.
function facts(goal, draft, who, parts) {
  const plan = draft ? draft.plan : planOf(goal);
  const known = draft ? new Set(draft.orig.steps.map((s) => s.key)) : null;
  const part = (ref) => {
    const seen = parts.get(ref.toLowerCase());
    if (seen) return seen;
    const item = who.info.get(ref.toLowerCase());
    if (!item) return { ref, kind: null, state: "not checked yet", title: "", url: null, done: false };
    return { ref: item.ref, kind: item.kind, state: standing(item)[1].toLowerCase(), title: item.title, url: item.url, done: item.state === "closed" || item.state === "merged" };
  };
  const steps = plan.steps.map((s) => {
    const rows = s.parts.map(part), done = s.ticked || (rows.length > 0 && rows.every((p) => p.done));
    const people = done ? [] : who.on(s.parts);
    const asking = people.filter(who.asks), ready = !done && s.parts.some((r) => who.ready.has(r.toLowerCase()));
    const moving = !done && rows.some((p) => p.kind === "pr" && !p.done && p.state !== "closed");
    return { ...s, rows, done, moving, people, asking, waits: asking.length > 0 || ready, fresh: known ? !known.has(s.key) : false,
      askWords: asking.length ? who.words(asking[0]) : ready ? "Ready to merge" : "" };
  });
  for (const s of steps) {
    const blocked = s.after.some((k) => { const p = steps.find((x) => x.key === k); return p && !p.done; });
    s.state = s.done ? "done" : s.waits ? "waits" : s.moving || s.people.some((n) => liveOf(n) === "working") ? "now" : "open";
    s.word = s.done ? "Done" : s.fresh ? "Not saved yet" : s.waits ? s.askWords : s.state === "now" ? "In work" : blocked ? "Not yet" : "Nobody on it";
  }
  const own = who.on([goal.ref]), everyone = [...new Set([...own, ...steps.flatMap((s) => s.people)])];
  const nDone = steps.filter((s) => s.done).length, unmet = plan.done.filter((d) => !d.met).length;
  const waits = steps.some((s) => s.waits) || own.some(who.asks);
  const [status, tone] = goalStatus({ closed: goal.closed, stage: goal.stage, steps: steps.length, done: nDone, written: planWritten(steps), unmet, waits,
    working: everyone.filter((n) => liveOf(n) === "working").length, moving: steps.some((s) => s.state === "now") });
  const byRepo = [...new Set(steps.flatMap((s) => s.parts.map((r) => r.split("#")[0])))].map((repo) => {
    const all = steps.flatMap((s) => s.rows.filter((p) => p.ref.split("#")[0] === repo));
    return { repo, done: all.filter((p) => p.done).length, total: all.length };
  });
  return { goal, plan, draft, steps, nDone, unmet, waits, status, tone, byRepo, own,
    written: planWritten(steps), allClosed: steps.length > 0 && nDone === steps.length, allDone: planWritten(steps) && nDone === steps.length, ordered: steps.some((s) => s.after.length) };
}

// An issue's own words: `code` and **bold** as they're meant, everything else as text.
export function marks(text) {
  return String(text).split(/(`[^`]+`|\*\*[^*]+\*\*)/).filter(Boolean).map((t) => (t.length > 2 && t[0] === "`" && t.endsWith("`") ? ["code", t.slice(1, -1)]
    : t.length > 4 && t.startsWith("**") && t.endsWith("**") ? ["strong", t.slice(2, -2)] : ["", t]));
}
const Words = ({ text }) => marks(text).map(([tag, t]) => (tag === "code" ? html`<code>${t}</code>` : tag ? html`<strong>${t}</strong>` : t));

// A change in words, short enough for the bar at the top.
export function brief(words) {
  return words.length > 90 ? `${words.slice(0, 89).trimEnd()}…` : words;
}

// --- small pieces -----------------------------------------------------------------------------------------------------
const Err = ({ text }) => (text ? html`<p class="fr-err" role="alert">${text}</p>` : null);
function Progress({ rows }) {
  return rows.map((p) => html`<p class="rm-prog" key=${p.repo}><span class="ow-mono">${p.repo}</span><i aria-hidden="true"><b style=${`width: ${p.total ? Math.round(100 * p.done / p.total) : 0}%`}></b></i><span>${p.done} of ${p.total}</span></p>`);
}
function People({ people, who, button }) {
  return people.map((n) => html`<a key=${n.name} class=${button || "of-work"} data-waits=${who.asks(n) ? "true" : "false"} href=${sessionHref(n.name)}>
    <${Face} node=${who.asks(n) ? { ...n, cards: 1 } : n} /><span>${button ? html`<b>${whoOf(n)}</b> · ` : ""}${who.words(n)}</span></a>`);
}
// Planning is a session's job: the launcher opens with the goal filled in, and drafts issues for the person to file.
function planGoal(goal) {
  const ref = `${goal.repo}#${goal.number}`;
  launch({ action: "new-roadmap-item", repos: [goal.repo], context: ref, describe: goal.title,
    notes: `Plan the steps of ${ref}${goal.item ? ", which is already on the roadmap" : ""}. Draft no strategic issue: every draft's parent is ${ref}.`,
    pins: [{ kind: "ref", label: ref }], from: { view: "Roadmap", ref } });
}
// The Steward answers in its own conversation: send it if it runs, else take the words along to where it's started.
async function askSteward(nodes, text) {
  const node = nodes[STEWARD];
  if (node && node.live !== "ended" && node.live !== "stopped") { await post("agents/say", { name: STEWARD, text: text.slice(0, 4000), where: "Roadmap" }); return "Sent to the Steward."; }
  try { sessionStorage.setItem("steward-draft", text.slice(0, 4000)); } catch { /* it only helps */ }
  location.hash = "#/steward";
  return "";
}

function AskBox({ label, placeholder, button, plain, onAsk }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(["", ""]);
  const send = async (e) => {
    e.preventDefault();
    if (!text.trim() || busy) return;
    setBusy(true); setNote(["", ""]);
    try { const said = await onAsk(text.trim()); setText(""); setNote(["", said || ""]); } catch (err) { setNote([err.message, ""]); }
    setBusy(false);
  };
  return html`<form class=${plain ? "rm-add" : "of-ask-author"} onSubmit=${send}><input class=${plain ? "rm-input" : null} aria-label=${label} placeholder=${placeholder} autocomplete="off" maxlength="1000" value=${text} onInput=${(e) => setText(e.target.value)} />
    <button class="ow-btn" data-plain=${plain ? "true" : null} data-main=${plain ? null : "true"} type="submit" disabled=${!text.trim() || busy}>${button}</button></form>
    ${note[0] && html`<${Err} text=${note[0]} />`}${note[1] && html`<p class="ow-small" role="status">${note[1]} <a href="#/steward">Open the conversation</a></p>`}`;
}

// A goal not on the board: how it gets there, or why it can't.
function OffBoard({ goal, ctx }) {
  const can = !ctx.noBoard;
  return html`<div class="rm-off"><span>Not on the GitHub roadmap${can ? ", so it has no stage and no place in the order." : "."}</span>
    ${can && html`<button class="ow-btn" data-plain="true" disabled=${ctx.busy} onClick=${() => ctx.add(goal)}>Add to the board</button>`}
    <${Err} text=${ctx.errors[goal.ref]} /></div>`;
}

// --- one step ----------------------------------------------------------------------------------------------------------
function StepForm({ f, step, at, ctx }) {
  const [text, setText] = useState("");
  const [bad, setBad] = useState("");
  const { goal, plan } = f, key = step.key;
  const edit = (words, change, typing) => ctx.edit(goal, words, (p) => ({ ...p, steps: p.steps.map((s) => (s.key === key ? change(s) : s)) }), typing);
  const later = (k, seen = []) => plan.steps.filter((x) => x.after.includes(k) && !seen.includes(x.key)).flatMap((x) => [x.key, ...later(x.key, [...seen, x.key])]);
  const cant = later(key), rest = plan.steps.filter((x) => x.key !== key && !cant.includes(x.key));
  const link = (e) => {
    e.preventDefault();
    const ref = text.trim();
    if (!REF.test(ref)) return setBad("Write it as repository#number, such as epd#6.");
    const owner = ctx.owner(ref);
    if (owner) return setBad(`${ref} already belongs to ${owner}.`);
    setBad(""); setText("");
    edit(`${ref} belongs to “${step.title}” of ${goal.ref}`, (s) => ({ ...s, parts: [...s.parts, ref], file: null }));
  };
  const move = (d) => ctx.edit(goal, `Steps of ${goal.ref} in another order`, (p) => { const steps = [...p.steps]; const [x] = steps.splice(at, 1); steps.splice(at + d, 0, x); return { ...p, steps }; });
  const cover = step.rows.find((p) => !p.done && p.kind);
  return html`<div class="rm-form">
    <label class="rm-field">What it is<input class="rm-input" maxlength="300" value=${step.title} onInput=${(e) => { const v = e.target.value; edit(`Step “${v}” of ${goal.ref}`, (s) => ({ ...s, title: v }), `title-${key}`); }} /></label>
    ${!step.title.trim() && html`<p class="rm-error" role="alert">A step needs a few words before it can be saved.</p>`}
    <label class="rm-check"><input type="checkbox" checked=${step.ticked} onChange=${(e) => { const on = e.target.checked; edit(`Step “${step.title}” of ${goal.ref} is ${on ? "done" : "not done"}`, (s) => ({ ...s, ticked: on })); }} /><span>Ticked as done in the plan</span></label>
    <fieldset><legend>Comes after</legend>${rest.map((x) => html`<label class="rm-check" key=${x.key}><input type="checkbox" checked=${step.after.includes(x.key)}
      onChange=${(e) => { const on = e.target.checked; edit(`“${step.title}” comes ${on ? "after" : "no longer after"} “${x.title}”`, (s) => ({ ...s, after: on ? [...s.after, x.key] : s.after.filter((a) => a !== x.key) })); }} /><span>${plan.steps.indexOf(x) + 1}. ${x.title}</span></label>`)}
      ${!rest.length && html`<p class="ow-soft">${plan.steps.length > 1 ? "Every other step already comes after this one." : "There is no other step yet."}</p>`}</fieldset>
    <fieldset><legend>Issues and pull requests</legend>
      <ul class="rm-parts">${step.rows.map((p, i) => html`<li key=${p.ref} data-fixed=${step.derived ? "true" : null}>${p.kind ? html`<a class="ow-mono" href=${itemHref({ kind: p.kind, repo: p.ref.split("#")[0], number: p.ref.split("#")[1] })}>${p.ref}</a>` : html`<span class="ow-mono">${p.ref}</span>`}
        <span class="ow-tag" data-tone=${TONES[p.state] || "soft"}>${p.state}</span><span>${p.title}</span>
        ${!step.derived && html`<button class="rm-x" aria-label=${`Unlink ${p.ref}`} onClick=${() => edit(`${p.ref} leaves “${step.title}”`, (s) => ({ ...s, parts: s.parts.filter((_, n) => n !== i) }))}>×</button>`}</li>`)}</ul>
      ${!step.rows.length && html`<p class="ow-soft">None yet. Link one, or have an issue filed for it.</p>`}
      <form class="rm-add" onSubmit=${link}><input class="rm-input" aria-label="An issue or pull request that belongs here" placeholder="Such as epd#6" value=${text} onInput=${(e) => { setText(e.target.value); setBad(""); }} />
        <button class="ow-btn" data-plain="true" type="submit" disabled=${!text.trim()}>Link it</button></form>
      ${bad && html`<p class="rm-error" role="alert">${bad}</p>`}
    </fieldset>
    ${!step.rows.length && html`<label class="rm-field">File an issue for it when you save<select class="rm-select" value=${step.file || ""} onChange=${(e) => { const v = e.target.value || null; edit(v ? `An issue for “${step.title}” in ${v}` : `No issue for “${step.title}”`, (s) => ({ ...s, file: v })); }}>
      <option value="">No issue</option>${ctx.repos.map((r) => html`<option value=${r} key=${r}>In ${r}</option>`)}</select></label>
      ${step.file && html`<label class="rm-field">What the issue says<textarea class="rm-input" rows="3" maxlength="2000" value=${step.words} onInput=${(e) => { const v = e.target.value; edit(`Text for the issue of “${step.title}”`, (s) => ({ ...s, words: v }), `words-${key}`); }}></textarea></label>`}`}
    ${step.derived && html`<p class="ow-small ow-soft">This step is taken from an issue that belongs to the goal, so it stays while the issue says so. Change it and save to write it into the plan.</p>`}
    <div class="rm-acts"><button class="ow-btn" data-plain="true" disabled=${at === 0} onClick=${() => move(-1)}>Move up</button><button class="ow-btn" data-plain="true" disabled=${at === plan.steps.length - 1} onClick=${() => move(1)}>Move down</button>
      ${!step.derived && html`<button class="ow-btn" data-plain="true" onClick=${() => { ctx.openStep(goal.ref, ""); ctx.edit(goal, `Step “${step.title}” leaves ${goal.ref}`, (p) => ({ ...p, steps: p.steps.filter((s) => s.key !== key).map((s) => ({ ...s, after: s.after.filter((a) => a !== key) })) })); }}>Remove the step</button>`}
      ${!step.done && cover && html`<button class="ow-btn" data-main="true" onClick=${() => launch({ covers: [{ kind: cover.kind, repo: cover.ref.split("#")[0], number: Number(cover.ref.split("#")[1]) }], ...FROM })}>Start a session on it</button>`}</div>
  </div>`;
}

function StepRow({ f, step, at, ctx }) {
  const open = ctx.step === `${f.goal.ref}/${step.key}`;
  const nums = step.after.map((k) => f.plan.steps.findIndex((s) => s.key === k) + 1).filter(Boolean);
  return html`<li class="rm-step" data-s=${step.state} data-new=${step.fresh ? "true" : null} data-open=${open ? "true" : "false"} data-step=${`${f.goal.ref}/${step.key}`}>
    <button class="rm-stepbar" aria-expanded=${open ? "true" : "false"} onClick=${() => ctx.hold(`[data-step="${f.goal.ref}/${step.key}"]`, () => ctx.openStep(f.goal.ref, open ? "" : step.key))}><i class="of-dot" aria-hidden="true"></i>
      <span class="rm-name"><b>${f.ordered ? `${at + 1}. ` : ""}${step.title || "Untitled step"}</b><span class="rm-meta"><span class="rm-word" data-s=${step.state}>${step.word}</span>${nums.length > 0 && html`<span>after ${nums.join(", ")}</span>`}${step.parts.map((r) => html`<span class="ow-mono" key=${r}>${r}</span>`)}${step.file && !step.parts.length && html`<span>issue to be filed in ${step.file}</span>`}</span></span><i class="rm-chev" aria-hidden="true"></i></button>
    ${step.people.length > 0 && html`<div class="rm-mark"><${People} people=${step.people} who=${ctx.who} button="of-work" /></div>`}
    ${open && html`<${StepForm} key=${step.key} f=${f} step=${step} at=${at} ctx=${ctx} />`}
  </li>`;
}

// The done-run rows of a list of steps, or of the picture above it.
function Run({ f, run, ctx, small, children }) {
  const key = `${f.goal.ref}/${run.run[0].key}`;
  const open = ctx.runs[key] || run.run.some((s) => ctx.step === `${f.goal.ref}/${s.key}`);
  const bar = html`<button class=${small ? "rm-station" : "rm-stepbar rm-run"} aria-expanded=${open ? "true" : "false"} onClick=${() => ctx.hold(`[data-run="${key}"]`, () => { ctx.toggleRun(key, !open); if (open) ctx.openStep(f.goal.ref, ""); })}>
    ${!small && html`<i class="of-dot" aria-hidden="true"></i>`}<span class=${small ? "" : "rm-name"}><b>${run.run.length} done</b></span>${!small && html`<i class="rm-chev" aria-hidden="true"></i>`}</button>`;
  return html`<li class=${small ? "" : "rm-step"} data-s="done" data-run=${key}>${small ? html`<i class="of-dot" aria-hidden="true"></i><div class="of-at">${bar}${open && run.run.map((s) => html`<span class="of-note" key=${s.key}>${s.title}</span>`)}</div>` : bar}
    ${!small && open && html`<ol class="rm-steps rm-inrun">${children}</ol>`}</li>`;
}

// The closed goal's picture: stations on a line when its steps have an order, a plain list when they don't.
function Track({ f, ctx }) {
  const show = (key) => ctx.hold(`[data-goal="${f.goal.ref}"]`, () => { ctx.openGoal(f.goal.ref, key); });
  let rows = runs(f.steps, (s) => s.done, LONG_RUN), more = 0;
  if (!f.ordered) { const left = rows.filter((r) => r.step && !r.step.done).slice(SHOWN_LOOSE); more = left.length; rows = rows.filter((r) => !left.includes(r)); }
  return html`<div class="of-pic"><ol class=${f.ordered ? "of-track rm-track" : "rm-plainlist"} data-many=${rows.length > 6 ? "true" : null} aria-label=${`Steps of ${f.goal.title}`}>
    ${rows.map((r) => (r.run ? html`<${Run} key=${r.run[0].key} f=${f} run=${r} ctx=${ctx} small=${true} />` : html`<li key=${r.step.key} data-s=${r.step.state} data-dash=${r.step.done ? "false" : "true"}><i class="of-dot" aria-hidden="true"></i>
      <div class="of-at"><button class="rm-station" onClick=${() => show(r.step.key)}>${r.step.title}</button><span class="of-note" data-s=${r.step.state}>${r.step.word}</span><${People} people=${r.step.people} who=${ctx.who} /></div></li>`))}
  </ol>${more > 0 && html`<button class="ow-back" onClick=${() => show("")}>${count(more, "more step")}</button>`}</div>`;
}

// --- one goal, opened -----------------------------------------------------------------------------------------------------
function says(f) {
  const { goal, steps } = f;
  if (f.draft) return "Your changes aren't saved yet.";
  if (goal.closed || goal.stage === "done") return "This goal is finished.";
  if (f.allDone) return f.unmet ? `Every step is done. ${count(f.unmet, "sign")} under Done when ${f.unmet === 1 ? "isn't" : "aren't"} ticked, so I would have a look before calling it finished.` : "Every step is done. I would finish it.";
  if (f.allClosed) return "Every issue that belongs to it is closed, but no plan says if that was all of it.";
  const needs = steps.find((s) => s.waits);
  if (needs) return `“${needs.title}” ${needs.asking.length ? "waits for your answer" : "is ready to merge"}.`;
  if (!steps.length) return "This has no steps yet, so nobody could start on it.";
  const free = steps.find((s) => s.word === "Nobody on it");
  return free ? `“${free.title}” can start now, and nobody is on it.` : "The next step is in work.";
}

function Goal({ f, group, ctx }) {
  const { goal, plan, steps } = f, open = ctx.open === goal.ref;
  const [sign, setSign] = useState("");
  const [confirm, setConfirm] = useState(false);
  const draft = f.draft, stale = draft && draft.base !== goal.version;
  const needs = steps.find((s) => s.waits), free = steps.find((s) => s.word === "Nobody on it");
  const after = plan.after.map((r) => ({ ref: r, title: ctx.titleOf(r) }));
  const afterWords = after.length ? `After: ${after.map((a) => a.title || a.ref).join(" and ")}` : "";
  const countWords = steps.length && !f.written ? `${f.nDone} of ${count(steps.length, "linked issue")} closed` : steps.length ? `${f.nDone} of ${count(steps.length, "step")}` : plan.done.length ? `${count(plan.done.length, "sign")} that it's done` : "No steps";
  const bar = html`<button class="rm-bar" aria-expanded=${open ? "true" : "false"} onClick=${() => ctx.hold(`[data-goal="${goal.ref}"]`, () => ctx.openGoal(open ? "" : goal.ref))}>
      <span class="rm-name"><b>${goal.title}</b><span class="rm-meta"><span class="ow-mono">${goal.ref}</span><span>${countWords}</span>${afterWords && html`<span>${afterWords}</span>`}${draft && html`<span style="font-weight: 600">Not saved</span>`}</span></span>
      <span class="rm-pill" data-tone=${f.tone}>${f.status}</span><i class="rm-chev" aria-hidden="true"></i></button>`;
  const head = html`${bar}
    ${!open && steps.length > 0 && html`<${Track} f=${f} ctx=${ctx} />`}
    ${!open && !steps.length && html`<div class="rm-noplan"><p><${Words} text=${goal.why || "No steps yet."} /></p><button class="ow-btn" data-plain="true" onClick=${() => planGoal(goal)}>Plan it with a session</button></div>`}
    ${!goal.item && !goal.closed && html`<${OffBoard} goal=${goal} ctx=${ctx} />`}`;
  const card = (body) => html`<article class="rm-goal" data-goal=${goal.ref} data-open=${open ? "true" : "false"}>${head}${body}</article>`;
  if (!open) return card(null);

  const change = (words, fn, typing) => ctx.edit(goal, words, fn, typing);
  const offers = [needs && { text: "Answer it", go: () => { const n = needs.asking[0], p = ctx.who.piece(needs.parts); location.hash = n ? sessionHref(n.name) : p ? pieceHref(p.id) : `#/overview`; } },
    !steps.length && { text: "Plan it with a session", go: () => planGoal(goal) },
    f.allClosed && !f.written && !goal.closed && { text: "Plan what's left with a session", go: () => planGoal(goal) },
    f.allDone && f.unmet && !goal.closed && { text: "Add a step to check it", go: () => change(`New step “Check it” for ${goal.ref}`, (p) => ({ ...p, steps: [...p.steps, { key: ctx.key(), title: "Check what Done when says", ticked: false, after: [p.steps[p.steps.length - 1].key], parts: [], derived: false, file: null, words: "" }] })) },
    !needs && free && { text: `Show “${free.title}”`, go: () => ctx.openStep(goal.ref, free.key) }].filter(Boolean);
  const piece = ctx.who.piece([goal.ref, ...steps.flatMap((s) => s.parts)]);
  const rows = runs(steps, (s) => s.done, LONG_RUN);
  const Row = (s, at) => html`<${StepRow} key=${s.key} f=${f} step=${s} at=${at} ctx=${ctx} />`;
  const addSign = (e) => { e.preventDefault(); const t = sign.trim(); if (!t) return; setSign(""); change(`${goal.ref} is done when: ${t}`, (p) => ({ ...p, done: [...p.done, { text: t, met: false }] })); };
  const stageName = (key) => ctx.stages.find((s) => s.key === key);
  const canFinish = f.allClosed && !goal.closed && goal.stage !== "done" && !draft;
  const finishWords = goal.closed || goal.stage === "done" ? "It is closed or in the Done stage." : draft ? "Save or undo your changes first." : !f.allClosed ? "Possible once every step is done."
    : f.unmet ? `${count(f.unmet, "sign")} above ${f.unmet === 1 ? "isn't" : "aren't"} ticked. You can still finish it.` : f.written ? "Everything above is met." : "Every linked issue is closed. You know if that was all of it.";
  const item = goal.item, at = group.indexOf(item);
  const holds = ctx.goals.filter((g) => g.plan.after.some((r) => r.toLowerCase() === goal.ref.toLowerCase())).map((g) => g.goal.title);
  const others = ctx.goals.filter((g) => g.goal.ref !== goal.ref && !g.plan.after.some((r) => r.toLowerCase() === goal.ref.toLowerCase()) && !plan.after.some((r) => r.toLowerCase() === g.goal.ref.toLowerCase()));

  return card(html`<div class="rm-open"><div class="rm-left">
      ${goal.why && html`<p class="rm-why"><${Words} text=${goal.why} /></p>`}
      ${stale && html`<div class="rm-conflict" role="alert"><p><b>Somebody changed ${goal.ref} since you started editing.</b> Your changes are kept here. Read what the issue says now, then choose.</p>
        <p><a href=${goal.url} target="_blank" rel="noreferrer">Read ${goal.ref} on GitHub</a></p>
        <div class="rm-acts"><button class="ow-btn" data-plain="true" onClick=${() => ctx.rebase(goal)}>Keep mine: replace its Done when and Plan</button><button class="ow-btn" data-plain="true" onClick=${() => ctx.drop(goal.ref)}>Drop my changes</button></div></div>`}
      <${Err} text=${ctx.errors[goal.ref]} />
      <div class="rm-here"><i class="ow-face" data-fam="steward" aria-hidden="true">St</i><div><p aria-live="polite">${says(f)}</p>
        ${offers.length > 0 && html`<div class="rm-acts">${offers.map((o) => html`<button class="ow-btn" data-plain="true" key=${o.text} onClick=${o.go}>${o.text}</button>`)}</div>`}
        <${AskBox} plain=${true} label="Ask the Steward about this goal" placeholder="Ask about this goal, or say what should change" button="Ask" onAsk=${(t) => askSteward(ctx.who.nodes, `About ${goal.ref} (“${goal.title}”): ${t}`)} /></div></div>
      ${f.own.length > 0 && html`<div class="rm-mark rm-own"><${People} people=${f.own} who=${ctx.who} button="of-work" /></div>`}
      <section><h3>Done when</h3>
        <ul class="rm-done">${plan.done.map((d, i) => html`<li key=${i}><label><input type="checkbox" checked=${d.met} onChange=${(e) => { const on = e.target.checked; change(`${goal.ref}: “${d.text}” is ${on ? "met" : "open"}`, (p) => ({ ...p, done: p.done.map((x, n) => (n === i ? { ...x, met: on } : x)) })); }} /><span><${Words} text=${d.text} /></span></label>
          ${f.allDone && !d.met && html`<em>Needs a look</em>`}<button class="rm-x" aria-label=${`Remove: ${d.text}`} onClick=${() => change(`${goal.ref} no longer needs “${d.text}”`, (p) => ({ ...p, done: p.done.filter((_, n) => n !== i) }))}>×</button></li>`)}</ul>
        ${!plan.done.length && html`<p class="ow-soft">Nothing says yet how you would know it's done.</p>`}
        <form class="rm-add" onSubmit=${addSign}><input class="rm-input" aria-label="Another sign that it is done" placeholder="Another sign that it's done" maxlength="300" value=${sign} onInput=${(e) => setSign(e.target.value)} /><button class="ow-btn" data-plain="true" type="submit" disabled=${!sign.trim()}>Add</button></form></section>
      <section><div class="rm-stephead"><h3>Steps</h3></div>
        ${steps.length > 0 && !goal.planned && !draft && html`<p class="ow-small ow-soft">Taken from the issues that belong to ${goal.ref}. Nothing has been planned in the issue's text yet.</p>`}
        ${steps.length > 0 && html`<${f.ordered ? "ol" : "ul"} class="rm-steps" data-unordered=${f.ordered ? null : "true"}>${rows.map((r) => (r.run
          ? html`<${Run} key=${r.run[0].key} f=${f} run=${r} ctx=${ctx}>${r.run.map((s, i) => Row(s, r.at + i))}<//>` : Row(r.step, r.at)))}<//>`}
        ${!steps.length && html`<p class="ow-soft">No steps yet, so nobody could start on it.</p>`}
        <div class="rm-acts"><button class="ow-btn" data-plain="true" onClick=${() => { const key = ctx.key(); change(`New step for ${goal.ref}`, (p) => ({ ...p, steps: [...p.steps, { key, title: "New step", ticked: false, after: [], parts: [], derived: false, file: null, words: "" }] })); ctx.openStep(goal.ref, key); }}>+ Add a step</button></div></section>
    </div>
    <div class="rm-side">
      <label class="rm-field">When<select class="rm-select" value=${plan.when || ""} onChange=${(e) => { const v = e.target.value || null; change(`${goal.ref} is for ${v || "no particular time"}`, (p) => ({ ...p, when: v })); }}>
        <option value="">No time set</option>${WHENS.map(([v, l]) => html`<option value=${v} key=${v}>${l}</option>`)}</select></label>
      ${item ? html`<label class="rm-field">Stage on GitHub<select class="rm-select" value=${goal.stage} disabled=${ctx.busy || ctx.noBoard} onChange=${(e) => ctx.move(`side:${goal.ref}`, item, e.target.value)}>
        ${ctx.stages.map((s) => html`<option value=${s.key} key=${s.key} disabled=${!s.options.some((o) => o.mapped) && s.key !== goal.stage}>${s.name}</option>`)}</select></label>
        <p class="ow-small ow-soft">Moves on GitHub at once.</p>` : html`<p class="ow-small ow-soft">No stage: it isn't on the GitHub roadmap.</p>`}
      ${goal.note && html`<p class="ow-small">${goal.note}</p>`}
      <div class="rm-field">Comes after${after.map((a) => html`<span class="rm-afterrow" key=${a.ref}><span>${a.title || a.ref}</span><button class="rm-x" aria-label=${`No longer after ${a.title || a.ref}`} onClick=${() => change(`${goal.ref} no longer waits for ${a.ref}`, (p) => ({ ...p, after: p.after.filter((r) => r !== a.ref) }))}>×</button></span>`)}
        <select class="rm-select" aria-label="Another goal this one comes after" value="" onChange=${(e) => { const v = e.target.value; if (v) change(`${goal.ref} comes after ${v}`, (p) => ({ ...p, after: [...p.after, v] })); }}>
          <option value="">${after.length ? "And after…" : "Nothing"}</option>${others.map((g) => html`<option value=${g.goal.ref} key=${g.goal.ref}>${g.goal.title}</option>`)}</select></div>
      ${holds.length > 0 && html`<p class="ow-small">Waits for this one: ${holds.join(", ")}.</p>`}
      <${Err} text=${ctx.errors[`side:${goal.ref}`]} />
      <p class="ow-small">Assigned: ${goal.assignees.join(", ") || "nobody"}</p>
      ${item && !ctx.noBoard && html`<div class="rm-acts"><button class="ow-btn" data-plain="true" disabled=${ctx.busy || ctx.filtered || at <= 0} onClick=${() => ctx.order(`side:${goal.ref}`, item, group, -1)}>Earlier</button><button class="ow-btn" data-plain="true" disabled=${ctx.busy || ctx.filtered || at < 0 || at >= group.length - 1} onClick=${() => ctx.order(`side:${goal.ref}`, item, group, 1)}>Later</button></div>
        ${ctx.filtered && html`<p class="ow-small ow-soft">Show all goals to change the order.</p>`}`}
      ${f.byRepo.length > 0 && html`<div><h3>By repository</h3><${Progress} rows=${f.byRepo} /></div>`}
      <div class="rm-links"><a href=${hash("work", { tab: "issues", repo: goal.repo, item: goal.number, road: 1 })}>Open ${goal.ref} in the hub</a>
        ${goal.url && html`<a href=${goal.url} target="_blank" rel="noreferrer">${goal.ref} on GitHub</a>`}
        ${piece && html`<a href=${pieceHref(piece.id)}>Open the work and its sessions</a>`}</div>
      <button class="ow-btn" data-plain="true" onClick=${() => planGoal(goal)}>Plan issues with a session</button>
      ${confirm ? html`<div class="rm-confirm" role="group" aria-label="Finish this goal"><p>Closes ${goal.ref} on GitHub as completed.</p><div class="rm-acts">
          <button class="ow-btn" data-main="true" disabled=${ctx.busy} onClick=${() => { setConfirm(false); ctx.finish(goal); }}>Close it</button><button class="ow-btn" data-plain="true" onClick=${() => setConfirm(false)}>Keep it open</button></div></div>`
        : html`<button class="ow-btn" data-main=${canFinish ? "true" : null} disabled=${!canFinish || ctx.busy} aria-expanded="false" onClick=${() => setConfirm(true)}>Finish this goal</button>`}
      <p class="ow-small ow-soft">${finishWords}</p>
    </div></div>`);
}

// --- the board --------------------------------------------------------------------------------------------------------------
function Board({ project, ctx, hit }) {
  const data = project.data;
  if (!data) return project.error ? html`<${Err} text=${`The board can't be read: ${project.error}`} />` : html`<p class="ow-soft">Loading…</p>`;
  if (!data.columns) return null; // the setup above says why
  const byItem = new Map(ctx.goals.filter((g) => g.goal.item).map((g) => [g.goal.item, g]));
  const stages = data.columns.map((c) => ({ key: c.key, name: c.name, option: c.options.find((o) => o.mapped) }));
  return html`<div class="rm-board">${data.columns.map((col) => {
    const shown = col.items.filter((i) => hit(byItem.get(i.id), i));
    return html`<section key=${col.key} aria-label=${col.name}><h2>${col.name}<span>${col.items.length}</span></h2>
      ${shown.map((i) => {
        const f = byItem.get(i.id), ref = i.repo ? `${i.repo}#${i.number}` : null, kind = i.kind === "PullRequest" ? "pr" : "issue", at = col.items.indexOf(i);
        const on = f ? [...new Set([...f.own, ...f.steps.flatMap((s) => s.people)])] : ref ? ctx.who.on([ref]) : [];
        const rows = f && f.byRepo.length ? f.byRepo : i.progress || [];
        const order = (dir) => ctx.order(i.id, i.id, col.items.map((x) => x.id), dir, data.columns.flatMap((c) => c.items).sort((a, b) => a.at - b.at).map((x) => x.id));
        return html`<article class="rm-tile" key=${i.id}>
          ${f ? html`<button class="of-title" onClick=${() => ctx.show(f.goal.ref)}>${i.title}</button>` : ref ? html`<a class="of-title" href=${itemHref({ kind, repo: i.repo, number: i.number })}>${i.title}</a>` : data.url ? html`<a class="of-title" href=${data.url} target="_blank" rel="noopener noreferrer">${i.title}</a>` : html`<b>${i.title}</b>`}
          <p class="rm-meta">${ref ? html`<a class="ow-mono" href=${hash("work", { tab: kind === "pr" ? "prs" : "issues", repo: i.repo, item: i.number, ...(kind === "issue" ? { road: 1 } : {}) })}>${ref}</a>` : html`<span>Draft on the board</span>`}${f && html`<span class="rm-pill" data-tone=${f.tone}>${f.status}</span>`}</p>
          ${i.note && html`<p class="ow-small ow-soft">${i.note}</p>`}
          ${kind === "issue" && ref && (rows.length ? html`<div><${Progress} rows=${rows} /></div>` : html`<p class="ow-small ow-soft">No issues are part of it yet.</p>`)}
          <p class="ow-small">Assigned: ${i.assignees.join(", ") || "nobody"}</p>
          ${on.length > 0 && html`<div class="rm-mark"><${People} people=${on.slice(0, 3)} who=${ctx.who} button="of-work" />${on.length > 3 && html`<a href="#/shells?tab=all">${on.length - 3} more</a>`}</div>`}
          <label class="rm-move">Move to <select class="rm-select" aria-label=${`Stage of ${i.title}`} value=${col.key} disabled=${ctx.busy} onChange=${(e) => ctx.move(i.id, i.id, e.target.value)}>
            ${stages.map((s) => html`<option value=${s.key} key=${s.key} disabled=${!s.option && s.key !== col.key}>${s.name}</option>`)}</select></label>
          <div class="rm-acts"><button class="ow-btn" data-plain="true" aria-label=${`Earlier in ${col.name}: ${i.title}`} disabled=${ctx.busy || ctx.filtered || at === 0} onClick=${() => order(-1)}>Earlier</button>
            <button class="ow-btn" data-plain="true" aria-label=${`Later in ${col.name}: ${i.title}`} disabled=${ctx.busy || ctx.filtered || at === col.items.length - 1} onClick=${() => order(1)}>Later</button>
            ${kind === "issue" && ref && html`<button class="ow-btn" data-plain="true" onClick=${() => planGoal({ repo: i.repo, number: i.number, title: i.title, item: i.id })}>Plan issues</button>`}</div>
          <${Err} text=${ctx.errors[i.id]} />
        </article>`;
      })}
      ${!shown.length && html`<p class="ow-small ow-soft">${col.items.length ? "Nothing here matches." : "Nothing here."}</p>`}</section>`;
  })}</div>
  ${ctx.filtered && html`<p class="ow-small ow-soft">Show all goals to change the order.</p>`}
  ${data.unmapped && data.unmapped.length > 0 && html`<p class="ow-small ow-soft">Status ${data.unmapped.length === 1 ? "option" : "options"} with no column, shown under Planned: ${data.unmapped.join(", ")}. The map is <code>[roadmap]</code> in <code>config/repos.toml</code>.</p>`}
  <p class="ow-small ow-soft">Progress counts an issue once, closed as done${data.from_store === false ? "; without the work store only sub-issues count" : ""}.</p>`;
}

// Any issue or pull request of the organization onto the board.
function AddExisting({ repos, ctx }) {
  const [open, setOpen] = useState(false);
  const [repo, setRepo] = useState("hub");
  const [number, setNumber] = useState("");
  const [note, setNote] = useState("");
  const add = async (e) => {
    e.preventDefault();
    setNote("");
    if (await ctx.run("add-existing", () => post("project/add", { repo, number: Number(number) }))) { setNote(`${repo}#${number} is on the board.`); setNumber(""); }
  };
  return html`<div class="rm-existing"><div class="rm-acts"><a class="ow-btn" data-plain="true" href=${hash("work", { tab: "issues", repo: "hub", new: 1, roadmap: 1 })}>New strategic issue</a>
      <button class="ow-btn" data-plain="true" aria-expanded=${open ? "true" : "false"} disabled=${ctx.noBoard} onClick=${() => setOpen(!open)}>Add an existing issue</button></div>
    ${open && !ctx.noBoard && html`<form class="rm-add" onSubmit=${add} aria-label="Add an existing issue or pull request to the board">
      <select class="rm-select" aria-label="Repository of the issue" value=${repo} onChange=${(e) => setRepo(e.target.value)}>${repos.map((r) => html`<option value=${r} key=${r}>${r}</option>`)}</select>
      <input class="rm-input" inputmode="numeric" aria-label="Number of the issue or pull request" placeholder="Number" value=${number} onInput=${(e) => { setNumber(e.target.value.replace(/\D/g, "")); setNote(""); }} />
      <button class="ow-btn" data-plain="true" type="submit" disabled=${!number || ctx.busy}>Add</button></form>`}
    <${Err} text=${ctx.errors["add-existing"]} />${note && html`<p class="ow-small" role="status">${note}</p>`}</div>`;
}

// --- the page ---------------------------------------------------------------------------------------------------------------
export function RoadmapPage({ home, inter, query }) {
  const goalsLoad = useLoad(() => api("goals"), [], 60000);
  const [view, setView] = useState(query.goal ? "goals" : KEPT.view);
  const project = useLoad(() => (view === "board" ? api("project") : Promise.resolve(null)), [view], 120000);
  const [, setTick] = useState(0);
  const draw = () => setTick((n) => n + 1);
  const [repo, setRepo] = useState("");
  const [find, setFind] = useState("");
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState("");
  const [openRuns, setRuns] = useState({});
  const held = useRef(null);
  const data = goalsLoad.data;
  KEPT.view = view;
  if (query.goal && KEPT.asked !== query.goal) { KEPT.asked = query.goal; KEPT.open = query.goal; KEPT.step = ""; }
  if (!query.goal) KEPT.asked = "";

  // the bar that was pressed stays where it is, whatever opens or closes above it
  const hold = (sel, change) => { const el = document.querySelector(sel); held.current = el ? [sel, el.getBoundingClientRect().top] : null; change(); draw(); };
  useLayoutEffect(() => {
    const h = held.current;
    if (!h) return;
    held.current = null;
    const el = document.querySelector(h[0]);
    if (el) window.scrollBy(0, el.getBoundingClientRect().top - h[1]);
  });
  const scrollTo = (ref) => requestAnimationFrame(() => { const el = document.querySelector(`[data-goal="${ref}"]`); if (el) { el.scrollIntoView({ block: "start" }); el.querySelector("button").focus({ preventScroll: true }); } });
  const arrived = useRef(false);
  useEffect(() => { if (data && query.goal && !arrived.current) { arrived.current = true; scrollTo(query.goal); } }, [data]);
  // what the store says now against what was typed
  useEffect(() => {
    if (!data) return;
    let changed = false;
    for (const [ref, d] of Object.entries(KEPT.drafts)) {
      const g = data.goals.find((x) => x.ref === ref);
      if (!g) continue;
      const next = settle(d, g);
      if (next !== d) { KEPT.drafts[ref] = next; changed = true; }
    }
    if (changed) draw();
  }, [data]);

  const title = html`<h1>Roadmap</h1>`;
  if (!data || data.ready === false) {
    return html`<div class="ow rm"><main class="ow-main">${title}
      ${goalsLoad.error ? html`<${Err} text=${`The roadmap can't be read: ${goalsLoad.error}`} /><button class="ow-btn" style="align-self: start" onClick=${goalsLoad.reload}>Try again</button>`
        : html`<p class="ow-soft" role="status">${data ? data.says : "Loading…"}</p>`}</main></div>`;
  }

  const who = crew(home, inter);
  const parts = new Map(data.goals.flatMap((g) => g.steps.flatMap((s) => s.parts)).map((p) => [p.ref.toLowerCase(), p]));
  const all = data.goals.map((g) => facts(g, KEPT.drafts[g.ref], who, parts));
  const board = data.board || {}, noBoard = !!(board.needs_scope || board.missing);
  const filtered = !!(repo || find.trim());
  const repos = [...new Set([...((home && home.repos) || []).map((r) => r.name), ...data.strategy])].sort();
  const goalRepos = (f) => { const list = [...f.steps.flatMap((s) => [...s.parts.map((r) => r.split("#")[0]), ...(s.file ? [s.file] : [])])]; return list.length ? list : [f.goal.repo]; };
  const words = find.trim().toLowerCase();
  const says_ = (f) => [f.goal.title, f.goal.ref, f.goal.why, ...f.steps.flatMap((s) => [s.title, ...s.rows.flatMap((p) => [p.ref, p.title])])].join(" ").toLowerCase();
  const hit = (f) => (!repo || goalRepos(f).includes(repo)) && (!words || says_(f).includes(words));
  const hitItem = (f, i) => (f ? hit(f) : (!repo || i.repo === repo) && (!words || `${i.repo}#${i.number} ${i.title}`.toLowerCase().includes(words)));

  const run = async (at, fn) => {
    setBusy(true); setSaved(""); setErrors((e) => ({ ...e, [at]: null }));
    let ok = true;
    try { await fn(); } catch (err) { ok = false; setErrors((e) => ({ ...e, [at]: err.message })); }
    await goalsLoad.reload(); if (view === "board") await project.reload();
    setBusy(false);
    return ok;
  };
  const forget = (ref) => !KEPT.drafts[ref] || (KEPT.hist = KEPT.hist.filter((h) => h.ref !== ref));
  const drop = (ref) => { forget(ref); delete KEPT.drafts[ref]; setErrors((e) => ({ ...e, [ref]: null })); draw(); };
  // one change in words that can be undone; typing in one field counts as one change
  const edit = (goal, what, fn, typing) => {
    const d = KEPT.drafts[goal.ref] || { base: goal.version, orig: planOf(goal), plan: planOf(goal), title: goal.title };
    const last = KEPT.hist[KEPT.hist.length - 1];
    if (typing && last && last.ref === goal.ref && last.typing === typing) last.words = what;
    else KEPT.hist.push({ ref: goal.ref, words: what, typing, before: d.plan });
    KEPT.drafts[goal.ref] = { ...d, plan: fn(d.plan) };
    setSaved(""); draw();
  };
  const undo = () => {
    const last = KEPT.hist.pop();
    if (!last) return;
    if (KEPT.hist.some((h) => h.ref === last.ref)) KEPT.drafts[last.ref] = { ...KEPT.drafts[last.ref], plan: last.before };
    else delete KEPT.drafts[last.ref];
    draw();
  };
  const drafts = Object.entries(KEPT.drafts);
  const stale = drafts.filter(([ref, d]) => data.goals.some((g) => g.ref === ref && g.version !== d.base)).map(([ref]) => ref);
  const untitled = drafts.filter(([, d]) => d.plan.steps.some((s) => !s.title.trim())).map(([ref]) => ref);
  const filing = drafts.flatMap(([ref, d]) => toSend(d.orig, d.plan).steps.filter((s) => s.file).map((s) => `an issue “${s.title}” in ${s.file}`));
  const promoted = drafts.some(([, d]) => stepsChanged(d.orig, d.plan) && d.plan.steps.some((s) => s.derived));
  const save = async () => {
    setBusy(true); setSaved("");
    const done = [], filed = [], failed = {}, sent = new Map(drafts.map(([ref, d]) => [ref, d.plan])), before = new Set(KEPT.hist);
    for (const [ref, d] of drafts) {
      if (stale.includes(ref) || untitled.includes(ref)) continue;
      const [name, number] = ref.split("#");
      try {
        const r = await post(`goals/${encodeURIComponent(name)}/${number}`, { expected: d.base, plan: toSend(d.orig, d.plan) });
        done.push(ref); filed.push(...(r.filed || []));
        const at = KEPT.drafts[ref];
        if (at && at.plan !== sent.get(ref)) { KEPT.drafts[ref] = { ...at, savedAs: r.version }; KEPT.hist = KEPT.hist.filter((h) => h.ref !== ref || !before.has(h)); }
      } catch (err) { failed[ref] = err.message; }
    }
    await goalsLoad.reload();
    for (const ref of done) if (KEPT.drafts[ref] && KEPT.drafts[ref].plan === sent.get(ref)) { forget(ref); delete KEPT.drafts[ref]; }
    setErrors((e) => ({ ...e, ...Object.fromEntries(done.map((r) => [r, null])), ...failed }));
    if (done.length) setSaved(`Saved ${done.join(", ")}.${filed.length ? ` Filed ${filed.join(", ")}.` : ""}`);
    setBusy(false);
  };

  const ctx = {
    who, goals: all, repos, noBoard, filtered, busy, errors, stages: data.stages, open: KEPT.open, step: KEPT.step, runs: openRuns, hold, edit, drop, run,
    key: () => `n${++KEPT.serial}`,
    openGoal: (ref, step) => { KEPT.open = ref; KEPT.step = step ? `${ref}/${step}` : ""; draw(); },
    openStep: (ref, key) => { KEPT.step = key ? `${ref}/${key}` : ""; draw(); },
    toggleRun: (key, on) => setRuns((r) => ({ ...r, [key]: on })),
    titleOf: (ref) => { const g = data.goals.find((x) => x.ref.toLowerCase() === ref.toLowerCase()); return g ? g.title : ""; },
    owner: (ref) => { const f = all.find((g) => g.steps.some((s) => s.parts.some((p) => p.toLowerCase() === ref.toLowerCase()))); return f ? f.goal.ref : null; },
    rebase: (goal) => { const d = KEPT.drafts[goal.ref]; KEPT.drafts[goal.ref] = { ...d, base: goal.version, orig: planOf(goal) }; setErrors((e) => ({ ...e, [goal.ref]: null })); draw(); },
    add: (goal) => run(goal.ref, () => post("project/add", { repo: goal.repo, number: goal.number })),
    move: (at, item, stage) => {
      const option = ((data.stages.find((s) => s.key === stage) || {}).options || []).find((o) => o.mapped);
      if (option) run(at, () => post("project/move", { project: board.id, item, field: board.status_field, option: option.id }));
    },
    order: (at, item, group, dir, items) => {
      const after = orderAfter(items || data.goals.filter((g) => g.item).map((g) => g.item), group, item, dir);
      if (after !== undefined) run(at, () => post("goals/order", { item, after }));
    },
    finish: (goal) => run(`side:${goal.ref}`, async () => {
      await post(`issues/${encodeURIComponent(goal.repo)}/${goal.number}/close`, { reason: "completed" });
      const option = ((data.stages.find((s) => s.key === "done") || {}).options || []).find((o) => o.mapped);
      if (goal.item && option) await post("project/move", { project: board.id, item: goal.item, field: board.status_field, option: option.id });
    }),
    show: (ref) => { setView("goals"); setRepo(""); setFind(""); KEPT.open = ref; KEPT.step = ""; draw(); scrollTo(ref); },
  };

  const shown = all.filter(hit);
  const groupOf = (f) => (f.goal.closed || f.goal.stage === "done" ? "done" : planWritten(f.goal.steps) && f.goal.steps.every((s) => s.done) ? "finished" : f.goal.when || "none");
  const offBoard = data.goals.filter((g) => !g.item && !g.closed);
  const onBoard = data.goals.some((g) => g.item);
  const finished = all.filter((f) => f.allDone && !f.goal.closed && f.goal.stage !== "done");
  const unplanned = all.filter((f) => !f.written && !f.goal.closed && f.goal.stage !== "done");
  const waiting = all.filter((f) => f.waits);
  const ideas = [
    finished[0] && { id: finished[0].goal.ref, text: `Look at “${finished[0].goal.title}”`, why: finished[0].unmet ? "Every step is done, not every sign is ticked." : "Every step is done.", go: () => ctx.show(finished[0].goal.ref) },
    waiting[0] && { id: `w${waiting[0].goal.ref}`, text: `See what waits in “${waiting[0].goal.title}”`, why: "Something there needs you.", go: () => ctx.show(waiting[0].goal.ref) },
    ...unplanned.filter((f) => f.allClosed).slice(0, 1).map((f) => ({ id: `c${f.goal.ref}`, text: `Plan what's left of “${f.goal.title}”`, why: "Every linked issue is closed, and no plan says if that was all.", go: () => ctx.show(f.goal.ref) })),
    ...["now", "next"].map((w) => unplanned.find((f) => f.goal.when === w)).filter(Boolean).slice(0, 1).map((f) => ({ id: `p${f.goal.ref}`, text: `Plan “${f.goal.title}”`, why: `It is ${f.goal.when}, and has no plan.`, go: () => planGoal(f.goal) })),
    ...all.filter((f) => !f.waits && f.steps.some((s) => s.word === "Nobody on it") && !f.goal.closed).slice(0, 1).map((f) => ({ id: `s${f.goal.ref}`, text: `Start on “${f.goal.title}”`, why: "A step can start, and nobody is on it.", go: () => ctx.show(f.goal.ref) })),
  ].filter(Boolean).slice(0, 3);
  const steward = [finished.length ? `${count(finished.length, "goal")} ${finished.length === 1 ? "has" : "have"} every step done.` : "", waiting.length ? `${count(waiting.length, "goal")} ${waiting.length === 1 ? "waits" : "wait"} for you.` : "",
    unplanned.length ? `${count(unplanned.length, "goal")} ${unplanned.length === 1 ? "has" : "have"} no plan yet.` : ""].filter(Boolean).join(" ") || (all.length ? "Nothing here needs you." : "There is no goal yet. Say what should exist, and why.");
  const summary = `${count(all.length, "goal")}. ${waiting.length} ${waiting.length === 1 ? "waits" : "wait"} for you, ${finished.length} ${finished.length === 1 ? "has" : "have"} every step done, ${unplanned.length} ${unplanned.length === 1 ? "has" : "have"} no plan yet.`;
  const loose = data.loose.filter((l) => !ctx.owner(l.ref) && (!repo || l.repo === repo) && (!words || `${l.ref} ${l.title}`.toLowerCase().includes(words)));
  const addAll = () => run("add-all", async () => { for (const g of offBoard) await post("project/add", { repo: g.repo, number: g.number }); });
  const setup = board.needs_scope ? { title: "The hub's GitHub login can't see projects.", text: "You can read the goals, but not save their order or stage. Run this on the computer the hub runs on, then reload:", command: board.command }
    : board.missing ? { title: `There is no project called “${board.title}”.`, text: "Create it once on the computer the hub runs on, then reload:", command: `gh project create --owner GlassineOS --title "${board.title}"` }
      : !onBoard && offBoard.length ? { title: "None of these goals is on the GitHub roadmap yet.", text: "They are open issues that say when they're done. Add them to put them in order and give them a stage.", all: true } : null;

  return html`<div class="ow rm">
    ${(drafts.length > 0 || saved) && html`<div class="rm-unsaved" role="status">${drafts.length ? html`<b>Not on GitHub yet</b><span>${KEPT.hist.length > 1 ? `${count(KEPT.hist.length, "change")}. Last: ` : ""}${KEPT.hist.length ? brief(KEPT.hist[KEPT.hist.length - 1].words) : ""}.</span>
      <button class="ow-btn" data-plain="true" disabled=${busy || !KEPT.hist.length} onClick=${undo}>Undo</button><button class="ow-btn" data-main="true" disabled=${busy || drafts.every(([r]) => stale.includes(r) || untitled.includes(r))} onClick=${save}>${busy ? "Saving…" : "Save to GitHub"}</button>
      <p>Saving writes it as text into ${drafts.length === 1 ? "the issue" : "the issues"} ${drafts.map(([r]) => r).join(", ")}, under “Done when” and “Plan”.${filing.length ? ` It also files ${filing.join(", and ")}.` : ""}${promoted ? " Steps taken from issues are written into the plan too." : ""}</p>
      ${stale.length > 0 && html`<p><b>${stale.join(", ")} changed on GitHub.</b> Open the goal to choose what happens. <button class="ow-link" onClick=${() => ctx.show(stale[0])}>Show it</button></p>`}
      ${untitled.length > 0 && html`<p><b>A step of ${untitled.join(", ")} has no words yet.</b></p>`}`
      : html`<span>${saved}</span>`}
      ${drafts.length > 0 && saved && html`<p>${saved}</p>`}
      ${drafts.map(([r]) => errors[r] && html`<p class="rm-error" key=${r}>${r}: ${errors[r]}</p>`)}</div>`}
    <main class="ow-main">
      <div class="ow-head"><div>${title}<p class="ow-soft">${summary}</p></div>
        <div class="rm-tools">
          <div class="ow-seg" role="group" aria-label="View"><button aria-pressed=${view === "goals" ? "true" : "false"} onClick=${() => setView("goals")}>Goals</button><button aria-pressed=${view === "board" ? "true" : "false"} onClick=${() => setView("board")}>Board</button></div>
          <select class="rm-select" aria-label="Repository" value=${repo} onChange=${(e) => setRepo(e.target.value)}><option value="">Every repository</option>${repos.map((r) => html`<option value=${r} key=${r}>${r}</option>`)}</select>
          <input class="ow-find" type="search" aria-label="Find a goal, a step or an issue" placeholder="Find" value=${find} onInput=${(e) => setFind(e.target.value)} /></div></div>
      ${goalsLoad.error && html`<${Err} text=${`This is what was last read. ${goalsLoad.error}`} />`}
      ${setup && html`<section class="ow-group"><h2>Set up the board</h2><div class="rm-setup"><p><b>${setup.title}</b></p><p>${setup.text}</p>
        ${setup.command && html`<pre data-theme="white-night" tabindex="0">${setup.command}</pre>`}
        ${setup.all && html`<button class="ow-btn" data-main="true" disabled=${busy} onClick=${addAll}>${busy ? "Adding…" : `Add all ${offBoard.length}`}</button>`}<${Err} text=${errors["add-all"]} /></div></section>`}
      <section class="of-buddy rm-buddy" aria-label="Steward"><i class="ow-face" data-fam="steward" aria-hidden="true">St</i>
        <div><h2>Steward</h2><p aria-live="polite">${steward}</p>
          <${AskBox} label="Say what should exist, and why" placeholder="Say what should exist, and why" button="Plan it with a session" onAsk=${(t) => { launch({ action: "new-roadmap-item", repos: ["hub"], describe: t, ...FROM }); return ""; }} />
          ${ideas.length > 0 && html`<div class="of-ideas">${ideas.map((i) => html`<button key=${i.id} onClick=${i.go}>${i.text}<small>${i.why}</small></button>`)}</div>`}</div></section>
      <${AddExisting} repos=${repos} ctx=${ctx} />
      ${view === "board" ? (noBoard ? null : html`<${Board} project=${project} ctx=${ctx} hit=${hitItem} />`) : html`
        ${filtered && html`<p role="status">${count(shown.length, "goal")} shown. <button class="ow-back" onClick=${() => { setRepo(""); setFind(""); }}>Show all goals</button></p>`}
        ${!all.length && !data.loose.length && html`<p>No goals yet. A goal is an issue in ${data.strategy.join(", ")} that says when it's done.</p>`}
        ${GROUPS.map(([id, name, hint]) => {
          const mine = shown.filter((f) => groupOf(f) === id);
          const order = all.filter((f) => groupOf(f) === id && f.goal.item).map((f) => f.goal.item);
          return mine.length > 0 && html`<section class="ow-group rm-group" data-when=${id} key=${id}><h2>${name}<small>${hint}</small></h2>${mine.map((f) => html`<${Goal} key=${f.goal.ref} f=${f} group=${order} ctx=${ctx} />`)}</section>`;
        })}
        ${loose.length > 0 && html`<section class="ow-group"><h2>Belongs to no goal<small>Open issues in ${data.strategy.join(", ")}</small></h2>
          <ul class="rm-loose">${loose.map((l) => html`<li key=${l.ref}><span><a class="ow-mono" href=${itemHref({ kind: "issue", repo: l.repo, number: l.number })}>${l.ref}</a> ${l.title}</span>
            <select class="rm-select" aria-label=${`Goal for ${l.ref}`} value="" onChange=${(e) => { const g = data.goals.find((x) => x.ref === e.target.value); if (g) edit(g, `${l.ref} belongs to ${g.ref}`, (p) => ({ ...p, steps: [...p.steps, { key: ctx.key(), title: l.title.slice(0, 300), ticked: false, after: [], parts: [l.ref], derived: false, file: null, words: "" }] })); }}>
              <option value="">Put it under a goal</option>${data.goals.filter((g) => !g.closed).map((g) => html`<option value=${g.ref} key=${g.ref}>${g.title}</option>`)}</select>
            ${!noBoard && html`<button class="ow-btn" data-plain="true" disabled=${busy} onClick=${() => run(l.ref, () => post("project/add", { repo: l.repo, number: l.number }))}>Add to the board</button>`}
            <${Err} text=${errors[l.ref]} /></li>`)}</ul></section>`}`}
    </main></div>`;
}
