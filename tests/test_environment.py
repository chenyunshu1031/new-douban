"""项目环境冒烟测试。仅在进程内运行，不绑定端口或连接数据库。"""

from secrets import token_urlsafe
from typing import Annotated

import httpx
import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import FastAPI, Form, Request
from fastapi.templating import Jinja2Templates
from jinja2 import DictLoader, Environment
from psycopg import pq
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def test_psycopg_binary():
    """调用随 wheel 提供的 libpq 解析参数，整个过程不发起连接。"""
    assert pq.__impl__ == "binary"
    assert pq.version() > 0
    params = {"application_name": "PJ2 smoke test", "connect_timeout": "2"}
    assert conninfo_to_dict(make_conninfo(**params)) == params


def test_argon2id():
    hasher = PasswordHasher()
    sample = token_urlsafe(24)
    encoded = hasher.hash(sample)
    assert encoded.startswith("$argon2id$")
    assert hasher.verify(encoded, sample)
    with pytest.raises(VerifyMismatchError):
        hasher.verify(encoded, sample + "x")


def make_probe_app():
    app = FastAPI()
    loader = DictLoader({"title.html": "<h1>{{ title }}</h1>"})
    templates = Jinja2Templates(env=Environment(loader=loader, autoescape=True))

    @app.post("/preview")
    async def preview(request: Request, title: Annotated[str, Form()]):
        return templates.TemplateResponse(request, "title.html", {"title": title})

    return app


@pytest.mark.anyio
async def test_form_and_template():
    transport = httpx.ASGITransport(app=make_probe_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        result = await client.post("/preview", files={"title": (None, "<新豆瓣>")})
        assert result.status_code == 200
        assert result.text == "<h1>&lt;新豆瓣&gt;</h1>"
        missing = await client.post("/preview")
        assert missing.status_code == 422
