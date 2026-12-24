// SPDX-License-Identifier: GPL-2.0-or-later
// Work (spec 014): the organization at a glance, its pieces of work with who is on them, one piece, one session's conversation.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { count, hash, launch, post, useAct, useLoad, api, Md, SessionView, MachinePanel, useConfirm, TerminalView, ScreenDialog, askWhy, needsYou, STEWARD } from "../app.js";
import { Face, WAITING, doing, forWords, liveOf, pieceHref, sessionHref, titleOf, waitingOf, whoOf } from "./frame.js";
import { askedOf } from "./ask.js";
import { eventWords } from "./flowdef.js";

const FROM = { from: { view: "Overview" } };
export const itemHref = (i) => hash("work", { tab: i.kind === "pr" ? "prs" : "issues", at: i.repo, item: i.number });

// What a trigger started says so (spec 012 FR-119).
export const byTrigger = (node) => { const o = node.origin; return o && o.kind === "trigger" ? (o.event === "agent" ? `started because ${node.started_by && node.started_by !== "you" ? node.started_by : "an agent"} asked` : `started by itself: ${eventWords(o.event)}`) : ""; };

// How an issue or pull request stands: a tone and the words that say the same.
export function standing(i) {
  if (i.kind === "issue") return i.state === "closed" ? ["pass", "Closed"] : ["soft", "Open"];
  if (i.state === "merged") return ["pass", "Merged"];
  if (i.state === "closed") return ["soft", "Closed"];
  if (i.conflicts) return ["back", "Conflicts"];
  if (i.checks === "failing") return ["fail", "Checks fail"];
  if (i.review === "CHANGES_REQUESTED") return ["back", "Changes asked for"];
  if (i.ready) return ["pass", "Ready to merge"];
  if (i.checks === "pending") return ["run", "Checks run"];
  if (i.draft || i.state === "draft") return ["soft", "Draft"];
  return ["soft", i.review === "REVIEW_REQUIRED" ? "Needs a review" : "Open"];
}
// The one that started the others first, each with its own under it.
function lead(names, nodes) {
  const team = names.map((n) => nodes[n]).filter(Boolean), out = [];
  const put = (n) => { if (!out.includes(n)) { out.push(n); team.filter((k) => k.parent === n.name).forEach(put); } };
  team.filter((n) => !names.includes(n.parent)).forEach(put);
  team.forEach(put);
  return out;
}
const Tag = ({ item }) => { const [tone, words] = standing(item); return html`<span class="ow-tag" data-tone=${tone}>${words}</span>`; };

const GROUPS = [["ready", "Ready to merge", 3], ["worked", "Being worked on", 1], ["nobody", "Nobody is on it", 2]];

function Piece({ p, nodes, inter }) {
  const team = lead(p.sessions, nodes);
  const covers = p.items.slice(0, 1).map((i) => ({ kind: i.kind, repo: i.repo, number: i.number }));
  return html`<article class="ow-w">
    <div><h3><a href=${pieceHref(p.id)}>${p.title || p.id}</a></h3>
      <ul class="ow-refs">${p.items.map((i) => html`<li key=${i.ref}><a class="ow-mono ow-ref" href=${itemHref(i)}>${i.ref}</a><${Tag} item=${i} /></li>`)}
        ${p.goals.map((g) => html`<li class="ow-soft">Part of <a href=${hash("roadmap", { goal: g })}>${g}</a></li>`)}</ul></div>
    <div class="ow-team">
      ${team.map((n) => html`<a key=${n.name} class=${p.sessions.includes(n.parent) ? "ow-under" : ""} href=${sessionHref(n.name)}><${Face} node=${waitingOf(inter, n.name).length ? { ...n, cards: 1 } : n} /><span><b>${whoOf(n)}</b> · ${waitingOf(inter, n.name).length ? WAITING : doing(n)}</span></a>`)}
      ${!team.length && html`<button class="ow-btn" style="align-self: start" onClick=${() => launch({ covers, ...FROM })}>Start a session</button>`}</div>
  </article>`;
}

