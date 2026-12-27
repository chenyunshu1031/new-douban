"use strict";

const el = id => document.getElementById(id);
const text = (id, value) => { el(id).textContent = value; };
let selectedPane = "batch";
const tabs = [...document.querySelectorAll("[data-pane]")];
function showPane(name) {
  selectedPane = name;
  for (const tab of tabs) {
    const current = tab.dataset.pane === name;
    tab.setAttribute("aria-pressed", String(current));
    el(tab.dataset.pane).hidden = !current || el("sections").hidden;
  }
}

function report(message, warning = false) {
  text("batch-result", message);
  el("batch-result").dataset.warning = String(warning);
}

function displayPlan(reply) {
  const movies = reply?.movies || [];
  const active = reply?.ok && movies.length === 10 && reply.committed === false && reply.detail_requests === 0;
  el("merge").dataset.ready = String(Boolean(active));
  if (!active) {
    text("coverage", "未就绪");
    el("progress").value = 0;
    text("pending", reply?.error === "no_saved_ranking" ? "请先从当前榜单提取前十名。"
      : "无法核对已有文件。请查看本机接收端记录。");
    return false;
  }
  const missing = movies.filter(m => !m.ready);
  const count = reply.counts.summary_and_reviews;
  text("coverage", count + " / 10");
  el("progress").value = count;
  text("pending", missing.length ? "待补齐 · " + missing.map(m => m.title).join("、")
    : "10 部均已有简介和短评。无需重复解析。");
  return true;
}

const reasonNames = {
  title: "验证或登录页标题", redirect: "页面自动跳转", heading: "验证或登录提示", dialog: "登录或验证弹窗",
  captcha_image: "验证码图片", captcha_input: "验证码输入框", security_frame: "安全验证框",
  captcha_form: "验证码表单", security_form: "安全验证表单", login_frame: "登录框", login_form: "登录表单",
  no_public_content: "存在验证组件且未见电影正文"
};

async function mergeSelected(inspectOnly = false) {
  setBusy(true);
  report("正在核对已选页面…");
  const site = {origins: ["https://movie.douban.com/*"]};
  try {
    // Optional site access must be requested directly by the user's click.
    const granted = inspectOnly ? await chrome.permissions.contains(site) : await chrome.permissions.request(site);
    if (!granted) return report("未授权读取电影站，未解析页面。", true);
    el("grant").hidden = true;
    const win = await chrome.windows.getCurrent();
    const data = await chrome.runtime.sendMessage({op: inspectOnly ? "inspect" : "batch", windowId: win.id});
    if (!displayPlan(data)) {
      if (data?.error === "unavailable") return offline();
      return report("未完成处理，请检查接收端和电影站权限。", true);
    }
    if (!data.selected) return report("未找到已选的电影详情页。请用 Ctrl 点选标签页后重试。", true);
    const {reused, duplicates, unavailable, outside} = data.stats;
    const nameOf = id => data.movies.find(m => m.id === id)?.title || "该页";
    const results = inspectOnly ? [] : ["新增或补齐 " + data.accepted.length + " 部"];
    if (reused) results.push("复用 " + reused + " 部");
    const skipped = duplicates + (data.skipped || 0);
    if (skipped) results.push("去重 " + skipped + " 页");
    if (unavailable) results.push("休眠或未加载 " + unavailable + " 页");
    if (outside) results.push("榜单外 " + outside + " 页");
    const issues = data.errors.map(issue => {
      const name = nameOf(issue.id);
      if (issue.error === "blocked") return name + " · " + (reasonNames[issue.reason] || "需要验证") + "，已跳过";
      if (["changed", "unreadable"].includes(issue.error)) return name + "未就绪或已切换";
      if (["no_content", "no_summary_or_reviews"].includes(issue.error)) return name + "暂无可用简介或短评";
      return name + "校验未通过（" + issue.error + "）";
    });
    if (inspectOnly) {
      const lines = data.checks.map(check => {
        const reason = check.blocked ? "停止 · " + reasonNames[check.blocked]
          : check.hidden.length ? "仅隐藏" + check.hidden.map(k => reasonNames[k]).join("、") : "未发现拦截";
        return nameOf(check.id) + " · " + reason;
      });
      return report([...lines, ...results, ...issues, "仅检查，未保存数据。"].join("\n"),
        Boolean(data.checks.some(c => c.blocked) || issues.length || unavailable));
    }
    report(results.join("，") + "。" + issues.join("。"), Boolean(issues.length || unavailable || outside));
  } catch {
    report("未能完成处理。请确认已授权电影站且本机接收端正在运行。", true);
  } finally {
    setBusy(false);
  }
}

const setBusy = busy => {
  el("inspect").disabled = el("merge").disabled = busy || el("merge").dataset.ready !== "true";
  for (const tab of tabs) tab.disabled = busy;
  el("choose").disabled = el("refresh").disabled = busy;
  el("collect").disabled = busy || el("collect").dataset.done === "true";
};

function state(kind, status, help) {
  document.body.dataset.state = kind;
  text("status", status);
  text("help", help);
  el("command").hidden = kind !== "offline";
  el("sections").hidden = kind !== "check";
  showPane(selectedPane);
}

