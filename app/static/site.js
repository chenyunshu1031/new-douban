"use strict";

// The server rendered the confirmation. Refreshing this page should not repeat it.
if (document.querySelector(".saved")) {
  const current = new URL(location.href);
  current.searchParams.delete("saved");
  history.replaceState(history.state, "", current);
}
// A back/forward cache entry can predate a logout, an unfollow or a deletion.
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});

for (const button of document.querySelectorAll(".eye")) {
  const input = document.getElementById(button.getAttribute("aria-controls"));
  button.hidden = false;
  button.addEventListener("click", () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute("aria-label", (show ? "隐藏" : "显示") + button.dataset.title);
  });
}

const confirmation = document.getElementById("confirm");
if (confirmation) {
  const first = document.getElementById("password");
  const compare = () => confirmation.setCustomValidity(
    confirmation.value && confirmation.value !== first.value ? "两次密码不一致，请重新确认。" : "");
  first.addEventListener("input", compare);
  confirmation.addEventListener("input", compare);
}

// With scripts disabled all tags remain available as ordinary GET links.
const filters = document.querySelector(".filters");
if (filters) {
  const more = filters.querySelector(".more");
  const tags = [...filters.querySelectorAll("a")];
  let expanded = false;
  function arrangeTags() {
    // Keep the selection visible and fit the expander into the last allowed line.
    tags.forEach(tag => { tag.hidden = false; });
    more.hidden = true;
    const maxRows = filters.clientWidth < 590 ? 2 : 1;
    const rowHeight = tags[0].offsetHeight + parseFloat(getComputedStyle(filters).rowGap);
    const bottom = tags[0].offsetTop + maxRows * rowHeight;
    if (tags.at(-1).offsetTop < bottom) {
      expanded = false;
      return;
    }
    more.hidden = false;
    more.setAttribute("aria-expanded", String(expanded));
    more.textContent = expanded ? "收起" : "更多";
    if (expanded) return;
    for (let i = tags.length - 1; i > 0 && more.offsetTop >= bottom; i--) {
      if (!tags[i].hasAttribute("aria-current")) tags[i].hidden = true;
    }
  }
  more.addEventListener("click", () => {
    expanded = !expanded;
    arrangeTags();
  });
  arrangeTags();
  window.addEventListener("resize", arrangeTags);
}

// Count Unicode code points as PostgreSQL char_length does, including non-BMP characters.
document.addEventListener("input", event => {
  const box = event.target;
  if (!box.matches(".editor-form textarea")) return;
  const count = [...box.value].length;
  box.form.querySelector(".length").textContent = count;
  box.setCustomValidity(count > Number(box.dataset.limit) ? "短评最多 4000 个字符。" :
    box.value.trim() ? "" : "请填写短评内容。");
});

document.addEventListener("click", event => {
  if (event.target.closest(".mine")) {
    const editor = document.querySelector(".my-movie .review-editor");
    if (editor) {
      editor.open = true;
      editor.querySelector("textarea").focus({preventScroll:true});
    }
  }
});

// Normal HTML forms also work without JavaScript. Refresh from the server after a write
// so the histogram and feedback never depend on client-side estimates.
document.addEventListener("submit", async event => {
  const form = event.target;
  const panel = form.closest(".my-movie");
  if (!panel || !form.closest(".activity") || !event.submitter || !window.fetch) return;
  event.preventDefault();
  if (panel.hasAttribute("aria-busy")) return;
  const body = new URLSearchParams(new FormData(form, event.submitter));
  const op = body.get("op");
  const editing = ["review", "edit", "erase"].includes(op);
  const link = form.action;
  panel.setAttribute("aria-busy", "true");
  try {
    const result = await fetch(link, {method:"POST", body});
    const next = new URL(result.url);
    if (next.pathname === "/login") {
      window.location.assign(next);
      return;
    }
    const doc = new DOMParser().parseFromString(await result.text(), "text/html");
    if (!result.ok) {
      showFailure(doc.querySelector('[role="alert"]')?.textContent);
      return;
    }
    const updated = doc.querySelector(".my-movie");
    if (!updated?.querySelector(".activity") || !doc.querySelector(".distribution")) {
      window.location.assign(next);
      return;
    }
    const draft = panel.querySelector(".review-editor[open]");
    if (draft && !editing) updated.querySelector(".review-editor").replaceWith(draft);
    const collectionDraft = panel.querySelector(".save-movie[open]");
    if (collectionDraft) updated.querySelector(".save-movie")?.replaceWith(collectionDraft);
    document.querySelector(".scores").replaceWith(doc.querySelector(".scores"));
    document.querySelector("#local-reviews").replaceWith(doc.querySelector("#local-reviews"));
    panel.replaceChildren(...updated.childNodes);
    const group = ["status","clear"].includes(op) ? ".status-choices" : ".star-choices";
    const focus = editing ? panel.querySelector(".review-editor > summary")
      : panel.querySelector(group + ' button[aria-pressed="true"]') || panel.querySelector(group + " button");
    focus.focus({preventScroll:true});
    next.searchParams.delete("saved");
    history.replaceState(null, "", next);
  } catch {
    showFailure();
  } finally {
    panel.removeAttribute("aria-busy");
  }
  function showFailure(message) {
    panel.querySelector(".saved, .error")?.remove();
    const warning = document.createElement("p");
    warning.className = "note error";
    warning.setAttribute("role", "alert");
    warning.textContent = message || "暂时无法确认结果，请刷新后检查。";
    panel.prepend(warning);
  }
});
