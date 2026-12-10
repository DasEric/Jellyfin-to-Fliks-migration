"""A stand-in Jellyfin for the end-to-end test: the API routes jf2fliks reads, plus a jellyfin.db.

    python fake_jellyfin.py <config-dir> <dotnet_vectors.tsv> [port]

Writes <config-dir>/data/jellyfin.db with a `Users` table shaped like Jellyfin's (GUIDs with dashes in
upper case, a PBKDF2-SHA512 hash made by .NET for "anna"), then serves the API on the port (default 8096).
"""

from __future__ import annotations

import os
import sqlite3
import sys

from aiohttp import web

ANNA = "a1" * 16
BEN = "b2" * 16
SERIES = "5e" * 16
API_KEY = "e2e-key"
PROVIDER = "Jellyfin.Server.Implementations.Users.DefaultAuthenticationProvider"


def dashed(guid: str) -> str:
    g = guid.upper()
    return f"{g[:8]}-{g[8:12]}-{g[12:16]}-{g[16:20]}-{g[20:]}"


def write_db(config_dir: str, vectors: str) -> None:
    hashes = dict(line.rstrip("\n").split("\t") for line in open(vectors, encoding="utf-8") if line.strip())
    os.makedirs(os.path.join(config_dir, "data"), exist_ok=True)
    path = os.path.join(config_dir, "data", "jellyfin.db")
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE Users (Id TEXT PRIMARY KEY, Username TEXT NOT NULL, Password TEXT, "
        "AuthenticationProviderId TEXT NOT NULL, MustUpdatePassword INTEGER NOT NULL)"
    )
    con.executemany(
        "INSERT INTO Users VALUES (?, ?, ?, ?, 0)",
        [(dashed(ANNA), "anna", hashes["geheim123"], PROVIDER), (dashed(BEN), "ben", None, PROVIDER)],
    )
    con.commit()
    con.close()


def ud(played=False, ticks=0, last=None, fav=False):
    return {"Played": played, "PlaybackPositionTicks": ticks, "LastPlayedDate": last, "IsFavorite": fav}


MATRIX = {"Id": "m1" * 16, "Type": "Movie", "Name": "Matrix", "Path": "/media/filme/Matrix (1999)/Matrix.mkv",
          "ProviderIds": {"Tmdb": "603"}, "RunTimeTicks": 81_600_000_000}
E1 = {"Id": "e1" * 16, "Type": "Episode", "Name": "Pilot", "SeriesName": "Serie X", "SeriesId": SERIES,
      "ParentIndexNumber": 1, "IndexNumber": 1, "Path": "/media/serien/Serie X/Season 01/Serie X S01E01.mkv",
      "RunTimeTicks": 26_000_000_000}
E2 = {**E1, "Id": "e2" * 16, "Name": "Zwei", "IndexNumber": 2,
      "Path": "/media/serien/Serie X/Season 01/Serie X S01E02.mkv"}
UNKNOWN = {"Id": "u1" * 16, "Type": "Movie", "Name": "Nicht in Fliks", "Path": "/media/filme/Fehlt/Fehlt.mkv",
           "ProviderIds": {"Tmdb": "999999"}}
SERIES_ITEM = {"Id": SERIES, "Type": "Series", "Name": "Serie X", "ProviderIds": {"Tvdb": "81189"}}

# Per user: (resume, played, resumable, favorites)
DATA = {
    ANNA: (
        [{**E2, "UserData": ud(ticks=12_000_000_000, last="2026-11-30T20:00:00.1234567Z")}],
        [
            {**MATRIX, "UserData": ud(played=True, last="2026-11-01T21:00:00.0000000Z", fav=True)},
            {**E1, "UserData": ud(played=True, last="2026-11-29T20:00:00Z")},
            {**UNKNOWN, "UserData": ud(played=True, last="2026-10-01T20:00:00Z")},
        ],
        [{**E2, "UserData": ud(ticks=12_000_000_000, last="2026-11-30T20:00:00Z")}],
        [{**MATRIX, "UserData": ud(fav=True)}, {**SERIES_ITEM, "UserData": ud(fav=True)}],
    ),
    BEN: (
        [],
        [{**MATRIX, "Path": "/anderswo/matrix-ben.mkv", "UserData": ud(played=True, last="2026-09-09T09:09:09Z")}],
        [],
        [],
    ),
}


def page(items):
    return web.json_response({"Items": items, "TotalRecordCount": len(items), "StartIndex": 0})


@web.middleware
async def auth(request, handler):
    if f'Token="{API_KEY}"' not in request.headers.get("Authorization", ""):
        return web.Response(status=401)
    return await handler(request)


async def system_info(_):
    return web.json_response({"Id": "f" * 32, "ServerName": "E2E-Jellyfin", "Version": "10.11.99"})


async def users(_):
    return web.json_response([
        {"Id": ANNA, "Name": "anna", "HasPassword": True,
         "Policy": {"IsAdministrator": True, "IsDisabled": False, "EnableAllFolders": True, "EnabledFolders": []}},
        {"Id": BEN, "Name": "ben", "HasPassword": False,
         "Policy": {"IsAdministrator": False, "IsDisabled": False, "EnableAllFolders": False,
                    "EnabledFolders": ["f1" * 16]}},
    ])


async def virtual_folders(_):
    return web.json_response([
        {"Name": "Filme", "ItemId": "f1" * 16, "Locations": ["/media/filme"]},
        {"Name": "Serien", "ItemId": "f2" * 16, "Locations": ["/media/serien"]},
    ])


async def items(request):
    q = {k.lower(): v for k, v in request.query.items()}
    if q.get("includeitemtypes") == "Series" and "userid" not in q:
        return page([SERIES_ITEM])
    resume, played, resumable, favorites = DATA.get(q.get("userid", ""), ([], [], [], []))
    if q.get("isplayed") == "true":
        return page(played)
    if q.get("filters") == "IsResumable":
        return page(resumable)
    if q.get("isfavorite") == "true":
        return page(favorites)
    return page([])


async def resume(request):
    q = {k.lower(): v for k, v in request.query.items()}
    return page(DATA.get(q.get("userid", ""), ([],))[0])


def main() -> None:
    write_db(sys.argv[1], sys.argv[2])
    app = web.Application(middlewares=[auth])
    app.router.add_get("/System/Info", system_info)
    app.router.add_get("/Users", users)
    app.router.add_get("/Library/VirtualFolders", virtual_folders)
    app.router.add_get("/Items", items)
    app.router.add_get("/UserItems/Resume", resume)
    web.run_app(app, host="0.0.0.0", port=int(sys.argv[3]) if len(sys.argv) > 3 else 8096)


if __name__ == "__main__":
    main()
