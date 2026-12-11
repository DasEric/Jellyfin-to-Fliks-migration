"""Login shim: lazy password migration in front of `POST /api/auth/login`.

Caddy sends only the login route here; everything else goes straight to Fliks. For a migrated account
whose Fliks password is still empty, the shim checks the typed password against the old Jellyfin hash.
On a match it stores the bcrypt hash Fliks expects, then hands the request to Fliks unchanged. Fliks
answers the login itself (tokens, cookie, throttle, disabled accounts) in every case.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import defaultdict, deque

import psycopg
from aiohttp import ClientSession, ClientTimeout, web
from multidict import CIMultiDict

from . import pbkdf2
from .config import Config

log = logging.getLogger("jf2fliks.shim")

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "host", "content-length", "accept-encoding",
}
MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60


class Hashes:
    """jellyfin-passwords.json, reloaded when the migration rewrites it."""

    def __init__(self, path: str):
        self.path = path
        self.mtime = -1.0
        self.data: dict[str, dict] = {}

    def get(self) -> dict[str, dict]:
        try:
            mtime = os.stat(self.path).st_mtime
        except FileNotFoundError:
            self.data, self.mtime = {}, -1.0
            return self.data
        if mtime != self.mtime:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
            self.mtime = mtime
            log.info("%d vorgemerkte Jellyfin-Passwörter geladen", len(self.data))
        return self.data


class Throttle:
    """Own limit for the Jellyfin check, since a pending account has no Fliks hash to throttle."""

    def __init__(self) -> None:
        self.failures: dict[tuple[str, str], deque] = defaultdict(deque)

    def blocked(self, key: tuple[str, str]) -> bool:
        q = self.failures[key]
        while q and q[0] < time.monotonic() - WINDOW_SECONDS:
            q.popleft()
        return len(q) >= MAX_FAILURES

    def fail(self, key: tuple[str, str]) -> None:
        self.failures[key].append(time.monotonic())

    def clear(self, key: tuple[str, str]) -> None:
        self.failures.pop(key, None)


def client_ip(request: web.Request) -> str:
    """The address the proxy in front of the shim saw.

    That proxy (Nginx Proxy Manager, Caddy) appends the real peer as the LAST entry; earlier entries
    come from the client and could be forged to dodge the throttle.
    """
    entries = [e.strip() for e in request.headers.get("X-Forwarded-For", "").split(",") if e.strip()]
    return entries[-1] if entries else (request.remote or "")


async def migrate_if_pending(app: web.Application, username: str, password: str, ip: str) -> None:
    cfg: Config = app["cfg"]
    pending = app["hashes"].get()
    if not pending:
        return
    async with await psycopg.AsyncConnection.connect(cfg.db_conninfo, autocommit=True) as conn:
        rows = await (
            await conn.execute(
                'SELECT id, "passwordHash" IS NULL FROM users WHERE lower(username) = lower(%s)',
                (username,),
            )
        ).fetchall()
        candidates = [uid for uid, empty in rows if empty and str(uid) in pending]
        if len(candidates) != 1 or len(rows) != 1:
            return
        user_id = candidates[0]
        key = (ip, username.lower())
        throttle: Throttle = app["throttle"]
        if throttle.blocked(key):
            log.warning("Zu viele Fehlversuche für %s von %s", username, ip)
            return
        stored = pending[str(user_id)]["hash"]
        loop = asyncio.get_running_loop()
        ok = await loop.run_in_executor(None, pbkdf2.verify, password, stored)
        if not ok:
            throttle.fail(key)
            return
        throttle.clear(key)
        new_hash = await loop.run_in_executor(None, pbkdf2.fliks_bcrypt, password)
        cur = await conn.execute(
            """UPDATE users SET "passwordHash" = %s, "updatedAt" = now()
                WHERE id = %s AND "passwordHash" IS NULL""",
            (new_hash, user_id),
        )
        if cur.rowcount:
            log.info("Passwort von %s (Fliks-ID %s) aus Jellyfin übernommen", username, user_id)


async def login(request: web.Request) -> web.StreamResponse:
    body = await request.read()
    try:
        payload = json.loads(body) if body else {}
    except ValueError:
        payload = {}
    username = payload.get("username") if isinstance(payload, dict) else None
    password = payload.get("password") if isinstance(payload, dict) else None
    ip = client_ip(request)
    if isinstance(username, str) and isinstance(password, str) and username and password:
        try:
            await migrate_if_pending(request.app, username, password, ip)
        except Exception:  # the login itself must still reach Fliks
            log.exception("Passwort-Übernahme fehlgeschlagen")
    response = await forward(request, body)
    # No username in this line: it only shows that logins reach the shim (proxy set up right).
    log.info("Login von %s an Fliks weitergereicht: %s", ip, response.status)
    return response


async def preflight(request: web.Request) -> web.StreamResponse:
    """The CORS preflight of the login, answered by Fliks itself.

    The iOS/Android apps run the web client in a WebView whose origin is not the server's
    (capacitor://localhost), so the WebView asks `OPTIONS /api/auth/login` before every login.
    A proxy that sends the whole login path here (Nginx Proxy Manager's custom location) sends
    that too; without this route the shim answered 405 and the app showed "server not reachable".
    """
    return await forward(request, b"")


async def forward(request: web.Request, body: bytes) -> web.Response:
    cfg: Config = request.app["cfg"]
    headers = CIMultiDict(
        (k, v) for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP
    )
    headers["Accept-Encoding"] = "identity"
    session: ClientSession = request.app["session"]
    async with session.request(
        request.method, cfg.fliks_url + request.rel_url.path_qs, headers=headers, data=body,
        allow_redirects=False,
    ) as upstream:
        payload = await upstream.read()
        out = CIMultiDict(
            (k, v) for k, v in upstream.headers.items()
            if k.lower() not in HOP_BY_HOP
        )
        return web.Response(status=upstream.status, body=payload, headers=out)


async def health(_: web.Request) -> web.Response:
    return web.Response(text="ok")


async def _startup(app: web.Application) -> None:
    app["session"] = ClientSession(timeout=ClientTimeout(total=60), auto_decompress=False)
    pending = app["hashes"].get()
    log.info("Login-Shim bereit, leitet an %s weiter (%d Konten offen)", app["cfg"].fliks_url, len(pending))


async def _cleanup(app: web.Application) -> None:
    await app["session"].close()


def serve(cfg: Config, port: int = 8080) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = web.Application(client_max_size=64 * 1024)
    app["cfg"] = cfg
    app["hashes"] = Hashes(cfg.hashes_file)
    app["throttle"] = Throttle()
    app.router.add_post("/api/auth/login", login)
    app.router.add_route("OPTIONS", "/api/auth/login", preflight)
    app.router.add_get("/healthz", health)
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    web.run_app(app, host="0.0.0.0", port=port, access_log=None)
