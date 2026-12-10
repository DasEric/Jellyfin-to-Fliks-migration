"""The migration run: Jellyfin users, watch state and favourites into Fliks.

Safe to run again: users are found through their mapping, watch state is only written when Fliks has
nothing newer, likes are idempotent. `--dry-run` does every step inside transactions it rolls back.
"""

from __future__ import annotations

import csv
import json
import os
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import fliks, pbkdf2
from .config import Config, normalize_path
from .jellyfin import DEFAULT_AUTH_PROVIDER, JellyfinApi, norm_id, read_password_hashes

TICKS_PER_SECOND = 10_000_000


class _Rollback(Exception):
    pass


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    # .NET writes 7 fractional digits; Python accepts at most 6.
    value = re.sub(r"(\.\d{6})\d+", r"\1", value.strip()).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.year < 1971:  # Jellyfin's DateTime.MinValue placeholders
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass
class Match:
    item_id: int | None
    media_id: int | None
    how: str


@dataclass
class Report:
    users: list[dict] = field(default_factory=list)
    unmatched: list[dict] = field(default_factory=list)
    totals: Counter = field(default_factory=Counter)


class Matcher:
    def __init__(self, ix: fliks.Index, cfg: Config, series: dict[str, dict]):
        self.ix = ix
        self.cfg = cfg
        self.series = series  # Jellyfin series id -> ProviderIds
        self.hits: Counter = Counter()

    def _media_by_ids(self, kind: str, provider_ids: dict | None) -> int | None:
        for provider in ("Tmdb", "Imdb", "Tvdb"):
            value = (provider_ids or {}).get(provider)
            if value:
                media_id = self.ix.media_by_id.get((kind, provider.lower(), str(value).strip().lower()))
                if media_id:
                    return media_id
        return None

    def _series_media(self, item: dict) -> int | None:
        return self._media_by_ids("series", self.series.get(norm_id(item.get("SeriesId"))))

    def by_path(self, item: dict) -> int | None:
        path = item.get("Path")
        if not path:
            return None
        mapped = self.cfg.path_map.apply(path)
        item_id = self.ix.by_path.get(mapped)
        if item_id:
            self.hits["pfad"] += 1
            return item_id
        candidates = self.ix.by_name.get(posixpath.basename(normalize_path(path)), [])
        if len(candidates) == 1:
            self.hits["dateiname"] += 1
            return candidates[0]
        return None

    def playable(self, item: dict) -> Match:
        """Movie or Episode -> Fliks item."""
        item_id = self.by_path(item)
        if item_id:
            return Match(item_id, self.ix.item_media.get(item_id), "pfad")
        if item.get("Type") == "Movie":
            media_id = self._media_by_ids("movie", item.get("ProviderIds"))
            if not media_id:
                return Match(None, None, "Film nicht in Fliks (weder Pfad noch TMDB/IMDb/TVDB-ID)")
            item_id = self.ix.movie_item.get(media_id)
            if not item_id:
                return Match(None, media_id, "Film in Fliks ohne eindeutiges Item (mehrere Fassungen?)")
            self.hits["id"] += 1
            return Match(item_id, media_id, "id")
        media_id = self._series_media(item)
        if not media_id:
            return Match(None, None, "Serie nicht in Fliks (weder Pfad noch Serien-ID)")
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        if season is None or episode is None:
            return Match(None, media_id, "Folge ohne Staffel-/Folgennummer")
        item_id = self.ix.episode.get((media_id, season, episode))
        if not item_id:
            return Match(None, media_id, f"S{season:02d}E{episode:02d} fehlt in Fliks")
        self.hits["id"] += 1
        return Match(item_id, media_id, "id")

    def like_target(self, item: dict) -> tuple[int, int | None, int | None] | str:
        """(mediaId, groupId, itemId) for a favourite, or a reason string."""
        kind = item.get("Type")
        if kind in ("Movie", "Episode"):
            m = self.playable(item)
            if not m.item_id or not m.media_id:
                return m.how
            return (m.media_id, None, None) if kind == "Movie" else (m.media_id, None, m.item_id)
        if kind == "Series":
            media_id = self._media_by_ids("series", item.get("ProviderIds"))
            return (media_id, None, None) if media_id else "Serie nicht in Fliks"
        if kind == "Season":
            media_id = self._series_media(item)
            if not media_id:
                return "Serie nicht in Fliks"
            group_id = self.ix.group.get((media_id, item.get("IndexNumber")))
            return (media_id, group_id, None) if group_id else "Staffel fehlt in Fliks"
        return f"Typ {kind} wird nicht übernommen"


