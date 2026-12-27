// Optional offline QA. Render only the user's saved document in an empty, offline Edge profile.
// stdout is a private pipe to the Python verifier. Do not redirect it to a shared test log.
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");

// Run only in the offline copy of the existing movie. Change the challenge UI, never the film.
function guardScenarios(read) {
  const url = document.querySelector('meta[property="og:url"]').content;
  const id = new URL(url).pathname.split("/")[2];
  const baseline = read(id, false, document, url).page;
  const test = (label, reason = null, hidden = []) => {
    const check = read(id, true, document, url);
    const full = read(id, false, document, url);
    if (JSON.stringify(check) !== JSON.stringify({check: {blocked: reason, hidden}})) {
      throw new Error("offline_diagnostic_" + label);
    }
    if (reason) {
      if (full.error !== "blocked" || full.reason !== reason || full.page) throw new Error("offline_stop_" + label);
    } else if (!full.page || full.page.synopsis !== baseline.synopsis
        || JSON.stringify(full.page.reviews) !== JSON.stringify(baseline.reviews)) {
      throw new Error("offline_public_" + label);
    }
    verified.push(label);
  };
  const verified = [];
  const slot = document.body.appendChild(document.createElement("div"));
  const add = (tag, attrs = {}) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    slot.append(node);
    return node;
  };
  test("normal");
  // A local about:blank fragment exercises the exact selector without a site navigation.
  const frame = add("iframe", {src: "about:blank#sec.douban.com", style: "display:none"});
  if (!document.querySelector('iframe[src*="sec.douban.com"]')) throw new Error("offline_marker");
  test("hidden_frame", null, ["security_frame"]);
  frame.style.display = "block";
  slot.style.visibility = "hidden";
  test("hidden_parent", null, ["security_frame"]);
  slot.style.visibility = "visible";
  slot.style.opacity = "0";
  test("transparent_parent", null, ["security_frame"]);
  slot.style.opacity = "1";
  frame.style.height = "0";
  test("empty_frame", null, ["security_frame"]);
  frame.style.height = "100px";
  test("visible_frame", "security_frame");
  frame.style.display = "none";
  const second = add("iframe", {src: "about:blank#sec.douban.com", "aria-hidden": "true"});
  test("visible_after_hidden", "security_frame");
  second.remove();
  const title = document.querySelector('h1 [property="v:itemreviewed"]');
  title.hidden = true;
  test("missing_movie_title", "no_public_content");
  title.hidden = false;
  const hide = add("style");
  hide.textContent = '[property="v:summary"], #comments-section #hot-comments .short {display:none!important}';
  test("missing_public_body", "no_public_content");
  hide.remove();
  const modal = add("div", {role: "dialog"});
  modal.textContent = "请先登录";
  test("visible_login", "dialog");
  modal.hidden = true;
  test("hidden_login", null, ["security_frame"]);
  slot.replaceChildren();
  const controls = [
    ["captcha_image", "img", {id: "captcha_image", width: "80", height: "25"}],
    ["captcha_input", "input", {name: "captcha-solution"}],
    ["captcha_form", "form", {action: "#captcha", style: "height:30px"}],
    ["security_form", "form", {action: "#sec.douban.com", style: "height:30px"}],
    ["login_frame", "iframe", {src: "about:blank#accounts.douban.com/passport/login"}]
  ];
  for (const [kind, tag, attrs] of controls) {
    const node = add(tag, attrs);
    slot.hidden = true;
    test("hidden_" + kind, null, [kind]);
    slot.hidden = false;
    test("visible_" + kind, kind);
    node.remove();
  }
  const form = add("form", {action: "#captcha", style: "display:contents"});
  form.append(document.createElement("button"));
  test("visible_form_child", "captcha_form");
  form.remove();
  const login = add("form", {action: "#login"});
  const input = document.createElement("input");
  input.type = "password";
  login.append(input);
  test("visible_password_form", "login_form");
  slot.replaceChildren();
  const heading = add("h1");
  heading.textContent = "访问受限";
  test("restricted_heading", "heading");
  heading.remove();
  add("meta", {"http-equiv": "refresh"});
  test("redirect_marker", "redirect");
  slot.remove();
  const oldTitle = document.title;
  document.title = "安全验证";
  test("challenge_title", "title");
  document.title = oldTitle;
  return verified;
}

