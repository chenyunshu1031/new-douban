// Manifest V3 content script. Only the dedicated local synthetic list is in scope.
(() => {
  "use strict";
  const root = "http://localhost:8013/pj2-s3/";
  if (window !== top || location.href !== root || !chrome.runtime.id) return;
  const $ = id => document.getElementById(id);
  const start = $("start"), stop = $("stop"), frame = $("preview");
  if (!start || document.body.dataset.lab !== "pj2-s3-synthetic") return;
  const source = "pj2_synthetic_movie";
  const method = "extension_local";
  let controller;

  function status(state, title, message) {
    document.body.dataset.state = state;
    $("phase").textContent = title;
    $("message").textContent = message;
  }

  function discover() {
    const links = new Map();
    for (const anchor of $("movies").querySelectorAll("a[href]")) {
      let url;
      try { url = new URL(anchor.getAttribute("href"), root); } catch { continue; }
      if (url.origin !== location.origin || url.username || url.password) continue;
      const match = /^\/pj2-s3\/subject\/([1-9][0-9]{0,11})\/$/.exec(url.pathname);
      if (!match || links.has(match[1])) continue;
      if (links.size === 10) throw Error("超过本地测试上限，未发送请求。");
      // Rebuild only the allowlisted path. Never copy query parameters or fragments.
      links.set(match[1], {url: root + "subject/" + match[1] + "/", row: anchor.closest("li")});
    }
    if (!links.size) throw Error("未发现有效的本地电影链接。");
    return links;
  }

  async function request(url, options = {}) {
    const response = await fetch(url, {...options, credentials: "omit", cache: "no-store",
      mode: "same-origin", redirect: "manual", referrerPolicy: "no-referrer",
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])});
    if (response.type === "opaqueredirect" || response.redirected) throw Error("发现跳转，已停止，未继续访问。");
    if (response.status !== 200) throw Error("请求返回 HTTP " + response.status + "，未重试。");
    return response;
  }

  async function openDetail(url) {
    const res = await request(url);
    if (!/^text\/html\b/i.test(res.headers.get("Content-Type") || "")) throw Error("详情页类型不正确。");
    const html = await res.text();
    if (html.length > 100000) throw Error("详情页超过大小限制。");
    const doc = new DOMParser().parseFromString(html, "text/html");
    if (/验证|登录|访问异常|访问受限|captcha|access denied/i.test(doc.title) ||
        doc.querySelector('input[type=password], #captcha, [data-verification]')) {
      throw Error("遇到登录或安全验证，已停止。");
    }
    if (!doc.querySelector('article[data-synthetic=true]') ||
        doc.querySelector("script, base, form, object, iframe, embed, link, meta[http-equiv], [src]")) {
      throw Error("页面不符合本地合成样例格式。");
    }
    // Load the requested document once, in a private script-free preview. No tab access.
    $("empty").hidden = true;
    frame.hidden = false;
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error("详情预览加载超时。")), 4000);
      frame.onload = () => { clearTimeout(timer); resolve(); };
      frame.srcdoc = html;
    });
    controller.signal.throwIfAborted();
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(html));
    const sha = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
    return {doc: frame.contentDocument, sha};
  }

  function extract(doc, sha, id, url) {
    const field = (sel, key = "textContent") => {
      const el = doc.querySelector(sel);
      const val = key === "textContent" ? el?.textContent : el?.getAttribute(key);
      if (!val?.trim()) throw Error("详情字段缺失，未发送批次。");
      return val;
    };
    const texts = sel => Array.from(doc.querySelectorAll(sel), el => el.textContent);
    if (field("article", "data-subject") !== id) throw Error("页面编号与链接不匹配。");
    const votes = doc.querySelector('[property="v:votes"]')?.textContent;
    const reviews = [];
    for (const item of doc.querySelectorAll(".comment-item[data-cid]")) {
      const span = item.querySelector(".short");
      const body = span?.textContent.trim() || "";
      if (!/^[0-9]{1,20}$/.test(item.dataset.cid) || !body.startsWith("【合成】") ||
          span.querySelector("a") || /[@＠]|https?:\/\/|www\.|(?:\d[\s-]?){7}|微信|电话|\/people\//i.test(body)) continue;
      reviews.push({comment_key: item.dataset.cid, body});
      if (reviews.length === 2) break;
    }
    const title = field('[property="v:itemreviewed"]');
    const synopsis = field('[property="v:summary"]');
    const directors = texts('[rel="v:directedBy"]'), tags = texts('[property="v:genre"]');
    if (!title.startsWith("【合成】") || !synopsis.startsWith("【合成】") ||
        !directors.length || !tags.length || !reviews.length) throw Error("合成标记或必填字段缺失。");
    return {external_id: id, locator: "synthetic://pj2/movie/" + id, page_url: url,
      page_sha256: sha, observed_at: new Date().toISOString(), title, synopsis, directors, tags,
      release: field("time", "datetime"), duration: field("[data-duration]", "data-duration"),
      score: field('[property="v:average"]'), minimum: field(".score", "data-low"),
      maximum: field(".score", "data-high"), voters: votes == null ? null : Number(votes), reviews};
  }

  async function run() {
    const links = discover(), records = [];
    const progress = $("progress");
    progress.max = links.size;
    progress.value = 0;
    $("count").textContent = "0 / " + links.size;
    for (const {row} of links.values()) {
      row.className = "";
      row.querySelector(".flag").setAttribute("aria-label", "等待");
    }
    for (const [id, {url, row}] of links) {
      controller.signal.throwIfAborted();
      row.className = "current";
      row.querySelector(".flag").setAttribute("aria-label", "采集中");
      $("current").textContent = "条目 " + id;
      status("running", "正在采集第 " + (records.length + 1) + " 部电影", "已识别 " + links.size + " 个不同的本地电影链接。");
      const {doc, sha} = await openDetail(url);
      records.push(extract(doc, sha, id, url));
      row.className = "done";
      row.querySelector(".flag").setAttribute("aria-label", "已采集");
      progress.value = records.length;
      $("count").textContent = records.length + " / " + links.size;
      if (records.length < links.size) await new Promise(ok => setTimeout(ok, 450));
    }
    controller.signal.throwIfAborted();
    stop.hidden = true;
    const payload = JSON.stringify({source, synthetic: true, policy_ref: "PJ2:S3:synthetic-only:v1",
      batch_key: source + ":v1", method, seed_url: root, records}, null, 2);
    status("checking", "正在核对整批数据", "Python 正在清洗并验证电影字段。");
    const response = await request(root + "result", {method: "POST",
      headers: {"Content-Type": "application/json", "X-PJ2-Lab": method}, body: payload});
    const result = await response.json();
    if (!result.ok || result.movies !== records.length) throw Error("清洗结果与采集数量不一致。");
    const link = $("export");
    link.href = URL.createObjectURL(new Blob([payload + "\n"], {type: "application/json"}));
    link.hidden = false;
    $("current").textContent = "条目 " + records.at(-1).external_id;
    status("done", "已保存原始和清洗后的 JSON", result.movies + " 部合成电影 · " + result.reviews +
      " 条短评 · " + (result.rollback ? "测试库验证通过，已回滚" : "未连接数据库"));
    start.textContent = "采集完成";
  }

  start.addEventListener("click", async event => {
    if (!event.isTrusted || controller || start.disabled) return;
    controller = new AbortController();
    start.disabled = true;
    start.textContent = "采集中…";
    stop.hidden = false;
    try {
      await run();
    } catch (err) {
      const cancelled = controller.signal.aborted;
      status("error", cancelled ? "已停止采集" : "本次采集未完成", cancelled ?
        "未发送不完整的数据。" : (err.name === "Error" ? err.message : "请求未完成，请检查本机测试服务。"));
      start.disabled = false;
      start.textContent = "重新采集";
    } finally {
      stop.hidden = true;
      controller = null;
    }
  });
  stop.addEventListener("click", () => controller?.abort());
  window.addEventListener("pagehide", () => controller?.abort(), {once: true});
  status("ready", "本地扩展已就绪", "完成后自动生成 JSON 并交给 Python 清洗。");
  start.textContent = "开始采集";
  start.disabled = false;
})();
