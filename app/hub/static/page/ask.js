// SPDX-License-Identifier: GPL-2.0-or-later
// How a session's question, permission request or decision looks and is answered (design board OrgAsk). A drafted workflow
// change, handed-in work and what you allowed keep InteractionCard. app.js imports from here and this imports app.js: imports are used only inside functions.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { ago, answerAt, askResult, hash, useAct, waitedWords, toolTitle, shownLabel, AskContent, InteractionCard, resultTitle, STEWARD } from "../app.js";
import { Face, sessionHref } from "./frame.js";
import { ACTIONS } from "./device.js";
import { Proposal } from "./knowledge.js";
import { eventWords, listWords } from "./flowdef.js";

const MAX_TEXT = 2000; // hubd's, for an answer, a note and a reason

// --- drafts: what you've picked and typed outlives the card (polling, closing the window, chat or terminal) ----------
const DRAFTS = new Map(); // by ask id
const SENT = new Set(); // what was answered from a card in this page: Needs you keeps it in view until it's closed
export const forgetSent = () => SENT.clear();
// Why a decision went without your answer, or null where you answered it, here or on another page.
export function wentWhy(row, sent = SENT) {
  const why = row && row.kind === "decision" && !row.handled && !sent.has(row.id) && row.status !== "pending" && row.detail.why_ended;
  if (!why) return null;
  const words = String(why).replace(/^withdrawn: /, "");
  return words.slice(0, 1).toUpperCase() + words.slice(1);
}
export function useDraft(id) {
  const [, draw] = useState(0);
  const set = (change) => { const now = DRAFTS.get(id) || {}; DRAFTS.set(id, { ...now, ...(typeof change === "function" ? change(now) : change) }); draw((n) => n + 1); };
  return [DRAFTS.get(id) || {}, set];
}

// --- the logic of an answer, as plain functions so it can be tested ----------------------------------------------------
export function valueOf(draft, q) {
  return (draft.values || {})[q.question] || { picked: [], other: false, text: "" };
}

export function answerOf(v) {
  return [...v.picked, ...(v.other && v.text.trim() ? [v.text.trim()] : [])];
}

// "Something else" with nothing typed isn't an answer, whatever else is ticked.
export function answeredQ(v) {
  return v.other && !v.text.trim() ? false : v.picked.length > 0 || v.other;
}

export function pickOption(q, v, label) {
  if (!q.multiSelect) return { ...v, picked: [label], other: false };
  const has = v.picked.includes(label);
  return { ...v, picked: (q.options || []).map((o) => o.label).filter((l) => (l === label ? !has : v.picked.includes(l))) };
}

export function answerBody(questions, draft) {
  const answers = {}, notes = {};
  for (const q of questions) {
    const parts = answerOf(valueOf(draft, q)), note = ((draft.notes || {})[q.question] || "").trim();
    answers[q.question] = q.multiSelect ? parts : parts[0];
    if (note) notes[q.question] = note;
  }
  return { verdict: "answer", answers, ...(Object.keys(notes).length ? { notes } : {}) };
}

// A preview as sent: a diff is coloured by its lines, with the + and - kept; anything else is shown as it is.
export function previewOf(text) {
  const fence = /^\s*```([\w+-]*)[^\n]*\n([\s\S]*?)\n?```\s*$/.exec(text);
  const whole = fence && !fence[2].includes("```");
  const body = whole ? fence[2] : text, lang = whole ? fence[1] : "";
  const lines = body.split("\n");
  const marked = lines.every((l) => l === "" || /^([ +\-@\\]|diff |index )/.test(l));
  const plus = lines.some((l) => /^\+(?![-+=|])/.test(l)), other = lines.some((l) => /^(-(?![-=>|])| )/.test(l));
  if (lang !== "diff" && !lines.some((l) => /^@@ /.test(l)) && !(marked && plus && other)) return { kind: "text", body };
  return { kind: "diff", body, lines: lines.map((l) => {
    const add = l.startsWith("+") && !l.startsWith("+++"), del = l.startsWith("-") && !l.startsWith("---");
    return { sign: add ? "+" : del ? "-" : "", text: add || del || l.startsWith(" ") ? l.slice(1) : l, tone: add ? "add" : del ? "del" : "same" };
  }) };
}