async function run() {
  const [file, listFile] = process.argv.slice(2);
  const html = fs.readFileSync(file, "utf8");
  const board = JSON.parse(fs.readFileSync(listFile, "utf8"));
  assert.equal(board.method, "top250_visible_dom");
  const reader = fs.readFileSync("extension/top250/detail.js", "utf8");
  const selected = fs.readFileSync("extension/top250/selected.js", "utf8");
  const browser = await chromium.launch({channel: "msedge", headless: true, chromiumSandbox: true,
    args: ["--disable-background-networking", "--disable-sync"]});
  let result, guard;
  try {
    const context = await browser.newContext({offline: true, javaScriptEnabled: false, serviceWorkers: "block"});
    const page = await context.newPage();
    const network = [];
    await context.route("**/*", route => { network.push(route.request().resourceType()); return route.abort(); });
    const policy = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
      + 'style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">';
    await page.setContent(policy + html, {waitUntil: "domcontentloaded"});
    // The archived page declares its actual canonical URL. It is a string input, not a navigation.
    result = await page.evaluate(reader + '\n;(() => {\n'
      + 'const url = document.querySelector(\'meta[property="og:url"]\').content;\n'
      + 'const id = new URL(url).pathname.split("/")[2];\n'
      + 'return readSelectedMovie(id, false, document, url);\n})()');
    if (!result?.page) throw new Error("offline_" + (result?.error || "not_parsed"));
    guard = await page.evaluate(reader + "\n;(" + guardScenarios.toString() + ")(readSelectedMovie)");
    // Restrict the same local document to other comment tabs. Never harvest those as public excerpts.
    const checks = await page.evaluate(reader + '\n;(() => {\n'
      + 'const url = document.querySelector(\'meta[property="og:url"]\').content;\n'
      + 'const id = new URL(url).pathname.split("/")[2];\n'
      + 'const hot = document.querySelector("#comments-section #hot-comments");\n'
      + 'const other = document.querySelector("#comments-section #following-comments");\n'
      + 'hot.id = "excluded"; other.style.display = "block";\n'
      + 'const count = readSelectedMovie(id, false, document, url).page.reviews.length;\n'
      + 'const changed = readSelectedMovie(id, false, document, "about:blank").error;\n'
      + 'document.title = "安全验证";\n'
      + 'return {count, changed, blocked: readSelectedMovie(id, false, document, url).error};\n})()');
    assert.deepEqual(checks, {count: 0, changed: "changed", blocked: "blocked"});
    assert.equal(page.url(), "about:blank");
    assert.equal(network.length, 0);
  } finally {
    await browser.close();
  }

  // Unit tests exercise selection only, using real board IDs. There are no live tabs here.
  const id = result.page.external_id;
  const movies = board.records.map(row => ({id: row.external_id, ready: false}));
  const tabs = board.records.map((row, index) => ({
    id: index + 1, url: row.locator, highlighted: true, status: "complete"
  }));
  const current = tabs.find(t => t.url === result.page.locator);
  assert.ok(current);
  const second = tabs.find(t => t !== current);
  const pool = [current, {...current, id: 11}, {...second, id: 12, highlighted: false},
    {...second, id: 13, discarded: true}, {...second, id: 14, frozen: true},
    {...second, id: 15, status: "loading"}, {...second, id: 16, url: board.list_url}];
  const called = [];
  const context = vm.createContext({
    chrome: {
      permissions: {contains: async () => true},
      tabs: {query: async args => {
        assert.ok(args.highlighted && args.windowId === 1 && args.url === "https://movie.douban.com/subject/*");
        return pool;
      }},
      scripting: {executeScript: async args => {
        assert.equal(args.target.tabId, current.id);
        assert.equal(args.args[0], id);
        assert.equal(args.world, "ISOLATED");
        assert.equal(args.target.frameIds[0], 0);
        called.push(current.id);
        return [{result}];
      }}
    },
    forward: async msg => {
      if (msg.op === "plan") return {ok: true, movies, snapshot: board.observed_at};
      assert.equal(msg.op, "details");
      assert.equal(msg.pages.length, 1);
      assert.equal(msg.pages[0].external_id, id);
      return {ok: true, accepted: [id], errors: [], skipped: 0};
    }
  });
  vm.runInContext(reader + "\n" + selected, context);
  const all = context.candidates(tabs, movies);
  assert.equal(all.targets.length, 10);
  // Only the ranking plan may be sent. Diagnostic results stay out of the merge handler.
  const send = context.forward;
  const inject = context.chrome.scripting.executeScript;
  const ops = [];
  context.forward = async message => {
    ops.push(message.op);
    return send(message);
  };
  context.chrome.scripting.executeScript = async args => {
    assert.equal(args.args[1], true);
    assert.equal(args.target.tabId, current.id);
    return [{result: {check: {blocked: null, hidden: ["security_frame"]}}}];
  };
  const inspect = await context.collectSelected(1, true);
  assert.deepEqual(ops, ["plan"]);
  assert.equal(inspect.checks[0].hidden[0], "security_frame");
  assert.ok(!JSON.stringify(inspect).includes("synopsis") && !inspect.accepted);
  context.chrome.scripting.executeScript = async () => [{result}];
  const unexpected = await context.collectSelected(1, true);
  assert.equal(unexpected.errors[0].error, "unreadable");
  assert.deepEqual(ops, ["plan", "plan"]);
  context.chrome.scripting.executeScript = inject;
  context.forward = send;
  const batch = await context.collectSelected(1);
  assert.equal(batch.stats.duplicates, 1);
  assert.equal(batch.stats.unavailable, 3);
  assert.equal(batch.stats.outside, 1);
  assert.deepEqual(called, [current.id]);
  movies.find(m => m.id === id).ready = true;
  const reuse = await context.collectSelected(1);
  assert.equal(reuse.stats.reused, 1);
  assert.deepEqual(called, [current.id]);
  movies.find(m => m.id === id).ready = false;
  let queries = 0;
  context.chrome.tabs.query = async () => ++queries === 1 ? [current] : [];
  const changed = await context.collectSelected(1);
  assert.equal(changed.errors[0].error, "changed");
  assert.deepEqual(called, [current.id]);
  context.chrome.tabs.query = async () => [second, current];
  const successful = context.chrome.scripting.executeScript;
  context.chrome.scripting.executeScript = async args => args.target.tabId === second.id
    ? [{result: {error: "blocked"}}] : successful(args);
  const mixed = await context.collectSelected(1);
  assert.equal(mixed.errors.length, 1);
  assert.equal(mixed.errors[0].error, "blocked");
  assert.deepEqual(mixed.accepted, [id]);
  assert.deepEqual(called, [current.id, current.id]);
  context.chrome.permissions.contains = async () => false;
  assert.equal((await context.collectSelected(1)).error, "permission");
  assert.deepEqual(called, [current.id, current.id]);
  process.stdout.write(JSON.stringify({mode: "offline_saved_html", browser: browser.version(),
    candidates: all.targets.length, network: 0, guard, page: result.page}));
}
run().catch(error => {
  const code = /^offline_[a-z_]+$/.test(error.message) ? error.message : error.name;
  process.stderr.write("FAIL " + code + " line=" + (error.stack?.match(/selected_details\.cjs:(\d+)/)?.[1] || ""));
  process.exitCode = 1;
});
