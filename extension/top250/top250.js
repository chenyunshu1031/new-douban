// Injected only after a toolbar action. No navigation, subresources, HTML export or detail requests.
(() => {
  "use strict";
  const base = "https://movie.douban.com";
  const here = new URL(location.href);
  if (window.top !== window || here.origin !== base || !/^\/top250\/?$/.test(here.pathname)
      || !here.searchParams.getAll("start").every(v => v === "0")
      || !here.searchParams.getAll("filter").every(v => v === "")) {
    return {error: "wrong_page"};
  }
  if (/登录豆瓣|登录 - 豆瓣|验证|访问异常|访问受限|访问过于频繁|captcha|access denied/i.test(document.title)
      || document.querySelector('input[name="captcha-solution"], #captcha_image')) {
    return {error: "blocked"};
  }
  // Visibility means rendered in the document, including items the user can scroll to.
  function visible(node) {
    return node?.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      && node.getClientRects().length > 0;
  }
  function rendered(node) {
    return visible(node) ? node.innerText.trim() : "";
  }
  const compact = value => value.replace(/\s+/gu, " ").trim();
  const nodes = [...document.querySelectorAll("ol.grid_view > li")].filter(visible).slice(0, 10);
  if (nodes.length !== 10) return {error: "need_ten_rows"};
  const observed = new Date().toISOString();
  const records = [];
  const seen = new Set();
  for (const [index, node] of nodes.entries()) {
    const rank = index + 1;
    const get = selector => rendered(node.querySelector(selector));
    const link = node.querySelector(".hd a[href]");
    const heading = compact(rendered(link));
    const title = compact(get(".hd a .title"));
    if (get(".pic em") !== String(rank) || !heading || !title) return {error: "heading", rank};
    const url = new URL(link.href);
    const match = /^\/subject\/([1-9][0-9]{0,11})\/?$/.exec(url.pathname);
    if (url.origin !== base || url.username || url.password || !match || seen.has(match[1])) {
      return {error: "movie_link", rank};
    }
    seen.add(match[1]);
    // Extract the displayed text, even if the site rearranges wrappers or uses <br> + empty lines.
    const lines = rendered(node).split(/\r?\n/u).map(compact).filter(Boolean);
    const creditsLine = lines.find(line => /^导演\s*[:：]/u.test(line));
    const metaLine = lines.find(line => /^[1-9]\d{3}\s*\/[^/]+\/.+/u.test(line));
    const info = compact(get(".bd p:not(.quote)") || lines.join(" "));
    const pair = info.match(/(导演\s*[:：].*?)\s+([1-9]\d{3}\s*\/\s*[^/]+\s*\/\s*[^0-9]+?)(?=\s*(?:\d+\.\d|$))/u);
    const credits = metaLine ? creditsLine : pair?.[1];
    const metadata = metaLine || pair?.[2];
    if (!credits || !metadata) return {error: "credits", rank};
    const spans = [...node.querySelectorAll("span")].map(rendered).map(compact);
    const combined = lines.join(" ").match(/((?:10|\d)\.\d)\s*([\d,，]+\s*人评价)/u);
    const score = get(".rating_num") || spans.find(s => /^(?:10|\d)\.\d$/u.test(s)) || combined?.[1];
    const voters = spans.find(s => /^[\d,，]+\s*人评价$/u.test(s)) || combined?.[2];
    if (!score || !voters) return {error: "rating", rank};
    records.push({
      rank, locator: base + "/subject/" + match[1] + "/", title, heading,
      badge: get(".hd").includes("[可播放]") ? "[可播放]" : null,
      credits: compact(credits), metadata: compact(metadata), score, voters,
      quote: compact(get(".quote") || get(".inq")) || null
    });
  }
  return {source: "douban_movie", method: "top250_visible_dom", synthetic: false,
    list_url: base + "/top250", observed_at: observed, detail_requests: 0, records};
})();