// The devices as lines under the repository map (007 FR-003): in words from their own reports, never a bare free or held.
function DeviceLines() {
  const { data, error, reload } = useLoad(() => api("device"), [], 15000);
  const [screen, setScreen] = useState(null);
  const [note, setNote] = useState({});
  const act = useAct(reload);
  if (error) return html`<div class="ow-dev"><p><span>Devices can't be read: ${error}</span></p></div>`;
  return html`${((data && data.devices) || []).filter((d) => d.device).map((d) => {
    const why = askWhy(d), id = `dev-why-${d.device}`;
    return html`<div class="ow-dev" key=${d.device}><p><a class="ow-name" style="display: inline-flex; align-items: center" href="#/device">${d.device}</a><span>${note[d.device] || `${d.lines[0] || "Never asked"}.`}</span>${why && html`<span class="ow-soft" id=${id}>${why}</span>`}</p>
      <div><button class="ow-btn" data-plain="true" disabled=${act.busy || !!why} aria-describedby=${why ? id : null} onClick=${() => act.run(async () => { const r = await post("device/refresh", { device: d.device }); setNote({ ...note, [d.device]: r.words }); })}>${act.busy ? "Asking…" : "Ask it now"}</button>
        <button class="ow-btn" data-plain="true" disabled=${!!why} aria-describedby=${why ? id : null} onClick=${() => setScreen(d.device)}>Show its screen</button>
        <a class="ow-btn" data-plain="true" href="#/device">Lend it</a></div>
      ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}</div>`;
  })}
  ${screen && html`<div class="hub-old"><${ScreenDialog} device=${screen} onClose=${() => setScreen(null)} /></div>`}`;
}

