// Called only by the rollback suite. New isolated Edge contexts with disposable test sessions.
"use strict";
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const fs=require("node:fs"), path=require("node:path");
const input=JSON.parse(fs.readFileSync(0,"utf8"));
assert.ok(Number.isInteger(input.port) && input.port>1024 && input.port<=65535 && input.port!==8012);
const [aid,bid]=input.users, [first,second]=input.movies;
for(const id of [...input.users,first,second]) assert.ok(Number.isSafeInteger(id) && id>0);
const origin="http://127.0.0.1:"+input.port;
const output=path.resolve(__dirname,"../../..","02_实验过程与证据",input.journey?"S8":"S7",
  "edge-"+new Date().toISOString().replace(/[-:.]/g,""));
let step="launch", foreign=0;
const errors=[], sizes=[1440,1024,820,768,390,320];
async function run(){
  const browser=await chromium.launch({channel:"msedge",headless:true,chromiumSandbox:true,
    args:["--disable-background-networking","--disable-sync"]});
  try {
    if(input.shots) {
      fs.mkdirSync(output,{recursive:true});
      console.log("SHOTS "+path.basename(output));
    }
    const open=async (token,js=true)=>{
      const context=await browser.newContext({serviceWorkers:"block",javaScriptEnabled:js,locale:"zh-CN",
        reducedMotion:"reduce",viewport:{width:1440,height:940}});
      if(token){
        assert.match(token,/^[\w-]{43}$/);
        await context.addCookies([{url:origin,name:"pj2_session",value:token,httpOnly:true,sameSite:"Lax"}]);
      }
      await context.route("**/*",r=>{
        if(new URL(r.request().url()).origin===origin) return r.continue();
        foreign++;
        return r.abort();
      });
      const p=await context.newPage();
      p.setDefaultTimeout(6000);
      p.on("pageerror",()=>errors.push("script"));
      p.on("response",r=>{if(r.status()>=400) errors.push(r.status());});
      return p;
    };
    const go=async(p,url)=>assert.equal((await p.goto(origin+url)).status(),200);
    const nav=async(p,item)=>Promise.all([p.waitForEvent("domcontentloaded"),item.click()]);
    const btn=(p,name)=>p.getByRole("button",{name,exact:true});
    const tab=(p,link)=>p.locator('.social-nav a[href="'+link+'"]');
    const layout=async(p,name,capture=true)=>{
      for(const width of sizes){
        step=name+"_"+width;
        await p.setViewportSize({width,height:width<500?844:940});
        await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        const fit=await p.evaluate(()=>{
          const nodes=[...document.querySelectorAll(".bar a,.social-nav,main a,main button,main input,main select,main textarea,main h1,main summary")];
          const within=n=>{
            // Chromium can retain layout boxes for controls inside collapsed details.
            if(n.closest("details:not([open]) > :not(summary)")) return true;
            const box=n.getBoundingClientRect();
            return !box.width || (box.left>=-1 && box.right<=innerWidth+1);
          };
          const outside=nodes.find(n=>!within(n));
          if(outside){
            const box=outside.getBoundingClientRect();
            return outside.localName+"_"+[Math.round(box.left),Math.round(box.right)].join("_");
          }
          if(document.documentElement.scrollWidth>innerWidth) return "page_"+document.documentElement.scrollWidth;
          return document.querySelectorAll("h1").length===1?"":"heading";
        });
        if(fit) {
          errors.push(fit);
          if(input.shots) await p.screenshot({path:path.join(output,step+"_failed.png"),fullPage:true});
          assert.fail("layout");
        }
        if(capture && input.shots && [1440,390,320].includes(width)) {
          await p.evaluate(()=>window.scrollTo(0,0));
          await p.screenshot({path:path.join(output,step+".png"),fullPage:true,animations:"disabled"});
        }
      }
    };
    const listForm=async(editor,name,description)=>{
      await editor.locator(":scope > summary").click();
      await editor.locator("input[name=name]").fill(name);
      await editor.locator("textarea[name=description]").fill(description);
    };
    const react=async(p,block,expected)=>{
      const control=block.locator("button.like-control");
      const [r]=await Promise.all([p.waitForResponse(r=>r.url().endsWith("/like")&&r.request().method()==="POST"),
        control.click()]);
      assert.equal(r.status(),200);
      await block.locator(".like-count").filter({hasText:new RegExp("^"+expected+"$")}).waitFor();
      assert.equal(await control.getAttribute("aria-pressed"),String(expected>0));
    };
    if(input.journey) {
      await require("./journey_browser.cjs")({open,go,nav,btn,tab,layout,listForm,react,stage:s=>{step=s;}});
      assert.equal(foreign,0);
      assert.deepEqual(errors,[]);
      console.log("PASS edge widths="+sizes.join(",")+" external_requests=0 script_http_errors=0 version="+browser.version());
      console.log("PJ2_S8_EDGE_OK");
      return;
    }
    const a=await open(input.tokens[0]),b=await open(input.tokens[1]),guest=await open();
    step="profile";
    await go(a,"/me");
    await nav(a,a.locator('.profile-social a[href="/feed"]'));
    await nav(a,tab(a,"/people"));
    const member=p=>p.locator('[data-member="'+bid+'"]');
    await nav(a,member(a).locator(".person-name"));
    assert.equal(new URL(a.url()).pathname,"/people/"+bid);
    assert.equal(await a.locator(".event").count(),1);
    await nav(a,a.locator(".follow-form button"));
    assert.equal(await a.locator(".follow-form button").getAttribute("value"),"unfollow");
    await layout(a,"member");
    step="network";
    await nav(a,tab(a,"/following"));
    assert.equal(await member(a).count(),1);
    await go(b,"/followers");
    assert.equal(await b.locator('[data-member="'+aid+'"]').count(),1);
    await nav(b,b.locator(".follow-form button"));
    await go(a,"/followers");
    assert.equal(await member(a).count(),1);
    await nav(a,tab(a,"/feed"));
    const timeline=()=>a.locator(".event").evaluateAll(nodes=>nodes.map(n=>n.dataset.event));
    const order=await timeline();
    assert.equal(order.length,2);
    assert.ok(order[0].startsWith("rating-") && order[1].startsWith("review-"));
    step="reactions";
    await go(b,"/movies/"+first);
    const personal=b.locator(".local-entry").filter({has:b.locator(".mine")});
    assert.equal(await personal.locator(".like-form").count(),0);
    assert.equal(await b.locator(".external .reaction").count(),0);
    await react(a,a.locator('.event[data-event^="review-"]'),1);
    await personal.locator(".like-count").filter({hasText:/^1$/}).waitFor({timeout:13000});
    const plainA=await open(input.tokens[0],false);
    await go(plainA,"/feed");
    const plainHeart=plainA.locator(".like-control");
    await nav(plainA,plainHeart);
    assert.equal(await plainHeart.getAttribute("aria-pressed"),"false");
    assert.equal(await plainA.locator(".like-count").innerText(),"0");
    await nav(plainA,plainHeart);
    assert.equal(await plainA.locator(".like-count").innerText(),"1");
    const accountB=await open(input.tokens[1],false);
    await go(accountB,"/me?tab=body");
    assert.equal(await accountB.locator(".like-count").innerText(),"1");
    assert.equal(await accountB.locator(".like-form").count(),0);
    await accountB.context().close();
    await plainA.context().close();
    await go(guest,"/people/"+bid);
    assert.equal(await guest.locator(".like-form").count(),0);
    assert.equal(await guest.locator(".like-count").innerText(),"1");
    await go(a,"/movies/"+first);
    const authored=a.locator(".local-entry").filter({has:a.locator('a[href="/people/'+bid+'"]')});
    assert.equal(await authored.locator("button.like-control").getAttribute("aria-pressed"),"true");
    await react(a,authored,0);
    await react(a,authored,1);
    await personal.locator(".mine").click();
    await b.locator(".editor-form textarea").fill("修改后的观影笔记，原发表时间保留。");
    await btn(b,"保存修改").click();
    await b.locator(".saved").filter({hasText:"短评已更新"}).waitFor();
    await go(a,"/feed");
    assert.deepEqual(await timeline(),order);
    assert.ok((await a.locator('.event[data-event^="review-"]').innerText()).includes("修改后的观影笔记"));
    await layout(a,"feed");
    console.log("PASS edge profiles=true following_followers=true like_unlike_live_two_sessions=true own_and_external_hidden=true feed_edit_stable=true");

    step="collections";
    await nav(a,tab(a,"/collections"));
    const create=a.locator(".community > .list-editor");
    await listForm(create,"周末放映室","把喜欢的故事放在一起。");
    await nav(a,btn(create,"创建豆列"));
    const listPath=new URL(a.url()).pathname;
    assert.match(listPath,/^\/collections\/\d+$/);
    const timestamp=await a.locator(".collection-head time").getAttribute("datetime");
    const editor=a.locator(".list-tools .list-editor");
    await listForm(editor,"周末的两部电影","关于选择、记忆与人生。");
    await layout(a,"edit",false);
    await nav(a,btn(editor,"保存修改"));
    assert.equal(new URL(a.url()).pathname,listPath);
    assert.equal(await a.locator(".collection-head time").getAttribute("datetime"),timestamp);
    const add=a.locator(".add-item");
    await add.locator("summary").click();
    await add.locator("select").selectOption(String(first));
    await layout(a,"add",false);
    await nav(a,btn(add,"确认添加"));
    assert.equal(await a.locator('.add-item option[value="'+first+'"]').count(),0);
    const entry=a.locator('.list-movie[data-work="'+first+'"]');
    const reason=entry.locator(".reason-editor");
    await reason.locator("summary").click();
    await reason.locator("textarea").fill("很适合安静地看第二遍。");
    await layout(a,"reason");
    await nav(a,btn(reason,"保存推荐语"));
    assert.equal(await entry.locator(".recommendation").innerText(),"很适合安静地看第二遍。");
    await go(a,"/movies/"+second);
    const choose=a.locator(".save-movie");
    await choose.locator(":scope > summary").click();
    await choose.locator("select").selectOption(listPath.split("/").pop());
    await choose.locator(":scope > form textarea").fill("和朋友聊聊电影里的选择。");
    await layout(a,"save",false);
    await nav(a,btn(choose,"加入选中豆列"));
    assert.equal(await a.locator(".list-movie").count(),2);
    await layout(a,"collection");
    await go(a,"/movies/"+first);
    await choose.locator(":scope > summary").click();
    assert.equal(await choose.locator("select").count(),0);
    await nav(a,choose.locator(".already-in"));
    assert.equal(new URL(a.url()).pathname,listPath);
    step="public_list";
    await go(b,"/people/"+aid);
    await nav(b,b.locator(".list-card h3 a"));
    assert.equal(await b.locator(".list-movie").count(),2);
    assert.equal(await b.locator(".list-tools,.item-tools").count(),0);
    await go(guest,listPath);
    assert.equal(await guest.locator("main form").count(),0);
    await layout(guest,"public");
    step="profile_lists";
    await go(a,"/me?tab=lists");
    await layout(a,"lists");
    await nav(a,a.locator(".list-card h3 a"));
    await nav(a,btn(entry,"移出豆列"));
    assert.equal(await a.locator(".list-movie").count(),1);
    const erase=async()=>{
      await a.locator(".remove-list summary").click();
      await layout(a,"confirm",false);
      await nav(a,btn(a,"确认删除豆列"));
      assert.equal(await a.locator(".list-card").count(),0);
    };
    await erase();
    await go(a,"/movies/"+first);
    await choose.locator(":scope > summary").click();
    await listForm(choose.locator(".list-editor"),"从电影创建","自动收录首部电影");
    await nav(a,btn(choose,"创建并加入"));
    assert.equal(await a.locator(".list-movie").count(),1);
    await erase();
    console.log("PASS edge no_js_likes=true own_profile_count=true already_in_link=true");
    console.log("PASS edge lists_create_edit=true movie_save=true optional_reason=true public_read_only=true remove_delete=true create_with_movie=true");
    step="delete_unfollow";
    await go(b,"/movies/"+first);
    await b.locator(".review-editor > summary").click();
    await b.locator(".delete-review summary").click();
    await btn(b,"确认删除").click();
    await b.locator(".saved").filter({hasText:"短评已删除"}).waitFor();
    await go(a,"/feed");
    assert.deepEqual(await timeline(),[order[0]]);
    await nav(a,tab(a,"/following"));
    await nav(a,member(a).locator("button"));
    assert.equal(await a.locator(".member").count(),0);
    await nav(a,tab(a,"/feed"));
    assert.equal((await timeline()).length,0);
    const plain=await open(input.tokens[1],false);
    await go(plain,"/following");
    await nav(plain,plain.locator(".member button"));
    assert.equal(await plain.locator(".member").count(),0);
    assert.equal(foreign,0);
    assert.deepEqual(errors,[]);
    console.log("PASS edge deletion_and_unfollow=true no_js=true widths="+sizes.join(",")+" external_requests=0 script_http_errors=0 version="+browser.version());
    console.log("PJ2_S7_EDGE_OK");
  }finally{ await browser.close(); }
}
run().catch(e=>{
  const line=(e.stack||"").match(/\.cjs:(\d+):/);
  console.log("FAILED "+step+" "+e.name+" line="+(line?line[1]:"unknown")+" errors="+errors.join(","));
  process.exitCode=1;
});