def _libraries_for(jf_user: dict, folders: dict[str, list[str]], ix: fliks.Index, cfg: Config) -> list[int]:
    policy = jf_user.get("Policy") or {}
    if policy.get("EnableAllFolders", True):
        return list(ix.libraries)
    wanted = set()
    for folder_id in policy.get("EnabledFolders") or []:
        for location in folders.get(norm_id(folder_id), []):
            loc = cfg.path_map.apply(location)
            for library_id, path in ix.library_folders:
                if loc == path or loc.startswith(path + "/") or path.startswith(loc + "/"):
                    wanted.add(library_id)
    return sorted(wanted) or list(ix.default_libraries)


def _resolve_user(conn, cfg: Config, ix: fliks.Index, provider: str, jf_user: dict,
                  folders: dict[str, list[str]]) -> tuple[int | None, str]:
    jf_id = norm_id(jf_user["Id"])
    name = (jf_user.get("Name") or "").strip()
    user_id = fliks.mapped_user(conn, provider, jf_id)
    if user_id:
        return user_id, "schon zugeordnet"
    if not name:
        return None, "Jellyfin-Benutzer ohne Namen übersprungen"
    existing = fliks.users_by_name(conn, name)
    if existing:
        if not cfg.map_existing_by_name:
            return None, "Name in Fliks schon vergeben (MAP_EXISTING_BY_NAME=false)"
        if len(existing) > 1:
            return None, "Name in Fliks mehrfach vergeben"
        if fliks.is_mapped_elsewhere(conn, existing[0], provider):
            return None, "Fliks-Konto gleichen Namens gehört schon einem anderen Jellyfin-Benutzer"
        fliks.add_mapping(conn, provider, jf_id, existing[0])
        return existing[0], "bestehendem Fliks-Konto zugeordnet (Name)"
    policy = jf_user.get("Policy") or {}
    user_id = fliks.create_user(
        conn,
        name,
        ix.default_role,
        bool(policy.get("IsAdministrator")),
        not policy.get("IsDisabled", False),
        _libraries_for(jf_user, folders, ix, cfg),
    )
    fliks.add_mapping(conn, provider, jf_id, user_id)
    return user_id, "neu angelegt"


def _import_watch_state(conn, jf: JellyfinApi, matcher: Matcher, user_id: int, jf_user: dict,
                        report: Report) -> Counter:
    """Fliks' Emby rules 17-18: resume beats played beats resumable, first occurrence wins."""
    stats: Counter = Counter()
    jf_id = jf_user["Id"]
    resume = jf.resume(jf_id)
    resume_ids = {i["Id"] for i in resume}
    seen: set[str] = set()
    for item in [*resume, *jf.played(jf_id), *jf.resumable(jf_id)]:
        if item["Id"] in seen:
            continue
        seen.add(item["Id"])
        data = item.get("UserData") or {}
        played = data.get("Played") is True
        ticks = int(data.get("PlaybackPositionTicks") or 0)
        in_resume = item["Id"] in resume_ids
        if not played and ticks == 0 and not in_resume:
            stats["übersprungen"] += 1
            continue
        match = matcher.playable(item)
        if not match.item_id:
            stats["nicht gefunden"] += 1
            report.unmatched.append(_unmatched_row(jf_user, item, "Wiedergabe", match.how))
            continue
        when = (
            parse_date(data.get("LastPlayedDate"))
            or parse_date(item.get("DateCreated"))
            or parse_date(item.get("PremiereDate"))
            or datetime.now(timezone.utc)
        )
        written = fliks.upsert_playback_state(
            conn,
            user_id,
            match.item_id,
            ticks // TICKS_PER_SECOND,
            int(item.get("RunTimeTicks") or 0) // TICKS_PER_SECOND,
            False if in_resume else played,
            (not in_resume) and (not played) and ticks > 0,
            when,
        )
        stats["übernommen" if written else "Fliks neuer"] += 1
    return stats


