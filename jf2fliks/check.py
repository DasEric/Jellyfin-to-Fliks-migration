"""`check`: does this tool fit the Fliks database it points at?

Checks the schema, runs every read the migration uses, and runs the user writes inside a transaction
that is rolled back. Nothing is changed. Used before a migration and by CI against a fresh Fliks schema.
"""

from __future__ import annotations

import psycopg

from . import fliks
from .config import Config


def run(cfg: Config) -> int:
    conn = fliks.connect(cfg.db_conninfo)
    missing = fliks.check_schema(conn)
    if missing:
        print("Schema passt NICHT. Es fehlt:")
        for m in missing:
            print(f"  - {m}")
        return 2
    print("Schema: ok")

    ix = fliks.load_index(conn)
    print(f"Lesezugriffe: ok ({ix.file_count()} Dateien, {len(ix.libraries)} Bibliotheken, "
          f"Standardrolle {ix.default_role or 'keine'})")

    try:
        with conn.transaction():
            user_id = fliks.create_user(
                conn, "jf2fliks-selbsttest", ix.default_role, False, True, ix.default_libraries
            )
            fliks.add_mapping(conn, "jellyfin:selbsttest", "0" * 32, user_id)
            assert fliks.mapped_user(conn, "jellyfin:selbsttest", "0" * 32) == user_id
            assert fliks.users_by_name(conn, "JF2FLIKS-Selbsttest") == [user_id]
            assert fliks.password_hash_is_null(conn, user_id)
            raise psycopg.Rollback
    except AssertionError:
        print("Schreibzugriffe: FEHLER (Benutzer anlegen/zuordnen liefert falsche Werte)")
        return 3
    print("Schreibzugriffe (Benutzer anlegen, zuordnen; zurückgerollt): ok")
    conn.close()
    return 0
