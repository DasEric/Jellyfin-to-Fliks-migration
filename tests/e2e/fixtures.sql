-- Minimal Fliks library for the end-to-end test: one movie, one series with two episodes.
-- Only S01E01 and the movie have files (path match); S01E02 is found through the series' TVDB id.
BEGIN;

INSERT INTO libraries (id, name) VALUES (9001, 'E2E Filme'), (9002, 'E2E Serien');
INSERT INTO library_folders (id, "libraryId", path) VALUES
  (9001, 9001, '/medias/filme'),
  (9002, 9002, '/medias/serien');

-- Movie "Matrix": TMDB 603
INSERT INTO media (id, title, type, "libraryId") VALUES (9101, 'Matrix', 'movie', 9001);
INSERT INTO editions (id, "mediaId", family) VALUES (9101, 9101, 'video');
INSERT INTO items (id, "mediaId", "editionId", title) VALUES (9101, 9101, 9101, 'Matrix');
INSERT INTO media_external_ids ("mediaId", kind, provider, value) VALUES (9101, 'movie', 'tmdb', '603');
INSERT INTO media_files (id, "folderId", "relativePath", size, quality, "mediaId")
  VALUES (9101, 9001, 'Matrix (1999)/Matrix.mkv', 1000, 'Bluray-1080p', 9101);
INSERT INTO item_parts ("itemId", "mediaFileId", "mediaId", version, position) VALUES (9101, 9101, 9101, 0, 0);

-- Series "Serie X": TVDB 81189, season 1 with episodes 1 and 2
INSERT INTO media (id, title, type, "libraryId") VALUES (9201, 'Serie X', 'series', 9002);
INSERT INTO editions (id, "mediaId", family) VALUES (9201, 9201, 'video');
INSERT INTO media_external_ids ("mediaId", kind, provider, value) VALUES (9201, 'series', 'tvdb', '81189');
INSERT INTO item_groups (id, "mediaId", number) VALUES (9201, 9201, 1);
INSERT INTO items (id, "mediaId", "editionId", "groupId", number, title) VALUES
  (9211, 9201, 9201, 9201, 1, 'Pilot'),
  (9212, 9201, 9201, 9201, 2, 'Zwei');
INSERT INTO media_files (id, "folderId", "relativePath", size, quality, "mediaId")
  VALUES (9211, 9002, 'Serie X/Season 01/Serie X S01E01.mkv', 1000, 'WEBDL-1080p', 9201);
INSERT INTO item_parts ("itemId", "mediaFileId", "mediaId", version, position) VALUES (9211, 9211, 9201, 0, 0);

COMMIT;