// --- words ----------------------------------------------------------------------------------------------------------
const questionsOf = (ask) => (ask.kind === "question" && ask.input && ask.input.questions) || [];
const previewText = (o) => (typeof o.preview === "string" && o.preview.trim() ? o.preview : null);
export const whoName = (item) => (item.session === STEWARD ? "The Steward" : (item.persona && item.persona.name) || item.session || (item.kind === "decision" && item.detail.kind === "workflow.trigger" ? "A trigger" : item.kind === "decision" && item.detail.kind === "problem" ? "A reported problem" : "The hub"));
const askerName = (item) => (item.session === STEWARD ? "the Steward" : item.persona && item.persona.name ? `the ${item.persona.name.replace(/^[A-Z](?![A-Z])/, (c) => c.toLowerCase())}` : item.session);
const titleFor = (ask, qs) => (ask.kind === "permission" ? `${toolTitle(ask.tool)}?` : qs.length > 1 ? `${qs.length} questions` : qs.length ? qs[0].question : "A question");
const refWords = (i) => (i.kind === "run" ? `${i.repo} run ${i.number}` : `${i.repo}#${i.number}`);
const refHref = (i) => hash("work", { tab: i.kind === "pr" ? "prs" : i.kind === "run" ? "actions" : "issues", at: i.repo, item: i.number });
// leaving for a page closes the window the card is in, so the page isn't behind it
const leave = (e) => { const d = e.target.closest("dialog"); if (d) d.close(); };
const DONE_WORD = { allowed: "✓ Allowed", always: "✓ Allowed", denied: "Denied", answered: "✓ Answered", back: "Asked back", terminal: "Answered in the terminal", timeout: "Timed out", stopped: "Ended" };

function waitWords(ask) {
  const left = ask.left === null ? null : `${Math.floor(ask.left / 60)}:${String(ask.left % 60).padStart(2, "0")}`;
  if (ask.terminal) return `Also open in the terminal, and whichever answer comes first wins. It waits here ${left === null ? "until you answer" : `for ${left} more`}.`;
  if (ask.kind === "permission") return left === null ? "Nothing runs until you allow it." : `Waits for ${left} more, then it is refused. Nothing runs until you allow it.`;
  return `It waits ${left === null ? "until you answer" : `for ${left} more`}. Esc in its terminal cancels the question.`;
}

// --- answered: quiet, no yellow left ----------------------------------------------------------------------------------
function Done({ item, ask, qs }) {
  useEffect(() => { DRAFTS.delete(ask.id); }, []);
  const h = item.handled;
  const by = !h || h.by === "terminal" ? "" : ` by ${h.by}${h.where ? `, in ${h.where}` : ""}`;
  const when = item.settled ? `, ${ago(item.settled * 1000)}` : "";
  const notes = ask.notes || {};
  return html`<article class="oa-card" data-sent="true" aria-label=${`${titleFor(ask, qs)}, ${item.session}, ${DONE_WORD[ask.state] || ask.state}`}>
    <div class="oa-done">
      <header><b>${titleFor(ask, qs)}</b><span data-tone=${["denied", "timeout", "stopped"].includes(ask.state) ? "soft" : "pass"}>${DONE_WORD[ask.state] || ask.state}${by}${when}</span></header>
      ${ask.state === "answered" && ask.said ? html`<ul>${qs.map((q) => html`<li key=${q.question}><span>${q.header || q.question}:</span><b>${ask.said[q.question]}</b>${notes[q.question] && html`<em>Note: ${notes[q.question]}</em>`}</li>`)}</ul>`
        : html`<p>${askResult(ask)[0]}</p>`}
      <p class="ow-small ow-soft"><a href=${sessionHref(item.session)} onClick=${leave}>${item.session}</a>${item.items.map((i) => html` · <a key=${refWords(i)} href=${refHref(i)} onClick=${leave}>${refWords(i)}</a>`)}</p>
    </div></article>`;
}

