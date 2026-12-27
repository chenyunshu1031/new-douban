// An isolated Edge profile per role. Never attach to the user's browser or production session.
"use strict";
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const input = JSON.parse(fs.readFileSync(0,"utf8"));
assert.ok(Number.isInteger(input.port) && input.port > 1024 && input.port <= 65535 && input.port !== 8012);
assert.ok(Number.isSafeInteger(input.work) && input.work > 0);
const origin = "http://127.0.0.1:" + input.port;
const detail = "/movies/" + input.work;
const target = path.resolve(__dirname, "../../..", "02_实验过程与证据/S6",
  "edge-" + new Date().toISOString().replace(/[-:.]/g, ""));
const errors = [];
let step = "launch";
let external = 0;
const widths = [1440,1024,820,768,390,320];

async function run() {
  const browser = await chromium.launch({channel:"msedge", headless:true, chromiumSandbox:true,
    args:["--disable-background-networking","--disable-sync"]});
  try {
    if (input.shots) {
      fs.mkdirSync(target, {recursive:true});
      console.log("SHOTS " + path.basename(target));
    }
    const open = async (token, js=true) => {
      const context = await browser.newContext({locale:"zh-CN", reducedMotion:"reduce",
        serviceWorkers:"block", javaScriptEnabled:js, viewport:{width:1440,height:900}});
      if (token) {
        assert.match(token, /^[\w-]{43}$/);
        await context.addCookies([{name:"pj2_session",value:token,url:origin,httpOnly:true,sameSite:"Lax"}]);
      }
      await context.route("**/*", r => {
        if (new URL(r.request().url()).origin === origin) return r.continue();
        external++;
        return r.abort();
      });
      const page = await context.newPage();
      page.setDefaultTimeout(5500);
      page.on("pageerror", () => errors.push("script"));
      page.on("response", r => { if (r.status() >= 400) errors.push(r.status()); });
      return page;
    };
    const go = async (p, url) => assert.equal((await p.goto(origin+url)).status(), 200);
    const layout = async (p, name, width, shot=true) => {
      step = name + "_" + width;
      await p.setViewportSize({width, height:width < 500 ? 844 : 940});
      await p.waitForLoadState("load");
      await p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const ok = await p.evaluate(() => {
        const fit = e => {
          const b=e.getBoundingClientRect();
          return b.width===0 || (b.left>=-1 && b.right<=innerWidth+1);
        };
        const items = document.querySelectorAll(".bar a,main button,main a,.cover,textarea,progress,h1,h2,.scores,.activity");
        return document.documentElement.scrollWidth<=innerWidth && [...items].every(fit)
          && document.querySelectorAll("h1").length===1;
      });
      assert.equal(ok,true);
      if (input.shots && shot && [1440,390,320].includes(width)) {
        await p.screenshot({path:path.join(target,step+".png"),fullPage:true,animations:"disabled"});
      }
    };
    const button = (p, name) => p.getByRole("button",{name,exact:true});
    const save = async (p, locator, msg) => {
      const [r] = await Promise.all([
        p.waitForResponse(r => r.url().includes("/activity") && r.request().method()==="POST"), locator.click()
      ]);
      assert.equal(r.status(),303);
      await p.waitForFunction(text =>
        !document.querySelector(".my-movie[aria-busy]") && document.querySelector(".saved")?.textContent === text, msg);
    };
    const nav = async (p, link) => {
      await Promise.all([p.waitForEvent("domcontentloaded"),link.click()]);
    };
    const bars = async (p, extra) => {
      const values = [...input.seed];
      if (extra) values[extra-1]++;
      const n = values.reduce((a,b)=>a+b,0);
      const mean = values.reduce((s,c,i)=>s+(i+1)*c,0)/n;
      const result = await p.locator(".bin progress").evaluateAll(bars => bars.map(b=>[b.value,b.max]));
      assert.deepEqual(result, values.reverse().map(c=>[c,n]));
      assert.equal(await p.locator(".site strong").innerText(),(Math.round(mean*10)/10).toFixed(1));
      assert.ok((await p.locator(".site").innerText()).includes(n+" 人评分"));
    };
    step = "guest";
    const guest = await open();
    await go(guest,detail);
    assert.equal(await guest.locator(".activity").count(),0);
    const externalScore = await guest.locator(".douban").innerText();
    await bars(guest,0);
    for (const w of widths) await layout(guest,"guest",w,false);
    await nav(guest,guest.locator(".sign-to-rate a"));
    assert.ok((await guest.locator(".form-inner form").getAttribute("action")).endsWith("?movie="+input.work));

    step = "signed";
    const a = await open(input.token), b = await open(input.other);
    await go(a,detail+"?tag=剧情&page=2&view=list");
    await go(b,detail);
    await layout(a,"signed",1440);
    step = "mark";
    for (const label of ["想看","在看","看过"]) {
      await save(a,button(a,label),"已更新观影状态");
      assert.equal(await button(a,label).getAttribute("aria-pressed"),"true");
    }
    assert.equal(await b.locator(".status-choices [aria-pressed=true]").count(),0);
    step = "rate";
    await a.locator(".review-editor > summary").click();
    await a.locator("textarea").fill("浏览器验收，保留这段草稿。");
    await save(a,button(a,"5 星"),"已保存评分");
    assert.equal(await a.locator("textarea").inputValue(),"浏览器验收，保留这段草稿。");
    await bars(a,5);
    await a.locator("textarea").fill("只留一条短评。\n第二行。");
    await save(a,button(a,"发表短评"),"短评已发表");
    assert.equal(await a.locator(".local-entry .mine").count(),1);
    await bars(a,5);
    for (const w of widths) await layout(a,"rated",w);
    step = "edit";
    await a.locator(".mine").click();
    await a.locator("textarea").fill("修改后的短评 <文字> & 保留标点");
    await layout(a,"editor",390);
    await save(a,button(a,"保存修改"),"短评已更新");
    assert.ok((await a.locator(".local").innerText()).includes("修改后的短评 <文字> & 保留标点"));
    assert.equal(await a.locator(".local-entry .mine").count(),1);
    await save(a,button(a,"2 星"),"已更新评分");
    await bars(a,2);
    assert.equal(await a.locator(".douban").innerText(),externalScore);
    assert.equal(new URL(a.url()).searchParams.get("page"),"2");
    await b.reload();
    assert.equal(await b.locator(".mine").count(),0);
    assert.equal(await b.locator(".delete-review").count(),0);
    assert.equal(await b.locator("textarea").inputValue(),"");
    assert.match(await b.locator(".local").innerText(), /修改后的短评/);
    await go(guest,detail);
    await bars(guest,2);
    assert.equal(await guest.locator(".activity").count(),0);
    console.log("PASS edge guest=true two_sessions=true statuses=3 rating_create_update=true bars=true draft=true review_create_edit=true owned_controls=true");

    step = "profile";
    await nav(a,a.locator(".me-link"));
    await nav(a,a.locator('.tabs a[href="/me?tab=status"]'));
    await nav(a,a.locator('.my-statuses a[href$="done"]'));
    assert.equal(await a.locator(".records article").count(),1);
    assert.match(await a.locator(".record-text").innerText(),/修改后的短评/);
    await a.locator(".manage > summary").click();
    for (const w of widths) {
      await layout(a,"profile",w);
      const sameRow = await a.locator(".manage .action-row").evaluateAll(rows=>rows.every(row => {
        const forms = row.querySelectorAll("form");
        const y = el => el.getBoundingClientRect().top + el.offsetHeight / 2;
        return forms.length === 2 && Math.abs(y(forms[0]) - y(forms[1])) <= 2;
      }));
      assert.ok(sameRow);
    }
    step = "profile_update";
    await nav(a,button(a,"在看"));
    assert.equal(await a.locator(".records article").count(),0);
    await nav(a,a.locator('.my-statuses a[href$="doing"]'));
    assert.equal(await a.locator(".records article").count(),1);
    await nav(a,a.locator('.main-nav a[href="/ranking"]'));
    const list = a.locator(".rank-list li");
    assert.ok(await list.count() >= 4);
    const row = list.filter({has:a.locator('a[href="'+detail+'?from=ranking"]')});
    assert.equal(await row.count(),1);
    for (const w of widths) await layout(a,"ranking",w);
    await nav(a,row.locator("a"));
    assert.equal(await a.locator(".back-row a").getAttribute("href"),"/ranking");
    step = "remove";
    await save(a,button(a,"取消标记"),"已取消标记");
    await bars(a,2);
    await save(a,button(a,"删除评分"),"已删除评分");
    assert.equal(await a.locator(".mine").count(),1);
    await bars(a,0);
    await save(a,button(a,"1 星"),"已保存评分");
    await a.locator(".review-editor > summary").click();
    await a.locator(".delete-review summary").click();
    await save(a,button(a,"确认删除"),"短评已删除");
    assert.equal(await a.locator(".mine").count(),0);
    await bars(a,1);
    await save(a,button(a,"删除评分"),"已删除评分");
    await bars(a,0);
    await nav(a,a.locator(".back-row a"));
    assert.equal(new URL(a.url()).pathname,"/ranking");
    await nav(a,a.locator(".me-link"));
    assert.equal(await a.locator(".records article").count(),0);
    console.log("PASS edge mobile_profile=true filter_edit=true rank_detail_return=true delete_independent=true zero_own_records=true");

    step = "without_js";
    const plain = await open(input.token,false);
    await go(plain,detail);
    await nav(plain, button(plain,"想看"));
    assert.equal(await button(plain,"想看").getAttribute("aria-pressed"),"true");
    await nav(plain,button(plain,"取消标记"));
    assert.equal(await plain.locator(".status-choices [aria-pressed=true]").count(),0);
    assert.equal(external,0);
    assert.deepEqual(errors,[]);
    console.log("PASS edge no_js=true widths="+widths.join(",")+" external_requests=0 script_or_http_errors=0 version="+browser.version());
    console.log("PJ2_S6_EDGE_OK");
  } finally {
    await browser.close();
  }
}
run().catch(err => {
  const line = (err.stack||"").match(/\.cjs:(\d+):/);
  console.log("FAILED " + step + " " + err.name + " line=" + (line ? line[1] : "unknown") + " errors=" + errors.join(","));
  process.exitCode=1;
});
