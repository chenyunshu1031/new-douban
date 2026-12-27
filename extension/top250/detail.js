"use strict";

// Chrome serializes this one function into the isolated world of the selected top frame.
// Only the explicit public-field projection is returned. No DOM serialization or link traversal.
function readSelectedMovie(expected, inspectOnly = false, doc = document, href = doc.location.href) {
  const base = "https://movie.douban.com";
  const compact = value => typeof value === "string" ? value.replace(/\s+/gu, " ").trim() : "";
  const clip = (value, limit) => {
    const chars = [...compact(value)];
    return (chars.length > limit ? chars.slice(0, limit - 1).join("").trimEnd() + "…" : chars.join("")) || null;
  };
  const subject = url => {
    try {
      const u = new URL(url, base);
      if (u.origin === base && !u.username && !u.password) {
        return /^\/subject\/([1-9]\d{0,11})\/?$/.exec(u.pathname)?.[1];
      }
    } catch {}
    return undefined;
  };
  if (!expected || subject(href) !== expected || doc.readyState !== "complete") return {error: "changed"};
  const nodes = selector => [...doc.querySelectorAll(selector)];
  const visible = node => Boolean(node?.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
    && [...node.getClientRects()].some(r => r.width > 0 && r.height > 0));
  const rendered = selector => nodes(selector).filter(visible).map(n => compact(n.innerText)).filter(Boolean);

  // A redirect or a challenge page is a hard stop, even when it contains movie metadata.
  const gate = /安全验证|访问异常|访问受限|访问过于频繁|登录豆瓣|登录\s*[-–]\s*豆瓣|验证码|请先登录|请完成验证|captcha|access denied/i;
  const stop = reason => inspectOnly ? {check: {blocked: reason, hidden: []}} : {error: "blocked", reason};
  if (gate.test(doc.title)) return stop("title");
  if (doc.querySelector('meta[http-equiv="refresh" i]')) return stop("redirect");
  if (rendered("h1, main > h2, #content > h2").some(t => gate.test(t))) return stop("heading");
  const dialogs = 'dialog[open], [role="dialog"], [aria-modal="true"], .dui-dialog, .account-form';
  if (rendered(dialogs).some(t => gate.test(t) || /登录|验证后继续|人机验证/.test(t))) return stop("dialog");

  // Do not inspect a frame's contents, form values, links or tokens. A hidden placeholder is
  // inconclusive. A visible challenge anywhere on the page always wins over public film fields.
  const signals = [
    ["captcha_image", "#captcha_image"],
    ["captcha_input", 'input[name="captcha-solution"]'],
    ["security_frame", 'iframe[src*="sec.douban.com"]'],
    ["captcha_form", 'form[action*="captcha"]'],
    ["security_form", 'form[action*="sec.douban.com"]'],
    ["login_frame", 'iframe[src*="accounts.douban.com/passport/login"]'],
    ["login_form", 'form[action*="login"] input[type="password"]']
  ];
  const hidden = new Set();
  for (const [kind, selector] of signals) {
    for (const node of nodes(selector)) {
      const frame = node.tagName === "IFRAME";
      const empty = frame && (!node.clientWidth || !node.clientHeight);
      // A form using display:contents may have visible controls but no box of its own.
      const controls = node.tagName === "FORM" && [...node.querySelectorAll("input, button, img, iframe, textarea")]
        .some(visible);
      if (controls || (!empty && visible(node))) return stop(kind);
      hidden.add(kind);
    }
  }
  const title = rendered('h1 [property="v:itemreviewed"]')[0];
  const hasPublicBody = nodes('[property="v:summary"], #comments-section #hot-comments .short').some(visible);
  if (!title || !hasPublicBody) {
    if (hidden.size) return stop("no_public_content");
    return {error: title ? "no_content" : "no_title"};
  }
  if (inspectOnly) return {check: {blocked: null, hidden: [...hidden]}};
  const array = v => Array.isArray(v) ? v : v == null ? [] : [v];
  const strings = v => [...new Set(array(v).map(compact).filter(Boolean))];
  const names = v => strings(array(v).map(entry => entry?.name));
  const scalar = v => typeof v === "number" && Number.isFinite(v) ? String(v) : compact(v) || null;
  const movies = [];
  for (const script of nodes('script[type="application/ld+json"]')) {
    try {
      const parsed = JSON.parse(script.textContent);
      movies.push(...array(parsed).filter(obj => obj?.["@type"] === "Movie"));
    } catch {} // Some pages use only the rendered properties.
  }
  if (movies.length > 1) return {error: "identity"};
  const movie = movies[0] || {};
  const declarations = [
    ...nodes('link[rel="canonical"]').map(n => n.getAttribute("href")),
    ...nodes('meta[property="og:url"]').map(n => n.getAttribute("content")),
    movie.url
  ].filter(Boolean);
  if (!declarations.length || !declarations.every(url => subject(url) === expected)) {
    return {error: "identity"};
  }
  const reviews = [], ids = new Set(), bodies = new Set();
  // The same CSS class also occurs in the personal "following" tab. Use only public hot comments.
  for (const item of nodes("#comments-section #hot-comments .comment-item")) {
    if (reviews.length === 2) break;
    const span = item.querySelector(".short");
    const cid = item.dataset.cid || /^comment-(\d+)$/.exec(item.id)?.[1];
    if (!cid || !/^\d{1,20}$/.test(cid) || ids.has(cid) || !visible(span) || span.querySelector("a")) continue;
    const raw = compact(span.innerText);
    if (!raw || /[@＠]|https?:\/\/|www\.|(?:\d[\s-]?){7}|微信|手机号|电话|QQ号|\/people\//iu.test(raw)) continue;
    const body = clip(raw, 60);
    if (bodies.has(body)) continue;
    ids.add(cid);
    bodies.add(body);
    reviews.push({comment_key: cid, body});
  }
  const synopsis = clip(rendered('[property="v:summary"]')[0], 160);
  if (!synopsis && !reviews.length) return {error: "no_content"};
  const directors = rendered('#info [rel="v:directedBy"], #info [property="v:directedBy"]');
  const genres = rendered('#info [property="v:genre"]');
  const cast = rendered('#info [rel="v:starring"], #info [property="v:starring"]');
  const tagLinks = nodes('.tags-body a[href^="/tag/"], .tags-body a[href^="https://movie.douban.com/tag/"]');
  const tags = tagLinks.filter(visible).filter(a =>
    /^(?:https:\/\/movie\.douban\.com)?\/tag\/[^/?#]+\/?$/.test(a.getAttribute("href"))
  ).map(a => a.innerText);
  const runtime = nodes('[property="v:runtime"]').find(visible);
  const duration = scalar(movie.duration);
  const minutes = /^\s*(\d{1,5})(?:\s*分钟)?\s*$/u.exec(runtime?.getAttribute("content") || runtime?.innerText || "");
  const rating = movie.aggregateRating || {};
  const visibleScore = rendered('[property="v:average"]')[0];
  return {page: {
    external_id: expected, declared_id: subject(declarations[0]), locator: base + "/subject/" + expected + "/",
    observed_at: new Date().toISOString(), title,
    year: rendered("h1 .year")[0]?.replace(/[()（）]/gu, "").trim() || null,
    directors: directors.length ? strings(directors) : names(movie.director),
    cast_names: (cast.length ? strings(cast) : names(movie.actor)).slice(0, 100),
    genres: strings(genres.length ? genres : movie.genre), member_tags: strings(tags),
    release_dates: strings(rendered('#info [property="v:initialReleaseDate"]')),
    published: strings(movie.datePublished),
    duration: duration || (minutes ? "PT" + minutes[1] + "M" : null),
    synopsis, reviews, score: visibleScore || scalar(rating.ratingValue),
    voters: rendered('[property="v:votes"]')[0] || null, structured_voters: scalar(rating.ratingCount),
    minimum: scalar(rating.worstRating), maximum: scalar(rating.bestRating)
  }};
}