// --- one question: its choices, the preview beside them, a note ---------------------------------------------------------
function Question({ q, i, uid, single, on, draft, set, steward }) {
  const v = valueOf(draft, q), multi = !!q.multiSelect, options = q.options || [], hid = `${uid}-q${i}`;
  const withPreview = options.filter(previewText);
  const shownName = (draft.shown || {})[q.question];
  const shown = withPreview.find((o) => o.label === shownName) || withPreview.find((o) => shownLabel(o.label) !== o.label) || withPreview[0];
  const comparing = !!(draft.compare || {})[q.question] && withPreview.length > 1;
  const note = (draft.notes || {})[q.question] || "";
  const noteOpen = !!(draft.noteOpen || {})[q.question] || !!note;
  const value = (next) => set((d) => ({ values: { ...d.values, [q.question]: next } }));
  const look = (label) => set((d) => ({ shown: { ...d.shown, [q.question]: label } }));
  const choose = (o) => { value(pickOption(q, v, o.label)); if (previewText(o)) look(o.label); };
  const first = v.picked.length ? options.findIndex((o) => o.label === v.picked[0]) : v.other ? -1 : 0;
  const key = (e) => {
    const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
    if (!step || multi || e.target.getAttribute("role") !== "radio") return;
    e.preventDefault();
    const all = [...e.currentTarget.querySelectorAll('[role="radio"]')], next = all[(all.indexOf(e.target) + step + all.length) % all.length];
    next.focus(); next.click();
  };
  const role = multi ? "checkbox" : "radio";
  const pane = (o) => {
    const p = previewOf(o.preview), chosen = v.picked.includes(o.label);
    return html`<figure class="oa-pane" key=${o.label}>
      <figcaption><b>${shownLabel(o.label)}</b><span>${p.kind === "diff" ? "Preview: a change" : "Preview"}</span></figcaption>
      <div class="oa-pbody" tabindex="0" role="region" aria-label=${`Preview of ${shownLabel(o.label)}`}>
        ${p.kind === "diff" ? html`<div class="oa-lines">${p.lines.map((l, n) => html`<span key=${n} data-tone=${l.tone}><i>${l.sign}</i>${l.text}</span>`)}</div>` : html`<pre>${p.body}</pre>`}</div>
      ${comparing && html`<button type="button" class="ow-btn oa-choosethis" data-main=${chosen ? "true" : "false"} aria-pressed=${chosen ? "true" : "false"} onClick=${() => choose(o)}>${chosen ? "✓ Chosen" : "Choose this"}</button>`}
    </figure>`;
  };
  return html`<section class="oa-q" data-on=${on ? "true" : "false"} aria-labelledby=${hid}>
    <div class="oa-qhead">
      <div><h3 id=${hid} class=${single ? "ow-sr" : ""} tabindex="-1">${q.question}</h3>
        ${multi && html`<p>Choose any. ${v.picked.length + (v.other ? 1 : 0)} chosen.</p>`}</div>
      ${withPreview.length > 1 && html`<button type="button" class="ow-btn oa-compare" data-plain="true" aria-pressed=${comparing ? "true" : "false"}
        onClick=${() => set((d) => ({ compare: { ...d.compare, [q.question]: !comparing } }))}>${comparing ? "Close compare" : "Compare previews"}</button>`}
    </div>
    <div class="oa-choose" data-has=${withPreview.length ? "true" : "false"} data-compare=${comparing ? "true" : "false"}>
      <div class="oa-opts" role=${multi ? "group" : "radiogroup"} aria-labelledby=${hid} data-preview=${withPreview.length ? "true" : "false"} onKeyDown=${key}>
        ${options.map((o, n) => { const picked = v.picked.includes(o.label), rec = shownLabel(o.label) !== o.label; return html`<div class="oa-opt" key=${o.label} data-picked=${picked ? "true" : "false"} data-shown=${o === shown ? "true" : "false"} style=${`order: ${n * 2}`}>
          <button type="button" class="oa-pick" role=${role} aria-checked=${picked ? "true" : "false"} tabindex=${multi || n === first ? "0" : "-1"} onClick=${() => choose(o)}
            onFocus=${(e) => { if (previewText(o) && e.target.matches(":focus-visible") && o !== shown) look(o.label); }}>
            <span class="oa-mark" aria-hidden="true"></span>
            <span class="oa-words"><span class="oa-label">${shownLabel(o.label)}</span>${rec && html`<span class="oa-rec">${steward ? "Steward's pick" : "Recommended"}</span>`}
              ${o.description && html`<span class="oa-desc">${o.description}</span>`}</span></button></div>`; })}
        <div class="oa-opt oa-else" data-picked=${v.other ? "true" : "false"} style="order: 900">
          <button type="button" class="oa-pick" role=${role} aria-checked=${v.other ? "true" : "false"} tabindex=${multi || first === -1 ? "0" : "-1"}
            onClick=${() => value(multi ? { ...v, other: !v.other } : { ...v, picked: [], other: true })}>
            <span class="oa-mark" aria-hidden="true"></span><span class="oa-words"><span class="oa-label">Something else</span></span></button>
          ${v.other && html`<label><span class="ow-sr">Your own answer</span><input class="oa-field" type="text" maxlength=${MAX_TEXT} placeholder="Type your answer" autocomplete="off" value=${v.text}
            onInput=${(e) => value({ ...v, text: e.target.value })} /></label>`}</div>
      </div>
      ${withPreview.length > 0 && html`<div class="oa-panes" style=${`--ord: ${options.indexOf(shown) * 2 + 1}`}>${(comparing ? withPreview : [shown]).map(pane)}</div>`}
    </div>
    <div class="oa-note">
      <button type="button" class="oa-link" aria-expanded=${noteOpen ? "true" : "false"}
        onClick=${() => set((d) => ({ noteOpen: { ...d.noteOpen, [q.question]: !noteOpen }, ...(noteOpen ? { notes: { ...d.notes, [q.question]: "" } } : {}) }))}>${noteOpen ? "Remove note" : "Add a note"}</button>
      ${noteOpen && html`<label><span class="ow-sr">Note with this answer</span><textarea class="oa-field" rows="2" maxlength=${MAX_TEXT} placeholder="Goes along with your answer" value=${note}
        onInput=${(e) => { const t = e.target.value; set((d) => ({ notes: { ...d.notes, [q.question]: t }, noteOpen: { ...d.noteOpen, [q.question]: true } })); }}></textarea></label>`}
    </div></section>`;
}

