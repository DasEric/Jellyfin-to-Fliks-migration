# Jellyfin → Fliks Migration – Plan

Stand: 10.12.2026. Recherchiert an `jellyfin/jellyfin@master` (9.12.2026) und `fliks-app/fliks@main`.

> **Umsetzung:** [README](../README.md). Sie überspringt Phase 1: Statt des Emby-Imports von Fliks
> nutzt das Tool direkt die neue Jellyfin-API und schreibt mit denselben SQL-Regeln wie Fliks' Importer.
> Dadurch muss `EnableLegacyAuthorization` nicht eingeschaltet werden. Playlists und Avatare (Phase 4) fehlen noch.

## Ziel

Alle Jellyfin-Benutzer landen in Fliks mit:
1. gleichem Benutzernamen **und gleichem Passwort**
2. allem, was sie gesehen haben (gesehen-Häkchen, Datum)
3. der Stelle, an der sie stehen geblieben sind („Weiterschauen“)
4. optional: Favoriten → Fliks-Likes, Admin-Status, Bibliothekszugriff

## Was die Recherche ergeben hat

### Ein echtes „Plugin“ geht auf keiner Seite
- **Fliks-Plugins** sind WebAssembly-Sandboxen mit eigenem DB-Schema. Sie kommen nicht an die
  Tabellen `users` oder `playback_states` heran und können sich nicht in den Login einklinken
  (`docs/plugins.md`, Scope-Tabelle). Damit lässt sich die Migration nicht als Fliks-Plugin bauen.
