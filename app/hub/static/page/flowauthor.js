// SPDX-License-Identifier: GPL-2.0-or-later
// The Workflow author beside the editor and on top of the overview (spec 012 FR-062): a real session of the
// workflow-change workflow. With none running for a workflow, what you write starts one with those words.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { api, post, useAct, useLoad } from "../app.js";
import { Face, WAITING, doing, sessionHref, waitingOf } from "./frame.js";
import { Held, Log, useTalk } from "./work.js";

const AUTHOR = { persona: { id: "workflow-author", initials: "Wa" } };
const MAX = 3000;

export const changeCards = (inter) => inter.items.filter((r) => r.kind === "decision" && r.status === "pending" && r.detail.decision_kind === "workflow.change");

export function useAuthors() {
  const got = useLoad(() => api("workflow-authors"), [], 5000);
  const [started, setStarted] = useState([]);
  return { list: (got.data && got.data.authors) || [], error: got.error, started, reload: got.reload,
    add: (name, workflow) => setStarted((s) => [...s, { name, workflow, draft: null }]) };
}
// The authors that still run, newest first: the list from hubd and what was just started here, before the lists catch up.
export function liveAuthors(authors, nodes) {
  const known = new Set(authors.list.map((a) => a.name)), fresh = new Set(authors.started.map((a) => a.name));
  const goes = (a) => (nodes[a.name] ? nodes[a.name].live !== "ended" : fresh.has(a.name));
  const all = [...authors.list.filter(goes), ...authors.started.filter((a) => !known.has(a.name) && goes(a))];
  return all.sort((a, b) => ((nodes[b.name] || {}).started || Infinity) - ((nodes[a.name] || {}).started || Infinity));
}

export function request(words, workflow, scope, isNew) {
  const which = !workflow ? "No workflow is named: pick the one this is about among the hub's, or draft a new one if none does it."
    : isNew ? `The workflow: ${workflow}, for the organisation (scope org). It doesn't exist yet: draft it new, under this name.`
    : `The workflow: ${workflow}, for ${scope === "org" ? "the organisation (scope org)" : `${scope.split("__")[1]} (scope ${scope})`}.`;
  return `${which}\n\nThe change I ask for:\n${words.trim()}`;
}

function useSend(authors, author, workflow, scope, isNew) {
  const [note, setNote] = useState("");
  const act = useAct();
  const send = (words, done) => act.run(async () => {
    if (author) {
      const r = await post("agents/say", { name: author.name, text: words, where: "SessionView" });
      setNote(r.sent ? "" : `Queued, ${r.queued} waiting. It goes when this turn ends.`);
    } else {
      const r = await post("agents/run", { action: "workflow-change", notes: request(words, workflow, scope, isNew) });
      authors.add(r.name, workflow);
      setNote("A Workflow author started on it.");
      authors.reload();
    }
    done();
  });
  return { send, busy: act.busy, error: act.error, note, clear: () => setNote("") };
}

