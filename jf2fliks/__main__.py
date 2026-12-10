"""jf2fliks: Jellyfin -> Fliks.

    python -m jf2fliks migrate [--dry-run]   Benutzer, Wiedergabestand, Favoriten übertragen
    python -m jf2fliks status                Wer hat sein Passwort schon übernommen?
    python -m jf2fliks check                 Passt das Tool zur Fliks-Datenbank? (ändert nichts)
    python -m jf2fliks shim                  Login-Shim starten (Port 8080)
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import config


def status(cfg: config.Config) -> int:
    import psycopg

    if not os.path.exists(cfg.hashes_file):
        print("Keine vorgemerkten Passwörter (noch kein Import gelaufen?).")
        return 0
    with open(cfg.hashes_file, encoding="utf-8") as f:
        pending = json.load(f)
    with psycopg.connect(cfg.db_conninfo, autocommit=True) as conn:
        done = {
            str(r[0])
            for r in conn.execute(
                'SELECT id FROM users WHERE id = ANY(%s) AND "passwordHash" IS NOT NULL',
                ([int(k) for k in pending],),
            )
        }
    for uid, entry in sorted(pending.items(), key=lambda e: e[1]["username"].lower()):
        print(f"  {'übernommen' if uid in done else 'offen     '}  {entry['username']}")
    print(f"{len(done)} von {len(pending)} übernommen.")
    if pending and len(done) == len(pending):
        print("Alle übernommen: Shim und Caddy können weg, jellyfin-passwords.json löschen.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="jf2fliks")
    sub = parser.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate", help="Jellyfin nach Fliks übertragen")
    m.add_argument("--dry-run", action="store_true", help="alles prüfen, nichts speichern")
    sub.add_parser("status", help="Stand der Passwort-Übernahme")
    sub.add_parser("check", help="Passt das Tool zur Fliks-Datenbank? (ändert nichts)")
    s = sub.add_parser("shim", help="Login-Shim starten")
    s.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    if args.cmd == "migrate":
        from . import migrate

        return migrate.run(config.load(need_jellyfin=True), args.dry_run)
    cfg = config.load(need_jellyfin=False)
    if args.cmd == "status":
        return status(cfg)
    if args.cmd == "check":
        from . import check

        return check.run(cfg)
    from . import shim

    shim.serve(cfg, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
