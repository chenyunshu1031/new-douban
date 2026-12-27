"""Jinja2 movie catalog and accounts. The launcher supplies two role-bound connections."""
from datetime import timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import psycopg
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import activity, community
from .accounts import Accounts, DuplicateUser, InvalidLogin, InvalidSession
from .catalog import Filters, MAX_ID, art, positive
from .security import (LIFETIME, NONCE, SESSION, TOKEN, FormLimit, check_password,
                       display_name, form_proof, new_token, session_digest, username_key, valid_proof)

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8012
ORIGIN = f"http://{HOST}:{PORT}"
BEIJING = timezone(timedelta(hours=8))
TABS = {"all": "全部记录", "status": "标记", "stars": "评分", "body": "短评", "lists": "豆列"}
FIELDS = {
    "/login": {"username", "password"},
    "/register": {"username", "password", "confirm", "nickname"},
    "/logout": {"scope"},
}
MESSAGES = {
    400: "表单内容不完整，请返回后重新填写。",
    401: "请先登录再进行这项操作。",
    403: "页面凭证已失效，请刷新页面后重试。",
    404: "没有找到这个页面。",
    405: "请通过页面上的按钮完成操作。",
    413: "提交内容过长，请检查后重试。",
    415: "请使用网页表单提交。",
    429: "操作过于频繁，请稍等一分钟再试。",
    503: "暂时无法连接数据库，请稍后重试。",
}
templates = Jinja2Templates(directory=str(ROOT / "templates"))
templates.env.globals.update(statuses=activity.STATUS, review_limit=activity.REVIEW_LIMIT, social=True)
templates.env.filters["art"] = art
templates.env.filters["number"] = lambda v: format(v, ",")
templates.env.filters["score"] = lambda v: str(Decimal(str(v)).quantize(Decimal(".1"), rounding=ROUND_HALF_UP))
templates.env.filters["localdate"] = lambda dt: dt.astimezone(BEIJING).strftime("%Y 年 %m 月 %d 日")
templates.env.filters["localtime"] = lambda dt: dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def redirect(url):
    return RedirectResponse(url, status_code=303)


def clear_session(url):
    response = redirect(url)
    response.delete_cookie(SESSION, httponly=True, samesite="lax")
    response.delete_cookie(NONCE, httponly=True, samesite="strict")
    return response


