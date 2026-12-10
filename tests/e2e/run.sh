#!/usr/bin/env bash
# End-to-end test: real Fliks schema and server, a fake Jellyfin, the jf2fliks image.
#
#   tests/e2e/run.sh                      # jf2fliks:test must be built: docker build -t jf2fliks:test .
#   JF2FLIKS_IMAGE=... FLIKS_IMAGE=... tests/e2e/run.sh
#
# Everything runs in containers on a private network; nothing is published on the host.
set -euo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash on Windows: keep /container/paths as they are

JF2FLIKS_IMAGE="${JF2FLIKS_IMAGE:-jf2fliks:test}"
FLIKS_IMAGE="${FLIKS_IMAGE:-ghcr.io/fliks-app/fliks:latest}"
P="jf2fliks-e2e"
HERE="$(cd "$(dirname "$0")/.." && (pwd -W 2>/dev/null || pwd))"   # the tests/ folder
ROOT="$(cd "$(dirname "$0")/../.." && (pwd -W 2>/dev/null || pwd))"  # the repo (Caddyfile)

DB=(-e DB_HOST=$P-pg -e DB_PORT=5432 -e DB_NAME=fliks -e DB_USERNAME=fliks_app -e DB_PASSWORD=app-e2e-pw)
JF=(-e JELLYFIN_URL=http://$P-jellyfin:8096 -e JELLYFIN_API_KEY=e2e-key -e JELLYFIN_DB=/jellyfin-config/data/jellyfin.db
    -e "PATH_MAP=/media=>/medias")

cleanup() {
  if [ "${KEEP:-}" != "1" ]; then
    docker rm -f $P-pg $P-jellyfin $P-fliks $P-shim $P-caddy >/dev/null 2>&1 || true
    docker volume rm $P-jfconfig $P-data >/dev/null 2>&1 || true
    docker network rm $P >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
cleanup
step() { echo; echo "== $*"; }

docker network create $P >/dev/null
docker volume create $P-jfconfig >/dev/null
docker volume create $P-data >/dev/null

step "Postgres"
docker run -d --name $P-pg --network $P -e POSTGRES_USER=fliks -e POSTGRES_PASSWORD=admin-e2e-pw \
  -e POSTGRES_DB=fliks postgres:18.3 >/dev/null
for _ in $(seq 1 60); do docker exec $P-pg pg_isready -h 127.0.0.1 -U fliks >/dev/null 2>&1 && break; sleep 2; done
docker exec $P-pg pg_isready -h 127.0.0.1 -U fliks

step "Fliks-Schema ($FLIKS_IMAGE)"
docker run --rm --network $P "${DB[@]}" -e DB_ADMIN_USERNAME=fliks -e DB_ADMIN_PASSWORD=admin-e2e-pw \
  "$FLIKS_IMAGE" fliks-server db-role 2>&1 | tail -1
docker run --rm --network $P "${DB[@]}" "$FLIKS_IMAGE" fliks-server migrate 2>&1 | tail -1

step "jf2fliks check auf leerem Schema"
docker run --rm --network $P "${DB[@]}" "$JF2FLIKS_IMAGE" check

step "Testdaten"
docker exec -i $P-pg psql -U fliks -d fliks -v ON_ERROR_STOP=1 -q < "$(dirname "$0")/fixtures.sql"

step "Fake-Jellyfin"
docker run -d --name $P-jellyfin --network $P -v $P-jfconfig:/jfconfig -v "$HERE:/tests:ro" \
  --entrypoint python "$JF2FLIKS_IMAGE" /tests/e2e/fake_jellyfin.py /jfconfig /tests/dotnet_vectors.tsv >/dev/null

step "Probelauf (darf nichts schreiben)"
docker run --rm --network $P "${DB[@]}" "${JF[@]}" -v $P-jfconfig:/jellyfin-config:ro -v $P-data:/data \
  "$JF2FLIKS_IMAGE" migrate --dry-run
n=$(docker exec $P-pg psql -U fliks -d fliks -At -c "SELECT count(*) FROM users")
[ "$n" = "0" ] || { echo "Probelauf hat $n Benutzer angelegt"; exit 1; }
echo "ok: Probelauf hat nichts geschrieben"

step "Import"
docker run --rm --network $P "${DB[@]}" "${JF[@]}" -v $P-jfconfig:/jellyfin-config:ro -v $P-data:/data \
  "$JF2FLIKS_IMAGE" migrate
docker exec -i $P-pg psql -U fliks -d fliks -v ON_ERROR_STOP=1 -q < "$(dirname "$0")/verify.sql"

step "Import zweimal (darf nichts verdoppeln)"
docker run --rm --network $P "${DB[@]}" "${JF[@]}" -v $P-jfconfig:/jellyfin-config:ro -v $P-data:/data \
  "$JF2FLIKS_IMAGE" migrate >/dev/null
docker exec -i $P-pg psql -U fliks -d fliks -v ON_ERROR_STOP=1 -q < "$(dirname "$0")/verify.sql"

step "Fliks-Server, Login-Shim und Caddy (Login auf dem Weg Caddy -> Shim -> Fliks)"
# The aliases are the service names the repo's Caddyfile and compose file use.
docker run -d --name $P-fliks --network $P --network-alias fliks "${DB[@]}" -e PORT=4848 "$FLIKS_IMAGE" >/dev/null
docker run -d --name $P-shim --network $P --network-alias jf2fliks-shim "${DB[@]}" -e FLIKS_URL=http://fliks:4848 \
  -v $P-data:/data "$JF2FLIKS_IMAGE" shim >/dev/null
docker run -d --name $P-caddy --network $P -v "$ROOT/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2 >/dev/null
docker run --rm --network $P -v "$HERE:/tests:ro" --entrypoint python "$JF2FLIKS_IMAGE" \
  /tests/e2e/login_check.py http://$P-caddy:4848 http://fliks:4848 http://jf2fliks-shim:8080 \
  || { for c in caddy shim fliks; do echo "--- $c"; docker logs $P-$c 2>&1 | tail -20; done; exit 1; }

hash=$(docker exec $P-pg psql -U fliks -d fliks -At -c "SELECT left(\"passwordHash\", 7) FROM users WHERE username='anna'")
[ "$hash" = '$2b$12$' ] || { echo "anna: Hash-Format $hash"; exit 1; }
docker run --rm --network $P "${DB[@]}" -v $P-data:/data "$JF2FLIKS_IMAGE" status

echo; echo "E2E: alles ok"
