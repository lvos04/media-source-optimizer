"""S6: koppelen op IMDb/TMDb/TVDb en overige id's, normalisatie van resultaten en ontdubbeling."""

from __future__ import annotations

import pytest
from test_search_orchestrator_support import Fake, rel

from mso.features.search_orchestrator import matching
from mso.features.search_orchestrator.models import SearchRequest

H1, H2 = "a" * 40, "b" * 40


def test_imdb_id_in_vaste_vorm() -> None:
    assert matching.imdb("tt123") == "tt0000123" and matching.imdb("0133093") == "tt0133093"
    assert matching.imdb("TT0133093") == "tt0133093" and matching.imdb("tt12345678") == "tt12345678"
    for bad in (None, "", "tt", "abc", "tt0", "tt12x"):
        assert matching.imdb(bad) is None


def test_ongeldig_id_is_een_fout_van_de_vrager() -> None:
    assert matching.clean_request(SearchRequest(imdb_id="133093", titles=(" A ", " "))).imdb_id == "tt0133093"
    assert matching.clean_request(SearchRequest(titles=(" A ", " "))).titles == ("A",)
    for bad in ({"imdb_id": "nope"}, {"tmdb_id": 0}, {"tvdb_id": -4}, {"anidb_id": True}, {"tvmaze_id": "12"}):
        with pytest.raises(ValueError):
            matching.clean_request(SearchRequest(**bad))  # type: ignore[arg-type]


def test_vraag_per_bron_id_als_de_bron_het_kan_anders_titel() -> None:
    req = SearchRequest(kind="movie", titles=("The Matrix",), year=1999, imdb_id="tt0133093", tmdb_id=603)
    q, basis = matching.query_for(req, Fake("direct:a", id_params=("imdbid",)).indexer)  # type: ignore[misc]
    assert (basis, q.kind, q.imdb_id, q.tmdb_id, q.q) == ("id", "movie", "tt0133093", None, "")
    q, basis = matching.query_for(req, Fake("direct:b").indexer)  # type: ignore[misc]
    assert (basis, q.kind, q.q, q.imdb_id) == ("titel_jaar", "movie", "The Matrix 1999", None)
    q, basis = matching.query_for(req, Fake("direct:c", id_params=("imdbid",), search_modes=("search",)).indexer)  # type: ignore[misc]
    assert (basis, q.kind, q.q) == ("titel_jaar", "search", "The Matrix 1999")
    tv = SearchRequest(kind="tvsearch", titles=("Serie",), season=2, episode=5, tvdb_id=77)
    q, basis = matching.query_for(tv, Fake("direct:d", id_params=("tvdbid",)).indexer)  # type: ignore[misc]
    assert (basis, q.tvdb_id, q.season, q.episode) == ("id", 77, 2, 5)
    q, basis = matching.query_for(tv, Fake("direct:e", search_modes=("search",)).indexer)  # type: ignore[misc]
    assert (basis, q.q, q.season) == ("titel", "Serie S02E05", None)
    assert matching.query_for(SearchRequest(kind="movie", imdb_id="tt0133093"), Fake("direct:f").indexer) is None


def test_resultaat_met_ander_id_wordt_verworpen() -> None:
    req = SearchRequest(kind="movie", titles=("The Matrix",), year=1999, imdb_id="tt0133093", tmdb_id=603,
                        tvdb_id=5, anidb_id=9, tvmaze_id=11)
    assert matching.verify(rel("The.Matrix.1999", imdb_id="tt0133093"), req, "titel_jaar") == (None, "id")
    assert matching.verify(rel("The.Matrix.1999", imdb_id="133093"), req, "titel") == (None, "id")
    for other in ({"imdb_id": "tt0234215"}, {"tmdb_id": 604}, {"tvdb_id": 6}, {"anidb_id": 10},
                  {"extra": {"tvmaze_id": 12}}):
        assert matching.verify(rel("The.Matrix.1999", **other), req, "id")[0] == "ander_id", other
    # een goed id weegt niet op tegen een ander, fout id
    assert matching.verify(rel("X", imdb_id="tt0133093", tmdb_id=1), req, "id")[0] == "ander_id"