export function AuthorBuddy({ authors, nodes, inter }) {
  const [words, setWords] = useState("");
  const running = liveAuthors(authors, nodes);
  const s = useSend(authors, null, null, "org");
  return html`<section class="of-buddy" aria-label="Workflow author"><${Face} node=${{ ...AUTHOR, live: running.some((a) => waitingOf(inter, a.name).length) ? "waits" : running.length ? "working" : "ended" }} />
    <div><h2>Workflow author</h2>
      <p>Say what should happen, and when. It drafts the change, the hub checks it, and nothing is saved until you save it. It can also make a new one.</p>
      <form class="of-ask-author" onSubmit=${(e) => { e.preventDefault(); if (words.trim() && !s.busy) s.send(words, () => setWords("")); }}>
        <input aria-label="Say what should happen, and when" placeholder="Say what should happen, and when" autocomplete="off" maxlength=${MAX} value=${words} onInput=${(e) => { setWords(e.target.value); s.clear(); }} />
        <button class="ow-btn" data-main="true" type="submit" disabled=${!words.trim() || s.busy}>${s.busy ? "Starting…" : "Write it with me"}</button></form>
      ${(s.note || s.error) && html`<p class=${s.error ? "fr-err" : "ow-small"} role="status">${s.error || s.note}</p>`}
      ${running.length > 0 && html`<div class="of-ideas">${running.map((a) => { const n = nodes[a.name], waits = waitingOf(inter, a.name).length > 0;
        return html`<a class="fl-author" key=${a.name} href=${a.workflow ? `#/workflows/${encodeURIComponent(a.workflow)}${a.draft && a.draft.new ? "?new=1" : ""}` : sessionHref(a.name)}>${a.workflow ? `Working on ${a.workflow}` : "Working on your request"}<small>${waits ? WAITING : n ? doing(n) : "Starting"}${a.draft ? ", has a draft" : ""}</small></a>`; })}</div>`}</div></section>`;
}

// What stands beside the editor. here: what the author's panel says about the workflow and the chosen row.
export function AuthorPanel({ name, scope, authors, nodes, inter, reload, here, count, offer, notices, dirty, save, dock, setDock, isNew }) {
  const author = liveAuthors(authors, nodes).find((a) => a.workflow === name) || null;
  const node = author && nodes[author.name];
  const { talk, error } = useTalk(author && author.name, !author);
  const cards = author ? waitingOf(inter, author.name) : [];
  const s = useSend(authors, author, name, scope, isNew);
  const [words, setWords] = useState("");
  const log = useRef(null);
  const n = talk ? talk.messages.length : 0;
  useEffect(() => { const el = log.current; if (el) el.scrollTop = el.scrollHeight; }, [n, cards.length, dock]);
  const last = talk && [...talk.messages].reverse().find((m) => m.role === "assistant");
  const state = !author ? "Not running" : cards.length ? WAITING : node ? doing(node) : "Starting";
  const go = () => { if (words.trim() && !s.busy) s.send(words, () => setWords("")); };
  return html`<aside class="oe-author" aria-label="Workflow author">
    <div class="oe-who"><${Face} node=${{ ...AUTHOR, live: cards.length ? "waits" : node ? node.live : "ended" }} />
      <div><b>Workflow author</b><p class="oe-doing">${state}${author && html` · <a href=${sessionHref(author.name)}>Open its conversation</a>`}</p>
        <p class="oe-latest">${count ? `${count.n} to keep or undo.` : last ? last.text : state}</p></div>
      ${save}
      <button class="oe-dockbtn" type="button" aria-expanded=${dock ? "true" : "false"} aria-label=${dock ? "Fold the Workflow author" : "Show the Workflow author"} onClick=${() => setDock(!dock)}>${dock ? "▾" : "▴"}</button></div>
    <div class="oe-authorbody">
      ${count && html`<div class="oe-count" role="status"><b>${count.words}</b><button class="oe-btn" type="button" onClick=${count.show}>Show them</button><button class="oe-btn" type="button" onClick=${count.undoAll}>Undo all</button><button class="oe-btn" type="button" onClick=${count.keepAll}>Keep all</button></div>`}
      <div class="ow-log oe-log" role="log" aria-label="Conversation with the Workflow author" ref=${log}>
        ${!author && html`<p class="ow-m">No Workflow author is working on ${name}. What you write below starts one with your words.</p>`}
        ${author && !talk && !error && html`<p class="ow-soft">Loading…</p>`}
        ${talk && !talk.messages.length && html`<p class="ow-soft">It has said nothing yet.</p>`}
        ${talk && html`<${Log} messages=${talk.messages} cut=${talk.cut} />`}
        ${author && error && html`<p class="fr-err" role="alert">The conversation can’t be read: ${error}. <a href=${sessionHref(author.name)}>Open the session</a></p>`}
        ${cards.map((c) => html`<${Held} key=${c.id} item=${c} />`)}</div>
      <div class="oe-now">
        <div aria-live="polite">
          ${offer && html`<div class="oe-notice"><span>${offer.text}</span>${offer.go && html`<div class="oe-sugg"><button type="button" onClick=${offer.go}>${offer.label}</button></div>`}</div>`}
          ${notices.map((x) => html`<div class="oe-notice" key=${x.text}><span>${x.text}</span>${x.go && html`<div class="oe-sugg"><button type="button" onClick=${x.go}>${x.label}</button></div>`}</div>`)}</div>
        <div class="oe-looking"><h2>Looking at <b>${here.name}</b>${here.drop && html`<button class="oe-link" type="button" onClick=${here.drop}>Whole workflow</button>`}</h2>
          <p>${here.text}</p>
          <div class="oe-sugg">${here.suggestions.map((g) => html`<button type="button" key=${g.label} onClick=${g.go}>${g.label}</button>`)}</div></div></div></div>
    <form class="oe-compose" onSubmit=${(e) => { e.preventDefault(); go(); }}>
      <textarea class="oe-input" rows="2" aria-label="Message the Workflow author" maxlength=${MAX} placeholder=${author ? "Say what to change" : "Say what should change"} value=${words} onInput=${(e) => { setWords(e.target.value); s.clear(); }}
        onKeyDown=${(e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); go(); } }}></textarea>
      <button class="ow-btn" data-main="true" type="submit" disabled=${!words.trim() || s.busy}>${s.busy ? "Sending…" : "Ask"}</button></form>
    ${(s.note || s.error || (dirty && words)) && html`<p class="fr-writenote" role="status">${s.error || s.note || (isNew ? "The author can’t see your edits here until you create the workflow." : "The author reads the saved version. Your unsaved edits aren’t part of it.")}</p>`}
  </aside>`;
}