def _import_favorites(conn, jf: JellyfinApi, matcher: Matcher, user_id: int, jf_user: dict,
                      report: Report) -> Counter:
    stats: Counter = Counter()
    for item in jf.favorites(jf_user["Id"]):
        target = matcher.like_target(item)
        if isinstance(target, str):
            stats["Favorit nicht gefunden"] += 1
            report.unmatched.append(_unmatched_row(jf_user, item, "Favorit", target))
            continue
        if fliks.add_like(conn, user_id, *target):
            stats["Favoriten"] += 1
    return stats


def _unmatched_row(jf_user: dict, item: dict, what: str, reason: str) -> dict:
    title = item.get("Name") or ""
    if item.get("Type") == "Episode":
        title = f"{item.get('SeriesName', '')} S{item.get('ParentIndexNumber') or 0:02d}E{item.get('IndexNumber') or 0:02d} {title}"
    return {
        "benutzer": jf_user.get("Name"),
        "art": what,
        "typ": item.get("Type"),
        "titel": title.strip(),
        "pfad": item.get("Path") or "",
        "tmdb": (item.get("ProviderIds") or {}).get("Tmdb", ""),
        "grund": reason,
    }


def _password_status(jf_user: dict, db_users: dict[str, dict]) -> tuple[str | None, str]:
    """(hash to migrate or None, explanation)."""
    entry = db_users.get(norm_id(jf_user["Id"]))
    if entry is None:
        entry = next(
            (u for u in db_users.values()
             if (u["username"] or "").lower() == (jf_user.get("Name") or "").lower()),
            None,
        )
    if not db_users:
        return None, "jellyfin.db nicht gelesen: Passwort nicht übertragbar"
    if entry is None:
        return None, "nicht in jellyfin.db gefunden"
    if (entry["provider"] or DEFAULT_AUTH_PROVIDER) != DEFAULT_AUTH_PROVIDER:
        return None, f"externer Login ({entry['provider']}): Passwort in Fliks setzen"
    if not entry["hash"]:
        return None, "kein Passwort in Jellyfin: in Fliks eines setzen"
    if not pbkdf2.is_supported(entry["hash"]):
        return None, "unbekanntes Hash-Format: Passwort in Fliks setzen"
    return entry["hash"], "wird beim ersten Login übernommen"