def test_terugval_op_titel_rekent_titel_jaar_en_aflevering_na() -> None:
    film = SearchRequest(kind="movie", titles=("The Matrix", "De Matrix"), year=1999)
    ok = matching.normalise(rel("The.Matrix.1999.1080p.BluRay"), Fake("direct:a").indexer, film)
    assert ok is not None and matching.verify(ok, film, "titel_jaar") == (None, "titel_jaar")
    variant = matching.normalise(rel("De.Matrix.1999.1080p"), Fake("direct:a").indexer, film)
    assert variant is not None and matching.verify(variant, film, "titel_jaar")[0] is None
    wrong = matching.normalise(rel("The.Animatrix.2003.1080p"), Fake("direct:a").indexer, film)
    assert wrong is not None and matching.verify(wrong, film, "titel_jaar")[0] == "andere_titel"
    sequel = matching.normalise(rel("The.Matrix.Reloaded.2003.1080p"), Fake("direct:a").indexer, film)
    assert sequel is not None and matching.verify(sequel, film, "titel_jaar")[0] == "ander_jaar"
    # de bron zocht op id: een vertaalde titel is geen bezwaar
    assert matching.verify(rel("Matriks.1999"), film, "id") == (None, "id")
    tv = SearchRequest(kind="tvsearch", titles=("Serie",), season=2, episode=5)
    ep = matching.normalise(rel("Serie.S02E06.720p"), Fake("direct:a").indexer, tv)
    assert ep is not None and matching.verify(ep, tv, "id")[0] == "andere_aflevering"
    good = matching.normalise(rel("Serie.S02E05.720p"), Fake("direct:a").indexer, tv)
    assert good is not None and matching.verify(good, tv, "titel")[0] is None
    # vrije tekst uit de UI blijft aan de bron
    free = SearchRequest(kind="search", titles=("matrix 4k",))
    assert matching.verify(rel("The.Matrix.1999.2160p"), free, "titel")[0] is None


def test_normalisatie_zet_een_resultaat_in_vaste_vorm() -> None:
    ix = Fake("direct:t", protocol="torrent").indexer
    req = SearchRequest(kind="movie", titles=("Film",), media_category="movies")
    r = matching.normalise(rel("  Film.2020.1080p.WEB  ", "torrent", infohash_v1=H1.upper(), infohash_v2="kort",
                               imdb_id="55", size_bytes=-1), ix, req)
    assert r is not None
    assert (r.title, r.source_id, r.infohash_v1, r.infohash_v2) == ("Film.2020.1080p.WEB", "direct:t", H1, None)
    assert (r.imdb_id, r.size_bytes, r.media_category) == ("tt0000055", None, "movies")
    assert r.parsed.resolution == 1080 and r.parsed.year == 2020
    assert matching.normalise(rel("   "), ix, req) is None
    assert matching.normalise(rel("Film", "torrent", guid=""), ix, req) is None
    assert matching.normalise(rel("Film", "usenet"), ix, req) is None, "verkeerd protocol voor deze bron"


def _src(r, sid):  # type: ignore[no-untyped-def]
    r.source_id = sid
    return r


def test_ontdubbeling_op_release_infohash_en_titel_plus_grootte() -> None:
    items = [
        _src(rel("Film.2020.1080p", "torrent", infohash_v1=H1, seeders=5), "direct:a"),
        _src(rel("Film 2020 1080p andere naam", "torrent", infohash_v1=H1, seeders=50), "direct:b"),   # infohash
        _src(rel("Serie.S01E01", message_id="<abc@x>"), "direct:c"),
        _src(rel("Serie S01E01 repost", message_id="ABC@x"), "direct:d"),                            # release
        _src(rel("Docu.2019.720p", size_bytes=700, guid="g1"), "direct:c"),
        _src(rel("docu 2019 720p", size_bytes=700, guid="g2"), "direct:d"),                          # titel + grootte
        _src(rel("Docu.2019.720p", size_bytes=701, guid="g3"), "direct:e"),                          # andere grootte
        _src(rel("Docu.2019.720p", guid="g4"), "direct:e"),                                          # geen grootte
    ]
    out = matching.dedupe(items)
    assert [r.source_id for r in out] == ["direct:a", "direct:c", "direct:c", "direct:e", "direct:e"]
    assert out[0].extra["also_from"] == ["direct:b"] and out[0].seeders == 50
    assert out[1].extra["also_from"] == ["direct:d"] and out[2].extra["also_from"] == ["direct:d"]


def test_titel_plus_grootte_voegt_geen_verschillende_infohashes_samen() -> None:
    a = _src(rel("Film.2020.1080p", "torrent", infohash_v1=H1, size_bytes=900), "direct:a")
    b = _src(rel("Film.2020.1080p", "torrent", infohash_v1=H2, size_bytes=900), "direct:b")
    zonder = _src(rel("Film.2020.1080p", "torrent", size_bytes=900, guid="x"), "direct:c")
    out = matching.dedupe([a, b, zonder])
    assert len(out) == 2 and out[0].extra["also_from"] == ["direct:c"] and out[1].extra["also_from"] == []
    # zwak eerst, daarna sterk: de sterke identiteit hecht zich aan het bestaande resultaat
    z2 = _src(rel("Film.2020.1080p", "torrent", size_bytes=900, guid="y"), "direct:c")
    a2 = _src(rel("Film.2020.1080p", "torrent", infohash_v1=H1, size_bytes=900), "direct:a")
    a3 = _src(rel("Andere titel", "torrent", infohash_v1=H1), "direct:d")
    out = matching.dedupe([z2, a2, a3])
    assert len(out) == 1 and out[0].extra["also_from"] == ["direct:a", "direct:d"]
    # usenet en torrent met dezelfde titel en grootte zijn verschillende releases
    assert len(matching.dedupe([_src(rel("F", size_bytes=1, guid="u"), "direct:a"),
                                _src(rel("F", "torrent", size_bytes=1, guid="t"), "direct:b")])) == 2
