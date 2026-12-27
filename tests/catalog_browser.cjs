// Only this project's loopback server. A new non-persistent Edge context for each run.
"use strict";
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const origin = "http://127.0.0.1:8012";
const signed = process.argv.includes("--signed");
const capture = process.argv.includes("--shots") && !signed;
const target = path.resolve(__dirname, "../../..", "02_实验过程与证据/S5");
let step = "launch";

async function run() {
  const browser = await chromium.launch({channel:"msedge", headless:true, chromiumSandbox:true,
    args:["--disable-background-networking", "--disable-sync"]});
  try {
    const context = await browser.newContext({serviceWorkers:"block", locale:"zh-CN",
      reducedMotion:"reduce", viewport:signed ? {width:390,height:844} : {width:1440,height:900}});
    if (signed) {
      const value = fs.readFileSync(0, "utf8").trim();
      assert.match(value, /^[\w-]{43}$/);
      await context.addCookies([{name:"pj2_session", value, url:origin, httpOnly:true, sameSite:"Lax"}]);
    }
    const external = [], errors = [];
    await context.route("**/*", route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      external.push(route.request().resourceType());
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", () => errors.push("script"));
    page.on("response", response => { if (response.status() >= 400) errors.push(response.status()); });
    const folder = path.join(target, "edge-" + new Date().toISOString().replace(/[-:.]/g,""));
    if (capture) fs.mkdirSync(folder, {recursive:true});
    const go = async url => {
      const response = await page.goto(origin + url);
      assert.equal(response.status(), 200);
    };
    const click = async locator => {
      await Promise.all([page.waitForEvent("domcontentloaded"), locator.click()]);
    };
    const ids = () => page.locator(".movie").evaluateAll(items => items.map(i => i.dataset.work));
    const tag = async value => {
      const item = page.locator(".filters").getByText(value, {exact:true});
      if (!await item.isVisible()) await page.locator(".more").click();
      await click(item);
    };
    const check = async (name, shot=false) => {
      step = name;
      await page.waitForLoadState("load");
      const layout = await page.evaluate(() => {
        const pictures = [...document.images];
        const visible = e => e.getBoundingClientRect().width > 0;
        const controls = [...document.querySelectorAll(".bar a,main a,main button,h1,h2,.movie,.cover,.scores")].filter(visible);
        const inBounds = el => {
          const b = el.getBoundingClientRect();
          return b.left >= -1 && b.right <= document.documentElement.clientWidth+1;
        };
        return {fit:document.documentElement.scrollWidth<=innerWidth && controls.every(inBounds),
          images:pictures.every(i => i.complete && i.naturalWidth>0),
          art:[...document.querySelectorAll(".print")].every(i =>
            getComputedStyle(i).backgroundImage.includes("covers.png") && !i.classList.contains("art-fallback")),
          title:document.querySelectorAll("h1").length};
      });
      if (!layout.fit || !layout.images || !layout.art || layout.title !== 1) console.log("LAYOUT", layout);
      assert.deepEqual(layout, {fit:true,images:true,art:true,title:1});
      if (capture && shot) await page.screenshot({path:path.join(folder,name+".png"),fullPage:true,animations:"disabled"});
    };

    step = "home";
    await go("/");
    await check("home");
    assert.equal((await ids()).length,5);
    const first = await ids();
    if (signed) {
      step = "profile";
      await click(page.locator(".me-link"));
      await check("profile");
      assert.equal(await page.locator(".profile .who h1").innerText(), "测试影迷0");
      await click(page.getByRole("link", {name:"去电影库看看", exact:true}));
    } else {
      assert.equal(await page.locator(".me-link").count(),0);
      step="keyboard";
      await page.keyboard.press("Tab");
      assert.equal(await page.locator(":focus").getAttribute("href"), "#main");
      await page.keyboard.press("Enter");
      await page.locator("main:focus").waitFor();
      await page.getByRole("searchbox").focus();
      assert.equal(await page.getByRole("searchbox").evaluate(el =>
        getComputedStyle(el).outlineStyle === "solid" && parseFloat(getComputedStyle(el).outlineWidth)>=2), true);
      await page.locator(".print").first().waitFor();
      await page.evaluate(async () => {
        const img = new Image();
        img.src = "/static/covers.png";
        await img.decode();
        if (img.naturalWidth < 1000) throw Error("missing covers");
      });
      for (const [width, height] of [[1440,900],[1024,768],[820,1180],[768,1024],[390,844],[320,700]]) {
        await page.setViewportSize({width,height});
        await page.waitForFunction(w => window.innerWidth === w, width);
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        await check("home_"+width, true);
        if (width <= 820) {
          const visible = await page.locator(".filters a:visible, .more:visible").evaluateAll(nodes =>
            nodes.map(el => ({height:el.offsetHeight,top:el.offsetTop})));
          assert.ok(visible.every(el=>el.height>=44));
          assert.ok(new Set(visible.map(el=>el.top)).size <= (width < 640 ? 2 : 1));
        }
      }
      console.log("PASS keyboard_skip=true search_focus=true mobile_tag_height_min=44 tablet_tags_one_row=true");
      step="mobile_more";
      await page.locator(".more").click();
      assert.equal(await page.locator(".filters a:visible").count(),17);
      await page.locator(".more").click();
      await page.setViewportSize({width:1440,height:900});
      await click(page.locator(".spotlight .see"));
      await check("featured", true);
      assert.match(await page.locator("h1").innerText(),/千与千寻/);
      await click(page.locator(".back-row a"));
    }
    step="pagination";
    await tag("剧情");
    await click(page.getByRole("link",{name:"下一页", exact:true}));
    const second = await ids();
    assert.equal(second.length,5);
    assert.equal(new Set([...first,...second]).size, 10);
    assert.equal(new URL(page.url()).searchParams.get("tag"),"剧情");
    await click(page.getByRole("link",{name:"列表视图"}));
    await check("list",true);
    assert.deepEqual(await ids(), second);
    const from = page.url();
    await click(page.locator(".movie-link").first());
    await check("detail_second", true);
    await click(page.locator(".back-row a"));
    assert.equal(page.url(), from);
    step="combined";
    await tag("科幻");
    await page.getByRole("searchbox").fill("星");
    await page.getByRole("searchbox").press("Enter");
    await page.getByRole("heading",{name:"搜索结果"}).waitFor();
    assert.equal((await ids()).length,1);
    assert.match(await page.locator(".movie h2").innerText(),/星际穿越/);
    assert.equal(new URL(page.url()).searchParams.getAll("tag").length,2);
    await click(page.locator(".movie-link"));
    await check("interstellar", !signed);
    assert.equal(await page.locator(".external blockquote").count(),2);
    assert.match(await page.locator(".douban").innerText(),/人评分/);
    assert.match(await page.locator(".site").innerText(),/暂无评分/);
    assert.equal(await page.locator(".me-link").count(),signed ? 1 : 0);
    await click(page.locator(".film-tags").getByText("科幻",{exact:true}));
    assert.equal((await ids()).length,3);
    await tag("爱情");
    await check("empty",true);
    assert.equal(await page.locator(".no-matches").count(),1);
    await click(page.getByRole("link",{name:"清空条件",exact:true}));
    assert.deepEqual(await ids(),first);
    console.log("PASS pagination=5+5 multi_tag=true keyword=true empty=true view_switch=true preserved_return=true");
    if (!signed) {
      step="detail_pages";
      for (const id of [...first,...second]) {
        await go("/movies/"+id);
        await check("movie");
        assert.equal(await page.locator("article.detail").getAttribute("data-work"),id);
        assert.equal(await page.locator(".reviews.external blockquote").count(),2);
        assert.match(await page.locator(".site").innerText(),/暂无评分/);
        assert.match(await page.locator(".site").innerText(),/0 人评分/);
      }
      console.log("PASS guest_details=10 external_reviews=20 local_unrated=10");
      for (const [width,height] of [[1440,900],[390,844],[320,700]]) {
        await page.setViewportSize({width,height});
        await go("/movies/"+first[0]);
        await check("detail_"+width, true);
        await click(page.locator(".sign-in"));
        await check("login_"+width,true);
        await page.locator(".eye").click();
        assert.equal(await page.locator("#password").getAttribute("type"), "text");
        await click(page.locator(".switch a"));
        await check("register_"+width,true);
        await click(page.locator(".brand"));
        await page.getByRole("searchbox").fill("千与");
        await click(page.getByRole("button",{name:"搜索电影"}));
        assert.equal((await ids()).length,1);
        await click(page.locator(".movie-link"));
        await check("result_"+width);
        await click(page.locator(".back-row a"));
        assert.equal(await page.getByRole("searchbox").inputValue(),"千与");
      }
      console.log("PASS layout_widths=1440,1024,820,768,390,320 login_register=true mobile_search=true covers=true");
      if (capture) console.log("SHOTS " + path.basename(folder));
    }
    step="network";
    assert.equal(external.length,0);
    assert.equal(errors.length,0);
    console.log("PASS external_requests=0 failed_responses=0 script_errors=0 Edge="+browser.version());
    console.log(signed ? "PJ2_S5_EDGE_SIGNED_OK" : "PJ2_S5_EDGE_GUEST_OK");
  } finally {
    await browser.close();
  }
}
run().catch(error => {
  console.log("FAILED " + step);
  console.error(error.name, (error.stack||"").split("\n").filter(l=>l.includes(".cjs:")).slice(0,2).map(l=>l.split(".cjs:")[1]));
  process.exitCode=1;
});