function offline() {
  state("offline", "未连接本机接收端", "请在项目仓库根目录用 PowerShell 运行下方命令，保留终端窗口并点击刷新。");
}

async function refresh() {
  setBusy(true);
  report("");
  el("result").hidden = true;
  text("feedback", "");
  text("choose", "选择本地 HTML");
  try {
    const reply = await chrome.runtime.sendMessage({op: "status"});
    if (!reply?.ok) return offline();
    if (reply.phase !== "check" || !reply.selected_details) {
      return state("warning", "接收端需更新", "请关闭旧接收端，启动新版 check_top250.cmd 后点刷新。");
    }
    state("check", "已连接 · 本机模式", "仅解析已打开的页面，不请求详情，不写数据库。");
    displayPlan(await chrome.runtime.sendMessage({op: "plan"}));
    el("grant").hidden = await chrome.permissions.contains({origins: ["https://movie.douban.com/*"]});
  } catch {
    offline();
  } finally {
    setBusy(false);
  }
}

async function collectList() {
  setBusy(true);
  el("result").hidden = true;
  text("feedback", "");
  text("list-result", "正在核对当前榜单…");
  const hints = {
    wrong_page: "请切回已经打开的豆瓣电影 Top250 第一页。",
    blocked: "页面要求登录或验证，已停止。",
    need_ten_rows: "未找到十条可见榜单记录，已停止。",
    heading: "片名或名次不完整，已停止。",
    movie_link: "条目链接无效或重复，已停止。",
    credits: "未识别到可见的导演、年份或类型，已停止。",
    rating: "未识别到可见的评分或评价人数，已停止。",
    unavailable: "未连接接收端。请启动 check_top250.cmd 后刷新。",
    not_allowed: "请重新加载此扩展，并使用新版检查启动器。"
  };
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab?.id || !/^https:\/\/movie\.douban\.com\/top250\/?(?:[?#]|$)/.test(tab.url || "")) {
      text("list-result", hints.wrong_page);
      return;
    }
    const [frame] = await chrome.scripting.executeScript({
      target: {tabId: tab.id, frameIds: [0]}, files: ["top250.js"], world: "ISOLATED"
    });
    const batch = frame?.result;
    if (!batch || batch.error) {
      const reason = hints[batch?.error] || "当前页无法提取。";
      text("list-result", (batch?.rank ? "第 " + batch.rank + " 名 · " : "") + reason);
      return;
    }
    const data = await chrome.runtime.sendMessage({op: "list", batch});
    if (!data?.ok || data.method !== "top250_visible_dom" || data.count !== 10
        || data.detail_requests !== 0 || data.committed !== false) {
      text("list-result", hints[data?.error] || "本机清洗未通过，请检查终端记录。");
      return;
    }
    text("list-result", "已保存 " + data.count + " 条，0 次详情请求。榜单短句单独保留，简介与短评留空。");
    text("collect", "提取完成 · 已核对 JSON");
    el("collect").dataset.done = "true";
  } catch {
    text("list-result", "当前页读取失败。请检查扩展是否已重新加载，并确认榜单页已正常显示。");
  } finally {
    setBusy(false);
  }
}

async function preview(file) {
  if (!file) return;
  el("result").hidden = true;
  if (!/\.html?$/i.test(file.name) || !file.size || file.size > 5000000) {
    text("feedback", "请选择小于或等于 5 MB 的 HTML 文件。");
    return;
  }
  setBusy(true);
  text("feedback", "正在本机解析和清洗…");
  try {
    const html = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    const data = await chrome.runtime.sendMessage({op: "preview", html, modified_ms: file.lastModified});
    if (data?.error === "unavailable") return offline();
    if (!data?.ok || data.method !== "saved_html" || data.committed !== false || data.automatic_fetch !== false) {
      text("feedback", data?.error === "verification_or_login_required"
        ? "文件为登录或验证页面，已停止。" : "无法识别完整的电影详情页，请检查所选文件和接收端模式。");
      return;
    }
    text("title", data.title);
    text("director", data.directors.join("、") + " 导演" + (data.minutes ? " · " + data.minutes + " 分钟" : ""));
    text("score", data.score + " / " + data.scale_max);
    text("votes", data.voters.toLocaleString("zh-CN"));
    text("reviews", data.reviews + " 条");
    text("release", data.release + " · " + data.dates + " 个上映日期 · 简介 " + data.summary_chars + " 字");
    text("tags", data.tags.join(" · "));
    text("feedback", "");
    text("choose", "重新选择 HTML");
    el("result").hidden = false;
  } catch {
    text("feedback", "读取失败，请检查文件编码和本机连接。");
  } finally {
    setBusy(false);
  }
}

for (const tab of tabs) tab.addEventListener("click", () => showPane(tab.dataset.pane));
el("merge").addEventListener("click", () => mergeSelected());
el("inspect").addEventListener("click", () => mergeSelected(true));
el("collect").addEventListener("click", collectList);
el("refresh").addEventListener("click", refresh);
el("choose").addEventListener("click", () => el("file").click());
el("file").addEventListener("change", event => {
  const file = event.target.files[0];
  event.target.value = "";
  void preview(file);
});
void refresh();
