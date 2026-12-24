// SPDX-License-Identifier: GPL-2.0-or-later
// What the retention rules mean for the worktrees at hand (spec 015): pure, so the page can show what a change would do
// before it is saved. The hub decides again, by the same rules, right before it removes anything.
export const DAY = 86400, FLOOR = 2; // nothing used in the last FLOOR days goes by itself
export const RULES = [ // [the item's state, its setting, in words, what it means]
  ["done", "done_days", "Pull request merged or closed", "after it was merged or closed"],
  ["pushed", "pushed_days", "On GitHub, no finished pull request", "after it was last used"],
  ["open", "open_days", "Pull request still open", "after it was last used"],
  ["work", "work_days", "Has work that is only here", "after it was last used. The work is saved first"],
  ["files", "files_days", "Has files too large to save", "after it was last used. The large files are lost, the rest is saved"],
  ["session", "session_days", "Ended sessions with no worktree", "after they ended. The conversation is deleted for good"]];
export const DAYS = [0, 1, 3, 7, 14, 30, 60, 90, 180, 365, null];
export const daysWords = (n) => (n === null ? "Never" : n === 0 ? "At once" : n === 1 ? "1 day" : `${n} days`);
export const gb = (n) => (n >= 9.995e11 ? `${+(n / 1e12).toFixed(1)} TB` : n >= 1e10 ? `${Math.round(n / 1e9)} GB` : n >= 9.95e8 ? `${+(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${Math.round(n / 1e6)} MB` : n > 0 ? `${Math.max(1, Math.round(n / 1e3))} KB` : "0");
export const GROUPS = [["now", "Goes next"], ["later", "Goes later"], ["look", "Yours to decide"], ["kept", "Kept"], ["inuse", "In use"]];
export const groupOf = (x) => (x.state === "inuse" ? "inuse" : x.kept ? "kept" : !x.due ? "look" : x.due.now ? "now" : "later");

// When an item goes by the rules, or null when no rule takes it. `by` is the rule: a state, or "size".
export function dueOf(item, policy, now) {
  if (item.kept || item.blocked || ["inuse", "kept", "unknown"].includes(item.state)) return null;
  if (item.where === "elsewhere" && !policy.elsewhere) return null;
  const rule = RULES.find(([state]) => state === item.state), days = rule && policy[rule[1]];
  if (!rule || days === null || days === undefined) return null;
  const finished = item.state === "done" ? Math.max(0, ...item.repos.map((r) => (r.pr && r.pr.at) || 0)) : 0;
  const ended = item.state === "session" ? Math.max(0, ...item.sessions.map((s) => s.ended || 0)) : 0;
  const at = Math.max((finished || ended || item.used) + days * DAY, item.used + FLOOR * DAY);
  return { at, by: item.state, now: at <= now };
}

// Every item with its `due`, the size limit counted in: over it, the longest unused that may go go first.
const ORDER = { done: 0, pushed: 0, open: 0, work: 1 };
export function planned(items, policy, now) {
  const rows = items.map((x) => ({ ...x, due: dueOf(x, policy, now) }));
  if (policy.max_gb) {
    let left = rows.reduce((a, x) => a + (x.due && x.due.now ? 0 : x.size), 0) - policy.max_gb * 1e9;
    for (const x of rows.filter((r) => r.due && !r.due.now && r.state in ORDER && policy[`${r.state}_days`] !== null && r.used + FLOOR * DAY <= now).sort((a, b) => ORDER[a.state] - ORDER[b.state] || a.used - b.used)) {
      if (left <= 0) break;
      x.due = { at: now, by: "size", now: true }; left -= x.size;
    }
  }
  return rows.map((x) => ({ ...x, group: groupOf(x) }));
}
export const sum = (rows) => rows.reduce((a, x) => a + x.size, 0);

// The size on each of the coming days if nothing new came: [[day, bytes]], day 0 being now, before anything goes.
export function forecast(rows, now, days = 30) {
  const total = sum(rows);
  return Array.from({ length: days + 1 }, (_, d) => [d, d === 0 ? total : total - sum(rows.filter((x) => x.due && x.due.at <= now + d * DAY))]);
}

export const AGES = [["2 days", 2, "in the last 2 days"], ["1 week", 7, "2 to 7 days ago"], ["2 weeks", 14, "1 to 2 weeks ago"], ["1 month", 30, "2 to 4 weeks ago"], ["2 months", 60, "1 to 2 months ago"], ["Older", Infinity, "more than 2 months ago"]];
export const ageOf = (x, now) => AGES.findIndex(([, d]) => now - x.used <= d * DAY);
export function byAge(rows, now) {
  return AGES.map(([label, , words], n) => { const in_ = rows.filter((x) => ageOf(x, now) === n); return { label, words, count: in_.length, goes: sum(in_.filter((x) => x.group === "now")), later: sum(in_.filter((x) => x.group === "later")), stays: sum(in_.filter((x) => !["now", "later"].includes(x.group))) }; });
}
// Round steps for an axis that ends at or above `max` bytes.
export function ticks(max) {
  const g = Math.max(max / 1e9, 0.001), p = 10 ** Math.floor(Math.log10(g / 3)), step = [1, 2, 5, 10].map((m) => m * p).find((s) => g / s <= 4) || 10 * p;
  return Array.from({ length: Math.ceil(g / step) + 1 }, (_, i) => Math.round(i * step * 1e6) / 1e6 * 1e9);
}
