from collections import defaultdict

import pytest

from jf2fliks import fliks
from jf2fliks.config import Config, PathMap
from jf2fliks.migrate import Matcher, parse_date


def test_path_map():
    pm = PathMap.parse("/media=>/medias; /media/serien => /tv ;/data/filme=>/medias/filme")
    assert pm.apply("/media/filme/A (2001)/A.mkv") == "/medias/filme/A (2001)/A.mkv"
    assert pm.apply("/media/serien/X/S01/x.mkv") == "/tv/X/S01/x.mkv"  # longest prefix wins
    assert pm.apply("/mediathek/x.mkv") == "/mediathek/x.mkv"  # no partial-word match
    assert pm.apply("/data/filme//B/../B.mkv") == "/medias/filme/B.mkv"
    assert PathMap.parse("").apply("/x/y/") == "/x/y"


def test_path_map_rejects_bad_rule():
    with pytest.raises(SystemExit):
        PathMap.parse("/media:/medias")


def test_dates():
    d = parse_date("2024-05-01T20:15:30.1234567Z")
    assert d.year == 2024 and d.microsecond == 123456 and d.utcoffset().total_seconds() == 0
    assert parse_date("0001-01-01T00:00:00.0000000Z") is None
    assert parse_date("kaputt") is None and parse_date(None) is None
    assert parse_date("2024-05-01T20:15:30").tzinfo is not None


@pytest.fixture
def matcher():
    ix = fliks.Index()
    ix.by_path = {"/medias/filme/A/A.mkv": 10, "/medias/tv/X/S01E02.mkv": 21}
    ix.by_name = defaultdict(list, {"A.mkv": [10], "S01E02.mkv": [21], "dup.mkv": [1, 2]})
    ix.item_media = {10: 100, 21: 200, 30: 300, 22: 200}
    ix.media_by_id = {("movie", "tmdb", "603"): 300, ("series", "tvdb", "81189"): 200}
    ix.movie_item = {300: 30}
    ix.episode = {(200, 1, 3): 22}
    ix.group = {(200, 1): 7}
    cfg = Config("", "", "", "", PathMap.parse("/media=>/medias"), "", "", True, True)
    return Matcher(ix, cfg, {"ser1": {"Tvdb": "81189"}})


EP = {"Type": "Episode", "Path": "/nope/e.mkv", "SeriesId": "SER1", "ParentIndexNumber": 1, "IndexNumber": 3}


def test_match_order(matcher):
    assert matcher.playable({"Type": "Movie", "Path": "/media/filme/A/A.mkv"}).item_id == 10
    assert matcher.playable({"Type": "Movie", "Path": "/woanders/A.mkv"}).item_id == 10
    assert matcher.playable({"Type": "Movie", "Path": "/x/dup.mkv"}).item_id is None
    assert matcher.playable({"Type": "Movie", "Path": "/x/n.mkv", "ProviderIds": {"Tmdb": "603"}}).item_id == 30
    assert matcher.playable(EP).item_id == 22
    missing = matcher.playable({**EP, "IndexNumber": 9})
    assert missing.item_id is None and "S01E09" in missing.how


def test_like_targets(matcher):
    assert matcher.like_target({"Type": "Season", "SeriesId": "ser1", "IndexNumber": 1}) == (200, 7, None)
    assert matcher.like_target({"Type": "Series", "ProviderIds": {"Tvdb": "81189"}}) == (200, None, None)
    assert matcher.like_target(EP) == (200, None, 22)
    assert isinstance(matcher.like_target({"Type": "BoxSet"}), str)
