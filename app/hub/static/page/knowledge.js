// SPDX-License-Identifier: GPL-2.0-or-later
// Knowledge and Notes as one page (spec 014, boards OrgKnowledge and PhoneOrgKnowledge): one search over the docs, the notes
// and the work items, the topics there are, one notes topic or docs page, and the Archivist beside them. Notes are only on this
// computer and say so on every row; what you search for never goes into the address.
import { html, useState, useEffect } from "../vendor/preact-htm.js";
import { api, post, hash, count, ago, launch, useLoad, useAct, ResultView, answerAt, copyText, seenRepos } from "../app.js";
import { Face, doing, sessionHref, whoOf } from "./frame.js";
import { useTalk, itemHref } from "./work.js";

// --- in words ---------------------------------------------------------------------------------------------------------
// How a note says it is known: a mark, a word and a tone. The kinds are the notes tool's.
export function claimHow(claim) {
  const gone = { retracted: ["×", "Retracted", "fail"], replaced: ["×", "Replaced", "soft"], closed: ["×", "Closed", "soft"],
    out: ["×", "No longer current", "back"], deleted: ["×", "Deleted", "soft"] }[claim.state];
  if (gone) return gone;
  const how = { user: ["◆", "You decided", "go"], seen: ["✓", "Seen on a device", "pass"], inferred: ["∴", "Follows from", "run"],
    guess: ["?", "Guess", "back"], archive: ["≈", "Not reviewed", "soft"] }[claim.kind];
  return how || ["·", "Log line", "soft"];
}
// The state `notes find` says on a row; one the page doesn't know never reads as a fact.
export function foundHow(state) {
  return { current: ["✓", "Current", "pass"], open: ["?", "Open question", "back"], history: ["·", "History", "soft"], retracted: ["×", "Retracted", "fail"],
    "archive, unreviewed": ["≈", "Not reviewed", "soft"] }[state] || ["?", "No status", "fail"];
}
const TRIES = ["how do I get back into recovery?", "why LUT version 3", "which repositories does the Steward read?", "e-ink refresh modes"];
const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
export function topicWords(name) { const t = String(name || "").replace(/[-_]+/g, " "); return t ? t[0].toUpperCase() + t.slice(1) : t; }
export function dayWords(day) {
  const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(day || "");
  return m ? `${Number(m[3])} ${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(m[2]) - 1]} ${m[1]}` : "";
}
// A notes topic and a docs page are one topic when their names clearly are: the topic's name is the page's last folder or file,
// or its title, and only one page has it. Returns { "area/topic": page url }.
export function matchTopics(topics, pages) {
  const names = new Map();
  for (const p of pages) {
    const last = p.url.replace(/\/$/, "").split("/").pop().replace(/\.html$/, "").replace(/^\d+-/, "");
    for (const n of new Set([slug(last), slug(p.title)])) if (n && n !== "index") names.set(n, names.has(n) && names.get(n) !== p.url ? null : p.url);
  }
  const out = {}, taken = new Set();
  for (const t of topics) {
    const url = names.get(slug(t.name));
    if (url && !taken.has(url)) { out[t.topic] = url; taken.add(url); }
  }
  return out;
}
export function shellWord(w) { return /^[A-Za-z0-9_./=,:+#-]+$/.test(w) ? w : `'${String(w).replace(/'/g, "'\\''")}'`; }
export function writeCommand(topic, claim) {
  const how = claim.kind === "seen" ? `--seen ${shellWord(claim.value)}` : claim.kind === "inferred" ? `--inferred ${claim.rests.join(",")}`
    : claim.kind === "archive" ? (claim.value ? `--archive ${shellWord(claim.value)}` : "--archive") : claim.kind === "user" ? "--user" : "--guess";
  return `tools/notes set ${topic} ${shellWord(claim.text)} ${how}${claim.section === "Open" ? " --open" : ""}`;
}
// Parts of a text with the words searched for marked (notes are matched by their words).
export function markParts(text, words) {
  const want = [...new Set(String(words || "").split(/\s+/).filter((w) => w.length > 1))];
  if (!want.length) return [[text, false]];
  const re = new RegExp(`(${want.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "ig");
  return String(text).split(re).filter(Boolean).map((t) => [t, want.some((w) => w.toLowerCase() === t.toLowerCase())]);
}
// What a note added from the page still needs, or why it can't be filed like that.
export function addProblem(a) {
  if (a.under === "known" && a.how === "guess") return { bad: "A guess can't be filed as known. Put it under open questions, or say how you saw it." };
  if (!a.words.trim()) return { need: "Write the words first." };
  if (!/^[A-Za-z0-9][A-Za-z0-9._+-]*\/[A-Za-z0-9][A-Za-z0-9._+-]*$/.test(a.topic)) return { need: "Name the topic as area/topic, with letters, digits, dots and dashes." };
  if (a.how === "seen" && (!a.base.trim() || !a.cmd.trim())) return { need: "Name the system version and the command or saved result." };
  if (a.how === "inferred" && !a.rests.length) return { need: "Pick at least one note it follows from." };
  return {};
}
// A pinned note goes to a session as text that starts like this: hubd then refuses it for any session that can post.
const NOTE_PIN = "Private note ";
export function notePin(topic, id, text) { return { kind: "text", label: `${NOTE_PIN}${topic}${id ? ` ${id}` : ""}: ${text}`.slice(0, 1000), note: true }; }
export function hasNote(pins) { return pins.some((p) => p.note); }
const bare = (pins) => pins.map(({ kind, label }) => ({ kind, label }));
const MAX_PINS = 12;
const FROM = { from: { view: "Knowledge" } };
const NOTES_FIRST = 20, NOTES_MOST = 100;

const Where = ({ pub }) => html`<span class="ok-where" data-pub=${pub ? "true" : "false"}>${pub ? "Published" : "Only on this computer"}</span>`;
const Sure = ({ how }) => html`<span class="ok-sure" data-tone=${how[2]}><i aria-hidden="true">${how[0]}</i>${how[1]}</span>`;
const Chev = () => html`<i class="ok-chev" aria-hidden="true"></i>`;
const Marked = ({ text, marks }) => {
  const parts = []; let at = 0;
  for (const [a, b] of marks || []) { if (a < at || b > text.length) continue; parts.push(text.slice(at, a), html`<mark>${text.slice(a, b)}</mark>`); at = b; }
  parts.push(text.slice(at));
  return parts;
};
const Words = ({ text, q }) => markParts(text, q).map(([t, hit]) => (hit ? html`<mark>${t}</mark>` : t));
const Err = ({ text }) => (text ? html`<p class="fr-err" role="alert">${text}</p>` : null);
function Copy({ text }) {
  const [done, setDone] = useState(null);
  return html`<div class="ok-cmd"><code>${text}</code><button type="button" class="ow-btn" data-plain="true" onClick=${async () => setDone(await copyText(text))}>${done ? "Copied" : done === false ? "Select it by hand" : "Copy"}</button></div>`;
}
// One row that opens in place: the bar that opens it closes it.
function Unit({ id, open, onToggle, how, claim, tags, meta, pub, dim, children }) {
  return html`<div class="ok-unit" data-on=${open ? "true" : "false"}>
    <button type="button" class="ok-row" data-row=${id} data-dim=${dim ? "true" : "false"} aria-expanded=${open ? "true" : "false"} onClick=${onToggle}>
      <${Sure} how=${how} /><span class="ok-text"><span class="ok-claim">${claim}</span><span class="ok-meta">${tags}<small>${meta}</small></span></span><${Where} pub=${pub} /><${Chev} /></button>
    ${open && html`<div class="ok-detail">${children}</div>`}</div>`;
}
const Block = ({ title, sub, tone, children }) => html`<section class="ok-block" data-tone=${tone}><h2><span>${title}</span><small>${sub}</small></h2>${children}</section>`;
function Fold({ title, sub, open, onToggle, children }) {
  return html`<section class="ok-block" data-tone="soft"><button type="button" class="ok-h" aria-expanded=${open ? "true" : "false"} onClick=${onToggle}><span>${title}</span><small>${sub}</small><${Chev} /></button>${open && children}</section>`;
}

// --- research ----------------------------------------------------------------------------------------------------------
function Research({ first, scope, pins, onUnpin }) {
  const [question, setQuestion] = useState(first);
  const plan = (e) => { e.preventDefault(); launch({ action: "knowledge-research", notes: `Question: ${question.trim()}\nScope: ${scope}`.slice(0, 4000), pins: bare(pins).slice(0, MAX_PINS), ...FROM }); };
  return html`<form class="ok-panel" onSubmit=${plan}><label class="ok-field">Question<textarea rows="3" maxlength="2000" value=${question} onInput=${(e) => setQuestion(e.target.value)}></textarea></label>
    <p class="ow-small">Looks in: ${scope}. A research session reads only, hands in a report and posts nothing, so it may read pinned notes.</p>
    ${pins.length > 0 && html`<ul>${pins.map((p) => html`<li key=${p.label}><span class="kn-wrap">${p.label}</span> ${onUnpin && html`<button type="button" class="ow-back" aria-label=${`Unpin ${p.label}`} onClick=${() => onUnpin(p)}>Unpin</button>`}</li>`)}</ul>`}
    <button class="ow-btn" data-main=${question.trim() ? "true" : "false"} type="submit" disabled=${!question.trim()}>Plan a research session</button></form>`;
}

// --- the Archivist: always here -----------------------------------------------------------------------------------------
function Archivist({ node, topic, ideas, says, at }) {
  const [wish, setWish] = useState("");
  const [sent, setSent] = useState(null);
  const act = useAct();
  const { talk } = useTalk(node ? node.name : "", !node);
  const reply = talk && sent !== null ? [...talk.messages.slice(sent)].reverse().find((m) => m.role === "assistant") : null;
  const ask = (e) => {
    e.preventDefault();
    const text = wish.trim();
    if (!text || act.busy) return;
    if (node) act.run(async () => {
      const r = await post("agents/say", { name: node.name, text: topic ? `About the notes topic ${topic}: ${text}` : text, where: "Knowledge" });
      setSent(talk ? talk.messages.length : 0);
      setWish(r.sent ? "" : text);
      if (!r.sent) throw new Error(`Queued, ${r.queued} waiting. It goes when this turn ends.`);
    });
    else launch({ action: "notes-compact", notes: `${topic ? `Topic: ${topic}` : "All notes"}\n\n${text}`.slice(0, 4000), ...FROM });
  };
  return html`<section class="ok-buddy" aria-label="Archivist">
    <div class="ok-bhead"><i class="ow-face" data-fam="organise" aria-hidden="true">AV</i><div><h2>Archivist</h2><p class="ow-small ow-soft">${at}</p></div></div>
    <p class="ok-says">${says}</p>
    <form class="ok-ask" onSubmit=${ask}><input aria-label="Ask, or tell me something to remember" placeholder="Ask, or tell me something to remember" autocomplete="off" maxlength="500" value=${wish} onInput=${(e) => setWish(e.target.value)} />
      <button class="ow-btn" type="submit" disabled=${!wish.trim() || act.busy}>${node ? "Send" : "Start"}</button></form>
    <p class="ow-small ow-soft">${node ? html`Goes to <a href=${sessionHref(node.name)}>the Archivist session that is running</a> (${doing(node)}).` : "No Archivist is running. What you type starts one: Launch opens first, and you read it before it runs."}</p>
    ${ideas.length > 0 && html`<div class="ok-ideas">${ideas.map((i) => html`<button type="button" key=${i.text} onClick=${i.go}>${i.text}<small>${i.why}</small></button>`)}</div>`}
    <div class="ok-says ok-reply" role="status">${act.error ? act.error : reply ? html`<span class="kn-wrap">${reply.text.slice(0, 600)}</span>` : sent !== null && node ? "Sent. Its answer shows here." : null}</div></section>`;
}

// --- what a session proposes: keep or refuse, each on its own ----------------------------------------------------------
const OP_WORDS = { supersede: "Supersede a note", merge: "Merge notes into one", distil: "Distil notes into one", retract: "Retract a note", answer: "Answer an open question", add: "Add a note" };
const opAfter = (o) => (o.op === "retract" ? `Marked retracted, shown wrong by ${o.by}. It moves to History.` : o.op === "answer" ? "Closed. It moves to History."
  : o.op === "add" ? `${o.words}${o.open ? " (as an open question, a guess)" : ""}` : o.words);

function Proposal({ row, reload, onDone }) {
  const d = row.detail, ops = (d.payload && d.payload.ops) || [];
  const [refused, setRefused] = useState({});
  const [before, setBefore] = useState({});
  const act = useAct(reload);
  const names = [...new Set(ops.map((o) => o.topic))].join(" ");
  useEffect(() => {
    let live = true;
    (async () => {
      const out = {};
      for (const t of names.split(" ").filter(Boolean)) { try { out[t] = (await post("notes/topic", { topic: t })).claims; } catch { out[t] = []; } }
      if (live) setBefore(out);
    })();
    return () => { live = false; };
  }, [names]);
  const waiting = ops.map((o, i) => i).filter((i) => ops[i].state === "pending" || ops[i].state === "failed");
  const kept = waiting.filter((i) => !refused[i]), no = waiting.length - kept.length;
  const apply = () => act.run(async () => {
    if (!kept.length) { const out = await answerAt(row.id, { verdict: "dismiss" }, "Knowledge"); onDone({ words: "Set aside. The notes haven't changed.", topics: [] }); return out; }
    const r = await answerAt(row.id, { verdict: "apply", indexes: kept }, "Knowledge");
    const after = (r.item && r.item.detail.payload.ops) || [];
    // what you refused is set aside once all you kept is in; a failure leaves everything to look at
    const went = kept.filter((i) => after[i] && after[i].state === "applied");
    if (went.length) onDone({ words: `${count(went.length, "change")} applied${went.length < kept.length ? `, ${count(kept.length - went.length, "change")} not: see below` : ""}.`, topics: [...new Set(went.map((i) => ops[i].topic))] });
    if (no && r.item.status === "pending" && kept.every((i) => after[i] && after[i].state === "applied")) await answerAt(row.id, { verdict: "dismiss" }, "Knowledge");
    return r;
  });
  return html`<div class="ok-ops">
    ${d.payload.summary && html`<p class="ok-why kn-wrap">${d.payload.summary}</p>`}
    ${ops.map((o, i) => {
      const open = waiting.includes(i);
      const olds = [...(o.ids || []), ...(o.by ? [o.by] : [])].map((id) => ({ id, c: (before[o.topic] || []).find((c) => c.id === id) }));
      return html`<article class="ok-op" key=${i} data-verdict=${refused[i] ? "no" : ""}>
        <header><h3>${OP_WORDS[o.op] || o.op}</h3><span class="ow-small ow-soft">${o.topic} · Only on this computer</span></header>
        <div class="ok-ba"><div data-side="before"><b>Now</b>${olds.length ? olds.map(({ id, c }) => html`<p key=${id}>${c ? c.text : `${id}: not found in this topic`}<small>${id}${c ? `, ${claimHow(c)[1].toLowerCase()}${c.date ? `, ${dayWords(c.date)}` : ""}` : ""}${id === o.by ? ", what shows it wrong" : ""}</small></p>`) : html`<p class="ow-soft">Nothing yet.</p>`}</div>
          <div data-side="after"><b>After</b><p class="kn-wrap">${opAfter(o)}</p></div></div>
        ${o.why && html`<p class="ok-why kn-wrap"><b>Why:</b> ${o.why}</p>`}
        <p class="ow-mono ow-soft kn-wrap">${o.command}</p>
        ${!open && html`<p class="ow-small"><b>${o.state === "applied" ? "Applied" : o.state === "running" ? "Running" : "May be in the notes already"}</b></p>`}
        ${o.said && html`<p class=${o.state === "failed" || o.state === "unknown" ? "fr-err" : "ow-small kn-wrap"} role=${o.state === "failed" || o.state === "unknown" ? "alert" : null}>${o.state === "failed" ? "The notes tool said: " : ""}${o.said}</p>`}
        ${o.state === "unknown" && html`<div class="ok-acts"><span class="ow-small">Open the topic and look: is it there?</span>
          ${[[true, "It is in the notes"], [false, "It isn't"]].map(([found, w]) => html`<button type="button" class="ow-btn" disabled=${act.busy} onClick=${() => act.run(() => answerAt(row.id, { verdict: "resolve", index: i, found }, "Knowledge"))}>${w}</button>`)}</div>`}
        ${open && html`<div class="ok-verdict" role="group" aria-label=${`${OP_WORDS[o.op] || o.op} in ${o.topic}`}>
          <button type="button" class="ow-btn" aria-pressed=${refused[i] ? "false" : "true"} onClick=${() => setRefused({ ...refused, [i]: false })}>${refused[i] ? "Keep" : "✓ Keep"}</button>
          <button type="button" class="ow-btn" aria-pressed=${refused[i] ? "true" : "false"} onClick=${() => setRefused({ ...refused, [i]: true })}>${refused[i] ? "✕ Refused" : "Refuse"}</button></div>`}</article>`;
    })}
    <div class="ok-apply"><button type="button" class="ow-btn" data-main=${kept.length ? "true" : "false"} disabled=${act.busy} onClick=${apply}>${act.busy ? "Working…" : kept.length ? `Apply ${count(kept.length, "change")}` : waiting.length ? "Set all aside" : "Set aside"}</button>
      <span class="ow-small">${no && kept.length ? `${count(no, "refused change")} set aside with it.` : "Nothing is deleted: what is replaced or retracted stays in the topic's History."}</span></div>
    <${Err} text=${act.error} /></div>`;
}

function NeedsYou({ rows, open, onToggle, reload, openTopic }) {
  const [done, setDone] = useState(null);
  const told = done && html`<p class="kn-told" role="status"><b>${done.words}</b> ${done.topics.map((t) => html`<button type="button" key=${t} class="ow-back" onClick=${() => openTopic(t)}>Open ${t}</button>`)}</p>`;
  if (!rows.length) return told || null;
  return html`${told}<section class="ow-group ok-needs" data-rank="0"><h2>Needs you</h2>
    ${rows.map((r) => {
      const n = ((r.detail.payload || {}).ops || []).length, on = open === r.id;
      return html`<div key=${r.id}><button type="button" class="ok-bar" aria-expanded=${on ? "true" : "false"} onClick=${() => onToggle(on ? null : r.id)}><span><b>${r.session} proposes ${count(n, "change")} to the notes</b><small>Nothing changes until you apply it.</small></span><${Chev} /></button>
        ${on && html`<${Proposal} row=${r} reload=${reload} onDone=${setDone} />`}</div>`;
    })}</section>`;
}

// --- add a note -------------------------------------------------------------------------------------------------------
const HOWS = [["seen", "✓", "I saw it", "On a device or a build. Name the system version and what shows it."], ["inferred", "∴", "It follows from", "Pick the notes. If one falls, this falls with it."],
  ["user", "◆", "You decided", "Your word is enough. Use it for choices, not for facts about hardware."], ["guess", "?", "A guess", "Stays an open question until something shows it."]];
export const blankNote = (topic, extra) => ({ words: "", topic: topic || "", under: "open", how: "guess", base: "", cmd: "", art: false, rests: [], ...extra });

function AddNote({ topics, here, draft, setDraft, onSaved, said }) {
  const open = draft !== null, a = draft || blankNote(here);
  const [mine, setMine] = useState(false); // typing a new topic's name
  const act = useAct();
  const put = (patch) => setDraft({ ...a, ...patch });
  const known = topics.map((t) => t.topic);
  const picked = useLoad(() => (open && a.how === "inferred" && known.includes(a.topic) ? post("notes/topic", { topic: a.topic }) : Promise.resolve(null)), [open, a.how, a.topic, known.length]);
  const picks = picked.data && picked.data.topic === a.topic ? picked.data.claims.filter((c) => c.state === "current" && c.id) : [];
  const { bad, need } = addProblem(a);
  const ready = !bad && !need, under = a.how === "guess" ? "open" : a.under;
  const save = (e) => {
    e.preventDefault();
    if (!ready || act.busy) return;
    const extra = a.how === "seen" ? { base: a.base.trim(), [a.art ? "art" : "cmd"]: a.cmd.trim() } : a.how === "inferred" ? { rests: a.rests } : {};
    act.run(async () => {
      const r = await post("notes/write", { action: "add", topic: a.topic, words: a.words, how: a.how, open: under === "open", ...extra });
      setDraft(null);
      onSaved(`Saved: ${r.said}. Only on this computer.`);
    });
  };
  return html`<section class="ok-add" data-on=${open ? "true" : "false"}>
    <button type="button" class="ok-bar" aria-expanded=${open ? "true" : "false"} onClick=${() => { setDraft(open ? null : blankNote(here)); onSaved(null); }}><span><b>Add a note</b><small>Stays on this computer. Say how you know it.</small></span><${Chev} /></button>
    ${open && html`<form class="ok-form" onSubmit=${save}>
      <label class="ok-field">The words<textarea rows="3" maxlength="2000" value=${a.words} onInput=${(e) => put({ words: e.target.value })}></textarea></label>
      <label class="ok-field">Topic<select value=${mine || (a.topic && !known.includes(a.topic)) ? "" : a.topic} onChange=${(e) => { setMine(e.target.value === ""); put({ topic: e.target.value === "-" ? "" : e.target.value, rests: [] }); }}>
        <option value="-" disabled>Choose a topic</option>${topics.map((t) => html`<option key=${t.topic} value=${t.topic}>${t.topic}</option>`)}<option value="">A new topic…</option></select></label>
      ${(mine || !known.length || (a.topic && !known.includes(a.topic))) && html`<label class="ok-field">New topic, as area/topic<input maxlength="121" value=${a.topic} onInput=${(e) => put({ topic: e.target.value.trim(), rests: [] })} placeholder="boot/recovery" /></label>`}
      <fieldset><legend>File it under</legend><div class="ow-seg">${[["known", "What we know"], ["open", "Open questions"]].map(([k, w]) => html`<button type="button" aria-pressed=${a.under === k ? "true" : "false"} onClick=${() => put({ under: k })}>${w}</button>`)}</div></fieldset>
      <fieldset><legend>How do you know?</legend><div class="ok-hows" role="radiogroup" aria-label="How do you know?">${HOWS.map(([id, mark, label, what]) => html`<button type="button" key=${id} class="ok-how" role="radio" aria-checked=${a.how === id ? "true" : "false"} onClick=${() => put({ how: id })}><i aria-hidden="true">${mark}</i><span><b>${label}</b><small>${what}</small></span></button>`)}</div></fieldset>
      ${a.how === "seen" && html`<div class="ok-pair"><label class="ok-field">System version<input maxlength="80" value=${a.base} onInput=${(e) => put({ base: e.target.value })} /></label>
        <label class="ok-field">${a.art ? "Saved result, by its name in artifacts" : "Command that shows it"}<input maxlength="300" value=${a.cmd} onInput=${(e) => put({ cmd: e.target.value })} /></label></div>
        <label class="ok-box"><input type="checkbox" checked=${a.art} onChange=${(e) => put({ art: e.target.checked })} />It is a saved result, not a command</label>`}
      ${a.how === "inferred" && html`<fieldset><legend>It follows from</legend>${!picks.length && html`<p class="ow-small">Nothing is known in this topic yet, so nothing can follow from it.</p>`}
        ${picks.map((c) => html`<label class="ok-box" key=${c.id}><input type="checkbox" checked=${a.rests.includes(c.id)} onChange=${(e) => put({ rests: e.target.checked ? [...a.rests, c.id] : a.rests.filter((x) => x !== c.id) })} />${c.id}: ${c.text}</label>`)}</fieldset>`}
      <div class="ok-lands" data-bad=${bad ? "true" : "false"} role="status"><b>${bad ? "✕ Refused" : need ? "Not ready yet" : under === "open" ? "? Will land as an open question" : "✓ Will land as known"}</b><span>${bad || need || `In ${a.topic}. Only on this computer. The notes tool checks and scans it before it goes in.`}</span></div>
      <div class="ok-acts"><button class="ow-btn" data-main=${ready ? "true" : "false"} disabled=${!ready || act.busy} type="submit">${act.busy ? "Saving…" : "Save the note"}</button></div>
      <${Err} text=${act.error} /></form>`}
    ${said && html`<p class="ok-done" role="status">${said}</p>`}</section>`;
}

// --- one notes topic --------------------------------------------------------------------------------------------------
function ClaimPanel({ topic, claim, claims, kind, onDone, onClose }) {
  const [v, setV] = useState({ why: "", by: "", text: claim.text });
  const act = useAct();
  const set = (k) => (e) => setV({ ...v, [k]: e.target.value });
  const byId = (id) => claims.find((c) => c.id === id);
  const losing = claim.falls.length ? ["Also loses its standing, because it rests on this:", ...claim.falls.map((id) => `${id}: ${(byId(id) || {}).text || ""}`)] : ["Nothing else rests on it."];
  const others = claims.filter((c) => c.id && c.id !== claim.id && c.state === "current" && !claim.falls.includes(c.id));
  if (kind === "copy") return html`<div class="ok-panel"><b>The command that writes this note</b><p class="ow-small">Run it from the workspace.</p><${Copy} text=${writeCommand(topic, claim)} /></div>`;
  if (kind === "research") return html`<div class="ok-panel"><b>Research this</b><p class="ow-small">A research session reads only, hands in a report and posts nothing. The note goes with it as a private pin.</p>
    <button type="button" class="ow-btn" data-main="true" onClick=${() => launch({ action: "knowledge-research", notes: "Question: settle the open note pinned below.", pins: bare([notePin(topic, claim.id, claim.text)]), ...FROM })}>Plan a research session</button></div>`;
  if (kind === "delete" && claim.delete_blocked) return html`<div class="ok-panel" role="status"><b>${claim.id} can't be deleted</b><p>${claim.delete_blocked}</p></div>`;
  const need = [];
  if (kind === "retract" && !v.by) need.push("which note shows it wrong");
  if (kind !== "correct" && !v.why.trim()) need.push("a reason");
  if (kind === "correct" && (!v.text.trim() || v.text.trim() === claim.text)) need.push("the new words");
  const title = { retract: `Retract ${claim.id}: it moves to History, marked`, delete: `Delete ${claim.id}: the words are taken out`, close: `Close ${claim.id}: it moves to History`,
    correct: `Correct ${claim.id}: the new words replace it, marked as your decision` }[kind];
  const lines = kind === "delete" ? ["Only the id, the date and your reason stay. The notes' own history on this computer still has the words.", ...losing]
    : kind === "close" ? [] : kind === "correct" ? ["The old words move to History.", ...losing] : losing;
  const yes = { retract: "Retract", delete: "Delete for good", close: "Close it", correct: "Replace" }[kind];
  const go = (e) => {
    e.preventDefault();
    if (need.length || act.busy) return;
    const fields = kind === "correct" ? { words: v.text, open: claim.section === "Open" } : { why: v.why, ...(kind !== "close" && v.by ? { by: v.by } : {}) };
    act.run(async () => { const r = await post("notes/write", { action: kind, topic, id: claim.id, ...fields }); onDone(`${title.split(":")[0]} done: ${r.said}`); });
  };
  return html`<form class="ok-panel" onSubmit=${go}><b>${title}</b>
    ${lines.length > 0 && html`<ul>${lines.map((l) => html`<li class="kn-wrap">${l}</li>`)}</ul>`}
    ${kind === "correct" && html`<label class="ok-field">What it should say<textarea rows="2" maxlength="2000" value=${v.text} onInput=${set("text")}></textarea></label>`}
    ${(kind === "retract" || kind === "delete") && html`<label class="ok-field">${kind === "retract" ? "Which note shows it wrong?" : "Which note shows it wrong? (if one does)"}<select value=${v.by} onChange=${set("by")}><option value="">${kind === "retract" ? "Choose a note" : "None"}</option>
      ${others.map((c) => html`<option key=${c.id} value=${c.id}>${c.id}: ${c.text.slice(0, 80)}</option>`)}</select></label>`}
    ${kind === "retract" && !others.length && html`<p class="ow-small">Only a note under What we know can show it wrong, and there is no other one here. Add that note first.</p>`}
    ${kind !== "correct" && html`<label class="ok-field">Reason<input maxlength="500" value=${v.why} onInput=${set("why")} /></label>`}
    <div class="ok-acts"><button class="ow-btn" data-main=${need.length ? "false" : "true"} data-confirm="true" type="submit" disabled=${need.length > 0 || act.busy}>${act.busy ? "Working…" : yes}</button>
      <button type="button" class="ow-btn" data-plain="true" onClick=${onClose}>Cancel</button><span class="ow-small">${need.length ? `Still needed: ${need.join(" and ")}.` : ""}</span></div>
    <${Err} text=${act.error} /></form>`;
}

function ClaimRow({ topic, claim, claims, ui, pins, onPin, onDone }) {
  const open = !!ui.rows[claim.id || `line${claim.line}`], key = claim.id || `line${claim.line}`;
  const panel = ui.panel && ui.panel.id === claim.id ? ui.panel.kind : null;
  const byId = (id) => claims.find((c) => c.id === id);
  const under = claim.id ? claims.filter((c) => c.rests.includes(claim.id)) : [];
  const link = (id) => html`<button type="button" class="ok-link" onClick=${() => ui.openRow(id)}>${id}: ${(byId(id) || {}).text || "not in this topic"}</button>`;
  const pin = claim.id && claim.text ? notePin(topic, claim.id, claim.text) : null;
  const pinned = pin && pins.some((p) => p.label === pin.label);
  const live = claim.state === "current" || claim.state === "open";
  const act = (kind, word, main) => html`<button type="button" class="ow-btn" data-act=${kind} data-main=${main ? "true" : "false"} aria-expanded=${panel === kind ? "true" : "false"} onClick=${() => ui.setPanel(panel === kind ? null : { id: claim.id, kind })}>${word}</button>`;
  const ev = claim.evidence || {};
  const evidence = claim.state === "deleted" ? "The words were taken out." : claim.kind === "seen" ? `Seen on system ${ev.base || "?"}${ev.cmd ? `, by “${ev.cmd}”` : ""}${ev.art ? `, saved as ${ev.art}` : ""}.`
    : claim.kind === "user" ? "Your word." : claim.kind === "inferred" ? "Nothing of its own. It holds as long as what it follows from holds." : claim.kind === "archive" ? `Taken from ${claim.value || "an old archive"}. Nobody has checked it.`
    : claim.kind === "guess" ? "None yet." : "A line written as things happened.";
  const why = claim.state === "retracted" ? `Retracted by ${claim.by}: ${claim.why}` : claim.state === "replaced" ? `Replaced by ${claim.by}.` : claim.state === "closed" ? `Closed: ${claim.why}`
    : claim.state === "out" ? `Left with ${claim.by}, which it rested on.` : claim.state === "deleted" ? claim.why : "";
  const day = claim.when || claim.date;
  return html`<${Unit} id=${key} open=${open} onToggle=${() => ui.toggle(key)} how=${claimHow(claim)} pub=${false} dim=${!live && claim.state !== "log"}
      claim=${claim.state === "deleted" ? `${claim.id}: text removed` : claim.text}
      tags=${claim.falls.length > 0 && live ? html`<em data-tone="soft">${claim.falls.length} rest on it</em>` : null}
      meta=${[claim.id, claim.state === "open" ? "Open" : null, dayWords(day)].filter(Boolean).join(" · ")}>
    <dl><div><dt>${claim.state === "deleted" ? "Reason" : "Evidence"}</dt><dd class="kn-wrap">${claim.state === "deleted" ? why : evidence}</dd></div>
      ${why && claim.state !== "deleted" && html`<div><dt>Why it left</dt><dd class="kn-wrap">${why}</dd></div>`}
      ${claim.rests.length > 0 && html`<div><dt>Rests on</dt><dd>${claim.rests.map(link)}</dd></div>`}
      ${under.length > 0 && html`<div><dt>Rests on this</dt><dd>${under.map((c) => link(c.id))}</dd></div>`}</dl>
    <p class="ow-mono ok-raw">${[claim.id, claim.state, `notes/${topic}.md line ${claim.line}`, claim.kind ? `${claim.kind}${claim.value ? `: ${claim.value}` : ""}` : null].filter(Boolean).join(" · ")}</p>
    ${claim.id && claim.state !== "deleted" && html`<div class="ok-acts">
      <button type="button" class="ow-btn" aria-pressed=${pinned ? "true" : "false"} onClick=${() => onPin(pin)}>${pinned ? "Pinned ✓" : "Pin for a session"}</button>
      ${claim.state === "open" && act("research", "Research this", true)}
      ${live && act("correct", "Correct")}${claim.state === "open" && act("close", "Close")}${claim.state !== "retracted" && claim.state !== "closed" && claim.section !== "Log" && act("retract", "Retract")}
      ${act("delete", "Delete")}${act("copy", "Copy the command")}</div>`}
    ${panel && html`<${ClaimPanel} key=${`${claim.id}${panel}`} topic=${topic} claim=${claim} claims=${claims} kind=${panel} onDone=${onDone} onClose=${() => ui.setPanel(null)} />`}<//>`;
}

function TopicView({ topic, listed, data, error, ui, pins, onPin, onDone, said, docsUrl, pinDocs }) {
  const [area, name] = topic.split("/");
  const claims = data && data.topic === topic ? data.claims : null;
  const row = (c) => html`<${ClaimRow} key=${c.id || c.line} topic=${topic} claim=${c} claims=${claims} ui=${ui} pins=${pins} onPin=${onPin} onDone=${onDone} />`;
  const current = (claims || []).filter((c) => c.state === "current"), open = (claims || []).filter((c) => c.state === "open");
  const history = (claims || []).filter((c) => c.state !== "current" && c.state !== "open");
  const groups = [["Decided", "user"], ["Seen on a device", "seen"], ["Follows from others", "inferred"]].map(([w, k]) => [w, current.filter((c) => c.kind === k)]).filter(([, l]) => l.length);
  return html`${said && html`<p class="ok-done" role="status">${said}</p>`}
    <${Err} text=${error} />
    ${!claims && !error && html`<p class="ow-soft" role="status">Loading ${name}…</p>`}
    ${data && data.topic === topic && !data.here && html`<div class="ok-broken" role="alert"><b>The notes can't be read.</b><p class="kn-wrap">${data.says}</p></div>`}
    ${claims && data.unread.length > 0 && html`<div class="ok-weak" role="status"><b>${count(data.unread.length, "line")} in this topic can't be read.</b><p>Nothing is guessed from them. Fix them by hand in notes/${area}/${name}.md, then <span class="ow-mono">tools/notes lint ${topic}</span>.</p>
      <ul>${data.unread.map((u) => html`<li>${u.line ? `Line ${u.line}: ` : ""}${u.why}</li>`)}</ul></div>`}
    ${groups.length > 0 && html`<${Block} title="What we know" sub=${`${count(current.length, "note")} current`} tone="pass">${groups.map(([w, list]) => html`<h3 key=${w}>${w}</h3>${list.map(row)}`)}<//>`}
    ${open.length > 0 && html`<${Block} title="Open questions" sub="Not settled, so not part of what we know" tone="back">${open.map(row)}<//>`}
    ${claims && !groups.length && !open.length && html`<p class="ow-soft">Nothing is current or open in this topic.</p>`}
    ${history.length > 0 && html`<${Fold} title="History" sub=${count(history.length, "old line")} open=${!!ui.rows.history} onToggle=${() => ui.toggle("history")}>${history.map(row)}<//>`}
    ${docsUrl && html`<${DocsSections} url=${docsUrl} ui=${ui} pins=${pins} onPin=${pinDocs} title="What the docs say" />`}`;
}

// --- a docs page: what it says, with its link and date, and no claims of ours ------------------------------------------
function DocsSections({ url, ui, pins, onPin, title }) {
  const { data, error } = useLoad(() => api(`knowledge/page?url=${encodeURIComponent(url)}`), [url]);
  const mine = data && data.url === url ? data : null;
  return html`<${Block} title=${title} sub=${mine ? `docs.glassine.org, commit ${mine.commit.slice(0, 7)}` : "docs.glassine.org"} tone="go">
    <${Err} text=${error} />${!mine && !error && html`<p class="ok-work">Loading…</p>`}
    ${(mine ? mine.sections : []).map((s, i) => {
      const key = `d${i}:${url}`, pin = { kind: "docs", label: s.link }, pinned = pins.some((p) => p.label === pin.label);
      return html`<${Unit} key=${s.link} id=${key} open=${!!ui.rows[key]} onToggle=${() => ui.toggle(key)} how=${["¶", "Docs say", "soft"]} pub=${true}
          claim=${s.heading} meta=${s.verified ? `Says it was verified on ${dayWords(s.verified)}` : "Gives no date"}>
        <p class="kn-text">${s.text}</p>
        <div class="ok-acts"><a class="ow-btn" href=${s.link} target="_blank" rel="noreferrer noopener">Open on docs.glassine.org</a>
          <button type="button" class="ow-btn" aria-pressed=${pinned ? "true" : "false"} onClick=${() => onPin(pin)}>${pinned ? "Pinned ✓" : "Pin for a session"}</button>
          <button type="button" class="ow-btn" onClick=${() => launch({ action: "new-issue", repos: ["docs"], describe: `The docs page ${s.link} is wrong or out of date: `, ...FROM })}>Report it as wrong</button></div><//>`;
    })}<//>`;
}

// --- search results ----------------------------------------------------------------------------------------------------
function WorkRow({ r, nodes, ui, pins, onPin }) {
  const docs = r.domain === "docs";
  const key = docs ? r.link : `${r.repo}#${r.number}`;
  const pin = { kind: docs ? "docs" : "ref", label: key };
  const pinned = pins.some((p) => p.label === pin.label);
  const item = docs ? null : { kind: r.kind, repo: r.repo, number: r.number };
  const on = item ? Object.values(nodes).filter((n) => n.live !== "ended" && (n.items || []).some((i) => i.repo === r.repo && i.number === r.number)) : [];
  const how = docs ? ["¶", "Docs", "go"] : r.state && r.state.toLowerCase() !== "open" ? ["×", r.state.toLowerCase() === "merged" ? "Merged" : "Closed", "soft"] : ["○", r.kind === "pr" ? "Pull request" : "Issue", "run"];
  return html`<${Unit} id=${key} open=${!!ui.rows[key]} onToggle=${() => ui.toggle(key)} how=${how} pub=${true}
      claim=${html`<${Marked} text=${r.title} marks=${r.title_marks} />`}
      meta=${[docs ? "docs.glassine.org" : key, r.score == null ? `words ${Math.round((r.words || 0) * 100)}%` : `meaning ${r.score.toFixed(2)}`, on.length ? `${count(on.length, "session")} on it` : null].filter(Boolean).join(" · ")}>
    ${r.snippet && html`<p class="kn-wrap"><${Marked} text=${r.snippet} marks=${r.marks} /></p>`}
    ${on.length > 0 && html`<div class="ok-sessions">${on.map((n) => html`<a key=${n.name} href=${sessionHref(n.name)}><${Face} node=${n} /><span>${whoOf(n)}<small>${doing(n)}</small></span></a>`)}</div>`}
    <div class="ok-acts">${docs ? html`<a class="ow-btn" href=${r.link} target="_blank" rel="noreferrer noopener">Open</a>` : html`<a class="ow-btn" href=${itemHref(item)}>Open</a>`}
      <button type="button" class="ow-btn" aria-pressed=${pinned ? "true" : "false"} onClick=${() => onPin(pin)}>${pinned ? "Pinned ✓" : "Pin for a session"}</button></div><//>`;
}

function NoteHit({ r, i, q, topics, ui, pins, onPin }) {
  const key = `n${i}:${r.where}`, id = (/\bc\d+\b/.exec(r.label) || [null])[0], mine = r.topic && topics.some((t) => t.topic === r.topic);
  const pin = notePin(r.topic || r.where, id, r.text), pinned = pins.some((p) => p.label === pin.label);
  const long = r.text.length > 220;
  return html`<${Unit} id=${key} open=${!!ui.rows[key]} onToggle=${() => ui.toggle(key)} how=${foundHow(r.state)} pub=${false}
      claim=${html`<${Words} text=${long && !ui.rows[key] ? `${r.text.slice(0, 200)}…` : r.text} q=${q} />`}
      meta=${[r.topic || r.where, r.label, dayWords(r.date) || r.date].filter(Boolean).join(" · ")}>
    <p class="ow-mono ok-raw">${r.where}</p>
    <div class="ok-acts">${mine && html`<button type="button" class="ow-btn" data-main="true" onClick=${() => ui.openTopic(r.topic, id)}>Open the topic</button>`}
      <button type="button" class="ow-btn" aria-pressed=${pinned ? "true" : "false"} onClick=${() => onPin(pin)}>${pinned ? "Pinned ✓" : "Pin for a session"}</button></div><//>`;
}

// --- what is kept, and keeping it useful -------------------------------------------------------------------------------
function Reports({ ui, onNote }) {
  const [more, setMore] = useState([]);
  const first = useLoad(() => api("results?type=report&kept=1"), [], 60000);
  const act = useAct();
  const rows = [...((first.data && first.data.results) || []), ...more];
  const last = rows[rows.length - 1];
  // 008 FR-008: the report goes by its id, which only a research session can read: its text, which can be private, never sits in Launch.
  const follow = (r) => launch({ action: "knowledge-research", notes: `Follow-up on the kept report ${r.id}: ${(r.payload || {}).question || ""}`.slice(0, 4000), pins: [{ kind: "report", label: r.id }], ...FROM });
  return html`<${Block} title="Research reports" sub="What a research session handed in and you kept" tone="soft">
    <${Err} text=${first.error || act.error} />
    ${first.data && !rows.length && html`<p class="ok-work">No reports kept yet. A research session's report is kept when you press "Save to Knowledge" on it.</p>`}
    ${rows.map((r) => html`<${Unit} key=${r.id} id=${r.id} open=${!!ui.rows[r.id]} onToggle=${() => ui.toggle(r.id)} how=${["▤", "Report", "run"]} pub=${false}
        claim=${(r.payload || {}).question || r.id} meta=${`${r.session}, ${ago(new Date(r.made * 1000))}`}>
      <div class="ok-acts"><button type="button" class="ow-btn" data-main="true" onClick=${() => follow(r)}>Follow up</button>
        <button type="button" class="ow-btn" onClick=${() => onNote(`${(r.payload || {}).question || ""} ${(r.payload || {}).answer || ""}`.replace(/\s+/g, " ").trim().slice(0, 2000))}>Keep as a note</button></div>
      <div class="hub-old"><${ResultView} r=${r} where="Knowledge" /></div><//>`)}
    ${first.data && first.data.results.length >= 20 && more.length % 20 === 0 && last && html`<button type="button" class="ow-btn kn-pad" data-plain="true" disabled=${act.busy}
      onClick=${() => act.run(async () => { const r = await api(`results?type=report&kept=1&after=${encodeURIComponent(last.id)}`); setMore([...more, ...r.results]); })}>More reports</button>`}<//>`;
}

function Upkeep({ topics, open, onToggle }) {
  const totals = useLoad(() => (open ? api("notes/totals") : Promise.resolve(null)), [open]);
  const go = (action, topic) => launch({ action, notes: topic ? `Topic: ${topic}` : "All notes", ...FROM });
  const both = (topic) => html`<button type="button" class="ow-btn" aria-label=${`Compact ${topic || "all notes"}`} onClick=${() => go("notes-compact", topic)}>Compact</button>
    <button type="button" class="ow-btn" aria-label=${`Sweep ${topic || "all notes"} for the docs and issues`} onClick=${() => go("notes-sweep", topic)}>Sweep</button>`;
  const sum = topics.reduce((t, x) => ({ known: t.known + x.counts.known, open: t.open + x.counts.open, history: t.history + x.counts.history }), { known: 0, open: 0, history: 0 });
  const found = totals.data && totals.data.source ? totals.data : null;
  return html`<section class="ok-add"><button type="button" class="ok-bar" aria-expanded=${open ? "true" : "false"} onClick=${onToggle}><span><b>Keep notes useful</b><small>Compact them, or sweep them for the docs and issues</small></span><${Chev} /></button>
    ${open && html`<div class="ok-form">
      <p class="ow-small">Compact: an Archivist proposes changes (merge, distil, supersede, answer), each with its exact command, and you apply them. Nothing is deleted. Sweep: a docs writer drafts issues for what belongs in the docs.</p>
      <ul class="ok-legend">${["user", "seen", "inferred", "guess", "archive"].map((kind) => claimHow({ kind, state: "current" })).map((h) => html`<li key=${h[1]}><${Sure} how=${h} /><span>${{ "You decided": "Your word.", "Seen on a device": "A system version and a command or saved result show it.", "Follows from": "Holds only while what it rests on holds.", Guess: "Open until something shows it.", "Not reviewed": "From an old source nobody has checked." }[h[1]]}</span></li>`)}</ul>
      <div class="kn-line"><b>All notes: ${sum.known} current, ${sum.open} open, ${sum.history} in History</b>${both(null)}</div>
      ${topics.map((t) => html`<div class="kn-line" key=${t.topic}><span class="kn-wrap">${t.topic}: ${t.counts.known} current, ${t.counts.open} open, ${t.counts.history} in History</span>${both(t.topic)}</div>`)}
      ${found && html`<p class="ow-small">Your last search's ${count(found.rows, "note row")}: ${Object.entries(found.by_label).map(([k, v]) => `${v} ${foundHow(k)[1].toLowerCase()}`).join(", ")}.</p>`}
      <${Err} text=${totals.error} /></div>`}</section>`;
}

// --- the pinned tray ---------------------------------------------------------------------------------------------------
function Tray({ pins, onUnpin, onClear, scope, q }) {
  const [open, setOpen] = useState(null);
  const [kind, setKind] = useState("");
  if (!pins.length) return null;
  const note = hasNote(pins), bad = kind === "post" && note;
  const start = () => (kind === "post" ? launch({ pins: bare(pins), ...FROM }) : launch({ action: "knowledge-research", pins: bare(pins), ...FROM }));
  const bar = (id, word) => html`<button type="button" class="ow-btn" data-tray=${id} aria-expanded=${open === id ? "true" : "false"} onClick=${() => setOpen(open === id ? null : id)}>${word}</button>`;
  return html`<section class="ok-tray" aria-label="Pinned">
    ${open && html`<div class="ok-trayopen">
      ${open === "list" && html`<ul>${pins.map((p) => html`<li key=${p.label}><span class="kn-wrap">${p.label}</span><${Where} pub=${!p.note} /><button type="button" class="ow-btn" data-plain="true" aria-label=${`Unpin ${p.label}`} onClick=${() => onUnpin(p)}>Unpin</button></li>`)}</ul>`}
      ${open === "use" && html`<div class="ok-panel"><b>Which session gets the pins?</b>
        <div class="ok-hows" role="radiogroup" aria-label="Which session">${[["read", "◇", "A session that only reads", "Research: it hands in a report and posts nothing."], ["post", "✎", "A session that can post", "Any other action. You choose it in Launch."]].map(([id, mark, label, what]) => html`<button type="button" key=${id} class="ok-how" role="radio" aria-checked=${kind === id ? "true" : "false"} onClick=${() => setKind(id)}><i aria-hidden="true">${mark}</i><span><b>${label}</b><small>${what}</small></span></button>`)}</div>
        ${kind && html`<div class="ok-lands" data-bad=${bad ? "true" : "false"} role="status"><b>${bad ? "✕ Refused" : "✓ They can go"}</b><span>${bad ? "A pinned note is only on this computer and never goes to a session that can post. Unpin the notes, or use a session that only reads." : note ? "The notes go to a session that can't post them." : "Only published pages and items are pinned."}</span></div>`}
        <button type="button" class="ow-btn" data-main=${kind && !bad ? "true" : "false"} disabled=${!kind || bad} onClick=${start}>Plan the session</button></div>`}
      ${open === "research" && html`<${Research} first=${q} scope=${scope} pins=${pins} />`}</div>`}
    <div class="ok-traybar"><button type="button" class="ok-count" aria-expanded=${open === "list" ? "true" : "false"} onClick=${() => setOpen(open === "list" ? null : "list")}><b>${count(pins.length, "pin")}${pins.length >= MAX_PINS ? ", the most" : ""}</b><${Chev} /></button>
      ${bar("use", "Use in a new session")}${bar("research", "Research with these")}<button type="button" class="ow-btn" data-plain="true" onClick=${() => { setOpen(null); onClear(); }}>Clear</button></div></section>`;
}

// --- the page ----------------------------------------------------------------------------------------------------------
const SOURCES = [["docs", "Docs"], ["notes", "Notes"], ["work", "Issues and pull requests"]];
const INDEX_WORDS = { docs: "Docs", work: "Issues", code: "Code" };
let keptPins = []; // pins outlive a look at another page, as long as the tab does

export function KnowledgePage({ home, inter, reload, query }) {
  const onNotes = location.hash.startsWith("#/notes");
  const list = (v) => (v || "").split(",").filter(Boolean);
  const domains = list(query.domains).filter((d) => SOURCES.some(([id]) => id === d));
  const look = domains.length ? domains : onNotes ? ["notes"] : ["docs", "notes", "work"];
  const mode = query.mode === "exact" ? "exact" : "meaning", layout = query.layout === "grouped" ? "grouped" : "ranked";
  const openOnly = query.open === "1", repos = seenRepos(query.repos);
  const topic = /^[A-Za-z0-9][\w.+-]*\/[A-Za-z0-9][\w.+-]*$/.test(query.topic || "") ? query.topic : "";
  const pageUrl = !topic && query.page ? query.page : "";
  // An old link may still carry the words: searched once, then taken out of the address.
  const [q, setQ] = useState((query.q || "").slice(0, 500));
  const [typed, setTyped] = useState(q);
  const [limit, setLimit] = useState(NOTES_FIRST);
  const [ui, setUi] = useState({ rows: {}, panel: null, more: false, fresh: false, needs: null, upkeep: false, research: false });
  const [pins, setPinsState] = useState(keptPins);
  const [draft, setDraft] = useState(null);
  const [said, setSaid] = useState(null);
  const [wrote, setWrote] = useState(null);

  const go = (patch) => {
    const next = { domains: look.join(",") === "docs,notes,work" ? "" : look.join(","), mode: mode === "exact" ? "exact" : "", layout: layout === "grouped" ? "grouped" : "",
      open: openOnly ? "1" : "", repos: repos.join(","), topic, page: pageUrl, ...patch };
    location.hash = hash(onNotes && !patch.topic && !patch.page ? "notes" : "knowledge", next);
  };
  useEffect(() => { if (query.q) history.replaceState(null, "", hash(onNotes ? "notes" : "knowledge", { ...query, q: "" })); }, [query.q]);
  useEffect(() => { setSaid(null); setWrote(null); setDraft(null); window.scrollTo(0, 0); setUi((u) => ({ ...u, panel: null })); }, [topic, pageUrl]);

  const topics = useLoad(() => api("notes/topics"), [], 30000);
  const pages = useLoad(() => api("knowledge/pages"), []);
  const indexes = useLoad(() => api("knowledge/indexes"), [], 60000);
  const notesState = useLoad(() => api("notes"), [], 60000);
  const overview = useLoad(() => (ui.more ? api("overview") : Promise.resolve(null)), [ui.more]);
  const searching = !!q && !topic && !pageUrl;
  const asked = ["docs", "work"].filter((d) => look.includes(d));
  const found = useLoad(() => (searching && asked.length ? api(`knowledge/search?${new URLSearchParams({ q, mode, domains: asked.join(","), repos: repos.join(","), open: openOnly ? "1" : "" })}`) : Promise.resolve(null)),
    [q, mode, asked.join(), repos.join(), openOnly, searching]);
  const notes = useLoad(() => (searching && look.includes("notes") ? post("notes/find", { words: q, limit }).then((r) => ({ ...r, asked: q })) : Promise.resolve(null)), [q, limit, look.join(), searching]);
  // The tool brings its index up to date on each search: say so while it does (009 FR-004).
  useEffect(() => {
    if (!notes.loading || !searching) return undefined;
    const timer = setInterval(notesState.reload, 700);
    return () => { clearInterval(timer); notesState.reload(); };
  }, [notes.loading, searching]);
  const data = useLoad(() => (topic ? post("notes/topic", { topic }) : Promise.resolve(null)), [topic], 30000);
  const acted = useAct(indexes.reload);

  const listed = (topics.data && topics.data.topics) || [];
  const docsPages = (pages.data && pages.data.pages) || [];
  const match = matchTopics(listed, docsPages);
  const nodes = (home && home.tree && home.tree.nodes) || {};
  const node = Object.values(nodes).find((n) => n.persona && n.persona.id === "archivist" && n.live !== "ended" && n.live !== "stopped") || null;
  const proposals = inter.items.filter((r) => r.kind === "result" && r.status === "pending" && r.detail && r.detail.result_type === "notes");
  const sum = listed.reduce((t, x) => ({ known: t.known + x.counts.known, open: t.open + x.counts.open }), { known: 0, open: 0 });

  const setPins = (next) => { keptPins = next; setPinsState(next); };
  const onPin = (pin) => setPins(pins.some((p) => p.label === pin.label) ? pins.filter((p) => p.label !== pin.label) : pins.length >= MAX_PINS ? pins : [...pins, pin]);
  const unpin = (pin) => setPins(pins.filter((p) => p.label !== pin.label));
  const toggle = (key) => setUi((u) => ({ ...u, rows: { ...u.rows, [key]: !u.rows[key] }, panel: null }));
  const openRow = (id) => { setUi((u) => ({ ...u, rows: { ...u.rows, [id]: true, history: true }, panel: null }));
    setTimeout(() => { const el = document.querySelector(`[data-row="${id}"]`); if (el) { el.scrollIntoView({ block: "nearest" }); el.focus({ preventScroll: true }); } }); };
  const openTopic = (t, id) => { if (id) setUi((u) => ({ ...u, rows: { ...u.rows, [id]: true } })); go({ topic: t, page: "" }); };
  const rowsUi = { rows: ui.rows, panel: ui.panel, toggle, openRow, openTopic, setPanel: (panel) => setUi((u) => ({ ...u, panel })) };
  const changed = (words) => { setWrote(words); setUi((u) => ({ ...u, panel: null })); topics.reload(); data.reload(); };
  const note = (text) => { setDraft(blankNote(topic, { words: text || "", topic: topic || "" })); setTimeout(() => { const el = document.querySelector(".ok-add textarea"); if (el) { el.scrollIntoView({ block: "center" }); el.focus(); } }); };
  const refresh = () => { reload(); topics.reload(); data.reload(); };

  const scope = `${look.filter((d) => d !== "notes").map((d) => INDEX_WORDS[d] === "Issues" ? "issues and pull requests" : "the docs").join(" and ") || "the docs and the work items"}${repos.length ? ` in ${repos.join(", ")}` : ""}${openOnly && look.includes("work") ? ", open items only" : ""}`;
  const submit = (e) => { e.preventDefault(); if (!typed.trim()) return; setLimit(NOTES_FIRST); setQ(typed.trim()); setUi((u) => ({ ...u, rows: {} })); if (topic || pageUrl) go({ topic: "", page: "" }); };
  const clear = () => { setQ(""); setTyped(""); };
  const tryOne = (t) => { setTyped(t); setLimit(NOTES_FIRST); setQ(t); setUi((u) => ({ ...u, rows: {} })); };
  const toggleSource = (d) => { const next = look.includes(d) ? look.filter((x) => x !== d) : [...look, d]; if (next.length) go({ domains: ["docs", "notes", "work"].filter((x) => next.includes(x)).join(",") }); };

  const view = topic || pageUrl ? "topic" : searching ? "results" : "home";
  const notesGone = topics.data && !topics.data.here ? topics.data.says : null;

  // what the Archivist says and offers, from what is really there
  const ideas = [];
  let at = "Keeps the notes tidy", says = notesGone ? "I can't read the notes, so I only have the public docs." : !listed.length ? "There are no notes yet. Tell me something worth keeping and say how you know it."
    : `${count(sum.known, "thing")} known and ${count(sum.open, "open question")} in ${count(listed.length, "topic")}.`;
  const idea = (text, why, run) => ideas.push({ text, why, go: run });
  if (topic) {
    at = `Looking at ${topicWords(topic.split("/")[1])}`;
    const cur = data.data && data.data.topic === topic ? data.data.claims : [];
    const first = cur.find((c) => c.state === "open" && c.id);
    says = first ? "There is an open question here." : "Open a note and I can tell you what rests on it.";
    if (first) idea("Research the open question", first.text.slice(0, 80), () => { setUi((u) => ({ ...u, rows: { ...u.rows, [first.id]: true }, panel: { id: first.id, kind: "research" } })); openRow(first.id); });
    idea("Compact this topic", "Proposes changes you apply", () => launch({ action: "notes-compact", notes: `Topic: ${topic}`, ...FROM }));
    idea("Sweep this topic", "Drafts issues for what belongs in the docs", () => launch({ action: "notes-sweep", notes: `Topic: ${topic}`, ...FROM }));
  } else if (!notesGone) {
    if (proposals.length) idea("Look at the proposed changes", "Nothing changes until you apply them", () => setUi((u) => ({ ...u, needs: proposals[0].id })));
    if (listed.length) { idea("Compact all notes", "Proposes changes you apply", () => launch({ action: "notes-compact", notes: "All notes", ...FROM }));
      idea("Sweep all notes", "Drafts issues for what belongs in the docs", () => launch({ action: "notes-sweep", notes: "All notes", ...FROM })); }
  }

  const fresh = (indexes.data || []).map((i) => `${INDEX_WORDS[i.id] || i.id} ${i.state === "planned" ? "not indexed" : i.state === "ready" ? (i.stale ? "behind" : i.age ? ago(i.age) : "ready") : i.state}`);
  const notesLine = notesState.data ? `Notes ${notesState.data.indexing ? "indexing" : notesState.data.here ? "up to date" : "not here"}` : "";
  const failed = found.data ? found.data.domains.filter((d) => !d.ok) : [];
  const results = found.data && found.data.query === q ? found.data.results : [];
  const hits = notes.data && notes.data.asked === q && look.includes("notes") ? notes.data : null;
  const rows = hits && hits.here ? hits.rows : [];
  const more = hits && hits.here && hits.total > rows.length;
  const busy = found.loading || notes.loading;
  const weak = searching && !busy && found.data && !found.data.good && !rows.length;
  const workRow = (r) => html`<${WorkRow} key=${r.link + (r.number || "")} r=${r} nodes=${nodes} ui=${rowsUi} pins=${pins} onPin=${onPin} />`;
  const byRepo = () => { const by = new Map(); for (const r of results) { const g = r.repo || "docs.glassine.org"; by.set(g, [...(by.get(g) || []), r]); }
    return [...by].map(([g, l]) => html`<${Block} key=${g} title=${g} sub=${count(l.length, "result")} tone="soft">${l.map(workRow)}<//>`); };

  const groups = [...new Set(docsPages.map((p) => p.group))];
  const areas = [...new Set(listed.filter((t) => !match[t.topic]).map((t) => t.area))];
  const counts = (t) => `${t.counts.known} known${t.counts.open ? `, ${count(t.counts.open, "open question")}` : ""}`;
  const tile = (key, name, words, tag, onClick) => html`<button type="button" class="ok-topic" key=${key} onClick=${onClick}><b>${name}</b><span>${words}</span>${tag && html`<em data-tone="back">${tag}</em>`}</button>`;
  const pageTile = (p) => {
    const t = listed.find((x) => match[x.topic] === p.url);
    return t ? tile(p.url, p.title, `Docs and notes: ${counts(t)}`, t.unread ? "lines can't be read" : null, () => openTopic(t.topic))
      : tile(p.url, p.title, `${count(p.sections, "section")}${p.verified ? `, verified ${dayWords(p.verified)}` : ""}`, null, () => go({ page: p.url, topic: "" }));
  };
  const docsPage = pageUrl ? docsPages.find((p) => p.url === pageUrl) : null;

  return html`<div class="ow ok" data-view=${view} data-pins=${pins.length ? "true" : "false"}><main class="ow-main ok-main" data-view=${view}>
    ${view !== "topic" && html`<div class="ok-lead">
      <div><h1>${onNotes ? "Notes" : "Knowledge"}</h1><p class="ow-soft">${topics.data ? (notesGone ? "No notes are read." : `${count(sum.known, "thing")} known in ${count(listed.length, "notes topic")}, ${count(sum.open, "open question")}.`) : "Loading…"} ${pages.data ? `${count(docsPages.length, "page")} in the docs.` : ""} Notes are only on this computer.</p></div>
      <form class="ok-search" role="search" onSubmit=${submit}><label class="ow-sr" for="ok-q">Search the docs, notes and work items</label>
        <input id="ok-q" type="search" maxlength="500" autocomplete="off" placeholder="Ask in plain words, or type the exact words" value=${typed} onInput=${(e) => setTyped(e.target.value)} />
        <button class="ow-btn" data-main="true" type="submit" disabled=${!typed.trim()}>Search</button></form>
      <div class="ok-chips" role="group" aria-label="Where to look"><span class="ow-soft">Look in</span>
        ${SOURCES.map(([d, w]) => html`<button type="button" key=${d} class="ok-chip" aria-pressed=${look.includes(d) ? "true" : "false"} onClick=${() => toggleSource(d)}>${look.includes(d) ? "✓ " : ""}${w}</button>`)}
        <button type="button" class="ok-chip" data-planned="true" disabled>Code: not indexed yet</button>
        <button type="button" class="ok-chip" aria-expanded=${ui.research ? "true" : "false"} onClick=${() => setUi((u) => ({ ...u, research: !u.research }))}>Research a question</button>
        <button type="button" class="ok-more" aria-expanded=${ui.more ? "true" : "false"} onClick=${() => setUi((u) => ({ ...u, more: !u.more }))}>More<${Chev} /></button></div>
      ${ui.research && html`<${Research} first=${q || typed} scope=${scope} pins=${pins} onUnpin=${unpin} />`}
      ${ui.more && html`<div class="ok-options">
        <div><b>Match docs and issues</b><div class="ow-seg" role="group" aria-label="Match by">${[["meaning", "By meaning"], ["exact", "Exact words"]].map(([m, w]) => html`<button type="button" aria-pressed=${mode === m ? "true" : "false"} onClick=${() => go({ mode: m === "exact" ? "exact" : "" })}>${w}</button>`)}</div><small>Notes are always matched by their words.</small></div>
        <div><b>Repositories</b><div class="ok-chips">${((overview.data && overview.data.groups) || []).flatMap((g) => g.repos).map((r) => html`<button type="button" key=${r.name} class="ok-chip" aria-pressed=${repos.includes(r.name) ? "true" : "false"} disabled=${!repos.includes(r.name) && repos.length >= 10}
          onClick=${() => go({ repos: (repos.includes(r.name) ? repos.filter((x) => x !== r.name) : [...repos, r.name]).join(",") })}>${r.name}</button>`)}</div><small>None chosen means all. The docs are one site and are searched whole.</small></div>
        <div><b>Issues and pull requests</b><label class="ok-box"><input type="checkbox" checked=${openOnly} disabled=${!look.includes("work")} onChange=${(e) => go({ open: e.target.checked ? "1" : "" })} />Open only</label></div>
        <div><b>Show results</b><div class="ow-seg" role="group" aria-label="Layout">${[["ranked", "Ranked"], ["grouped", "By repository"]].map(([l, w]) => html`<button type="button" aria-pressed=${layout === l ? "true" : "false"} onClick=${() => go({ layout: l === "grouped" ? "grouped" : "" })}>${w}</button>`)}</div></div></div>`}
      ${!q && !topic && !pageUrl && html`<div class="ok-tries"><span>Try</span>${TRIES.map((t) => html`<button key=${t} type="button" class="ok-chip" onClick=${() => tryOne(t)}>${t}</button>`)}</div>`}
      <button type="button" class="ok-fresh" aria-expanded=${ui.fresh ? "true" : "false"} onClick=${() => setUi((u) => ({ ...u, fresh: !u.fresh }))}><span>${[...fresh, notesLine].filter(Boolean).join(" · ") || "Looking at the indexes…"}</span><${Chev} /></button>
      ${ui.fresh && html`<ul class="ok-freshlist">${(indexes.data || []).map((i) => html`<li key=${i.id}><b>${INDEX_WORDS[i.id] || i.id}</b><span>${i.state}${i.stale ? ", behind" : ""}<small>${i.says}${i.size != null ? `. ${i.size.toLocaleString()} ${i.id === "docs" ? "passages" : "issues and pull requests"}` : ""}</small></span>
          ${i.action && html`<button type="button" class="ow-btn" disabled=${acted.busy || !i.can_act} title=${i.can_act ? "" : "Nothing to do now"} onClick=${() => acted.run(() => post(i.action === "reindex" ? "docs/reindex" : "work/sync"))}>${i.action === "reindex" ? "Run docs CI now" : "Ingest now"}</button>`}</li>`)}
        <li><b>Notes</b><span>${notesState.data ? (notesState.data.here ? (notesState.data.indexing ? "Indexing" : "Ready") : "Not here") : "Loading"}<small>${notesState.data && notesState.data.says ? notesState.data.says : "Brought up to date on each search."}</small></span></li></ul>`}
      <${Err} text=${indexes.error || acted.error} /></div>`}
    ${view === "topic" && html`<div class="ok-thead"><button type="button" class="ok-back" onClick=${() => go({ topic: "", page: "" })}>All topics</button>
      <h1>${topic ? topicWords(topic.split("/")[1]) : docsPage ? docsPage.title : "Docs page"}</h1>
      <p class="ow-soft">${topic ? (() => { const t = listed.find((x) => x.topic === topic); return `${topic.split("/")[0]}${t ? ` · ${counts(t)}` : ""} · Only on this computer`; })() : `Docs${docsPage ? `, ${docsPage.group}` : ""} · Published`}</p></div>`}
    <${Archivist} node=${node} topic=${topic} at=${at} says=${says} ideas=${ideas.slice(0, 3)} />
    ${notesGone && html`<div class="ok-broken" role="alert"><b>The notes aren't here.</b><p class="ow-mono kn-wrap">${notesGone}</p><p>The docs and the work items are still searched.</p><button type="button" class="ow-btn" onClick=${() => topics.reload()}>Try again</button></div>`}
    ${topics.error && html`<div class="ok-broken" role="alert"><b>The notes can't be read.</b><p class="ow-mono kn-wrap">${topics.error}</p><button type="button" class="ow-btn" onClick=${() => topics.reload()}>Try again</button></div>`}
    ${view === "home" && html`<${NeedsYou} rows=${proposals} open=${ui.needs} onToggle=${(id) => setUi((u) => ({ ...u, needs: id }))} reload=${refresh} openTopic=${openTopic} />`}
    ${view !== "results" && topics.data && topics.data.here && html`<${AddNote} key=${topic} topics=${listed} here=${topic} draft=${draft} setDraft=${setDraft} said=${said} onSaved=${(words) => { setSaid(words); if (words) { topics.reload(); data.reload(); } }} />`}
    <div class="ok-rest">
      ${view === "results" && html`<div class="ok-rhead"><p role="status"><b>${busy && !results.length && !rows.length ? "Searching…" : `Results for “${q}”`}</b> <span class="ow-soft">${busy ? "The first search by meaning may take a while." : mode === "exact" ? "Each with every word." : "Docs and issues by meaning, notes by their words."}</span></p>
          <button type="button" class="ow-btn" data-plain="true" onClick=${clear}>Clear the search</button></div>
        <${Err} text=${found.error} />
        ${failed.map((d) => html`<p class="fr-err" role="status" key=${d.id}>${d.id === "docs" ? "The docs" : "The work items"} couldn't be searched: ${d.error}</p>`)}
        ${notes.error && html`<div class="ok-broken" role="alert"><b>The notes tool failed.</b><p class="ow-mono kn-wrap">${notes.error}</p><button type="button" class="ow-btn" onClick=${() => notes.reload()}>Try again</button></div>`}
        ${hits && !hits.here && html`<div class="ok-broken" role="status"><b>The notes tool isn't here.</b><p class="kn-wrap">${hits.says}</p></div>`}
        ${weak && html`<div class="ok-weak" role="status"><b>${results.length ? "Nothing here answers it well." : "Nothing found."}</b><p>That does not prove it isn't written down. A research session can look further and hand in a report.</p><${Research} first=${q} scope=${scope} pins=${pins} onUnpin=${unpin} /></div>`}
        ${(rows.length > 0 || (hits && hits.here)) && html`<${Block} title="Notes on this computer" sub=${rows.length ? `${hits.says}${more ? `, showing ${rows.length}` : ""}` : "Nothing matches these words"} tone="soft">
          ${hits.warnings.map((w) => html`<p class="ok-work" role="status">Warning: ${w}</p>`)}
          ${rows.map((r, i) => html`<${NoteHit} key=${`${r.where}-${i}`} r=${r} i=${i} q=${q} topics=${listed} ui=${rowsUi} pins=${pins} onPin=${onPin} />`)}
          ${more && rows.length < NOTES_MOST && html`<div class="ok-work"><button type="button" class="ow-btn" disabled=${notes.loading} onClick=${() => setLimit(Math.min(rows.length + NOTES_FIRST, NOTES_MOST))}>Show ${Math.min(NOTES_FIRST, NOTES_MOST - rows.length, hits.total - rows.length)} more</button><span>${hits.total - rows.length} more match.</span></div>`}
          ${more && rows.length >= NOTES_MOST && html`<div class="ok-work"><b>That is as many notes as this page shows (${NOTES_MOST}).</b><span>${hits.total} match. Narrow the words, or list them all in a terminal:</span><${Copy} text=${`tools/notes find --limit ${hits.total} -- ${q.split(/\s+/).map(shellWord).join(" ")}`} /></div>`}<//>`}
        ${results.length > 0 && (layout === "grouped" ? byRepo() : html`<${Block} title="Docs, issues and pull requests" sub=${`${count(results.length, "result")}, best match first`} tone="go">${results.map(workRow)}<//>`)}`}
      ${view === "home" && html`
        ${topics.data && topics.data.here && !listed.length && html`<div class="ok-weak"><b>No notes yet.</b><p>What you see below comes from the public docs. A note appears when you or a session adds one, and each says how it is known.</p></div>`}
        <${Err} text=${pages.error} />
        ${(!topics.data || !pages.data) && !pages.error && !topics.error && html`<p class="ow-soft" role="status">Loading the topics…</p>`}
        ${(groups.length > 0 || areas.length > 0) && html`<section class="ok-map" aria-label="Topics">
          ${groups.map((g) => html`<div key=${g}><h2>${g}</h2>${docsPages.filter((p) => p.group === g).map(pageTile)}</div>`)}
          ${areas.map((a) => html`<div key=${a}><h2 class="kn-private">Notes: ${a}</h2>${listed.filter((t) => t.area === a && !match[t.topic]).map((t) => tile(t.topic, topicWords(t.name), counts(t), t.unread ? "lines can't be read" : null, () => openTopic(t.topic)))}</div>`)}</section>`}
        ${topics.data && topics.data.cut && html`<p class="ow-small">Only the first ${listed.length} notes topics are listed. Search finds the rest.</p>`}
        <${Reports} ui=${rowsUi} onNote=${note} />
        ${topics.data && topics.data.here && html`<${Upkeep} topics=${listed} open=${ui.upkeep} onToggle=${() => setUi((u) => ({ ...u, upkeep: !u.upkeep }))} />`}`}
      ${view === "topic" && topic && html`<${TopicView} key=${topic} topic=${topic} listed=${listed} data=${data.data} error=${data.error} ui=${rowsUi} pins=${pins} onPin=${onPin} pinDocs=${onPin} onDone=${changed} said=${wrote} docsUrl=${match[topic]} />`}
      ${view === "topic" && pageUrl && html`<${DocsSections} url=${pageUrl} ui=${rowsUi} pins=${pins} onPin=${onPin} title="What the docs say" />`}
    </div>
    <${Tray} pins=${pins} onUnpin=${unpin} onClear=${() => setPins([])} scope=${scope} q=${q} />
  </main></div>`;
}