const LOOSE = 30;
export function WorkHome({ home, error, inter }) {
  const [repo, setRepo] = useState(null);
  const [find, setFind] = useState("");
  const [more, setMore] = useState(LOOSE);
  if (!home) return html`<div class="ow"><main class="ow-main"><h1>Work</h1>${error ? html`<p class="fr-err" role="alert">${error}</p>` : html`<p class="ow-soft">Loading…</p>`}</main></div>`;
  const nodes = home.tree.nodes || {}, words = find.trim().toLowerCase();
  const inRepo = (p) => p.items.some((i) => i.repo === repo) || p.sessions.some((n) => ((nodes[n] || {}).items || []).some((i) => i.repo === repo));
  const says = (p) => [p.title, p.id, ...p.items.flatMap((i) => [i.ref, i.title, i.branch || ""]), ...p.sessions.flatMap((n) => [n, nodes[n] ? `${whoOf(nodes[n])} ${titleOf(nodes[n])}` : ""])].join(" ").toLowerCase();
  const pieces = home.pieces.filter((p) => (!repo || inRepo(p)) && (!words || says(p).includes(words)));
  const loose = home.loose.filter((i) => (!repo || i.repo === repo) && (!words || `${i.ref} ${i.title}`.toLowerCase().includes(words)));
  const layers = [...new Set(home.repos.map((r) => r.title))].map((name) => ({ name, repos: home.repos.filter((r) => r.title === name) }));
  const busy = (name) => home.pieces.reduce((n, p) => n + p.sessions.filter((s) => nodes[s] && ["working", "waits"].includes(liveOf(nodes[s])) && ((nodes[s].items || []).some((i) => i.repo === name) || p.items.some((i) => i.repo === name))).length, 0);
  const on = Object.values(nodes).filter((n) => n.persona && !n.steward && ["working", "waits"].includes(liveOf(n))).length;
  const total = home.repos.reduce((t, r) => [t[0] + r.issues, t[1] + r.prs], [0, 0]);
  const steward = (text) => { try { sessionStorage.setItem("steward-draft", text); } catch { /* it only helps */ } location.hash = "#/steward"; };
  return html`<div class="ow"><main class="ow-main">
    <div class="ow-head"><div><h1>Work</h1><p class="ow-soft">${count(total[0], "open issue")} and ${count(total[1], "pull request")} in ${count(home.repos.length, "repository").replace("repositorys", "repositories")}. ${on ? `${count(on, "session")} on them.` : "No session is on them."}</p></div>
      <input class="ow-find" type="search" aria-label="Find work, an issue, a repository or a session" placeholder="Find" value=${find} onInput=${(e) => setFind(e.target.value)} /></div>
    <section class="ow-org" aria-label="Repositories">${layers.map((l) => html`<div key=${l.name}><h2>${l.name === "Unplaced" ? "In no layer yet" : l.name}</h2>${l.repos.map((r) => {
      const n = busy(r.name), counts = [r.issues ? count(r.issues, "issue") : "", r.prs ? count(r.prs, "PR") : ""].filter(Boolean);
      return html`<button class="ow-r" key=${r.name} data-quiet=${counts.length || n ? "false" : "true"} aria-pressed=${repo === r.name ? "true" : "false"} onClick=${() => setRepo(repo === r.name ? null : r.name)}><span>${r.name}</span><em class="ow-count" data-both=${counts.length > 1 ? "true" : "false"}>${counts.join(", ")}</em>${r.ci === "failing" && html`<em class="ow-tag" data-tone="fail">fails</em>`}${n > 0 ? html`<em data-live="working">${n} on it</em>` : null}</button>`;
    })}</div>`)}<${DeviceLines} /></section>
    ${(repo || words) && html`<p role="status">${count(pieces.length, "piece")} of work and ${loose.length} not linked${repo ? ` in ${repo}` : ""}${words ? ` with “${find.trim()}”` : ""}. <button class="ow-back" onClick=${() => { setRepo(null); setFind(""); }}>Show everything</button>${repo && html` <a href=${hash("work", { tab: "issues", repo })}>Open the lists of ${repo}</a>`}</p>`}
    ${GROUPS.map(([key, name, rank]) => { const rows = pieces.filter((p) => p.group === key); return rows.length > 0 && html`<section class="ow-group" key=${key} data-rank=${rank}><h2>${name}</h2>${rows.map((p) => html`<${Piece} key=${p.id} p=${p} nodes=${nodes} inter=${inter} />`)}</section>`; })}
    ${!home.pieces.length && html`<section class="ow-group"><h2>Nothing is under way</h2><div class="ow-w"><p>Pick something below and start a session on it, or <button class="ow-back" onClick=${() => steward("What should we start with?")}>ask the Steward what to start with</button>.</p></div></section>`}
    ${home.bumps.length > 0 && !repo && !words && html`<details class="ow-loose"><summary>Dependency updates · ${home.bumps.length}</summary><p class="ow-soft">The same update in several repositories is one decision.</p>
      <ul>${home.bumps.map((b) => html`<li key=${b.bump}><span>${count(b.items.length, "pull request")}</span><span>${b.bump}</span><a href=${hash("work", { tab: "prs", q: b.bump.split(" to ")[0] })}>Open</a></li>`)}</ul></details>`}
    ${loose.length > 0 && html`<details class="ow-loose" open=${!!(repo || words)}><summary>Not part of any work yet · ${words || repo ? loose.length : home.loose_total}</summary>
      <p class="ow-soft">Open issues and pull requests that nothing links together. <button class="ow-back" onClick=${() => steward("Sort the open issues and pull requests that aren't part of any work yet.")}>Ask the Steward to sort them</button></p>
      <ul>${loose.slice(0, more).map((i) => html`<li key=${i.ref}><a class="ow-mono ow-ref" href=${itemHref(i)}>${i.ref}</a><span>${i.title}</span><${Tag} item=${i} /></li>`)}</ul>
      ${loose.length > more && html`<button class="ow-back" style="min-height: 44px" onClick=${() => setMore(more + LOOSE)}>Show ${Math.min(LOOSE, loose.length - more)} more</button>`}</details>`}
  </main></div>`;
}

