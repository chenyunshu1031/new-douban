// Optional Playwright helper. One visible Edge document, never a personal browser profile.
const { chromium } = require("playwright");
const version = require("playwright/package.json").version;

async function launch() {
  return chromium.launch({channel: "msedge", headless: false, chromiumSandbox: true});
}

function restriction(location) {
  if (/sec\.douban\.com|captcha|challenge|\/verify/i.test(location)) return "verification";
  if (/accounts\.douban\.com|\/login/i.test(location)) return "login";
  return "";
}

async function visit(browser, url) {
  const context = await browser.newContext({
    acceptDownloads: false, serviceWorkers: "block",
    extraHTTPHeaders: {"X-PJ2-Client": "PJ2MovieCourse/1.0 (Playwright; local coursework)"}
  });
  const result = {playwright: version, edge: browser.version(), status: 0, requests: 0, stop: ""};
  try {
    const page = await context.newPage();
    // page.route alone cannot stop a redirect chain. Halt at response headers,
    // before Edge can navigate to a login or verification URL.
    const session = await context.newCDPSession(page);
    await session.send("Fetch.enable", {patterns: [
      {urlPattern: "*", requestStage: "Request"},
      {urlPattern: "*", resourceType: "Document", requestStage: "Response"}
    ]});
    session.on("Fetch.requestPaused", async event => {
      const {request, requestId, resourceType, responseStatusCode: status} = event;
      const refuse = () => session.send("Fetch.failRequest", {requestId, errorReason: "Aborted"});
      try {
        if (result.stop) return await refuse();
        if (request.url !== url || resourceType !== "Document" || request.method !== "GET") {
          result.stop = restriction(request.url);
          if (!result.stop && resourceType === "Document") result.stop = "unexpected_navigation";
          return await refuse();
        }
        if (event.responseErrorReason) result.stop = "network_error";
        else if (status) {
          result.status = status;
          const header = name => event.responseHeaders?.find(h => h.name.toLowerCase() === name)?.value || "";
          if (status !== 200) {
            const kind = restriction(header("location")) || (status >= 300 && status < 400 ? "redirect" : "refused");
            result.stop = "http_" + status + "_" + kind;
          } else if (!/^text\/html\b/i.test(header("content-type"))) result.stop = "unexpected_content_type";
          else if (Number(header("content-length")) > 2000000) result.stop = "oversize_document";
        } else if (result.requests || Object.keys(request.headers).some(h => /^(cookie|authorization)$/i.test(h))) {
          result.stop = "unexpected_request";
        } else result.requests++;
        if (result.stop) return await refuse();
        await session.send("Fetch.continueRequest", {requestId});
      } catch {
        if (!page.isClosed()) result.stop ||= "request_control_failed";
      }
    });

    const response = await page.goto(url, {waitUntil: "domcontentloaded", timeout: 20000});
    if (result.stop) return result;
    if (!response || response.status() !== 200 || result.status !== 200 || page.url() !== url ||
        response.request().redirectedFrom() || result.requests !== 1) {
      result.stop = "unexpected_navigation";
      return result;
    }
    // Take a small DOM projection, not a browser dump. No author, account, avatar or profile link.
    const data = await page.evaluate(() => {
      const visible = el => el && el.getClientRects().length && getComputedStyle(el).visibility !== "hidden";
      const wall = /安全验证|访问受限|访问异常|请求异常|请输入验证码|登录豆瓣|请先登录|captcha|access denied/i;
      if (wall.test(document.title) || wall.test(document.body.innerText.slice(0, 220)) ||
          [...document.querySelectorAll('input[type=password], #captcha, iframe[src*="captcha"]')].some(visible))
        return {stop: "verification_or_login_required"};
      const title = document.querySelector('h1 [property="v:itemreviewed"]') || document.querySelector("h1");
      if (!visible(title)) return {stop: "missing_visible_title"};
      const fragments = Array.from(document.querySelectorAll(
        'link[rel="canonical"],meta[property="og:url"],meta[property="og:title"],' +
        'meta[property="og:description"],script[type="application/ld+json"]'
      ), el => el.outerHTML);
      let count = 0;
      for (const item of document.querySelectorAll("div.comment-item")) {
        const text = item.querySelector("span.short");
        const id = item.dataset.cid || item.id.match(/^comment-(\d+)$/)?.[1];
        if (!visible(text) || !/^[0-9]{1,20}$/.test(id || "") || text.querySelector("a")) continue;
        if (/[@＠]|https?:\/\/|www\.|(?:\d[\s-]?){7}|微信|手机号|电话|QQ号|\/people\//i.test(text.innerText)) continue;
        const body = document.createElement("span");
        body.className = "short";
        body.textContent = text.innerText;
        fragments.push('<div class="comment-item" data-cid="' + id + '">' + body.outerHTML + '</div>');
        if (++count === 2) break;
      }
      return {fragment: fragments.join("\n"), title: title.innerText.trim(),
              score: document.querySelector('[property="v:average"]')?.innerText.trim() || ""};
    });
    if (result.stop || page.url() !== url) result.stop ||= "unexpected_navigation";
    else Object.assign(result, data);
    return result;
  } catch (error) {
    result.stop ||= error.name === "TimeoutError" ? "navigation_timeout" : "navigation_failed";
    return result;
  } finally {
    await context.close();
  }
}

async function main() {
  const id = process.argv[2];
  if (!/^[1-9][0-9]{0,11}$/.test(id || "")) throw Error("invalid_subject");
  const browser = await launch();
  try {
    const result = await visit(browser, "https://movie.douban.com/subject/" + id + "/");
    if (result.stop) delete result.fragment;
    process.stdout.write(JSON.stringify(result));
  } finally {
    await browser.close();
  }
}

module.exports = {launch, visit};
if (require.main === module) main().catch(() => {
  process.stderr.write("browser_launch_or_close_failed\n");
  process.exitCode = 1;
});