def create_app(accounts: Accounts, *, port=PORT):
    authority = f"{HOST}:{port}"
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, debug=False)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    secret = secrets.token_bytes(32)
    limiter = FormLimit()

    def error_page(request, status, message=None):
        headers = {"Retry-After": "60"} if status == 429 else {}
        return templates.TemplateResponse(request, "error.html",
            {"message": message or MESSAGES.get(status, "操作未完成，请稍后重试。")},
            status_code=status, headers=headers)

    @app.middleware("http")
    async def local_request(request, call_next):
        if request.headers.get("host") != authority:
            response = error_page(request, 400)
        elif request.method == "POST" and request.headers.get("origin") != f"http://{authority}":
            response = error_page(request, 403)
        else:
            response = await call_next(request)
        response.headers.update({
            "Cache-Control": ("private, max-age=3600" if request.url.path.startswith("/static/")
                              and response.status_code == 200 else "no-store"), "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                       "frame-ancestors 'none'; form-action 'self'",
        })
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return error_page(request, exc.status_code)

    @app.exception_handler(community.Problem)
    async def community_error(request, exc):
        return error_page(request, exc.code, str(exc))

    @app.exception_handler(psycopg.Error)
    @app.exception_handler(ConnectionError)
    async def storage_error(request, exc):
        # Database details can contain protected values. Never reflect them in HTTP.
        return error_page(request, 503)

    def page(request, template, action, status=200, **context):
        nonce = request.cookies.get(NONCE, "")
        if not TOKEN.fullmatch(nonce):
            nonce = new_token()
        raw = request.cookies.get(SESSION, "")
        context["csrf"] = form_proof(secret, nonce, raw, action)
        context["proof"] = lambda path: form_proof(secret, nonce, raw, path)
        if action == "/logout":
            # Each profile editor submits to exactly one movie, just like the detail page.
            context["movie_proof"] = lambda key: form_proof(secret, nonce, raw, f"/movies/{key}/activity")
        response = templates.TemplateResponse(request, template, context, status_code=status)
        response.set_cookie(NONCE, nonce, max_age=LIFETIME, httponly=True, samesite="strict")
        return response

    async def read_form(request: Request):
        route = request.scope["route"].path
        social_form = community.FORMS.get(route)
        movie_action = route == "/movies/{work_id}/activity"
        if (movie_action or social_form) and not session_digest(request.cookies.get(SESSION, "")):
            raise HTTPException(401)
        if social_form and request.query_params:
            raise HTTPException(400)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            raise HTTPException(415)
        size = request.headers.get("content-length", "")
        # Up to 4000 Unicode characters after form URL decoding.
        limit = 65536 if movie_action or social_form else 16384
        if not size.isascii() or not size.isdigit() or len(size) > 5 or int(size) > limit:
            raise HTTPException(413)
        action = request.url.path
        fields = await request.form()
        if not valid_proof(secret, request.cookies.get(NONCE, ""), request.cookies.get(SESSION, ""),
                           action, fields.get("csrf", "")):
            raise HTTPException(403)
        allowed = social_form[1] if social_form else {"op", "value"} if movie_action else FIELDS[action]
        if set(fields) != allowed | {"csrf"} or len(fields.multi_items()) != len(fields):
            raise HTTPException(400)
        if action in ("/login", "/register") and not limiter.allow():
            raise HTTPException(429)
        return fields

    def public_page(request, template, **context):
        raw = request.cookies.get(SESSION, "")
        viewer = None
        digest = session_digest(raw)
        if digest:
            try:
                viewer = accounts.viewer(digest)
            except InvalidSession:
                pass  # Expired sessions can still use the public catalog as guests.
        response = templates.TemplateResponse(request, template, {**context, "person": viewer})
        if raw and not viewer:
            response.delete_cookie(SESSION, httponly=True, samesite="lax")
        return response

    @app.get("/")
    @app.get("/movies")
    def index(request: Request):
        try:
            filters = Filters.parse(request.query_params)
            if filters.ranked:
                return redirect("/ranking")
        except ValueError:
            return error_page(request, 400, "请检查片名、标签或页码后再试。")
        home = request.url.path == "/" and filters == Filters()
        result = accounts.browse(filters, home=home)
        if result["page"] != filters.page:
            return redirect(filters.link(page=result["page"]))
        return public_page(request, "catalog.html", filters=filters, home=home,
                           auth_suffix="" if home else filters.auth_suffix(), **result)

    @app.get("/ranking")
    def ranking(request: Request):
        return public_page(request, "ranking.html", ranked=True, films=accounts.ranking(),
                           auth_suffix="?next=/ranking")

    @app.get("/community")
    def community_home(request: Request):
        return redirect("/feed" if request.cookies.get(SESSION) else "/collections")

    @app.get("/collections", name="collections")
    @app.get("/collections/{target}", name="collection")
    @app.get("/people", name="people")
    @app.get("/people/{target}", name="user")
    @app.get("/feed", name="feed")
    @app.get("/following", name="following")
    @app.get("/followers", name="followers")
    def social_page(request: Request):
        section = request.scope["route"].name
        raw = request.cookies.get(SESSION, "")
        digest = session_digest(raw)
        private = section in {"feed", "following", "followers"}
        if private and not digest:
            return clear_session("/login?next=" + request.url.path)
        try:
            target = positive(request.path_params["target"], MAX_ID) if request.path_params else None
        except ValueError:
            raise HTTPException(404)
        try:
            context = accounts.social(digest, section, target)
        except InvalidSession:
            if private:
                return clear_session("/login?notice=expired&next=" + request.url.path)
            context = accounts.social(None, section, target)
        context["auth_suffix"] = "?next=" + request.url.path
        context["notice"] = community.NOTICES.get(request.query_params.get("saved"))
        if context["person"]:
            return page(request, "community.html", request.url.path, **context)
        response = templates.TemplateResponse(request, "community.html", context)
        if raw:
            response.delete_cookie(SESSION, httponly=True, samesite="lax")
        return response

    @app.get("/reviews/likes")
    def likes(request: Request):
        values = request.query_params.getlist("id")
        if set(request.query_params) != {"id"} or not 1 <= len(values) <= 50:
            raise HTTPException(400)
        ids = list(dict.fromkeys(community.key(v) for v in values))
        digest = session_digest(request.cookies.get(SESSION, ""))
        try:
            return JSONResponse(accounts.reactions(digest, ids))
        except InvalidSession:
            return JSONResponse(accounts.reactions(None, ids))

    def social_submit(request: Request, fields=Depends(read_form)):
        kind, _ = community.FORMS[request.scope["route"].path]
        ids = {name: community.key(value) for name, value in request.path_params.items()}
        digest = session_digest(request.cookies[SESSION])
        try:
            target = accounts.social_change(digest, kind, ids, fields)
            if kind == "react" and request.headers.get("accept") == "application/json":
                return JSONResponse(accounts.reactions(digest, [ids["review"]]))
            notice = fields["op"] if kind == "connect" else kind
            if notice in community.NOTICES:
                target += ("&" if "?" in target else "?") + "saved=" + notice
            return redirect(target)
        except InvalidSession:
            return clear_session("/login?notice=expired")

    for path, (action, _) in community.FORMS.items():
        app.add_api_route(path, social_submit, methods=["POST"], name="social_" + action)

    @app.get("/movies/{work_id}")
    def movie_detail(request: Request, work_id: str):
        try:
            key = positive(work_id, MAX_ID)
        except ValueError:
            raise HTTPException(404)
        try:
            filters = Filters.parse(request.query_params)
            reviews = positive(request.query_params.get("reviews", "1"))
        except ValueError:
            return error_page(request, 400, "请检查查询条件或短评页码后再试。")
        raw = request.cookies.get(SESSION, "")
        digest = session_digest(raw)
        try:
            data = accounts.movie(key, reviews, digest) if digest else accounts.movie(key, reviews)
        except InvalidSession:
            data = accounts.movie(key, reviews)
        if data is None:
            return error_page(request, 404, "没有找到这部电影，可能已下架。")
        if reviews != data["review_page"]:
            return redirect(filters.link(key, reviews=data["review_page"]) + "#local-reviews")
        data["back_link"], data["back_title"] = filters.back()
        data["auth_suffix"] = filters.auth_suffix(key, reviews)
        if data.get("person"):
            return page(request, "detail.html", f"/movies/{key}/activity", filters=filters,
                        notice=activity.MESSAGES.get(request.query_params.get("saved")), **data)
        response = templates.TemplateResponse(request, "detail.html", {"filters": filters, **data})
        if raw:
            response.delete_cookie(SESSION, httponly=True, samesite="lax")
        return response

    @app.post("/movies/{work_id}/activity")
    def change_movie(request: Request, work_id: str, fields=Depends(read_form)):
        params = request.query_params
        tab = params.get("tab")
        state = params.get("state")
        if tab is not None:
            if (tab not in TABS or tab == "lists" or set(params) - {"tab", "state"}
                    or len(params.multi_items()) != len(params)
                    or (state is not None and (tab != "status" or state not in activity.STATUS))):
                raise HTTPException(400)
        elif set(params) - {"q", "tag", "view", "page", "reviews", "from"}:
            raise HTTPException(400)
        try:
            key = positive(work_id, MAX_ID)
            filters = Filters.parse(params)
            reviews = positive(params.get("reviews", "1"))
        except ValueError:
            raise HTTPException(400)
        op = fields["op"]
        try:
            accounts.change(session_digest(request.cookies[SESSION]), key, op, fields["value"])
        except InvalidSession:
            return clear_session("/login?notice=expired")
        except activity.UnavailableMovie:
            return error_page(request, 404, "没有找到这部电影，可能已下架。")
        except activity.DuplicateRecord:
            return error_page(request, 409, "已有这部电影的评分或短评，请刷新后使用修改功能。")
        except activity.NoOwnRecord:
            return error_page(request, 403, "没有可修改或删除的本人记录，请刷新后重试。")
        except ValueError as exc:
            return error_page(request, 400, str(exc))
        if tab:
            target = f"/me?tab={tab}" + (f"&state={state}" if state else "")
        else:
            target = filters.link(key, reviews=1 if op == "review" else reviews)
        return redirect(target + ("&" if "?" in target else "?") + "saved=" + op)

    def after_auth(request):
        # Only routes we construct here can be sign-in destinations.
        params = request.query_params
        path = params.get("next")
        value = params.get("movie")
        if any(len(params.getlist(k)) > 1 for k in ("next", "movie")):
            raise HTTPException(400)
        if path is not None:
            if value is not None:
                raise HTTPException(400)
            if path == "/movies":
                try:
                    filters = Filters.parse(params)
                except ValueError:
                    raise HTTPException(400)
                return filters.link(), filters.auth_suffix()
            if path != "/ranking" and not community.destination(path):
                raise HTTPException(400)
            return path, "?next=" + path
        if value is None:
            return "/me", ""
        try:
            key = positive(value, MAX_ID)
            filters = Filters.parse(params)
            reviews = positive(params.get("reviews", "1"))
            return filters.link(key, reviews=reviews), filters.auth_suffix(key, reviews)
        except ValueError:
            raise HTTPException(400)

    @app.get("/register")
    @app.get("/login")
    def auth_page(request: Request):
        destination, suffix = after_auth(request)
        if request.cookies.get(SESSION):
            return redirect(destination)
        action = request.url.path
        notice = {"out": "已退出当前设备。", "all": "已退出所有设备。",
                  "expired": "登录已失效，请重新登录。"}.get(request.query_params.get("notice"))
        return page(request, "auth.html", action, register=action == "/register", notice=notice, suffix=suffix)

    @app.post("/register")
    @app.post("/login")
    def submit(request: Request, fields=Depends(read_form)):
        action = request.url.path
        destination, suffix = after_auth(request)
        registering = action == "/register"
        username, password = fields["username"], fields["password"]
        nickname = fields.get("nickname", "")
        try:
            key = username_key(username)
            if registering:
                name = display_name(nickname)
                check_password(password, fields["confirm"])
                token = accounts.register(key, name, password)
            else:
                if not 1 <= len(password) <= 128:
                    raise InvalidLogin
                token = accounts.login(key, password)
        except ValueError as exc:
            message, code = str(exc), 400
        except InvalidLogin:
            message, code = "用户名或密码不正确。", 401
        except DuplicateUser:
            message, code = "这个用户名已被使用，请换一个。", 409
        else:
            response = redirect(destination)
            response.set_cookie(SESSION, token, max_age=LIFETIME, httponly=True, samesite="lax",
                                secure=request.url.scheme == "https")
            response.delete_cookie(NONCE, httponly=True, samesite="strict")
            return response
        return page(request, "auth.html", action, code, register=registering, error=message,
                    username=username[:128], nickname=nickname[:80], suffix=suffix)

    @app.get("/me")
    def profile(request: Request):
        raw = request.cookies.get(SESSION, "")
        digest = session_digest(raw)
        if not digest:
            return clear_session("/login?notice=expired" if raw else "/login")
        try:
            person, records, lists = accounts.profile(digest)
        except InvalidSession:
            return clear_session("/login?notice=expired")
        active = request.query_params.get("tab", "all")
        if active not in TABS:
            raise HTTPException(400)
        groups = {field: [r for r in records if r[field] is not None]
                  for field in ("status", "stars", "body")}
        groups.update(all=records, lists=lists)
        state = request.query_params.get("state")
        if state is not None and (active != "status" or state not in activity.STATUS):
            raise HTTPException(400)
        marked = {key: [r for r in groups["status"] if r["status"] == key] for key in activity.STATUS}
        return page(request, "profile.html", "/logout", person=person, active=active, tabs=TABS,
                    counts={k: len(v) for k, v in groups.items()}, state=state,
                    marked={k: len(v) for k, v in marked.items()},
                    notice=activity.MESSAGES.get(request.query_params.get("saved")) or
                           community.NOTICES.get(request.query_params.get("saved")),
                    entries=marked[state] if state else groups[active])

    @app.post("/logout")
    def logout(request: Request, fields=Depends(read_form)):
        if fields["scope"] not in ("current", "all"):
            raise HTTPException(400)
        every_device = fields["scope"] == "all"
        digest = session_digest(request.cookies.get(SESSION, ""))
        if digest:
            try:
                accounts.logout(digest, every_device)
            except InvalidSession:
                return clear_session("/login?notice=expired")
        return clear_session("/login?notice=all" if every_device else "/login?notice=out")

    return app