// --- a session's conversation ----------------------------------------------------------------------------------------------
const MODE = "hub-chat-mode";
const readMode = () => { try { return localStorage.getItem(MODE) === "terminal" ? "terminal" : "chat"; } catch { return "chat"; } };
const TALK_EVERY = 2500;

// What was said, read again every few seconds: an unchanged conversation answers with nothing but "same".
export function useTalk(name, off) {
  const [said, setRead] = useState({});
  const [again, setAgain] = useState(0);
  const set = (change) => setRead((r) => ({ ...(r.name === name ? r : {}), name, ...change }));
  useEffect(() => {
    if (off) return undefined;
    let live = true, stamp = null, timer = null;
    const read = async () => {
      if (!document.hidden) {
        try {
          const r = await post("agents/talk", { name, since: stamp });
          if (!live) return;
          if (!r.same) stamp = r.stamp;
          set({ error: null, ...(r.same ? {} : { talk: r }) });
        } catch (e) { if (live) set({ error: e.message }); }
      }
      if (live) timer = setTimeout(read, TALK_EVERY);
    };
    read();
    return () => { live = false; clearTimeout(timer); };
  }, [name, off, again]);
  const mine = !!name && said.name === name; // never what another session said
  return { talk: (mine && said.talk) || null, error: (mine && said.error) || null, reload: () => setAgain((n) => n + 1) };
}

export function toolWords(lines) {
  const kinds = [["edit", "write", "edited", "file"], ["read", "grep", "read", "file"], ["bash", "bash", "ran", "command"]];
  const parts = kinds.map(([a, b, verb, noun]) => { const n = lines.filter((l) => [a, b].includes(l.split(":")[0].toLowerCase())).length; return n ? `${verb} ${count(n, noun)}` : null; }).filter(Boolean);
  const others = lines.filter((l) => !kinds.some(([a, b]) => [a, b].includes(l.split(":")[0].toLowerCase()))).length;
  const text = [...parts, ...(others ? [`used ${count(others, parts.length ? "other tool" : "tool")}`] : [])].join(", ");
  return text[0].toUpperCase() + text.slice(1);
}

export function Log({ messages, cut }) {
  return html`${cut > 0 && html`<p class="ow-small ow-soft">${count(cut, "earlier message")} left out. The terminal has them.</p>`}
    ${messages.map((m, i) => (m.role === "tools" ? html`<details class="ow-tools" key=${i}><summary>${toolWords(m.lines)}</summary><ul>${m.lines.map((l) => html`<li>${l}</li>`)}</ul></details>`
      : m.by ? html`<details class="ow-tools" key=${i}><summary>From ${m.by}</summary><ul style="white-space: pre-wrap">${m.text}</ul></details>`
      : m.role === "user" && i === 0 && !cut && m.text.length > 280 ? html`<details class="ow-tools" key=${i}><summary>What it was started with</summary><ul style="white-space: pre-wrap">${m.text}</ul></details>`
      : m.role === "user" ? html`<div class="ow-m" key=${i} data-from="you">${m.text}</div>` : html`<div class="ow-m" key=${i}><${Md} text=${m.text} /></div>`))}`;
}

// What waits, said where it was asked. It is answered in Needs you, like everything else.
export const Held = ({ item }) => html`<p class="ow-held"><span>${WAITING}: ${askedOf(item)}</span><button class="ow-back" onClick=${() => needsYou({ id: item.id })}>Answer</button></p>`;

