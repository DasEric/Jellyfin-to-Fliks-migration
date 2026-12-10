"""Fliks side: schema check, lookup indexes and the writes, against Fliks' PostgreSQL.

The writes mirror Fliks' own Emby importer (server/crates/server/src/media_servers/import.rs and
server/docs/spec/media-servers.md rules 16-25), so imported rows look exactly like imported Emby rows.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from .config import normalize_path

REQUIRED_COLUMNS: dict[str, list[str]] = {
    "users": ["id", "username", "passwordHash", "roleId", "mediaServerType", "isAdmin", "enabled"],
    "user_external_ids": ["provider", "externalId", "userId"],
    "library_user_access": ["libraryId", "userId"],
    "libraries": ["id", "name"],
    "library_folders": ["id", "libraryId", "path"],
    "roles": ["id", "isDefault"],
    "role_default_libraries": ["roleId", "libraryId"],
    "media_files": ["id", "folderId", "relativePath", "mediaId"],
    "media_file_items": ["mediaFileId", "itemId"],
    "media_external_ids": ["mediaId", "kind", "provider", "value"],
    "items": ["id", "mediaId", "groupId", "number"],
    "item_groups": ["id", "mediaId", "number"],
    "playback_states": [
        "userId", "itemId", "positionSeconds", "durationSeconds", "completed",
        "hiddenFromContinueWatching", "lastPlayedAt", "playedAt",
    ],
    "likes": ["userId", "mediaId", "groupId", "itemId"],
}


def connect(conninfo: str) -> psycopg.Connection:
    # Autocommit for the reads; every write runs inside an explicit `conn.transaction()`.
    return psycopg.connect(conninfo, autocommit=True)


def check_schema(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
    ).fetchall()
    conn.rollback()
    have = defaultdict(set)
    for table, column in rows:
        have[table].add(column)
    missing = []
    for table, columns in REQUIRED_COLUMNS.items():
        if table not in have:
            missing.append(f"Tabelle {table}")
            continue
        missing += [f"{table}.{c}" for c in columns if c not in have[table]]
    return missing


@dataclass
class Index:
    """Everything needed to find a Fliks item for a Jellyfin item, loaded once."""

    by_path: dict[str, int] = field(default_factory=dict)
    by_name: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    media_by_id: dict[tuple[str, str, str], int] = field(default_factory=dict)
    movie_item: dict[int, int] = field(default_factory=dict)
    episode: dict[tuple[int, int, int], int] = field(default_factory=dict)
    group: dict[tuple[int, int], int] = field(default_factory=dict)
    item_media: dict[int, int] = field(default_factory=dict)
    group_media: dict[int, int] = field(default_factory=dict)
    library_folders: list[tuple[int, str]] = field(default_factory=list)
    libraries: list[int] = field(default_factory=list)
    default_role: int | None = None
    default_libraries: list[int] = field(default_factory=list)

    def file_count(self) -> int:
        return len(self.by_path)


def load_index(conn: psycopg.Connection) -> Index:
    ix = Index()
    for folder, rel, item_id in conn.execute(
        """SELECT lf.path, mf."relativePath", mfi."itemId"
             FROM media_files mf
             JOIN library_folders lf ON lf.id = mf."folderId"
             JOIN media_file_items mfi ON mfi."mediaFileId" = mf.id"""
    ):
        full = normalize_path(posixpath.join(folder, rel))
        ix.by_path[full] = item_id
        ix.by_name[posixpath.basename(full)].append(item_id)

    for media_id, kind, provider, value in conn.execute(
        """SELECT "mediaId", kind, provider, value FROM media_external_ids
            WHERE provider IN ('tmdb', 'tvdb', 'imdb') ORDER BY "mediaId" """
    ):
        ix.media_by_id.setdefault((kind, provider, value.strip().lower()), media_id)

    ungrouped = defaultdict(list)
    for item_id, media_id, group_id in conn.execute(
        'SELECT id, "mediaId", "groupId" FROM items'
    ):
        ix.item_media[item_id] = media_id
        if group_id is None:
            ungrouped[media_id].append(item_id)
    # Like Fliks' item_of(): only a media with exactly one ungrouped item names it.
    ix.movie_item = {m: items[0] for m, items in ungrouped.items() if len(items) == 1}

    for media_id, season, episode, item_id in conn.execute(
        """SELECT g."mediaId", g.number, i.number, i.id FROM items i
             JOIN item_groups g ON g.id = i."groupId"
            WHERE i.number IS NOT NULL ORDER BY i.id"""
    ):
        ix.episode.setdefault((media_id, season, episode), item_id)

    for group_id, media_id, number in conn.execute(
        'SELECT id, "mediaId", number FROM item_groups'
    ):
        ix.group[(media_id, number)] = group_id
        ix.group_media[group_id] = media_id

    ix.library_folders = [
        (lib, normalize_path(path))
        for lib, path in conn.execute('SELECT "libraryId", path FROM library_folders')
    ]
    ix.libraries = [r[0] for r in conn.execute("SELECT id FROM libraries ORDER BY id")]

    role = conn.execute(
        'SELECT id FROM roles WHERE "isDefault" = true ORDER BY id LIMIT 1'
    ).fetchone()
    if role:
        ix.default_role = role[0]
        ix.default_libraries = [
            r[0]
            for r in conn.execute(
                'SELECT "libraryId" FROM role_default_libraries WHERE "roleId" = %s', (role[0],)
            )
        ]
    conn.rollback()
    return ix


# ---------------------------------------------------------------- users


def mapped_user(conn: psycopg.Connection, provider: str, external_id: str) -> int | None:
    row = conn.execute(
        'SELECT "userId" FROM user_external_ids WHERE provider = %s AND "externalId" = %s',
        (provider, external_id),
    ).fetchone()
    return row[0] if row else None


def users_by_name(conn: psycopg.Connection, username: str) -> list[int]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT id FROM users WHERE lower(username) = lower(%s) ORDER BY id", (username,)
        )
    ]


def is_mapped_elsewhere(conn: psycopg.Connection, user_id: int, provider: str) -> bool:
    return (
        conn.execute(
            'SELECT 1 FROM user_external_ids WHERE "userId" = %s AND provider = %s',
            (user_id, provider),
        ).fetchone()
        is not None
    )


def add_mapping(conn: psycopg.Connection, provider: str, external_id: str, user_id: int) -> None:
    conn.execute(
        """INSERT INTO user_external_ids (provider, "externalId", "userId") VALUES (%s, %s, %s)
           ON CONFLICT DO NOTHING""",
        (provider, external_id, user_id),
    )


def create_user(
    conn: psycopg.Connection,
    username: str,
    role_id: int | None,
    is_admin: bool,
    enabled: bool,
    library_ids: list[int],
) -> int:
    user_id = conn.execute(
        """INSERT INTO users (username, "passwordHash", "roleId", "mediaServerType", "isAdmin", enabled)
           VALUES (%s, NULL, %s, 'local', %s, %s) RETURNING id""",
        (username, role_id, is_admin, enabled),
    ).fetchone()[0]
    for library_id in library_ids:
        conn.execute(
            """INSERT INTO library_user_access ("userId", "libraryId") VALUES (%s, %s)
               ON CONFLICT DO NOTHING""",
            (user_id, library_id),
        )
    return user_id


def password_hash_is_null(conn: psycopg.Connection, user_id: int) -> bool:
    row = conn.execute('SELECT "passwordHash" IS NULL FROM users WHERE id = %s', (user_id,)).fetchone()
    return bool(row and row[0])


# ---------------------------------------------------------------- watch state


def upsert_playback_state(
    conn: psycopg.Connection,
    user_id: int,
    item_id: int,
    position: int,
    duration: int,
    completed: bool,
    hidden: bool,
    when: datetime,
) -> bool:
    """Same single statement as Fliks' importer: a newer Fliks state always wins."""
    row = conn.execute(
        """INSERT INTO playback_states ("userId", "itemId", "positionSeconds", "durationSeconds",
               completed, "hiddenFromContinueWatching", "lastPlayedAt", "playedAt")
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT ("userId", "itemId") DO UPDATE SET
               "positionSeconds" = EXCLUDED."positionSeconds",
               "durationSeconds" = CASE WHEN EXCLUDED."durationSeconds" > 0
                   THEN EXCLUDED."durationSeconds" ELSE playback_states."durationSeconds" END,
               completed = EXCLUDED.completed,
               "hiddenFromContinueWatching" = EXCLUDED."hiddenFromContinueWatching",
               "lastPlayedAt" = EXCLUDED."lastPlayedAt", "playedAt" = EXCLUDED."playedAt"
           WHERE playback_states."lastPlayedAt" <= EXCLUDED."lastPlayedAt"
           RETURNING id""",
        (user_id, item_id, position, duration, completed, hidden, when, when),
    ).fetchone()
    return row is not None


def add_like(
    conn: psycopg.Connection,
    user_id: int,
    media_id: int,
    group_id: int | None,
    item_id: int | None,
) -> bool:
    row = conn.execute(
        """INSERT INTO likes ("userId", "mediaId", "groupId", "itemId") VALUES (%s, %s, %s, %s)
           ON CONFLICT DO NOTHING RETURNING id""",
        (user_id, media_id, group_id, item_id),
    ).fetchone()
    return row is not None