let cardSeq = 0;
function Full({ item, ask, qs, act, send }) {
  const [uid] = useState(() => `oa${++cardSeq}`);
  const [draft, set] = useDraft(ask.id);
  const card = useRef(null), focus = useRef(null);
  useEffect(() => {
    const sel = focus.current; focus.current = null;
    const el = sel && card.current && card.current.querySelector(sel);
    if (el) el.focus();
  });
  const permission = ask.kind === "permission", steward = item.session === STEWARD, asker = askerName(item);
  const many = qs.length > 1, step = Math.min(draft.step || 0, qs.length), review = many && step === qs.length;
  const missing = qs.filter((q) => !answeredQ(valueOf(draft, q)));
  const recs = qs.map((q) => (q.options || []).filter((o) => shownLabel(o.label) !== o.label).map((o) => o.label));
  const why = permission && ask.input && typeof ask.input.description === "string" ? ask.input.description : "";
  const headWords = permission ? "needs your permission" : steward ? "asks you to decide" : many ? `has ${qs.length} questions` : "has a question";
  const go = (n) => { focus.current = '.oa-q[data-on="true"] h3'; set({ step: n, stepsOpen: false }); };
  const toggle = (name, field) => { if (!draft[name]) focus.current = field; set({ [name]: !draft[name] }); };
  const reason = !missing.length || (many && !review) ? ""
    : missing.some((q) => valueOf(draft, q).other) ? (many ? `Type your answer for ${missing.filter((q) => valueOf(draft, q).other).map((q) => q.header || q.question).join(" and ")} first.` : "Type your answer first.")
    : many ? `Still to answer: ${missing.map((q) => q.header || q.question).join(", ")}.` : qs[0] && qs[0].multiSelect ? "Choose at least one to send." : "Choose an option to send.";
  // Esc closes what the card has opened, where it was opened; only then does it close the window around it.
  const esc = (e) => {
    if (e.key !== "Escape") return;
    const opened = draft.deny ? ["deny", ".oa-deny"] : draft.back ? ["back", ".oa-askback"] : draft.stepsOpen ? ["stepsOpen", ".oa-steps-now"] : null;
    if (!opened) return;
    e.preventDefault(); e.stopPropagation();
    focus.current = opened[1]; set({ [opened[0]]: false });
  };
  const words = (q) => answerOf(valueOf(draft, q)).map(shownLabel).join(", ");

  return html`<article class="oa-card" data-sent="false" ref=${card} onKeyDown=${esc} aria-label=${`${permission ? "Permission request" : "Question"} from ${item.session}, waiting`}>
    <header class="oa-head">
      <${Face} node=${{ persona: item.persona, live: "waits" }} live=${false} />
      <span class="oa-who">${whoName(item)} ${headWords}</span>
      <span class="oa-meta"><span>Waiting ${waitedWords(item.waited)}</span><a class="ow-mono" href=${sessionHref(item.session)} onClick=${leave}>${item.session}</a>
        ${item.items.map((i) => html`<a key=${refWords(i)} class="ow-mono" href=${refHref(i)} onClick=${leave}>${refWords(i)}</a>`)}</span>
    </header>
    <div class="oa-body">
      <div class="oa-title">
        <h2>${titleFor(ask, qs)}</h2>
        ${!many && qs[0] && qs[0].header && html`<p class="ow-small ow-soft">${qs[0].header}</p>`}
        ${why && html`<div class="oa-why"><p><b>Why, in its words:</b> ${why}</p></div>`}
      </div>
      ${permission && html`<figure class="oa-pane" data-full="true"><figcaption><b>What would run</b><span>${ask.tool.replace(/^mcp__glassine-hub__/, "hub.")}</span></figcaption>
        <div class="oa-pbody" tabindex="0" role="region" aria-label="What would run"><div class="hub-old"><${AskContent} ask=${ask} /></div></div></figure>`}
      ${many && html`<button type="button" class="oa-steps-now" aria-expanded=${draft.stepsOpen ? "true" : "false"} onClick=${() => set({ stepsOpen: !draft.stepsOpen })}>
          <span>${review ? "Review your answers" : `Question ${step + 1} of ${qs.length}: ${qs[step].header || ""}`}</span><i aria-hidden="true"></i></button>
        <nav class="oa-steps" data-open=${draft.stepsOpen ? "true" : "false"} aria-label="Questions">
          ${qs.map((q, i) => { const v = valueOf(draft, q), done = answeredQ(v), n = answerOf(v).length; return html`<button type="button" key=${q.question} class="oa-step" aria-current=${step === i ? "step" : "false"} data-done=${done ? "true" : "false"} onClick=${() => go(i)}>
            <i aria-hidden="true">${i + 1}</i><b>${q.header || `Question ${i + 1}`}</b><span>${done ? `✓ ${n > 1 ? `${n} chosen` : words(q)}` : "Not answered"}</span></button>`; })}
          <button type="button" class="oa-step" aria-current=${review ? "step" : "false"} onClick=${() => go(qs.length)}><i aria-hidden="true">${qs.length + 1}</i><b>Review</b><span>${missing.length ? `${missing.length} to answer` : "Ready to send"}</span></button></nav>`}
      ${!permission && html`<div class="oa-stage">
        ${qs.map((q, i) => html`<${Question} key=${q.question} q=${q} i=${i} uid=${uid} single=${!many} on=${!many || step === i} draft=${draft} set=${set} steward=${steward} />`)}
        ${many && html`<section class="oa-q oa-review" data-on=${review ? "true" : "false"} aria-label="Review"><h3 tabindex="-1">Your answers</h3>
          <ul>${qs.map((q, i) => { const v = valueOf(draft, q), note = (draft.notes || {})[q.question]; return html`<li key=${q.question}><small>${q.question}</small>
            <b data-missing=${answeredQ(v) ? "false" : "true"}>${answeredQ(v) ? words(q) : v.other ? "Something else: nothing typed yet" : "Not answered yet"}</b>
            ${note && note.trim() && html`<em>Note: ${note}</em>`}<button type="button" class="oa-link" aria-label=${`Change ${q.header || q.question}`} onClick=${() => go(i)}>Change</button></li>`; })}</ul></section>`}
      </div>`}
    </div>

    <footer class="oa-foot">
      ${permission && ask.always && !ask.too_long && html`<p class="oa-cover">“Always allow” covers ${ask.always}, in this session only.</p>`}
      <div class="oa-bar">
        ${many && html`<button type="button" class="ow-btn oa-back" data-plain="true" disabled=${step === 0} onClick=${() => go(step - 1)}>Back</button>`}
        ${many && recs.every((r) => r.length) && html`<button type="button" class="oa-link" onClick=${() => { focus.current = ".oa-review h3"; set({ values: Object.fromEntries(qs.map((q, i) => [q.question, { picked: q.multiSelect ? recs[i] : recs[i].slice(0, 1), other: false, text: "" }])), step: qs.length }); }}>Take the recommendations</button>`}
        ${!permission && html`<button type="button" class="oa-link oa-askback" aria-expanded=${draft.back ? "true" : "false"} onClick=${() => toggle("back", ".oa-backtext")}>Ask back</button>`}
        ${!permission && html`<p class="oa-reason" aria-live="polite">${reason}</p>`}
        ${!permission && html`<div class="oa-go">
          ${many && !review ? html`<button type="button" class="ow-btn oa-next" data-main="true" onClick=${() => go(step + 1)}>${step === qs.length - 1 ? "Review" : "Next"}</button>`
            : html`<button type="button" class="ow-btn oa-send" data-main=${missing.length ? "false" : "true"} disabled=${act.busy || !!missing.length} onClick=${() => send(answerBody(qs, draft))}>${act.busy ? "Sending…" : steward ? "Decide" : many ? "Send answers" : "Send answer"}</button>`}</div>`}
        ${permission && html`<div class="oa-go" data-stack="true">
          <button type="button" class="ow-btn" data-main="true" disabled=${act.busy || ask.too_long} onClick=${() => send({ verdict: "allow" })}>Allow once</button>
          ${ask.always && !ask.too_long && html`<button type="button" class="ow-btn" disabled=${act.busy} onClick=${() => send({ verdict: "always" })}>Always allow ${ask.always}</button>`}
          <button type="button" class="ow-btn oa-deny" aria-expanded=${draft.deny ? "true" : "false"} disabled=${act.busy} onClick=${() => toggle("deny", ".oa-denytext")}>Deny</button></div>`}
      </div>
      ${permission && draft.deny && html`<form class="oa-open" onSubmit=${(e) => { e.preventDefault(); send({ verdict: "deny", reason: draft.reason || "" }); }}>
        <label>Tell it why, or what to do instead<textarea class="oa-field oa-denytext" rows="2" maxlength=${MAX_TEXT} placeholder="For example: push after the build passes" value=${draft.reason || ""} onInput=${(e) => set({ reason: e.target.value })}></textarea></label>
        <button type="submit" class="ow-btn" disabled=${act.busy}>Deny and send</button><small>You can send it without a reason.</small></form>`}
      ${!permission && draft.back && html`<form class="oa-open" onSubmit=${(e) => { e.preventDefault(); if ((draft.backText || "").trim()) send({ verdict: "back", reason: draft.backText }); }}>
        <label>Your question to ${asker}<input class="oa-field oa-backtext" type="text" maxlength=${MAX_TEXT} autocomplete="off" value=${draft.backText || ""} onInput=${(e) => set({ backText: e.target.value })} /></label>
        <button type="submit" class="ow-btn" disabled=${act.busy || !(draft.backText || "").trim()}>Close and ask</button>
        <small>This closes the question without an answer. ${asker.replace(/^t/, "T")} reads your words and has to ask again.</small></form>`}
      ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
      <p class="oa-waits">${ask.left !== null && html`<span class="oa-meter" role="img" aria-label=${`${Math.round((100 * ask.left) / ask.wait)}% of the wait is left`}><span style=${`width: ${Math.round((100 * ask.left) / ask.wait)}%`}></span></span>`}${waitWords(ask)}</p>
    </footer>
  </article>`;
}