def run(cfg: Config, dry_run: bool) -> int:
    jf = JellyfinApi(cfg.jellyfin_url, cfg.jellyfin_api_key)
    info = jf.system_info()
    provider = f"jellyfin:{norm_id(info['Id'])}"
    print(f"Jellyfin: {info.get('ServerName')} {info.get('Version')} ({provider})")

    conn = fliks.connect(cfg.db_conninfo)
    missing = fliks.check_schema(conn)
    if missing:
        print("Das Fliks-Datenbankschema passt nicht zu diesem Tool. Es fehlt:")
        for m in missing:
            print(f"  - {m}")
        return 2
    ix = fliks.load_index(conn)
    print(f"Fliks: {ix.file_count()} Dateien, {len(ix.libraries)} Bibliotheken, "
          f"Standardrolle {ix.default_role or 'KEINE'}")
    if ix.default_role is None:
        print("WARNUNG: Fliks hat keine Standardrolle. Neue Benutzer bekommen keine Rolle.")

    series = {norm_id(s["Id"]): s.get("ProviderIds") or {} for s in jf.series()}
    folders = {norm_id(f.get("ItemId")): f.get("Locations") or [] for f in jf.virtual_folders()}
    matcher = Matcher(ix, cfg, series)
    db_users = read_password_hashes(cfg.jellyfin_db)
    if not db_users:
        print(f"WARNUNG: {cfg.jellyfin_db} nicht lesbar: Passwörter werden nicht übernommen.")

    report = Report()
    hashes: dict[str, dict] = {}
    for jf_user in jf.users():
        name = jf_user.get("Name") or ""
        row = {"jellyfin": name, "fliks_id": None, "status": "", "passwort": ""}
        try:
            with conn.transaction():
                user_id, status = _resolve_user(conn, cfg, ix, provider, jf_user, folders)
                row.update(fliks_id=user_id, status=status)
                if user_id is not None:
                    stats = _import_watch_state(conn, jf, matcher, user_id, jf_user, report)
                    if cfg.import_favorites:
                        stats += _import_favorites(conn, jf, matcher, user_id, jf_user, report)
                    row.update(stats)
                    report.totals.update(stats)
                    hash_value, why = _password_status(jf_user, db_users)
                    if not fliks.password_hash_is_null(conn, user_id):
                        why, hash_value = "Fliks-Konto hat schon ein Passwort", None
                    row["passwort"] = why
                    if hash_value:
                        hashes[str(user_id)] = {"username": name, "hash": hash_value}
                if dry_run:
                    raise _Rollback
        except _Rollback:
            pass
        except Exception as exc:  # one user never stops the others
            row["status"] = f"FEHLER: {exc}"
            report.totals["Benutzer mit Fehler"] += 1
        report.users.append(row)
        print(f"  {name}: {row['status']} | {row.get('übernommen', 0)} übernommen, "
              f"{row.get('nicht gefunden', 0)} nicht gefunden | Passwort: {row['passwort']}")

    _write_report(cfg, report, matcher, dry_run)
    if not dry_run:
        _write_hashes(cfg, hashes)
    conn.close()
    print()
    print("Zuordnung:", dict(matcher.hits))
    print("Summe:", dict(report.totals))
    if dry_run:
        print("Probelauf: nichts wurde gespeichert.")
    return 0


def _write_report(cfg: Config, report: Report, matcher: Matcher, dry_run: bool) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = os.path.join(cfg.data_dir, f"report-{stamp}{'-probelauf' if dry_run else ''}")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "benutzer.csv"), "w", newline="", encoding="utf-8-sig") as f:
        keys = sorted({k for r in report.users for k in r}, key=lambda k: (k not in
                      ("jellyfin", "fliks_id", "status", "passwort"), k))
        w = csv.DictWriter(f, fieldnames=keys, delimiter=";")
        w.writeheader()
        w.writerows(report.users)
    with open(os.path.join(folder, "nicht-gefunden.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(
            f, fieldnames=["benutzer", "art", "typ", "titel", "pfad", "tmdb", "grund"], delimiter=";"
        )
        w.writeheader()
        w.writerows(report.unmatched)
    with open(os.path.join(folder, "summe.json"), "w", encoding="utf-8") as f:
        json.dump({"totals": report.totals, "zuordnung": matcher.hits}, f, ensure_ascii=False, indent=2)
    print(f"Bericht: {folder}")


def _write_hashes(cfg: Config, hashes: dict[str, dict]) -> None:
    existing: dict[str, dict] = {}
    if os.path.exists(cfg.hashes_file):
        with open(cfg.hashes_file, encoding="utf-8") as f:
            existing = json.load(f)
    existing.update(hashes)
    tmp = cfg.hashes_file + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(existing, f, ensure_ascii=False, indent=2)
    os.replace(tmp, cfg.hashes_file)
    print(f"{len(hashes)} Passwörter für den Login-Shim vorgemerkt ({cfg.hashes_file}).")
