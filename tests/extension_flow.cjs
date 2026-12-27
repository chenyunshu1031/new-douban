// Local QA and an optional one-click demo. Never connect to a running user browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {join, resolve} = require("node:path");
const demo = process.argv.includes("--demo");
const db = process.argv.includes("--db");
const root = "http://localhost:8013/pj2-s3/";
const folder = resolve("../../02_实验过程与证据/S3/extension-local");
const stamp = new Date().toISOString().replace(/[-:.]/g, "");
const shot = (page, key) => fs.existsSync(folder)
  ? page.screenshot({path: join(folder, stamp + "-" + key + ".png"), fullPage: true}) : undefined;
const ready = page => page.locator('body[data-state="ready"]').waitFor({timeout: 6000});

async function negativeTests(page) {
  const second = root + "subject/102/";
  let posted = 0, extra = 0;
  const watch = req => {
    if (req.method() === "POST") posted++;
    if (req.url().includes("/unexpected") || req.url().includes("subject/103/")) extra++;
  };
  page.on("request", watch);
  for (const [name, mocked, message] of [
    ["redirect", {status:302, headers:{Location:root+"unexpected"}}, "跳转"],
    ["verification", {status:200, contentType:"text/html; charset=utf-8", body:"<title>安全验证</title>"}, "验证"],
    ["login", {status:200, contentType:"text/html", body:"<input type=password>"}, "登录"],
    ["denied", {status:403}, "403"],
    ["rate", {status:429}, "429"],
    ["missing", {status:200, contentType:"text/html", body:'<article data-synthetic="true" data-subject="102"></article>'}, "缺失"]
  ]) {
    const deny = route => route.fulfill(mocked);
    await page.route(second, deny);
    await page.goto(root);
    await ready(page);
    await page.locator("#start").click();
    await page.locator('body[data-state="error"]').waitFor({timeout:7000});
    assert.ok((await page.locator("#message").innerText()).includes(message), name);
    assert.equal(await page.locator("#export").isVisible(), false);
    assert.equal(posted, 0);
    assert.equal(extra, 0);
    console.log("PASS simulated=" + name + " subsequent_movies=0 partial_posts=0");
    await page.unroute(second, deny);
  }
  await page.goto(root);
  await ready(page);
  await page.locator("#start").click();
  await page.locator("#stop").click();
  await page.locator('body[data-state="error"]').waitFor({timeout:6000});
  assert.equal(posted, 0);
  console.log("PASS stop_button=true partial_posts=0");
  page.off("request", watch);
}

async function run() {
  const {chromium} = require("playwright");
  const context = await chromium.launchPersistentContext("", {
    channel:"msedge", headless: !(demo || db), chromiumSandbox:true, viewport: {width:1360,height:900},
    ignoreDefaultArgs:["--disable-extensions"], serviceWorkers:"block",
    args:["--enable-unsafe-extension-debugging", "--disable-background-networking", "--disable-sync"]
  });
  try {
    // The extension is loaded solely into this fresh developer profile via the test pipe.
    const session = await context.browser().newBrowserCDPSession();
    const {id} = await session.send("Extensions.loadUnpacked", {path:resolve("extension")});
    assert.ok(id);
    console.log("PASS edge=" + context.browser().version() + " manifest=3 loaded=true temporary_profile=true");
    const page = context.pages()[0] || await context.newPage();
    const blocked = [];
    await context.route("**/*", route => {
      const url = route.request().url();
      if (url === root || url === root+"result" ||
          /^http:\/\/localhost:8013\/pj2-s3\/subject\/[0-9]+\/$/.test(url)) return route.continue();
      blocked.push("outside_lab");
      return route.abort();
    });
    if (demo) {
      await page.goto(root);
      await ready(page);
      await page.bringToFront();
      console.log("点击测试页的“开始采集”，完成后关闭此临时窗口。");
      await page.waitForEvent("close", {timeout:0});
      return;
    }
    const sentinel = await context.newPage();
    await sentinel.goto("data:text/html,<title>Untouched</title><h1>isolated-test</h1>");
    const original = sentinel.url();
    await page.bringToFront();
    page.on("pageerror", e => console.log("JS_ERROR", e.name, e.message.slice(0,100)));
    if (!db) await negativeTests(page);
    await page.goto(root);
    await ready(page);
    assert.equal(await page.locator("#movies a").count(),13);
    await shot(page,"ready");
    const visits = [], posts = [];
    let exported;
    let active = 0, peak = 0;
    page.on("request", req => {
      if (req.method() === "POST") {
        posts.push(req.url());
        exported = req.postDataJSON();
      }
      if (req.url().includes("/subject/")) {
        visits.push(req.url()); active++; peak = Math.max(active,peak);
      }
    });
    page.on("requestfinished", req => { if (req.url().includes("/subject/")) active--; });
    await page.locator("#start").click();
    await page.locator('body:is([data-state="error"],[data-state="done"])').waitFor({timeout:35000});
    if (await page.locator("body").getAttribute("data-state") !== "done") {
      throw Error("Unexpected stop: " + await page.locator("#message").innerText());
    }
    assert.deepEqual(visits, Array.from({length:10},(_,i)=>root+"subject/"+(101+i)+"/"));
    assert.equal(peak,1);
    assert.deepEqual(posts,[root+"result"]);
    assert.equal(exported.synthetic,true);
    assert.equal(exported.method,"extension_local");
    assert.deepEqual(exported.records.map(r => r.page_url),visits);
    assert.equal(JSON.stringify(exported).includes("DO_NOT_EXPORT_USER"),false);
    assert.equal(exported.records.flatMap(r => r.reviews).length,14);
    assert.equal(blocked.length,0);
    assert.equal(sentinel.url(),original);
    assert.equal(await sentinel.locator("h1").innerText(),"isolated-test");
    assert.equal(await page.locator("#movies .done").count(),10);
    assert.ok(await page.locator("#export").isVisible());
    const result = await page.locator("#message").innerText();
    assert.ok(result.includes(db ? "已回滚" : "未连接数据库"));
    console.log("PASS clicks=1 links=13 discovered=10 sequential=true posts=1 unexpected_requests=0 other_tab_unchanged=true");
    console.log("PASS summary=" + result);
    await shot(page,db ? "database" : "complete");
    if (!db) {
      // Optional copy after the one-click run. Browser downloads stay in the temporary profile.
      const [download] = await Promise.all([
        page.waitForEvent("download", {timeout:5000}), page.locator("#export").click()
      ]);
      assert.equal(download.suggestedFilename(),"movies.extension.synthetic.raw.json");
      assert.deepEqual(JSON.parse(fs.readFileSync(await download.path(),"utf8")),exported);
      console.log("PASS optional_download_matches_post=true author_marker_absent=true");
      await page.setViewportSize({width:390,height:844});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
      await shot(page,"mobile");
    }
  } finally {
    await context.close();
  }
}

run().catch(e=>{
  console.error("EXTENSION_CHECK_FAILED",e.message.split("\n")[0].slice(0,190));
  process.exitCode=1;
});
