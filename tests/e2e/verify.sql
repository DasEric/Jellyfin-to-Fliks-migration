-- Expected state after `migrate` on fixtures.sql + fake_jellyfin.py. Any failed check raises an error.
DO $$
DECLARE
  anna int; ben int; n int;
BEGIN
  SELECT id INTO anna FROM users WHERE username = 'anna' AND "isAdmin" AND enabled AND "passwordHash" IS NULL;
  SELECT id INTO ben FROM users WHERE username = 'ben' AND NOT "isAdmin";
  IF anna IS NULL OR ben IS NULL THEN RAISE EXCEPTION 'Benutzer anna/ben fehlen oder falsch'; END IF;

  SELECT count(*) INTO n FROM user_external_ids
   WHERE provider = 'jellyfin:ffffffffffffffffffffffffffffffff' AND "userId" IN (anna, ben);
  IF n <> 2 THEN RAISE EXCEPTION 'Zuordnungen: % statt 2', n; END IF;

  -- Matrix: gesehen (Pfad)
  PERFORM 1 FROM playback_states WHERE "userId" = anna AND "itemId" = 9101 AND completed
     AND "lastPlayedAt" = '2026-11-01T21:00:00Z';
  IF NOT FOUND THEN RAISE EXCEPTION 'anna/Matrix nicht als gesehen'; END IF;
  -- S01E01: gesehen (Pfad)
  PERFORM 1 FROM playback_states WHERE "userId" = anna AND "itemId" = 9211 AND completed;
  IF NOT FOUND THEN RAISE EXCEPTION 'anna/S01E01 nicht als gesehen'; END IF;
  -- S01E02: Weiterschauen bei 20:00 (Serien-ID + Nummern, keine Datei)
  PERFORM 1 FROM playback_states WHERE "userId" = anna AND "itemId" = 9212 AND NOT completed
     AND "positionSeconds" = 1200 AND "durationSeconds" = 2600 AND NOT "hiddenFromContinueWatching";
  IF NOT FOUND THEN RAISE EXCEPTION 'anna/S01E02 Position falsch'; END IF;
  SELECT count(*) INTO n FROM playback_states WHERE "userId" = anna;
  IF n <> 3 THEN RAISE EXCEPTION 'anna: % Wiedergabestände statt 3', n; END IF;

  -- ben: Matrix über TMDB-ID (anderer Pfad, anderer Dateiname)
  PERFORM 1 FROM playback_states WHERE "userId" = ben AND "itemId" = 9101 AND completed;
  IF NOT FOUND THEN RAISE EXCEPTION 'ben/Matrix nicht über TMDB gefunden'; END IF;

  -- Favoriten -> Likes
  SELECT count(*) INTO n FROM likes WHERE "userId" = anna
     AND (("mediaId" = 9101 AND "groupId" IS NULL AND "itemId" IS NULL)
       OR ("mediaId" = 9201 AND "groupId" IS NULL AND "itemId" IS NULL));
  IF n <> 2 THEN RAISE EXCEPTION 'anna: % Likes statt 2', n; END IF;

  -- Bibliotheken: anna alle, ben nur Filme
  SELECT count(*) INTO n FROM library_user_access WHERE "userId" = anna AND "libraryId" IN (9001, 9002);
  IF n <> 2 THEN RAISE EXCEPTION 'anna: % Bibliotheken statt 2', n; END IF;
  PERFORM 1 FROM library_user_access WHERE "userId" = ben AND "libraryId" = 9001;
  IF NOT FOUND THEN RAISE EXCEPTION 'ben: Filme-Bibliothek fehlt'; END IF;
  PERFORM 1 FROM library_user_access WHERE "userId" = ben AND "libraryId" = 9002;
  IF FOUND THEN RAISE EXCEPTION 'ben: darf Serien nicht sehen'; END IF;

  RAISE NOTICE 'Datenbank nach Import: ok';
END $$;
