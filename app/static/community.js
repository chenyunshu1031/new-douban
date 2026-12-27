"use strict";

// Native submission retains the clicked button's name and value and also works without JS.
document.addEventListener("submit", event => {
  const form = event.target;
  if (!form.matches(".social-form,.follow-form,.item-tools > form")) return;
  if (form.hasAttribute("aria-busy")) event.preventDefault();
  else form.setAttribute("aria-busy", "true");
});

// Refresh from PostgreSQL, never add one to a cached count. Only local reviews have these nodes.
let changes = 0;
let polling = false;
function displayReactions(result, requested) {
  for (const row of document.querySelectorAll(".reaction[data-review]")) {
    const id = row.dataset.review;
    if (!requested.includes(id)) continue;
    const current = result[id];
    const button = row.querySelector("button");
    if (!current) {
      // Another session removed this review. A reload also updates the review pagination.
      if (button) button.disabled = true;
      row.querySelector(".like-label").textContent = "短评已删除";
      row.querySelector(".like-count").textContent = "";
      continue;
    }
    const count = row.querySelector(".like-count");
    if (count.textContent !== String(current.total)) count.textContent = current.total;
    if (!button) continue;
    button.value = current.liked ? "unlike" : "like";
    button.title = current.liked ? "取消点赞" : "点赞";
    button.setAttribute("aria-pressed", String(current.liked));
    button.querySelector(".like-label").textContent = current.liked ? "已赞" : "点赞";
  }
}

async function refreshReactions() {
  if (document.hidden || polling || document.querySelector(".like-form[aria-busy]")) return;
  const ids = [...new Set(Array.from(document.querySelectorAll(".reaction[data-review]"),
    el => el.dataset.review))];
  if (!ids.length) return;
  const version = changes;
  polling = true;
  try {
    while (ids.length && version === changes && !document.hidden) {
      const group = ids.splice(0, 50);
      const query = new URLSearchParams(group.map(id => ["id", id]));
      const response = await fetch("/reviews/likes?" + query);
      if (!response.ok) return;
      const result = await response.json();
      if (version === changes) displayReactions(result, group);
    }
  } catch {
    // Keep the last confirmed values until the connection is available again.
  } finally {
    polling = false;
  }
}
if (document.querySelector(".reaction, #local-reviews")) {
  setInterval(refreshReactions, 5000);
  document.addEventListener("visibilitychange", refreshReactions);
}
document.addEventListener("submit", async event => {
  const form = event.target;
  if (!form.matches(".like-form") || !window.fetch || !event.submitter) return;
  event.preventDefault();
  if (form.hasAttribute("aria-busy")) return;
  const id = form.closest(".reaction").dataset.review;
  const data = new URLSearchParams(new FormData(form, event.submitter));
  form.setAttribute("aria-busy", "true");
  form.querySelector('[role="alert"]')?.remove();
  changes++;
  try {
    const response = await fetch(form.action, {method:"POST", body:data, headers:{Accept:"application/json"}});
    if (response.redirected && new URL(response.url).pathname === "/login") {
      location.assign(response.url);
      return;
    }
    if (!response.ok) throw Error("rejected");
    displayReactions(await response.json(), [id]);
  } catch {
    const message = document.createElement("span");
    message.setAttribute("role","alert");
    message.textContent = "未能确认操作，已请求最新点赞数。";
    form.append(message);
  } finally {
    form.removeAttribute("aria-busy");
    if (form.querySelector('[role="alert"]')) refreshReactions();
  }
});
document.addEventListener("input", event => {
  const field = event.target;
  if (!field.matches(".social-form [data-max]")) return;
  const n = Number(field.dataset.max);
  field.setCustomValidity([...field.value.trim()].length > n ? "最多 " + n + " 个字符。" :
    field.required && !field.value.trim() ? "请输入有效内容。" : "");
});