const MAX_MESSAGE = 4000;
const TYPED = new Map(); // by session: a question takes the field away until it is answered, not your words
export function Write({ name, where = "Sessions", hint = "Message", off, first = "", after }) {
  const [text, setTextState] = useState(first || TYPED.get(name) || "");
  const setText = (t) => { TYPED.set(name, t); setTextState(t); };
  const [note, setNote] = useState("");
  const act = useAct();
  const send = () => { if (text.trim() && !act.busy) act.run(async () => {
    const r = await post("agents/say", { name, text, where });
    setText(""); setNote(r.sent ? "" : `Queued, ${r.queued} waiting. It goes when this turn ends.`);
    if (after) after();
  }); };
  return html`<form class="ow-write" onSubmit=${(e) => { e.preventDefault(); send(); }}>
      <textarea rows=${Math.min(8, text.split("\n").length)} aria-label=${`Message to ${name}`} placeholder=${off || hint} disabled=${!!off} maxlength=${MAX_MESSAGE} value=${text} onInput=${(e) => { setText(e.target.value); setNote(""); }}
        onKeyDown=${(e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } }}></textarea>
      <button class="ow-btn" type="submit" disabled=${!!off || !text.trim() || act.busy}>${act.busy ? "Sending…" : "Send"}</button></form>
    ${(note || act.error || text.length > MAX_MESSAGE - 400) && html`<p class="fr-writenote" role="status">${act.error || note || `${text.length} of ${MAX_MESSAGE} characters`}</p>`}`;
}

// extra: what a session has beyond the others, under its head. terminal: drawn instead of the session's own view.
export function Chat({ node, session, inter, asks, reload, extra, terminal, where = "Sessions", first, hint }) {
  const [mode, setModeState] = useState(node.persona ? readMode() : "terminal");
  const setMode = (m) => { setModeState(m); try { localStorage.setItem(MODE, m); } catch { /* it only helps */ } };
  const cards = waitingOf(inter, node.name), chat = mode === "chat";
  const { talk, error, reload: again } = useTalk(node.name, !chat || !node.persona);
  // the end stays in view while you are at it; scrolled up, nothing moves
  const end = useRef(null), stick = useRef(true);
  useEffect(() => {
    const on = () => { stick.current = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 120; };
    window.addEventListener("scroll", on, { passive: true });
    return () => window.removeEventListener("scroll", on);
  }, []);
  const n = talk ? talk.messages.length : 0;
  useEffect(() => { if (chat && stick.current && n) window.scrollTo(0, document.documentElement.scrollHeight); }, [talk, chat, cards.length]);
  const refs = (node.items || []).filter((i) => i.number).map((i) => `${i.repo}#${i.number}`);
  const ended = node.live === "ended" || node.live === "stopped";
  // the Steward's page has its own controls, and a plain terminal ends in its own view
  const own = Boolean(node.persona) && node.name !== STEWARD;
  const [confirm, dialog] = useConfirm(), stopping = useAct(reload), [flow, setFlow] = useState(false);
  const stop = () => confirm({ title: "Stop this session?", danger: true, label: "Stop session", text: `Stops ${titleOf(node)} (${node.name}) and everything running in its terminal. Its conversation can be resumed later.` },
    () => stopping.run(() => api(`shells/${encodeURIComponent(node.name)}`, { method: "DELETE" })));
  return html`${dialog}<section class="ow-chat" aria-label=${`${whoOf(node)}, ${titleOf(node)}`}>
    <div class="ow-chathead"><${Face} node=${cards.length ? { ...node, cards: 1 } : node} />
      <div><h2>${whoOf(node)}</h2><p class="ow-small ow-soft">${[...refs, cards.length ? WAITING : doing(node), forWords(node.seconds)].join(" · ")}${byTrigger(node) && html` · <a href=${hash(`workflows/${encodeURIComponent(node.origin.workflow)}`)}>${byTrigger(node)}</a>`}</p></div>
      ${node.persona && html`<div class="ow-seg" role="group" aria-label="Show as"><button aria-pressed=${chat ? "true" : "false"} onClick=${() => setMode("chat")}>Chat</button><button aria-pressed=${chat ? "false" : "true"} onClick=${() => setMode("terminal")}>Terminal</button></div>`}
      ${own && html`<div class="ow-chatdo">${node.machine && html`<button class="ow-btn" data-plain="true" aria-expanded=${flow ? "true" : "false"} onClick=${() => setFlow(!flow)}>${flow ? "Hide the workflow" : "Show the workflow"}</button>`}
        ${!ended && html`<button class="ow-btn" data-plain="true" disabled=${stopping.busy} onClick=${stop}>${stopping.busy ? "Stopping…" : "Stop…"}</button>`}</div>`}</div>
    ${stopping.error && html`<p class="fr-err" role="alert">${stopping.error}</p>`}
    ${own && flow && node.machine && html`<div class="hub-old ow-chatflow"><${MachinePanel} name=${node.name} onMoved=${reload} /></div>`}
    ${extra}
    ${chat ? html`<div class="ow-log">
        ${talk ? html`<${Log} messages=${talk.messages} cut=${talk.cut} />` : !error && html`<p class="ow-soft">Loading…</p>`}
        ${talk && !n && html`<p class="ow-soft">Nothing has been said yet.</p>`}
        ${error && html`<p class="fr-err" role="alert">The conversation can't be read: ${error}. <button class="ow-back" onClick=${() => setMode("terminal")}>Open the terminal</button></p>`}
        ${node.live === "working" && !cards.length && html`<p class="ow-small ow-soft" role="status">${doing(node)}…</p>`}
        ${cards.map((c) => html`<${Held} key=${c.id} item=${c} />`)}
        <div ref=${end}></div></div>
      ${html`<${Write} key=${node.name} name=${node.name} where=${where} first=${first} hint=${hint} off=${ended ? "It has ended. Open the terminal to resume it." : cards.some((c) => c.kind === "question") ? "Answer its question first" : null} after=${again} />`}`
    : html`<div class="hub-old">${terminal || session ? terminal || html`<${SessionView} key=${node.name} session=${session} mode="full" outer=${own} asks=${asks} onEnded=${reload} onGone=${reload} />`
        : html`<p>Its terminal isn't running. <a href=${hash("shells", { tab: "all", name: node.name })}>Open it under All sessions</a> to resume it.</p>`}</div>`}
  </section>`;
}