- **Ein Jellyfin-Plugin** (C#) käme zwar an alle Daten, könnte aber nichts in Fliks schreiben.
- → Die Lösung ist ein **eigenständiges Migrations-Tool** (Docker-Container), dazu ein kleiner
  **Login-Shim** für die Passwörter. Für dich fühlt sich das an wie ein Plugin: einmal starten, fertig.

### Fliks kann schon fast alles selbst: den Emby-Import
- Fliks hat `POST /api/media-servers/:id/import-watch-history` (Spec `server/docs/spec/media-servers.md`).
  Der Import legt Benutzer an (gleicher Name, `user_external_ids`-Mapping, Standardrolle und
  Standardbibliotheken) und übernimmt Gesehen-Status, Position, Weiterschauen-Liste und Datum.
- Er ist nur für den Typ `emby` freigeschaltet. **Jellyfin ist ein Emby-Fork**, die verwendeten
  Endpunkte (`/Users`, `/Users/{id}/Items`, `/Users/{id}/Items/Resume`, `/Users/{id}/Items/{itemId}`)
  gibt es in Jellyfin noch, als `[Obsolete("Kept for backwards compatibility")]`.
- **Haken:** Fliks schickt den Header `X-Emby-Token`. Jellyfin hat mit der Migration
  `20260531160000_DisableLegacyAuthorization` `EnableLegacyAuthorization` auf `false` gesetzt.
  Ohne diese Einstellung bekommt Fliks 401. → Für die Dauer des Imports in Jellyfin
  `EnableLegacyAuthorization = true` setzen (system.xml oder Dashboard/API), danach wieder aus.
- Er ordnet Titel **nur über TMDB-IDs** zu (Film: TMDB-ID, Folge: Serien-TMDB-ID + Staffel + Folge).
  Titel ohne TMDB-ID in Jellyfin, oder die Fliks anders erkannt hat, werden übersprungen.
- Er setzt **kein Passwort** (`passwordHash NULL`, siehe Spec Regel 29).

### Passwörter: nicht umrechenbar, aber übertragbar
- Jellyfin speichert in `jellyfin.db`, Tabelle `Users`, Spalte `Password`, einen PHC-String:
  `$PBKDF2-SHA512$iterations=<n>$<salt-hex>$<hash-hex>` (sehr alte Konten: `$PBKDF2$` = SHA1).
  Quelle: `Emby.Server.Implementations/Cryptography/CryptographyProvider.cs`.
- Fliks prüft ausschließlich **bcrypt** (`server/crates/server/src/auth/routes.rs`, `verify_password`).
- Ein Hash lässt sich nicht in einen anderen umrechnen. Möglich ist eine **Lazy Migration**:
  Beim ersten Fliks-Login prüft jemand das eingegebene Passwort gegen den alten Jellyfin-Hash.
  Passt es, wird daraus der bcrypt-Hash erzeugt und in Fliks gespeichert. Ab dann ist es ein ganz
  normales Fliks-Konto. Der Benutzer merkt davon nichts.
- Fliks-API-Keys dürfen keine Passwörter setzen (`auth.md` Regel 88). Der Shim schreibt deshalb
  direkt in die Fliks-Postgres-DB (`users."passwordHash"`) oder nutzt eine Admin-Session.

## Architektur

```
Clients (Web, Apps, TV) ──► Reverse-Proxy (Caddy) :4848
                               ├─ POST /api/auth/login ──► login-shim ──► fliks
                               └─ alles andere ─────────────────────────► fliks
```

Drei Bausteine in einem Repo/Container `jf2fliks`:

| Baustein | Aufgabe | Läuft |
|---|---|---|
| `export` | liest `jellyfin.db` (Kopie, read-only) und die Jellyfin-API → `export.json` | einmal |
| `import` | legt Benutzer an bzw. ordnet sie zu, überträgt Watch-State, Favoriten, Rechte | einmal (wiederholbar) |
| `login-shim` | Lazy-Passwort-Migration beim ersten Login | bis alle umgezogen sind, dann weg |

Sprache: **Python 3.12** (sqlite3, httpx, psycopg, bcrypt, hashlib.pbkdf2_hmac reichen) oder Rust, falls
du es näher an Fliks haben willst. Empfehlung: Python, der Code ist klein und einmalig.

## Phasen

### Phase 0 – Vorbereitung (manuell, ca. 30 min)
1. Backup: `jellyfin.db` und Fliks-Postgres (`pg_dump`).
2. Fliks installieren, **dieselben Medienordner** einbinden, scannen, Metadaten (TMDB) laden lassen.
3. Pfad-Zuordnung notieren: Jellyfin-Pfad (z. B. `/media/filme`) ↔ Fliks-Pfad (z. B. `/medias/filme`).
4. In Fliks: eine Standardrolle mit allen Bibliotheken als `defaultLibraries` anlegen,
   sonst sehen importierte Benutzer nichts (Spec Regel 24).

### Phase 1 – Schnelltest mit Bordmitteln (ohne eigenen Code)
1. Jellyfin: `EnableLegacyAuthorization` vorübergehend auf `true`, API-Key anlegen.
2. Fliks: Medienserver vom Typ `emby` mit Jellyfin-URL + Key anlegen → „Verbindung testen“.
3. `import-watch-history` starten und das SSE-Ergebnis ansehen (`users`, `imported`, `skipped`, `errors`).
4. Ergebnis: Benutzer und Großteil des Watch-States sind drin. Die `skipped`-Zahl zeigt, wie viel
   Phase 3 nachholen muss.

Wenn das reicht, fehlen nur noch die Passwörter (Phase 2).

### Phase 2 – Passwörter (Login-Shim)
1. `export` liest aus `jellyfin.db`: `Users.Id, Username, Password, MustUpdatePassword,
   AuthenticationProviderId`, Admin- und Disabled-Flag aus `Permissions`.
   Konten mit LDAP-/SSO-Provider oder ohne Passwort werden markiert und nicht über den Shim migriert.
2. Shim (`POST /api/auth/login`):
   - Request an Fliks weiterreichen. **Erfolg → unverändert zurück.**
   - 401 `Invalid credentials` und der Benutzer steht im Export mit PBKDF2-Hash:
     PBKDF2 mit Salt/Iterationen prüfen (konstante Laufzeit, `hmac.compare_digest`).
   - Passt es: bcrypt (Kosten 12, wie Fliks) erzeugen, `UPDATE users SET "passwordHash"=…
     WHERE id=… AND "passwordHash" IS NULL`, Eintrag als migriert markieren, Login erneut an
     Fliks schicken und dessen Antwort (Tokens + Cookie) zurückgeben.
   - Sonst: Fliks' 401 unverändert zurück (keine Infos über Konten nach außen).
3. Rate-Limit übernimmt Fliks selbst (das 401 läuft durch dessen Login-Throttle).
4. Jellyfin-Benutzer ohne Passwort (leer): in Fliks bekommen sie ein Passwort, das du setzt, denn
   Fliks verlangt mindestens 8 Zeichen.
5. Fertig, wenn alle Benutzer `migrated` sind → Shim und Caddy-Route entfernen.

**Alternative ohne Proxy:** Fliks forken und in `verify_password` einen Zweig für `$PBKDF2-SHA512$`
einbauen (ca. 40 Zeilen Rust, Re-Hash auf bcrypt). Nachteil: eigener Fliks-Build und dieser
Patch muss bei jedem Fliks-Update neu eingespielt werden. Deshalb nur zweite Wahl.

### Phase 3 – Lücken im Watch-State schließen
Der eigene `import` holt nach, was der Emby-Import überspringt:
1. Daten über die **neue** Jellyfin-API (Header `Authorization: MediaBrowser Token="…"`, kein
   Legacy-Modus nötig): `GET /Items?userId=…&Recursive=true&IncludeItemTypes=Movie,Episode&
   Fields=Path,ProviderIds,UserData,…` plus `GET /UserItems/Resume?userId=…`.
2. Zuordnung in dieser Reihenfolge:
   1. **Dateipfad** (mit Pfad-Mapping aus Phase 0) → `media_files` → Fliks-Item. Am zuverlässigsten,
      weil beide Server dieselben Dateien sehen.
   2. TMDB-ID, dann IMDb-ID, dann TVDB-ID (Fliks speichert alle drei).
   3. Bei Folgen: Serie über IDs + Staffel/Folge-Nummer.
3. Schreiben mit derselben Regel wie Fliks: ein Upsert in `playback_states`, nur wenn Fliks keinen
   neueren Stand hat (`lastPlayedAt`-Vergleich, Spec Regel 25). Damit ist der Import beliebig oft
   wiederholbar.
4. Report: CSV mit allen nicht zuordenbaren Titeln (Benutzer, Titel, Pfad, Grund).

### Phase 4 – Extras (optional)
| Jellyfin | Fliks | Weg |
|---|---|---|
| `IsFavorite` | Likes | `POST /api/likes` als jeweiliger Benutzer, oder Insert in `likes` |
| Admin / deaktiviert | `isAdmin`, `enabled` | `PUT /api/users/:id` (Admin-Session) |
| Bibliothekszugriff | `library_user_access` | per Ordnerpfad abgleichen, `libraryIds` setzen |
| Playlists | `playlists`, `playlist_items` | Einträge über dieselbe Zuordnung wie Phase 3 |
| Audio-/Untertitelwahl | „pro Serie gemerkt“ | prüfen, ob sinnvoll; eher weglassen |
| Avatare | `avatar` | `GET /Users/{id}/Images/Primary` hochladen |

Nicht übertragbar: Jellyfin-Geräte-Sessions/Tokens. Jedes Gerät meldet sich einmal neu an
(mit dem alten Passwort, siehe Phase 2). TVs per Quick Connect.

### Phase 5 – Umstellung
1. Jellyfin read-only lassen (oder stoppen), letzten Import-Lauf fahren (Delta).
2. Caddy + Shim vor Fliks schalten, Clients auf Fliks umziehen.
3. `EnableLegacyAuthorization` in Jellyfin wieder aus.
4. Nach ein paar Wochen: Shim-Report prüfen, wer noch nicht migriert ist → für diese Konten
   Passwort manuell setzen, Shim abschalten, Export-Datei mit den Hashes löschen.

## Risiken

| Risiko | Gegenmaßnahme |
|---|---|
| Jellyfin entfernt die Legacy-Routen / `X-Emby-Token` ganz | Phase 3 nutzt nur die neue API; Phase 1 ist nur Bequemlichkeit |
| Fliks-Schema ändert sich (Tabellen wurden schon umbenannt: `items`/`item_groups`) | DB-Zugriffe minimal halten, Schema beim Start prüfen, auf Fliks-Version pinnen |
| Gleicher Benutzername existiert in Fliks schon (z. B. dein Admin) | per `POST /api/imports/user-mappings` zuordnen statt neu anlegen |
| Groß/Kleinschreibung bei Namen | Fliks vergleicht `lower(username)`, Jellyfin auch; Kollisionen im Report melden |
| Export enthält Passwort-Hashes | Datei nur lokal, chmod 600, nach Abschluss löschen |
| Filme mit mehreren Versionen/Dateien | Zuordnung über Pfad nimmt die richtige Datei; Fallback „ungrouped item“ wie Fliks |

## Nächster Schritt

Für den Bau brauche ich von dir:
- Jellyfin-Version und wie es läuft (Docker? Windows?), Fliks dasselbe
- Pfad zu `jellyfin.db` und die Medienpfade auf beiden Seiten
- ungefähre Anzahl Benutzer, und ob jemand LDAP/SSO nutzt
