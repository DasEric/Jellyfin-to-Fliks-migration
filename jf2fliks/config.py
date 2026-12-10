from __future__ import annotations

import os
import posixpath
import unicodedata
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise SystemExit(f"Umgebungsvariable {name} fehlt (siehe .env.example).")
    return value or ""


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "ja", "on"}


def normalize_path(path: str) -> str:
    path = unicodedata.normalize("NFC", path.replace("\\", "/"))
    path = posixpath.normpath(path)
    return path.rstrip("/") or "/"


@dataclass
class PathMap:
    """Rewrites Jellyfin container paths to Fliks container paths, longest prefix first."""

    rules: list[tuple[str, str]] = field(default_factory=list)

    @classmethod
    def parse(cls, raw: str) -> "PathMap":
        rules = []
        for part in filter(None, (p.strip() for p in raw.split(";"))):
            if "=>" not in part:
                raise SystemExit(f"PATH_MAP-Eintrag ohne '=>': {part!r}")
            src, dst = (normalize_path(s.strip()) for s in part.split("=>", 1))
            rules.append((src, dst))
        rules.sort(key=lambda r: len(r[0]), reverse=True)
        return cls(rules)

    def apply(self, path: str) -> str:
        path = normalize_path(path)
        for src, dst in self.rules:
            if path == src:
                return dst
            if path.startswith(src + "/") or src == "/":
                tail = path[len(src):].lstrip("/")
                return normalize_path(posixpath.join(dst, tail))
        return path


@dataclass
class Config:
    jellyfin_url: str
    jellyfin_api_key: str
    jellyfin_db: str
    db_conninfo: str
    path_map: PathMap
    data_dir: str
    fliks_url: str
    map_existing_by_name: bool
    import_favorites: bool

    @property
    def hashes_file(self) -> str:
        return os.path.join(self.data_dir, "jellyfin-passwords.json")


def load(need_jellyfin: bool = True) -> Config:
    from psycopg.conninfo import make_conninfo

    conninfo = os.environ.get("DATABASE_URL") or make_conninfo(
        host=_env("DB_HOST", "postgres"),
        port=_env("DB_PORT", "5432"),
        dbname=_env("DB_NAME", "fliks"),
        user=_env("DB_USERNAME", required=True),
        password=_env("DB_PASSWORD", required=True),
    )
    return Config(
        jellyfin_url=_env("JELLYFIN_URL", required=need_jellyfin).rstrip("/"),
        jellyfin_api_key=_env("JELLYFIN_API_KEY", required=need_jellyfin),
        jellyfin_db=_env("JELLYFIN_DB", "/jellyfin-config/data/jellyfin.db"),
        db_conninfo=conninfo,
        path_map=PathMap.parse(_env("PATH_MAP", "")),
        data_dir=_env("DATA_DIR", "/data"),
        fliks_url=_env("FLIKS_URL", "http://fliks:4848").rstrip("/"),
        map_existing_by_name=_bool("MAP_EXISTING_BY_NAME", True),
        import_favorites=_bool("IMPORT_FAVORITES", True),
    )
