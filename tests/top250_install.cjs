// Optional offline Edge check. Supply an actual saved HTML file and its prior clean JSON.
// The Python bridge must already be in its default check mode. No live pages or fake movies.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {resolve, join} = require("node:path");
const {chromium} = require("playwright");

async function main() {
  const [file, cleanPath, out] = process.argv.slice(2);
  assert.ok(fs.existsSync(file) && fs.existsSync(cleanPath));
  const batch = JSON.parse(fs.readFileSync(cleanPath, "utf8"));
  assert.ok(batch.method === "saved_html" && batch.synthetic === false && batch.records.length === 1);
  const rec = batch.records[0], item = rec.item;
  const stamp = new Date().toISOString().replace(/[-:.]/g, "");
  const context = await chromium.launchPersistentContext("", {
    channel: "msedge", headless: true, chromiumSandbox: true,
    ignoreDefaultArgs: ["--disable-extensions"],
    args: ["--enable-unsafe-extension-debugging", "--disable-background-networking", "--disable-sync"],
    viewport: {width: 362, height: 600}
  });
  try {
    const session = await context.browser().newBrowserCDPSession();
    const {id} = await session.send("Extensions.loadUnpacked", {path: resolve("extension/top250")});
    assert.ok(id);
    console.log("PASS edge=" + context.browser().version() + " manifest=3 temporary_profile=true id=" + id);
    const page = context.pages()[0] || await context.newPage();
    page.setDefaultTimeout(9000);
    const errors = [], blocked = [];
    page.on("pageerror", error => errors.push(error.name));
    await context.route("**/*", route => {
      const url = route.request().url();
      if (url === "http://127.0.0.1:8015/s3/top250" || url.startsWith("chrome-extension://" + id + "/")) {
        return route.continue();
      }
      blocked.push("unexpected_request");
      return route.abort();
    });
    const shot = async name => {
      if (out) await page.locator("main").screenshot({path: join(out, stamp + "-" + name + ".png")});
    };
    await page.goto("chrome-extension://" + id + "/panel.html");
    await page.locator('body:not([data-state="loading"])').waitFor();
    await page.waitForFunction(() => !document.querySelector("#refresh").disabled);
    await shot("status");
    const phase = await page.locator("body").getAttribute("data-state");
    console.log("PANEL state=" + phase);
    assert.equal(phase, "check");
    const result = await page.evaluate(() => chrome.runtime.sendMessage({op: "begin"}));
    assert.deepEqual(result, {ok: false, error: "not_allowed"});
    console.log("PASS popup_cannot_begin=true");
    const plan = await page.evaluate(() => chrome.runtime.sendMessage({op: "plan"}));
    assert.ok(plan.ok && plan.movies.length === 10);
    assert.ok(plan.movies.some(m => m.id === item.external_id && m.ready));
    assert.equal(await page.locator("#coverage").textContent(), plan.counts.summary_and_reviews + " / 10");
    assert.ok((await page.locator("main").boundingBox()).height <= 600);
    const refused = await page.evaluate(async () => chrome.runtime.sendMessage({
      op: "batch", windowId: (await chrome.windows.getCurrent()).id
    }));
    assert.deepEqual(refused, {ok: false, error: "permission"});
    // Checking a page must never open a permissions prompt or start a data collection.
    await page.locator("#inspect").click();
    await page.waitForFunction(() => document.querySelector("#batch-result").textContent.includes("未授权"));
    assert.equal(await page.locator("#coverage").textContent(), plan.counts.summary_and_reviews + " / 10");
    const checked = await page.evaluate(async () => chrome.runtime.sendMessage({
      op: "inspect", windowId: (await chrome.windows.getCurrent()).id
    }));
    assert.deepEqual(checked, {ok: false, error: "permission"});
    console.log("PASS inspect_denied_without_access=true coverage_unchanged=true");
    if (process.argv.includes("--diagnostics-only")) {
      assert.deepEqual(errors, []);
      assert.deepEqual(blocked, []);
      console.log("PASS diagnostics_only=true no_preview=true no_merge=true ready=" + plan.counts.summary_and_reviews);
      return;
    }
    // Check the real browser's selected-tab query solely with blank tabs in this disposable profile.
    const blank = await context.newPage();
    await page.bringToFront();
    const n = await page.evaluate(async () => {
      const win = await chrome.windows.getCurrent();
      const self = await chrome.tabs.getCurrent();
      const tabs = await chrome.tabs.query({windowId: win.id});
      const peer = tabs.find(t => t.id !== self.id);
      await chrome.tabs.highlight({windowId: win.id, tabs: [self.index, peer.index]});
      return (await chrome.tabs.query({windowId: win.id, highlighted: true})).length;
    });
    assert.equal(n, 2);
    await blank.close();
    console.log("PASS real_edge_highlighted_tabs=" + n + " site_access_not_granted=true plan_movies=10");
    await page.locator('[data-pane="listing"]').click();
    assert.ok(await page.locator("#collect").isVisible());
    await page.locator('[data-pane="preview"]').click();
    const picker = page.waitForEvent("filechooser");
    await page.locator("#choose").click();
    await (await picker).setFiles(file);
    await page.waitForFunction(() => !document.querySelector("#choose").disabled);
    await shot("preview");
    assert.ok(await page.locator("#result").isVisible(), "preview_failed");
    const value = key => page.locator("#" + key).textContent();
    assert.ok(await value("title") === item.title);
    assert.ok(await value("director") === item.creators.map(c => c.name).join("、") + " 导演 · "
              + item.details.runtime_min + " 分钟");
    assert.equal(await value("score"), item.rating.score + " / " + item.rating.scale_max);
    assert.equal((await value("votes")).replaceAll(",", ""), String(item.rating.voter_count));
    assert.equal(await value("reviews"), item.reviews.length + " 条");
    assert.equal(await value("release"), item.release_value + " · " + rec.release_dates.length
                 + " 个上映日期 · 简介 " + [...item.synopsis].length + " 字");
    assert.ok(await value("tags") === item.tags.join(" · "));
    const bounds = await page.locator("main").boundingBox();
    assert.ok(bounds.height <= 600 && await page.evaluate(() => document.body.scrollWidth <= 362));
    assert.deepEqual(errors, []);
    assert.deepEqual(blocked, []);
    console.log("PASS method=saved_html subject=" + item.external_id + " cleaned_fields_match=true"
                + " dates=" + rec.release_dates.length + " tags=" + item.tags.length
                + " voters=" + item.rating.voter_count + " reviews=" + item.reviews.length
                + " popup_height=" + bounds.height);
    console.log("PASS automatic_fetch=false external_pages=0 database_access=false committed=false");
  } finally {
    await context.close();
  }
}

main().catch(error => {
  console.error("FAIL", error.name, error.code || "", error.stack?.match(/top250_install\.cjs:(\d+)/)?.[1] || "");
  process.exitCode = 1;
});
