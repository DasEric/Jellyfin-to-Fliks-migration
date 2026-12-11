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


async def _preflight(tmp_path):
    seen = {}

    async def fake_preflight(req):
        seen["origin"] = req.headers.get("Origin")
        seen["method"] = req.headers.get("Access-Control-Request-Method")
        return web.Response(status=204, headers={
            "Access-Control-Allow-Origin": "capacitor://localhost",
            "Access-Control-Allow-Methods": "POST",
            "Access-Control-Allow-Credentials": "true",
        })

    upstream = web.Application()
    upstream.router.add_route("OPTIONS", "/api/auth/login", fake_preflight)
    up_runner, up_url = await _start(upstream)

    cfg = Config("", "", "", "", PathMap.parse(""), str(tmp_path), up_url, True, True)
    app = web.Application()
    app["cfg"], app["hashes"], app["throttle"] = cfg, shim.Hashes(cfg.hashes_file), shim.Throttle()
    app.router.add_route("OPTIONS", "/api/auth/login", shim.preflight)
    app.on_startup.append(shim._startup)
    app.on_cleanup.append(shim._cleanup)
    shim_runner, shim_url = await _start(app)
    try:
        async with ClientSession() as s:
            async with s.options(shim_url + "/api/auth/login", headers={
                "Origin": "capacitor://localhost",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            }) as resp:
                assert resp.status == 204
                assert resp.headers["Access-Control-Allow-Origin"] == "capacitor://localhost"
                assert resp.headers["Access-Control-Allow-Credentials"] == "true"
        assert seen == {"origin": "capacitor://localhost", "method": "POST"}
    finally:
        await shim_runner.cleanup()
        await up_runner.cleanup()


def test_the_apps_preflight_reaches_fliks(tmp_path):
    """The mobile apps' WebView asks OPTIONS before the login; Fliks must answer it."""
    asyncio.run(_preflight(tmp_path))


def test_serve_routes_the_preflight():
    routes = {(r.method, r.resource.canonical) for r in _app_routes()}
    assert ("OPTIONS", "/api/auth/login") in routes
    assert ("POST", "/api/auth/login") in routes


def _app_routes():
    captured = {}

    def fake_run_app(app, **kwargs):
        captured["app"] = app

    original = web.run_app
    shim.web.run_app = fake_run_app
    try:
        cfg = Config("", "", "", "", PathMap.parse(""), "/tmp", "http://fliks", True, True)
        shim.serve(cfg)
    finally:
        shim.web.run_app = original
    return list(captured["app"].router.routes())


def test_client_ip_is_what_the_proxy_appended():
    from aiohttp.test_utils import make_mocked_request

    def ip(xff):
        headers = {"X-Forwarded-For": xff} if xff is not None else {}
        return shim.client_ip(make_mocked_request("POST", "/api/auth/login", headers=headers))

    # Nginx Proxy Manager: $proxy_add_x_forwarded_for = what the client sent + the real peer
    assert ip("6.6.6.6, 192.168.1.50") == "192.168.1.50"
    assert ip("192.168.1.50") == "192.168.1.50"  # Caddy: one entry
    assert ip(" 1.2.3.4 , ") == "1.2.3.4"
    assert ip(None) == ""


def test_throttle():
    t = shim.Throttle()
    key = ("1.1.1.1", "x")
    for _ in range(shim.MAX_FAILURES):
        assert not t.blocked(key)
        t.fail(key)
    assert t.blocked(key)
    t.clear(key)
    assert not t.blocked(key)
