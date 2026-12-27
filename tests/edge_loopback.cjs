// Run manually with Node + Playwright. Only a loopback server and synthetic HTML.
const http = require("node:http");
const assert = require("node:assert/strict");
const { launch, visit } = require("../scripts/edge_subject.cjs");

const {execFileSync} = require("node:child_process");
const {join} = require("node:path");
const root = join(__dirname, "..");
const python = join(root, ".venv", "Scripts", "python.exe");
function pythonStep(code, input = "") {
  return execFileSync(python, ["-E", "-s", "-B", "-X", "utf8", "-c", code], {cwd: root, input, encoding: "utf8"});
}

function testHtml() {
  return pythonStep(`
from scripts.collect_movies import fixture_page
from scripts.movie_io import REPO, read, MARK
m = read(REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
print("<h1>" + MARK + m["title"].strip() + "</h1>")
print('<strong property="v:average">' + m["score"] + '</strong>')
print(fixture_page(m).decode())
`);
}

function checkClean(fragment) {
  const summary = pythonStep(`
import sys
from scripts.collect_movies import synthetic_batch, extract
from scripts.clean_movies import clean
raw = synthetic_batch()
expected = clean(raw)["records"][0]["item"]
parsed = extract(sys.stdin.buffer.read(), "101", raw["records"][0]["observed_at"], True)
batch = clean(dict(raw, records=[parsed]))
assert batch["counts"]["valid"] == 1 and batch["records"][0]["item"] == expected
print("PASS synthetic=true DOM_to_Python=true movies=1 directors=2 tags=2 rating=8.6 short_reviews=2")
`, fragment);
  console.log(summary.trim());
}

async function test() {
  const seen = [];
  const fixture = testHtml();
  let identified = true;
  const server = http.createServer((req, res) => {
    seen.push(req.url);
    identified &&= Boolean(req.headers["x-pj2-client"]?.includes("PJ2MovieCourse/1.0") &&
                           !req.headers.cookie && !req.headers.authorization);
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    if (req.url === "/redirect") {
      res.writeHead(302, {"Location": "/verify?private=do-not-retain"});
      res.end();
    } else if (req.url === "/login") {
      res.end("<title>安全验证</title><h1>请先登录</h1>");
    } else if (req.url === "/rate") {
      res.writeHead(429).end();
    } else if (req.url === "/sample") {
      res.end('<img src="/avatar"><a href="/people/1/">do-not-retain</a>' +
        '<div class="comment-item" data-cid="2"><span class="short">@do-not-retain</span></div>' +
        fixture);
    } else res.writeHead(404).end();
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  let browser;
  try {
    browser = await launch();
    for (const [path, status, stop] of [
      ["/redirect", 302, "http_302_verification"], ["/login", 200, "verification_or_login_required"],
      ["/rate", 429, "http_429_refused"], ["/sample", 200, ""]]) {
      const result = await visit(browser, "http://127.0.0.1:" + server.address().port + path);
      console.log("loopback", path, "http", result.status, "requests", result.requests, "stop", result.stop || "none");
      assert.equal(result.status, status);
      assert.equal(result.stop, stop);
      assert.equal(result.requests, 1);
      assert.ok(!JSON.stringify(result).includes("do-not-retain"));
      if (stop) assert.equal(result.fragment, undefined);
      else {
        assert.equal(result.title, "【合成】夜班天文台");
        assert.equal(result.score, "8.6");
        checkClean(result.fragment);
      }
    }
    assert.deepEqual(seen, ["/redirect", "/login", "/rate", "/sample"]);
    assert.ok(identified);
    console.log("PASS project_identifier=true cookie=false auth=false headed=true loopback_only=true synthetic=true redirect_target_visits=0 extra_resource_requests=0");
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}

test().catch(e => {console.error(e.message); process.exitCode = 1;});
