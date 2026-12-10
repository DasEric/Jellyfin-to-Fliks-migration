"""The shim passes the login through untouched when nothing is pending (no database needed)."""

import asyncio
import json

from aiohttp import ClientSession, web

from jf2fliks import shim
from jf2fliks.config import Config, PathMap


async def _start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    host, port = runner.addresses[0][:2]
    return runner, f"http://{host}:{port}"


async def _scenario(tmp_path):
    seen = {}

    async def fake_login(req):
        seen["body"] = await req.read()
        seen["xff"] = req.headers.get("X-Forwarded-For")
        resp = web.json_response({"accessToken": "t"}, status=201)
        resp.set_cookie("fliks_access", "abc", httponly=True)
        resp.headers.add("Set-Cookie", "second=1")
        return resp

    upstream = web.Application()
    upstream.router.add_post("/api/auth/login", fake_login)
    up_runner, up_url = await _start(upstream)

    cfg = Config("", "", "", "", PathMap.parse(""), str(tmp_path), up_url, True, True)
    app = web.Application()
    app["cfg"], app["hashes"], app["throttle"] = cfg, shim.Hashes(cfg.hashes_file), shim.Throttle()
    app.router.add_post("/api/auth/login", shim.login)
    app.on_startup.append(shim._startup)
    app.on_cleanup.append(shim._cleanup)
    shim_runner, shim_url = await _start(app)

    body = json.dumps({"username": "eric", "password": "geheim123"}).encode()
    try:
        async with ClientSession() as s:
            async with s.post(shim_url + "/api/auth/login", data=body,
                              headers={"Content-Type": "application/json",
                                       "X-Forwarded-For": "192.168.1.50"}) as resp:
                assert resp.status == 201
                assert await resp.json() == {"accessToken": "t"}
                cookies = resp.headers.getall("Set-Cookie")
        assert len(cookies) == 2 and any(c.startswith("fliks_access=abc") for c in cookies)
        assert seen == {"body": body, "xff": "192.168.1.50"}
    finally:
        await shim_runner.cleanup()
        await up_runner.cleanup()


def test_login_is_forwarded_unchanged(tmp_path):
    asyncio.run(_scenario(tmp_path))


def test_throttle():
    t = shim.Throttle()
    key = ("1.1.1.1", "x")
    for _ in range(shim.MAX_FAILURES):
        assert not t.blocked(key)
        t.fail(key)
    assert t.blocked(key)
    t.clear(key)
    assert not t.blocked(key)
