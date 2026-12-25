// SPDX-License-Identifier: GPL-2.0-or-later
// The parts of a session's workflow story that are drawn (flowstory.js says what they say). The panel that holds them,
// and what they do, is app.js's MachinePanel.
import { html } from "../vendor/preact-htm.js";
import { nameOf, triesWords } from "./flowstory.js";

const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const SHOWN = 8;
const MARK = { done: ["✓", "Done"], pending: ["…", "Waiting"], fail: ["✗", "Didn’t happen"] };

export function After({ after, href, onDismiss }) {
  return html`<div class="fs-after" role="status">${after && html`
    <ul>${after.lines.map((l) => html`<li data-state=${l.state}><span class="fs-mark" aria-hidden="true">${MARK[l.state][0]}</span><span><span class="fs-soft">${MARK[l.state][1]}: </span>${l.text}${l.session && html` · <a href=${href(l.session)}>Open ${l.session}</a>`}</span></li>`)}</ul>
    <button type="button" class="ow-btn fs-btn" data-plain="true" onClick=${onDismiss}>Dismiss</button>`}</div>`;
}

function Stay({ row }) {
  const whose = row.asked && (row.asked.by === "maintainer" ? "the maintainer’s words" : row.asked.by === "session" ? "the session’s words" : `${row.asked.by}’s words, approved by you`);
  return html`<li class="fs-stay" data-tone=${row.tone} data-now=${row.now ? "true" : "false"}>
    <div class="fs-stayhead"><span><b>${row.name}</b>${row.now && html` <span class="fs-now-word">now</span>`}</span><span class="fs-took">${row.took}</span></div>
    ${row.tries.map((t) => html`<p class="fs-tries">${triesWords(t)}</p>`)}
    ${row.why && html`<p class="fs-why">${row.why}</p>`}
    ${row.asked && (row.asked.reasons || row.asked.handover) && html`<details><summary>What was asked, in ${whose}</summary>
      ${row.asked.reasons && html`<p class="fs-data"><b>Reasons:</b> ${row.asked.reasons}</p>`}${row.asked.handover && html`<p class="fs-data"><b>Hand-over:</b> ${row.asked.handover}</p>`}</details>`}</li>`;
}

export function Path({ rows, id }) {
  const older = rows.slice(0, Math.max(0, rows.length - SHOWN));
  return html`<section aria-labelledby=${id}><h3 class="fs-h" id=${id}>How it got here</h3>
    ${older.length > 0 && html`<details class="fs-older"><summary>${older.length} earlier step${older.length === 1 ? "" : "s"}</summary><ol class="fs-path">${older.map((r) => html`<${Stay} row=${r} />`)}</ol></details>`}
    <ol class="fs-path">${rows.slice(older.length).map((r) => html`<${Stay} row=${r} />`)}</ol></section>`;
}

// The short confirmation, right under what was pressed.
export function MoveConfirm({ to, words, busy, confirmRef, onYes, onCancel, children }) {
  return html`<div class="fs-confirm" role="group" aria-label=${`Move it to ${nameOf(to)}?`}>
    ${words.map((w) => html`<p>${w}</p>`)}
    <div class="fs-row"><button type="button" class="ow-btn fs-btn" data-main="true" ref=${confirmRef} disabled=${busy} onClick=${onYes}>${busy ? "Moving…" : `Move it to ${nameOf(to)}`}</button>
      <button type="button" class="ow-btn fs-btn" data-plain="true" disabled=${busy} onClick=${onCancel}>Cancel</button></div>
    ${children}</div>`;
}

// extra(key): what stands under a row's button, its confirmation or the hub's error.
export function Next({ rows, busy, onAsk, extra }) {
  return html`<ul class="fs-next">${rows.map((r) => html`<li key=${r.to} data-tone=${r.tone}>
    <p class="fs-to"><b><span aria-hidden="true">→ </span>${r.name}</b>${r.word && r.word !== r.name.toLowerCase() && html`<span class="fs-word">${r.word}</span>`}</p>
    <p>${cap(r.when)}.</p>
    ${r.waits && html`<p class="fs-soft">${r.waits}</p>`}
    ${!r.final && html`<button type="button" class="ow-btn fs-btn" data-plain="true" disabled=${busy} onClick=${(e) => onAsk(r.to, `next:${r.to}`, e.currentTarget)}>Move to ${r.name} now</button>`}
    ${extra(`next:${r.to}`)}</li>`)}</ul>`;
}