// --- a merge, a device or a move of a workflow that waits for your word ------------------------------------------------
// The record is hubd's (decisions.py): approving gives exactly its scope, or less where you untick something.
export function decisionWords(d) {
  const sc = d.scope || {};
  if (d.kind === "merge") return { asks: "asks to merge", title: `Merge ${sc.repo}#${sc.number}?`, yes: "Approve the merge", facts: [`For the commit ${String(sc.head || "").slice(0, 12)} only. If the pull request changes, this ends.`] };
  if (d.kind === "go") return { asks: "asks for a device", title: sc.device === "any" ? "May it use any device?" : `May it use ${sc.device}?`, yes: "Lend it", facts: [sc.session === "any" ? "Any session may use this." : `Only ${sc.session} may use this.`] };
  if (d.kind === "machine.ask") return { asks: "wants to use a tool", title: `Let it call ${sc.tool}?`, yes: "Allow this call", facts: [`${sc.tool === "merge_pr" ? "Allowing is your decision to merge this commit only. " : ""}It goes through once, when the session makes the same call again.`,
    ...(sc.always ? [`“Always allow” covers ${sc.always.covers}, in this conversation, until you end it under “What you allowed and answered”.`] : [])] };
  if (d.kind === "workflow.trigger") return { who: sc.workflow, asks: "would start by itself", because: `It asks you first because ${listWords(sc.reasons || [])}.`, title: `Start ${sc.label || sc.workflow} on ${sc.repo} ${String(sc.event).startsWith("run.") ? "run " : "#"}${sc.number}?`, yes: "Start it", facts: [`What happened: ${eventWords(sc.event)}.${sc.author ? ` It is by ${sc.author}.` : " The hub can’t tell whose it is."}`, "Starting it runs the workflow with the rights it has. Saying no starts nothing, and a later event asks again."] };
  if (d.kind === "problem") return { who: d.asked_by ? null : "A reported problem", asks: d.asked_by ? "asks about a problem a session reported" : "waits, and the Steward isn’t running", title: sc.question, because: sc.proposal,
    yes: d.asked_by ? "Do that" : "Sorted out", deny: d.asked_by ? "What to do instead" : "What the session should do instead", send: "Say no and send",
    facts: [`Reported by ${sc.session}${sc.number ? ` on ${sc.repo}#${sc.number}` : ""}: “${sc.title}”.${sc.blocking ? " It holds the session up." : ""}`, d.asked_by ? "Your answer goes to the Steward, which carries it out. It changes no rights by itself." : "Your words go to the session. They change no rights by themselves."] };
  if (d.kind === "machine.approve") return approveWords(d, sc);
  return { asks: "waits for your word", title: `${d.says}.`, yes: "Approve", facts: sc.does ? [`Approving does this: ${sc.does}, as your decision. If it no longer holds, this card says why and stays open.`] : [] };
}
// A workflow's card, in words for a person. What the sessions wrote and the rights by name are folded away under it.
const upper = (s) => s.slice(0, 1).toUpperCase() + s.slice(1);
function approveWords(d, sc) {
  const said = (sc.reports || []).filter((r, i, all) => all.findIndex((o) => o.from === r.from && o.evidence === r.evidence && o.proposal === r.proposal) === i);
  if (sc.type === "managed" && sc.start) { const s = sc.start; return { asks: "wants to start another agent", title: `${s.says}?`, because: s.why, yes: "Start it", start: s, facts: [s.covers],
    more: { title: "Rights by name, for checking", rows: said.map((r) => ["", r.evidence]) } }; }
  if (sc.type === "stuck" || sc.type === "stalled") return { asks: "can’t go on by itself", title: `${sc.type === "stalled" ? `${sc.session} is stuck` : sc.says}.`, yes: "I’ve seen it", facts: [] };
  if (sc.type === "design") return { asks: "has a design to look at", title: `${d.says}.`, yes: "I’ve looked", facts: [] };
  if (sc.type) return { asks: sc.does ? "asks for a decision" : "reports something it can’t settle", title: sc.does ? `${upper(sc.does)}?` : `${sc.session} needs an answer`, because: null, quote: said.length ? said[said.length - 1].proposal : null,
    yes: sc.does ? "Do it" : "Agree", facts: [sc.does ? "If this no longer holds when you say yes, the card says why and stays open." : "Your answer goes back to the session. It starts nothing and changes no rights by itself."],
    more: { title: "What it saw, in its words", rows: said.map((r) => [r.from, r.evidence]) } };
  return { asks: "wants to move on", title: `Let ${sc.session} go from “${sc.from}” to “${sc.to}”?`, yes: "Let it move on", facts: [] };
}
function Rights({ start }) {
  return html`${start.waits_for && html`<p><b>${start.waits_for}</b></p>`}
    ${start.summary && html`<p>${start.summary}</p>`}
    <div class="oa-rights"><div><h3>It may</h3><ul>${start.may.map((x) => html`<li key=${x}>${x}</li>`)}</ul></div>
      ${(start.asks.length > 0 || start.never.length > 0) && html`<div>${start.asks.length > 0 && html`<h3>Only if you say yes each time</h3><ul>${start.asks.map((x) => html`<li key=${x}>${upper(x)}</li>`)}</ul>`}
        ${start.never.length > 0 && html`<h3>It can’t</h3><ul>${start.never.map((x) => html`<li key=${x}>${upper(x)}</li>`)}</ul>`}</div>`}</div>`;
}
// What goes with an approval: nothing that stayed as it was asked for.
export function approval(d, draft) {
  const was = { unit: d.for_hours ? "hours" : "runs", amount: Number(d.for_hours || (d.ends && d.ends.runs) || 1) };
  const all = d.kind === "go" ? d.scope.actions : [], off = draft.off || [], actions = all.filter((a) => !off.includes(a));
  const unit = draft.unit || was.unit, amount = Number(draft.amount === undefined ? was.amount : draft.amount);
  return { unit, amount, actions, ready: d.kind !== "go" || (actions.length > 0 && amount > 0),
    body: { verdict: "approve", words: (draft.words || "").trim() || null, scope: actions.length < all.length ? { actions } : null, ends: d.kind === "go" && (unit !== was.unit || amount !== was.amount) ? { [unit]: amount } : null } };
}

function Decision({ item, act, where }) {
  const d = item.detail, w = decisionWords(d);
  const [draft, set] = useDraft(item.id);
  const card = useRef(null), focus = useRef(null);
  useEffect(() => { const sel = focus.current; focus.current = null; const el = sel && card.current && card.current.querySelector(sel); if (el) el.focus(); });
  const a = approval(d, draft), go = d.kind === "go";
  const send = (body) => act.run(async () => { await answerAt(d.id, body, where); SENT.add(item.id); });
  const toggle = (name, field) => { if (!draft[name]) focus.current = field; set({ [name]: !draft[name] }); };
  const own = d.asked_by && !d.kind.startsWith("machine.");
  const why = w.quote ? html`<p><b>It asks, in its words:</b> ${w.quote}</p>` : w.because ? html`<p>${w.because}</p>` : d.why && html`<p>${own || !d.kind.startsWith("machine.") ? html`<b>Why, in its words:</b> ` : ""}${d.why}</p>`;
  const who = w.who || (item.persona ? whoName(item) : item.session || "A hub shell");
  return html`<article class="oa-card" data-sent="false" ref=${card} aria-label=${`Decision for ${item.session || "a hub shell"}, waiting`}
      onKeyDown=${(e) => { if (e.key === "Escape" && (draft.deny || draft.note)) { e.preventDefault(); e.stopPropagation(); focus.current = draft.deny ? ".oa-deny" : ".oa-addnote"; set(draft.deny ? { deny: false } : { note: false }); } }}>
    <header class="oa-head"><${Face} node=${{ persona: item.persona, live: "waits" }} live=${false} /><span class="oa-who">${who} ${w.asks}</span>
      <span class="oa-meta"><span>Waiting ${waitedWords(item.waited)}</span>${item.session && html`<a class="ow-mono" href=${sessionHref(item.session)} onClick=${leave}>${item.session}</a>`}
        ${item.items.map((i) => html`<a key=${refWords(i)} class="ow-mono" href=${refHref(i)} onClick=${leave}>${refWords(i)}</a>`)}</span></header>
    <div class="oa-body"><div class="oa-title"><h2>${w.title}</h2>${why && html`<div class="oa-why">${why}</div>`}</div>
      ${go && html`<fieldset class="oa-plain"><legend>It may</legend><div class="dv-acts">${d.scope.actions.map((x) => { const known = ACTIONS.find(([id]) => id === x); return html`<label key=${x} class="dv-act"><input type="checkbox" checked=${a.actions.includes(x)}
            onChange=${() => set({ off: a.actions.includes(x) ? [...(draft.off || []), x] : (draft.off || []).filter((o) => o !== x) })} /><span><b>${known ? known[1] : x}</b>${known && html`<span>${known[2]}</span>`}</span></label>`; })}</div></fieldset>
        <p class="dv-row"><label>For <input class="oa-num" type="number" min="1" value=${a.amount} onInput=${(e) => set({ amount: e.target.value })} /></label> <select class="oa-num" aria-label="Runs or hours" value=${a.unit} onChange=${(e) => set({ unit: e.target.value })}><option value="runs">runs</option><option value="hours">hours</option></select></p>`}
      ${d.kind === "machine.ask" && html`<figure class="oa-pane" data-full="true"><figcaption><b>What it would send</b><span>${d.scope.tool}</span></figcaption><div class="oa-pbody" tabindex="0" role="region" aria-label="What it would send"><pre>${JSON.stringify(d.scope.arguments, null, 2)}</pre></div></figure>`}
      ${d.scope && d.scope.type === "design" && html`<p><a href=${hash("design", { name: d.scope.design })} onClick=${leave}>Look at the design</a></p>`}
      ${w.start && html`<${Rights} start=${w.start} />`}
      ${w.facts.map((f) => html`<p class="ow-small ow-soft" key=${f}>${f}</p>`)}
      ${w.more && w.more.rows.length > 0 && html`<details class="oa-more"><summary>${w.more.title}</summary>${w.more.rows.map(([from, text], i) => html`<p key=${i}>${from && html`<b>${from}:</b> `}${text}</p>`)}</details>`}
      <div class="oa-note"><button type="button" class="oa-link oa-addnote" aria-expanded=${draft.note ? "true" : "false"} onClick=${() => toggle("note", ".oa-words")}>Add a note</button>
        ${draft.note && html`<label>Kept with your decision, as your words<input class="oa-field oa-words" maxlength=${MAX_TEXT} value=${draft.words || ""} onInput=${(e) => set({ words: e.target.value })} /></label>`}</div></div>
    <footer class="oa-foot"><div class="oa-bar"><div class="oa-go" data-stack="true"><button type="button" class="ow-btn" data-main="true" disabled=${act.busy || !a.ready} onClick=${() => send(a.body)}>${w.yes}</button>
        ${d.kind === "machine.ask" && d.scope.always && html`<button type="button" class="ow-btn oa-always" disabled=${act.busy} onClick=${() => send({ ...a.body, always: true })}>Always allow</button>`}
        <button type="button" class="ow-btn oa-deny" aria-expanded=${draft.deny ? "true" : "false"} disabled=${act.busy} onClick=${() => toggle("deny", ".oa-denytext")}>Say no</button></div></div>
      ${draft.deny && html`<form class="oa-open" onSubmit=${(e) => { e.preventDefault(); send({ verdict: "deny", why: (draft.reason || "").trim() || null }); }}><label>${w.deny || (w.who ? "Why not, kept with your decision" : "Tell it why, or what to do instead")}<textarea class="oa-field oa-denytext" rows="2" maxlength=${MAX_TEXT} value=${draft.reason || ""} onInput=${(e) => set({ reason: e.target.value })}></textarea></label>
        <button type="submit" class="ow-btn" disabled=${act.busy}>${w.send || (w.who ? "Start nothing" : "Say no and send")}</button><small>You can ${w.who && !w.send ? "do so" : "send it"} without a reason.</small></form>`}
      ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}</footer></article>`;
}

// Answered from this page: quiet, like an answered question. What you allowed and still stands keeps its own card, to end it.
function Decided({ item }) {
  const d = item.detail, yes = item.status === "allowed", no = item.status === "denied";
  useEffect(() => { DRAFTS.delete(item.id); }, []);
  return html`<article class="oa-card" data-sent="true" aria-label=${decisionWords(d).title}><div class="oa-done">
    <header><b>${decisionWords(d).title}</b><span data-tone=${yes ? "pass" : "soft"}>${yes ? (d.kind === "go" ? "✓ Lent" : "✓ Approved") : no ? "Said no" : "Ended"}</span></header>
    ${d.words && d.words !== "Approved on its card." && html`<p>Your words: ${d.words}</p>`}${d.why_ended && html`<p>${d.why_ended}</p>`}</div></article>`;
}

// What it asks for, in one line: for the list in Needs you, and for where it was asked.
export function askedOf(item) {
  const d = item.detail;
  if (item.kind === "terminal") return "Asks in its terminal";
  if (item.kind === "permission") return (d.input && typeof d.input.description === "string" && d.input.description) || titleFor(d, []);
  const qs = questionsOf(d);
  if (item.kind === "question") return qs.length > 1 ? `${qs.length} questions: ${qs.map((q) => q.header || q.question).join(", ")}` : titleFor(d, qs);
  if (item.kind === "decision") return d.kind === "workflow.change" ? `Change the workflow ${d.scope.workflow}?` : decisionWords(d).title;
  if (item.kind === "result" && d.result_type === "notes") { const n = ((d.payload || {}).ops || []).length; return `${n} ${n === 1 ? "change" : "changes"} to the notes`; }
  return item.kind === "result" && d.type ? resultTitle(d) : d.title;
}

// item: a row of /api/interactions, always whole. Needs you draws it, and nothing else does: a page says at most that it waits.
export function AskCard({ item, where, reload }) {
  const act = useAct(reload);
  if (item.kind === "decision" && item.status === "pending" && item.detail.kind !== "workflow.change") return html`<div class="ow oa"><${Decision} item=${item} act=${act} where=${where} /></div>`;
  if (item.kind === "decision" && SENT.has(item.id) && item.status !== "pending" && item.detail.kind !== "workflow.change") return html`<div class="ow oa"><${Decided} item=${item} /></div>`;
  if (item.kind === "result" && item.status === "pending" && item.detail.result_type === "notes") return html`<div class="ow oa"><article class="oa-card">
    <header class="oa-head"><${Face} node=${{ persona: item.persona, live: "waits" }} live=${false} /><span class="oa-who">${whoName(item)} proposes changes to the notes</span></header>
    <div class="oa-body"><p>Nothing changes until you apply it.</p><${Proposal} row=${item} reload=${reload} /></div></article></div>`;
  if (item.kind !== "permission" && item.kind !== "question") return html`<div class="hub-old"><${InteractionCard} item=${item} where=${where} reload=${reload} /></div>`;
  const ask = item.detail, qs = questionsOf(ask);
  const send = (body) => act.run(async () => { await answerAt(`a:${ask.id}`, body, where); SENT.add(item.id); });
  const props = { item, ask, qs, act, send };
  return html`<div class="ow oa">${item.status !== "pending" ? html`<${Done} ...${props} />` : html`<${Full} ...${props} />`}</div>`;
}