// The Steward: a conversation like any other once it runs. Before that, the way to start it.
const draft = () => { try { const d = sessionStorage.getItem("steward-draft") || ""; sessionStorage.removeItem("steward-draft"); return d; } catch { return ""; } };
export function StewardChat({ node, running, state, controls, terminal, inter, asks, reload }) {
  const [first] = useState(draft);
  if (!running || !node) {
    return html`<section class="ow-chat" aria-label="Steward"><div class="ow-chathead"><${Face} node=${{ persona: { id: STEWARD }, live: "ended" }} /><div><h2>Steward</h2><p class="ow-small ow-soft">${state ? state.state : "Loading…"}</p></div></div>
      ${controls}${first && html`<p class="ow-log">Start it first, then ask: “${first}”</p>`}<div class="hub-old">${state && terminal}</div></section>`;
  }
  return html`<${Chat} node=${node} inter=${inter} asks=${asks} reload=${reload} extra=${controls} terminal=${terminal} first=${first} hint="Ask about any open work" />`;
}

// --- one piece of work: what belongs to it, who is on it, the conversation ----------------------------------------------
// id: the piece's own, or the session it was opened by.
export function PiecePage({ id, name, home, error, inter, asks, reload }) {
  const [open, setOpen] = useState(false);
  if (!home) return html`<div class="ow"><main class="ow-main">${error ? html`<p class="fr-err" role="alert">${error}</p>` : html`<p class="ow-soft">Loading…</p>`}</main></div>`;
  const nodes = home.tree.nodes || {};
  const known = name ? home.pieces.find((p) => p.sessions.includes(name)) : home.pieces.find((p) => p.id === id || p.items.some((i) => i.ref === id));
  const current = name || (known && (known.asks[0] || known.lead));
  const node = nodes[current];
  if (!known && !node) return html`<div class="ow"><main class="ow-main"><a class="ow-back" href="#/overview">All work</a><h1>${name || id}</h1><p>${name ? "This session isn't in the list. It may have ended." : "Nothing open belongs to this any more."} <a href=${hash("shells", { tab: "history" })}>Look in ended sessions</a></p></main></div>`;
  const p = known || { title: titleOf(node), items: [], sessions: [current], goals: [] };
  const team = lead(p.sessions, nodes);
  const covers = p.items.slice(0, 1).map((i) => ({ kind: i.kind, repo: i.repo, number: i.number }));
  const on = (i) => team.filter((n) => (n.items || []).some((x) => x.repo === i.repo && x.number === i.number));
  const placed = new Set(p.items.flatMap((i) => on(i).map((n) => n.name)));
  const Row = (n) => html`<a class="ow-s" key=${n.name} href=${sessionHref(n.name)} aria-current=${n.name === current ? "true" : null}><${Face} node=${waitingOf(inter, n.name).length ? { ...n, cards: 1 } : n} /><span><b>${whoOf(n)}</b><span>${waitingOf(inter, n.name).length ? WAITING : doing(n)} · ${forWords(n.seconds)}</span></span></a>`;
  const rest = team.filter((n) => !placed.has(n.name));
  const session = asks.sessions.find((s) => s.name === current);
  return html`<div class="ow"><div class="ow-one">
    <section class="ow-conn" data-open=${open ? "true" : "false"} aria-label="What belongs to this work">
      <a class="ow-back" href="#/overview">All work</a><h1>${p.title || id}</h1>
      <button class="ow-back ow-only-phone" aria-expanded=${open ? "true" : "false"} onClick=${() => setOpen(!open)}>${[p.items.length ? count(p.items.length, "item") : "", team.length ? count(team.length, "session") : ""].filter(Boolean).join(", ") || "Nothing linked"}</button>
      <div class="ow-things">
        ${p.items.map((i) => html`<div class="ow-thing" key=${i.ref}><div><a class="ow-mono" href=${itemHref(i)}>${i.ref}</a><${Tag} item=${i} /></div><p>${i.title}</p>${on(i).map(Row)}</div>`)}
        ${rest.length > 0 && html`<div class="ow-thing"><div><b>${p.items.length ? "Also on this" : "Sessions"}</b></div>${rest.map(Row)}</div>`}
        ${p.goals.length > 0 && html`<div class="ow-thing"><p>Part of ${p.goals.map((g) => html`<a href=${hash("roadmap", { goal: g })}>${g}</a> `)}</p></div>`}
        <div class="ow-thing" style="display: flex; flex-direction: column">${covers.length > 0 && html`<button class="ow-back" style="min-height: 44px" onClick=${() => launch({ covers, ...FROM })}>${team.length ? "Start another session on this" : "Start a session"}</button>`}
          ${node && node.machine && node.machine.workflow && html`<a class="ow-back ow-small ow-soft" style="min-height: 44px" href=${hash(`workflows/${encodeURIComponent(node.machine.workflow)}`)}>Change how this kind of work runs</a>`}</div>
      </div></section>
    ${node ? html`<${Chat} key=${current} node=${node} session=${session} inter=${inter} asks=${asks} reload=${reload} />`
      : html`<section class="ow-main"><h2>Nobody is on this yet</h2><p>Say what should happen, and a session starts on it.</p><div><button class="ow-btn" data-main="true" onClick=${() => launch({ covers, ...FROM })}>Start a session</button></div></section>`}
  </div></div>`;
}
