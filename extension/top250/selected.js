"use strict";

// This is the only tab query. It deliberately cannot enumerate non-selected tabs.
const movieSite = "https://movie.douban.com/*";
function detailID(url) {
  return /^https:\/\/movie\.douban\.com\/subject\/([1-9]\d{0,11})\/?(?:[?#].*)?$/.exec(url || "")?.[1];
}

function candidates(tabs, movies) {
  const known = new Map(movies.map(m => [m.id, m]));
  const unique = new Map();
  const stats = {reused: 0, duplicates: 0, unavailable: 0, outside: 0};
  for (const tab of tabs) {
    if (!tab.highlighted || !Number.isInteger(tab.id)) continue;
    const key = detailID(tab.url);
    if (!key || !known.has(key)) {
      stats.outside++;
      continue;
    }
    if (tab.discarded || tab.frozen || tab.pendingUrl || tab.status !== "complete") {
      stats.unavailable++;
      continue;
    }
    if (unique.has(key)) {
      stats.duplicates++;
      continue;
    }
    unique.set(key, tab);
    if (known.get(key).ready) stats.reused++;
  }
  return {targets: [...unique].filter(([key]) => !known.get(key).ready), stats};
}

async function collectSelected(windowId, inspectOnly = false) {
  if (!Number.isInteger(windowId) || windowId < 0) return {ok: false, error: "no_window"};
  if (!await chrome.permissions.contains({origins: [movieSite]})) return {ok: false, error: "permission"};
  const query = () => chrome.tabs.query({windowId, highlighted: true, url: "https://movie.douban.com/subject/*"});
  const selection = await query();
  const plan = await forward({op: "plan"});
  if (!plan.ok) return plan;
  const {targets, stats} = candidates(selection, plan.movies);
  const pages = [], failed = [], checks = [];
  for (const [key, tab] of targets) {
    // Recheck the selection and page before injection. Never activate, restore or reload any tab.
    const current = (await query()).find(t => t.id === tab.id && t.highlighted);
    if (!current || current.status !== "complete" || current.discarded || current.frozen
        || current.pendingUrl || detailID(current.url) !== key) {
      failed.push({id: key, error: "changed"});
      continue;
    }
    try {
      const [frame] = await chrome.scripting.executeScript({
        target: {tabId: tab.id, frameIds: [0]}, world: "ISOLATED",
        func: readSelectedMovie, args: [key, inspectOnly]
      });
      const result = frame?.result;
      if (inspectOnly && result?.check) checks.push({id: key, ...result.check});
      else if (!inspectOnly && result?.page?.external_id === key) pages.push(result.page);
      else failed.push({id: key, error: result?.error || "unreadable", reason: result?.reason});
    } catch {
      failed.push({id: key, error: "unreadable"});
    }
  }
  // Nothing from the inspected page leaves the extension in diagnostic mode.
  if (inspectOnly) return {...plan, checks, stats, errors: failed, selected: selection.length};
  const saved = pages.length
    ? await forward({op: "details", snapshot: plan.snapshot, pages})
    : {...plan, accepted: [], errors: [], skipped: 0};
  if (!saved.ok) return saved;
  return {...saved, stats, errors: failed.concat(saved.errors), selected: selection.length};
}
