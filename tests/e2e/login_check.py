"""Logs in through the shim against a real Fliks server and checks every answer.

    python login_check.py <entry-url> <fliks-url> [<shim-url>]

<entry-url> is what clients use: Caddy in front of shim and Fliks.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request


def wait_for(url: str, seconds: int = 180) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)
    raise SystemExit(f"{url} antwortet nicht")


def login(base: str, username: str, password: str) -> tuple[int, dict, list[str]]:
    # Fliks answers liveness before its API router is up; until then the API is 503.
    deadline = time.time() + 180
    while True:
        result = _login(base, username, password)
        if result[0] != 503 or time.time() > deadline:
            return result
        time.sleep(2)


def _login(base: str, username: str, password: str) -> tuple[int, dict, list[str]]:
    req = urllib.request.Request(
        base + "/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode(),
        headers={"Content-Type": "application/json", "X-Forwarded-For": "10.9.8.7"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}"), r.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), []


def expect(label: str, got: int, want: int) -> None:
    print(f"  {'ok ' if got == want else 'FEHLER'} {label}: {got} (erwartet {want})")
    if got != want:
        raise SystemExit(1)


def main() -> None:
    shim, fliks = sys.argv[1], sys.argv[2]
    wait_for(fliks + "/api/system/liveness")
    if len(sys.argv) > 3:
        wait_for(sys.argv[3] + "/healthz")
    wait_for(shim + "/api/system/liveness")  # Caddy -> Fliks for everything but the login
    status, _, _ = login(shim, "anna", "falsch-falsch")
    expect("anna, falsches Passwort", status, 401)
    status, body, cookies = login(shim, "ANNA", "geheim123")
    expect("anna, Jellyfin-Passwort (erster Login, andere Schreibweise)", status, 201)
    assert body.get("accessToken") and body.get("user", {}).get("username") == "anna", body
    assert any(c.startswith("fliks_access=") for c in cookies), cookies
    status, _, _ = login(fliks, "anna", "geheim123")
    expect("anna, direkt bei Fliks ohne Shim (Passwort jetzt nativ)", status, 201)
    status, _, _ = login(shim, "ben", "irgendwas1")
    expect("ben, hatte kein Jellyfin-Passwort", status, 401)
    print("Login über Shim: ok")


if __name__ == "__main__":
    main()
