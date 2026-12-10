# jf2fliks – Jellyfin nach Fliks umziehen

[![CI](https://github.com/DasEric/Jellyfin-to-Fliks-migration/actions/workflows/ci.yml/badge.svg)](https://github.com/DasEric/Jellyfin-to-Fliks-migration/actions/workflows/ci.yml)

Überträgt alle Jellyfin-Benutzer nach Fliks:

- **Benutzername** gleich, **Passwort** gleich (wird beim ersten Fliks-Login übernommen)
- **Gesehen**-Status mit Datum, **Weiterschauen**-Position
- **Favoriten** → Fliks-Likes
- Admin-Recht, gesperrt/aktiv, Bibliothekszugriff

Der Import kann beliebig oft laufen. Er überschreibt nie einen neueren Stand in Fliks.
Hintergrund und Entscheidungen: [docs/PLAN.md](docs/PLAN.md).

## Was du vorher brauchst

1. **Backups**: Jellyfin-Config-Ordner kopieren. Fliks-Datenbank sichern:
   ```bash
   docker compose exec postgres pg_dump -U fliks fliks > fliks-vor-import.sql
   ```
2. **Fliks läuft und kennt deine Filme**: dieselben Medienordner eingebunden, Bibliotheken
   angelegt, Scan und Metadaten fertig. Was Fliks nicht kennt, kann kein Wiedergabestand bekommen.
3. **Eine Standardrolle in Fliks** (Einstellungen → Rollen), mit den Bibliotheken als
   Standardbibliotheken. Die bekommen neue Benutzer, wenn sich Jellyfins Bibliotheksrechte nicht
   zuordnen lassen.
4. **Jellyfin-API-Schlüssel**: Jellyfin → Dashboard → API-Schlüssel → `+`.

## Einrichten

1. Im Ordner mit Fliks' `docker-compose.yml`:
   ```bash
   git clone https://github.com/DasEric/Jellyfin-to-Fliks-migration jf2fliks
   ```
2. `jf2fliks/.env.example` nach `jf2fliks/.env` kopieren und ausfüllen. Wichtig ist `PATH_MAP`:
   Wie heißt derselbe Ordner in Jellyfin und wie in Fliks? Steht jeweils rechts beim Volume-Mount.
   Beispiel: Jellyfin `- /srv/videos:/media`, Fliks `- /srv/videos:/medias` → `PATH_MAP=/media=>/medias`.
3. In `jf2fliks/docker-compose.jf2fliks.yml` den Jellyfin-Config-Pfad eintragen (`/pfad/zu/jellyfin/config`).

Alle Befehle unten im Ordner mit Fliks' `docker-compose.yml`. Damit sie kürzer werden:

```bash
alias dc='docker compose -f docker-compose.yml -f jf2fliks/docker-compose.jf2fliks.yml'
```

## 1. Verbindung prüfen und Probelauf

```bash
dc pull jf2fliks-migrate
dc run --rm jf2fliks-migrate check
dc run --rm jf2fliks-migrate migrate --dry-run
```

`check` prüft, ob das Tool zu deiner Fliks-Version passt, und ändert nichts.

Speichert nichts. Zeigt pro Benutzer, was passieren würde, und legt einen Bericht an:
`jf2fliks/data/report-…-probelauf/`

- `benutzer.csv`: angelegt, zugeordnet, übernommene Einträge, Passwortstatus
- `nicht-gefunden.csv`: jeder Titel, den das Tool in Fliks nicht gefunden hat, mit Grund

Am Ende steht `Zuordnung: {'pfad': …, 'dateiname': …, 'id': …}`. Wenn `pfad` fast 0 ist,
stimmt `PATH_MAP` nicht: in `nicht-gefunden.csv` die Spalte `pfad` ansehen und anpassen.

## 2. Import

```bash
dc run --rm jf2fliks-migrate migrate
```

Danach Fliks einmal neu starten (`dc restart fliks`), damit nichts Altes im Speicher hängt.

## 3. Login-Shim aktivieren

Zwei Wege, je nachdem, wie deine Benutzer Fliks öffnen.

### a) Fliks über eine Domain im Nginx Proxy Manager

Fliks bleibt, wie es ist. Nur die Login-Adresse geht über NPM an den Shim.

1. Shim starten, im Netzwerk von Fliks, erreichbar auf dem NAS-Port 8099
   (Netzwerkname und Pfade anpassen, siehe `docker network ls`):
   ```bash
   docker run -d --name jf2fliks-shim --restart unless-stopped --network flisk_default -p 8099:8080 \
     --env-file jf2fliks/.env -v "$PWD/jf2fliks/data:/data" ghcr.io/daseric/jellyfin-to-fliks-migration:latest shim
   ```
   `FLIKS_URL` in der `.env` ist der Fliks-Dienst in diesem Netzwerk, meist `http://fliks:4848`.
2. NPM → Proxy Hosts → der Eintrag für Fliks → **Custom Locations** → **Add location**:
   - Location: `/api/auth/login`
   - Scheme `http`, Forward Hostname/IP: die IP des NAS, Forward Port: `8099`
3. Prüfen: einmal falsch anmelden über die Domain, dann
   `docker logs jf2fliks-shim` → eine Zeile `Login von … an Fliks weitergereicht: 401`.

Achtung: Wer Fliks direkt über `IP:4848` öffnet, umgeht den Shim. Diese Geräte melden sich am
besten über die Domain an, bis ihr Passwort übernommen ist.

### b) Fliks direkt über Port 4848: Caddy davor

```bash
dc up -d
```

Ab jetzt nimmt Caddy Port 4848 an. Fliks selbst ist nur noch intern erreichbar.

### Für beide Wege

**Einmalig in Fliks** (als Admin, Einstellungen): `trusted_proxies` auf das Docker-Netz setzen,
z. B. `["172.16.0.0/12"]`. Sonst sieht Fliks alle Logins von derselben IP (Shim, Caddy, NPM) und
die Fehlversuch-Sperre trifft alle gleichzeitig.

Ein Benutzer meldet sich jetzt mit seinem Jellyfin-Passwort in Fliks an. Der Shim prüft es gegen
den alten Hash und speichert es als normales Fliks-Passwort. Danach ist es ein ganz normales Fliks-Konto.

Stand ansehen:

```bash
dc run --rm jf2fliks-migrate status
```

## 4. Aufräumen

Wenn `status` „Alle übernommen“ meldet (oder nach ein paar Wochen):

1. Wer noch offen ist: Passwort in Fliks als Admin setzen (Benutzer → bearbeiten).
2. Shim und Caddy entfernen: wieder nur mit Fliks' `docker-compose.yml` starten
   (`docker compose up -d --remove-orphans`), dann veröffentlicht Fliks Port 4848 selbst.
3. `jf2fliks/data/jellyfin-passwords.json` löschen. Die Datei enthält die alten Passwort-Hashes.

## Was nicht übertragen wird

| | Warum | Was tun |
|---|---|---|
| Angemeldete Geräte | Jellyfin-Tokens gelten in Fliks nicht | jedes Gerät meldet sich einmal neu an, TVs per Quick Connect |
| Konten ohne Jellyfin-Passwort | Fliks braucht eins | im Bericht als „kein Passwort in Jellyfin“; Passwort in Fliks setzen |
| LDAP-/SSO-Konten | kein Passwort-Hash in Jellyfin | Fliks hat eigenes OIDC, sonst Passwort setzen |
| Playlists, Untertitel-/Tonspurwahl | (noch) nicht eingebaut | – |
| Titel, die Fliks nicht kennt | kein Ziel für den Stand | `nicht-gefunden.csv`; nach Fliks-Scan einfach Import nochmal laufen lassen |

## Wie Titel gefunden werden

In dieser Reihenfolge, der erste Treffer zählt:

1. **Dateipfad** (über `PATH_MAP`). Am sichersten, beide Server sehen dieselbe Datei.
2. **Dateiname**, wenn er in Fliks nur einmal vorkommt.
3. **TMDB-, IMDb-, TVDB-ID**. Bei Folgen über die Serie plus Staffel- und Folgennummer.

## Sicherheit

- Jellyfin wird nur gelesen: per API und über eine Kopie der `jellyfin.db`.
- Der Shim prüft nur Konten, die der Import vorgemerkt hat und die in Fliks noch kein Passwort haben.
  Nach 5 Fehlversuchen in 15 Minuten prüft er für diese IP und dieses Konto nicht mehr.
- Fliks entscheidet den Login immer selbst. Der Shim setzt höchstens das Passwort vorher.

## Entwicklung und Tests

Der Workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) läuft bei jedem Push, jedem Pull
Request und jeden Montag:

1. **Unit-Tests** (`pytest`): Passwort-Prüfung gegen Hashes, die .NET genauso erzeugt wie Jellyfin
   (`tests/dotnet_vectors.tsv`), Pfad- und Titelzuordnung, Shim-Weiterleitung.
2. **End-to-End** (`tests/e2e/run.sh`): echtes Postgres, Schema vom aktuellen
   `ghcr.io/fliks-app/fliks:latest`, Testdaten, ein nachgebautes Jellyfin mit `jellyfin.db`.
   Er prüft Probelauf, Import, zweiten Import, dann den Login über den Shim gegen den echten
   Fliks-Server. Der Montagslauf meldet so, wenn ein Fliks-Update das Schema ändert.
3. **Image** nach `ghcr.io/daseric/jellyfin-to-fliks-migration` (amd64 und arm64), nur bei Push auf
   `main` oder einem Tag `v*`.

Lokal:

```bash
pip install -r requirements-dev.txt && pytest
docker build -t jf2fliks:test . && bash tests/e2e/run.sh
```
