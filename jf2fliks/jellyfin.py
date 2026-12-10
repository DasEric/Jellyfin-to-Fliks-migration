"""Jellyfin side: the REST API for users and watch state, the SQLite file for password hashes.

Only current (non-legacy) API routes and the `Authorization: MediaBrowser Token=...` header are used,
so `EnableLegacyAuthorization` can stay off.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from typing import Any

import httpx

PAGE = 500
DEFAULT_AUTH_PROVIDER = "Jellyfin.Server.Implementations.Users.DefaultAuthenticationProvider"
ITEM_FIELDS = "Path,ProviderIds,DateCreated,PremiereDate"


def norm_id(value: str | None) -> str:
    """Jellyfin GUIDs: API answers 32 hex chars, SQLite stores them with dashes, maybe upper case."""
    return (value or "").replace("-", "").lower()


class JellyfinApi:
    def __init__(self, url: str, api_key: str):
        self._client = httpx.Client(
            base_url=url,
            headers={
                "Authorization": f'MediaBrowser Token="{api_key}", Client="jf2fliks"',
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=False,
        )

    def _get(self, path: str, **params: Any) -> Any:
        response = self._client.get(path, params=params)
        if response.status_code == 401:
            raise SystemExit("Jellyfin antwortet 401: JELLYFIN_API_KEY prüfen.")
        response.raise_for_status()
        return response.json() if response.content else None

    def _paged(self, path: str, params: dict[str, Any]) -> Iterator[dict]:
        start = 0
        while True:
            page = self._get(
                path, **params, startIndex=start, limit=PAGE, enableTotalRecordCount="true"
            ) or {}
            items = page.get("Items") or []
            yield from items
            start += len(items)
            if not items or start >= (page.get("TotalRecordCount") or 0):
                return

    def system_info(self) -> dict:
        return self._get("/System/Info")

    def users(self) -> list[dict]:
        return self._get("/Users") or []

    def virtual_folders(self) -> list[dict]:
        return self._get("/Library/VirtualFolders") or []

    def series(self) -> list[dict]:
        return list(
            self._paged(
                "/Items",
                {"recursive": "true", "includeItemTypes": "Series", "fields": "ProviderIds,Path"},
            )
        )

    def _user_items(self, user_id: str, types: str, **flt: str) -> list[dict]:
        params = {
            "userId": user_id,
            "recursive": "true",
            "includeItemTypes": types,
            "fields": ITEM_FIELDS,
            "enableUserData": "true",
            "enableImages": "false",
            **flt,
        }
        return list(self._paged("/Items", params))

    def resume(self, user_id: str) -> list[dict]:
        params = {
            "userId": user_id,
            "mediaTypes": "Video",
            "fields": ITEM_FIELDS,
            "enableUserData": "true",
            "enableImages": "false",
        }
        return list(self._paged("/UserItems/Resume", params))

    def played(self, user_id: str) -> list[dict]:
        return self._user_items(user_id, "Movie,Episode", isPlayed="true")

    def resumable(self, user_id: str) -> list[dict]:
        return self._user_items(user_id, "Movie,Episode", filters="IsResumable")

    def favorites(self, user_id: str) -> list[dict]:
        return self._user_items(user_id, "Movie,Series,Season,Episode", isFavorite="true")


def read_password_hashes(db_path: str) -> dict[str, dict]:
    """Users of jellyfin.db by normalised id: {username, hash, provider, must_update}.

    The database is copied first (with its -wal/-shm), so a running Jellyfin is never locked or written to.
    """
    if not db_path or not os.path.exists(db_path):
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "jellyfin.db")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db_path + suffix):
                shutil.copy2(db_path + suffix, copy + suffix)
        con = sqlite3.connect(copy)
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT Id, Username, Password, AuthenticationProviderId, MustUpdatePassword FROM Users"
            ).fetchall()
        finally:
            con.close()
    return {
        norm_id(r["Id"]): {
            "username": r["Username"],
            "hash": r["Password"],
            "provider": r["AuthenticationProviderId"],
            "must_update": bool(r["MustUpdatePassword"]),
        }
        for r in rows
    }
