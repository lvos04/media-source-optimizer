"""Rekenkern van de Free-first Cost Optimizer (§13): de tien metrieken, de onzekerheidsmarge, het oordeel en de
besparing. Zuivere functies: geen database, geen netwerk."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from mso.features.indexer_costs import engine

TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)
PAID, PAID2, FREE = "direct:betaald", "direct:betaald2", "direct:gratis"


def bron(sid: str, cents: int | None = None, period: str = "maand", kind: str = "nzb_indexer",
         **kw: Any) -> dict[str, Any]:
    return {"id": sid, "label": sid.split(":")[1], "kind": kind, "private": False, "enabled": True,
            "amount_cents": cents, "billing_period": period if cents is not None else None, **kw}


def dl(sid: str, n: int, *, status: str = "success", also: list[str] | None = None, title: str = "Film.2023.1080p",
       cat: str = "movies", gb: float = 1.0, days: int = 20, key: str | None = None) -> list[dict[str, Any]]:
    """``n`` uitkomsten gespreid over ``days`` dagen. ``also=None``: andere bronnen niet vastgelegd."""
    return [{"source_id": sid, "status": status, "release_key": key and f"{key}{i}", "title": title,
             "media_category": cat, "size_bytes": int(gb * engine.GB), "downloaded_bytes": None,
             "meta": {} if also is None else {"also_from": also},
             "ts": NOW - timedelta(days=(i * (days - 1) // max(n - 1, 1)))} for i in range(n)]


def meet(sources: list[dict[str, Any]], rows: list[dict[str, Any]], sims: dict[str, Any] | None = None,
         **kw: Any) -> dict[str, dict[str, Any]]:
    items = engine.analyse(sources, rows, sims, period_days=30, min_sample=10, today=TODAY, **kw)
    return {m["source_id"]: m for m in items}


BRONNEN = [bron(PAID, 600), bron(FREE, 0)]


def test_tien_metrieken_uit_gemeten_downloads() -> None:
    rows = (dl(PAID, 12, also=[FREE], gb=2.0)                       # overlap met de gratis bron
            + dl(PAID, 6, also=[], gb=2.0)                           # aantoonbaar alleen hier
            + dl(PAID, 2, gb=2.0)                                    # andere bronnen niet vastgelegd
            + dl(PAID, 5, status="failed")
            + dl(FREE, 20, also=[]))
    m = meet(BRONNEN, rows)[PAID]
    assert (m["downloads"], m["successful_downloads"], m["sample_days"]) == (25, 20, 20)
    assert m["success_rate"] == 0.8
    assert (m["unique_downloads"], m["unique_downloads_max"], m["unique_share"]) == (6, 8, 0.3)
    assert m["overlap_ratio"] == 0.6
    assert m["overlapping_free"] == [{"source_id": FREE, "label": "gratis", "downloads": 12}]
    assert m["overlapping_paid"] == []
    assert m["cost_per_download"] == 0.3 and m["cost_per_unique_download"] == 1.0     # € 6 over 30 dagen
    assert m["gb"] == 40.0 and m["cost_per_gb"] == 0.15
    impact = m["hypothetical_disable_impact"]
    assert impact["non_destructive"] is True
    assert impact["per_category"]["totaal"] == {"downloads": 20, "absorbed": 12, "lost_min": 6, "lost_max": 8,
                                                "lost_share_min": 0.3, "lost_share_max": 0.4}
    assert impact["absorbed_by"] == [{"source_id": FREE, "label": "gratis", "paid": "gratis", "downloads": 12}]
    assert (impact["absorbed_by_free"], impact["absorbed_only_by_paid"]) == (12, 0)
    assert m["uncertainty"]["unknown_downloads"] == 2 and m["data_status"] == "voldoende"
    assert "_absorbed_by" not in engine.public(m)


def test_bijdrage_4k_anime_en_oudere_media_per_categorie() -> None:
    rows = (dl(PAID, 4, also=[], title="Film.2024.2160p.UHD") + dl(PAID, 3, also=[FREE], cat="tv-anime")
            + dl(PAID, 5, also=[], title="Oude.Film.1987.720p") + dl(PAID, 8, also=[FREE])
            + dl(FREE, 4, also=[], title="Andere.Film.2024.2160p") + dl(FREE, 16, also=[]))
    m = meet(BRONNEN, rows)[PAID]
    assert m["contribution_4k"] == {"downloads": 4, "unique_downloads": 4, "unique_downloads_max": 4,
                                    "share_of_all": 0.5}
    assert m["contribution_anime"]["downloads"] == 3 and m["contribution_anime"]["unique_downloads"] == 0
    assert m["contribution_anime"]["share_of_all"] == 1.0
    assert m["contribution_rare"]["unique_downloads"] == 5
    per = m["hypothetical_disable_impact"]["per_category"]
    assert per["4k"]["lost_min"] == 4 and per["anime"]["absorbed"] == 3 and per["zeldzaam"]["lost_share_min"] == 1.0


def test_overlap_via_dezelfde_release_bij_een_andere_bron() -> None:
    rows = dl(PAID, 15, key="nzb-") + dl(FREE, 15, key="nzb-", status="failed") + dl(FREE, 5, also=[])
    m = meet(BRONNEN, rows)[PAID]
    assert m["overlap_ratio"] == 1.0 and m["unique_downloads_max"] == 0


def test_uitgeschakelde_bron_vangt_niets_op() -> None:
    rows = dl(PAID, 15, also=[FREE])
    m = meet([bron(PAID, 600), bron(FREE, 0, enabled=False)], rows)[PAID]
    assert m["unique_downloads"] == 15 and m["overlap_ratio"] == 0.0


def test_te_weinig_meetgegevens_geeft_geen_oordeel_en_hoge_onzekerheid() -> None:
    weinig = meet(BRONNEN, dl(PAID, 4, also=[FREE]))[PAID]
    kort = meet(BRONNEN, dl(PAID, 40, also=[FREE], days=5))[PAID]
    leeg = meet(BRONNEN, [])[PAID]
    for m in (weinig, kort, leeg):
        assert m["data_status"] == m["verdict"] == "onvoldoende_meetgegevens"
        assert m["uncertainty"]["level"] == "hoog" and m["sufficient"] is False
    # niets gemeten is niets berekend: geen verzonnen nul of schatting
    assert leeg["success_rate"] is None and leeg["cost_per_download"] is None and leeg["unique_share"] is None
    assert leeg["cost_per_gb"] is None and leeg["contribution_4k"]["share_of_all"] is None
    assert engine.savings([weinig, kort, leeg])["expected_monthly_eur"] == 0.0


def test_veel_onbekend_geeft_middelhoge_onzekerheid() -> None:
    m = meet(BRONNEN, dl(PAID, 10, also=[FREE]) + dl(PAID, 10))[PAID]
    assert m["uncertainty"]["level"] == "middel" and m["uncertainty"]["unknown_share"] == 0.5


def test_overbodig_alleen_na_gestopte_simulatie_zonder_verlies() -> None:
    rows = dl(PAID, 30, also=[FREE]) + dl(FREE, 30, also=[])
    assert meet(BRONNEN, rows)[PAID]["verdict"] == "simulatie_nodig"
    assert meet(BRONNEN, rows, {PAID: {"status": "loopt", "result": None}})[PAID]["verdict"] == "simulatie_loopt"
    for conclusie in ("onvoldoende_meetgegevens", None):
        sim = {PAID: {"status": "gestopt", "result": conclusie and {"conclusion": conclusie}}}
        assert meet(BRONNEN, rows, sim)[PAID]["verdict"] == "simulatie_nodig"
    sim = {PAID: {"status": "gestopt", "result": {"conclusion": "geen_aantoonbaar_verlies", "days_run": 30}}}
    m = meet(BRONNEN, rows, sim)[PAID]
    assert m["verdict"] == "mogelijk_overbodig"
    assert any("nooit een abonnement op" in zin for zin in m["explanation"])
    # een simulatie die verlies aantoonde beschermt de bron
    sim = {PAID: {"status": "gestopt", "result": {"conclusion": "verlies_aangetoond"}}}
    assert meet(BRONNEN, rows, sim)[PAID]["verdict"] == "aantoonbare_unieke_waarde"


def test_unieke_4k_of_anime_beschermt_betaalde_indexer_ook_na_simulatie() -> None:
    sim = {PAID: {"status": "gestopt", "result": {"conclusion": "geen_aantoonbaar_verlies", "days_run": 30}}}
    for extra in (dl(PAID, 1, also=[], title="Film.2024.2160p"), dl(PAID, 1, also=[], cat="movies-anime"),
                  dl(PAID, 1, also=[], title="Klassieker.1961.1080p")):
        m = meet(BRONNEN, dl(PAID, 60, also=[FREE]) + extra, sim)[PAID]
        assert m["unique_share"] < engine.UNIQUE_SHARE_PROTECTS       # het aandeel alleen zou niet beschermen
        assert m["verdict"] == "aantoonbare_unieke_waarde"
        assert engine.savings([m])["max_monthly_eur"] == 0.0
    m = meet(BRONNEN, dl(PAID, 20, also=[FREE]) + dl(PAID, 5, also=[]), sim)[PAID]     # 20% uniek, geen 4K/anime
    assert m["verdict"] == "aantoonbare_unieke_waarde"


def test_gratis_bron_met_aanvullende_dekking() -> None:
    by = meet(BRONNEN + [bron("direct:stil", 0)],
              dl(PAID, 20, also=[FREE]) + dl(FREE, 20, also=[PAID]) + dl("direct:stil", 20, also=[FREE]))
    assert by[FREE]["verdict"] == "gratis_aanvullende_dekking" and by[FREE]["covers_paid_downloads"] == 20
    assert by["direct:stil"]["verdict"] == "gratis_zonder_aantoonbare_bijdrage"
    assert by[FREE]["cost_per_download"] == 0.0


def test_evaluatie_van_een_simulatie() -> None:
    def uitkomst(rows: list[dict[str, Any]]) -> str:
        return engine.evaluate_simulation(meet(BRONNEN, rows)[PAID], 20)["conclusion"]

    assert uitkomst(dl(PAID, 30, also=[FREE])) == "geen_aantoonbaar_verlies"
    assert uitkomst(dl(PAID, 29, also=[FREE]) + dl(PAID, 1, also=[])) == "verlies_aangetoond"
    assert uitkomst(dl(PAID, 5, also=[FREE])) == "onvoldoende_meetgegevens"
    assert uitkomst(dl(PAID, 15, also=[FREE]) + dl(PAID, 15)) == "onvoldoende_meetgegevens"   # te veel onbekend
    res = engine.evaluate_simulation(meet(BRONNEN, dl(PAID, 30, also=[FREE]))[PAID], 20)
    assert res["cancelled_anything"] is False and res["days_run"] == 20 and res["impact"]["non_destructive"]


def test_besparing_met_onzekerheidsmarge() -> None:
    zonder = {"status": "gestopt", "result": {"conclusion": "geen_aantoonbaar_verlies", "days_run": 30}}
    bronnen = [bron(PAID, 600), bron(PAID2, 12000, "jaar"), bron("direct:derde", 300), bron(FREE, 0)]
    rows = (dl(PAID, 30, also=[FREE]) + dl(PAID2, 28, also=[FREE]) + dl(PAID2, 2)
            + dl("direct:derde", 30, also=[FREE], days=16) + dl(FREE, 30, also=[]))
    items = list(meet(bronnen, rows, {PAID: zonder, PAID2: zonder}).values())
    s = engine.savings(items)
    # minimum: alleen PAID (alles vastgelegd); verwacht: + PAID2 (€ 120/jaar = € 10/maand); maximum: + nog te simuleren
    assert (s["min_monthly_eur"], s["expected_monthly_eur"], s["max_monthly_eur"]) == (6.0, 16.0, 19.0)
    assert (s["min_yearly_eur"], s["expected_yearly_eur"], s["max_yearly_eur"]) == (72.0, 192.0, 228.0)
    assert s["confidence_level"] == "middel" and s["sample_days"] == 20
    assert s["sources_expected"] == [PAID, PAID2] and "direct:derde" in s["sources_max"]

    alleen = engine.savings(list(meet(BRONNEN, dl(PAID, 30, also=[FREE]), {PAID: zonder}).values()))
    assert alleen["confidence_level"] == "hoog" and alleen["min_monthly_eur"] == alleen["max_monthly_eur"] == 6.0
    niets = engine.savings(list(meet(BRONNEN, []).values()))
    assert niets["confidence_level"] == "onbekend" and niets["max_monthly_eur"] == 0.0 and niets["sample_days"] == 0
    kandidaat = engine.savings(list(meet(BRONNEN, dl(PAID, 30, also=[FREE])).values()))
    assert (kandidaat["confidence_level"], kandidaat["expected_monthly_eur"], kandidaat["max_monthly_eur"]) == (
        "laag", 0.0, 6.0)


def test_twee_betaalde_bronnen_die_op_elkaar_leunen_tellen_niet_dubbel() -> None:
    zonder = {"status": "gestopt", "result": {"conclusion": "geen_aantoonbaar_verlies", "days_run": 30}}
    bronnen = [bron(PAID, 600), bron(PAID2, 400)]
    rows = dl(PAID, 30, also=[PAID2]) + dl(PAID2, 30, also=[PAID])
    by = meet(bronnen, rows, {PAID: zonder, PAID2: zonder})
    assert by[PAID]["overlapping_paid"][0]["source_id"] == PAID2
    assert by[PAID]["hypothetical_disable_impact"]["absorbed_only_by_paid"] == 30
    s = engine.savings(list(by.values()))
    assert s["expected_monthly_eur"] == 0.0 and s["max_monthly_eur"] == 10.0
    assert len(s["notices"]) == 2 and "niet tegelijk" in s["notices"][0]


def test_prijs_onbekend_is_niet_gratis_en_indexer_los_van_provider() -> None:
    assert engine.price(bron(PAID)) == ("onbekend", None, "prijs niet ingevuld")
    assert engine.price(bron(PAID, 0)) == ("gratis", 0, "indexerkosten")
    assert engine.price(bron(PAID, 6000, "jaar")) == ("betaald", 500, "indexerkosten")
    assert engine.price(bron("direct:open", kind="torrent_indexer"))[0] == "gratis"
    assert engine.price(bron("direct:prive", kind="torrent_indexer", private=True))[0] == "onbekend"
    # een eerder bij Kosten ingevuld bedrag telt, een automatisch geïmporteerde regel zonder prijs niet
    svc = {"svc_billing": "yearly", "svc_cents": 2400, "svc_currency": "EUR", "svc_missing": False}
    assert engine.price(bron(PAID, **svc)) == ("betaald", 200, "kosten")
    assert engine.price(bron(PAID, **{**svc, "svc_missing": True}))[0] == "onbekend"
    assert engine.price(bron(PAID, **{**svc, "svc_currency": "USD"}))[0] == "onbekend"

    m = meet([bron(PAID)], dl(PAID, 30, also=[]))[PAID]
    assert m["cost_per_download"] is None and m["monthly_eur"] is None and m["cost_kind"] == "indexer"
    assert any("prijs is niet ingevuld" in zin for zin in m["explanation"])
    # downloads van een Usenet-provider of onbekende bron tellen niet als indexerbijdrage
    by = meet(BRONNEN, dl(PAID, 20, also=["provider:x"]) + dl("provider:x", 20, also=[]))
    assert set(by) == {PAID, FREE} and by[PAID]["unique_downloads"] == 20
    assert "gratis toegang tot een betaalde Usenet-provider" in engine.PROVIDER_NOTE
