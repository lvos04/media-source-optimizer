"""S5: meetlaag en leesroutes tegen de echte database: echte meetwaarden, doelgroepen, proef, vastzetten, rollen."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from mso import state
from mso.db import jsonb
from mso.domain import outcomes
from mso.features.scoring import engine, trial

A, B, NEW = "direct:alfa", "direct:beta", "direct:nieuw"
URL = "/api/v1/scoring"


def searches(db: Any, sid: str, **per_status: int) -> None:
    for status, count in per_status.items():
        db.execute("INSERT INTO observations(subject,metric,value,labels) SELECT %s::text,'search.ok',%s,%s "
                   "FROM generate_series(1,%s)", (sid, 1.0 if status == "ok" else 0.0, jsonb({"status": status}),
                                                  count))


def source(db: Any, sid: str, kind: str = "nzb_indexer", age_days: int = 0, **kw: Any) -> None:
    outcomes.upsert_source(sid, kind, sid.split(":")[1].capitalize(), "direct", **kw)
    db.execute("UPDATE sources SET created_at = now() - make_interval(days => %s) WHERE id=%s", (age_days, sid))


def download(sid: str, ref: str, status: str, reason: str | None = None, title: str = "Film.2023.1080p") -> None:
    outcomes.upsert_outcome({"protocol": "usenet", "client": "sabnzbd", "client_ref": ref, "title": title,
                             "media_category": "movies", "source_id": sid, "status": status,
                             "failure_reason": reason, "finished_at": datetime.now(UTC)})


def dims(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {d["key"]: d for d in body["explanation"]["dimensions"]}


def trials_started(days_ago: int = 60) -> None:
    state.set_state(engine.STATE_KEY, {"since": (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(),
                                       "decisions": {}})


def test_alleen_met_inlog(client: Any, viewer: Any) -> None:
    for path in ("", "/dimensions", "/trials", "/sources/direct:alfa"):
        assert client.get(URL + path).status_code in (401, 403)
    assert viewer.get(URL).json()["items"] == []
    body = viewer.get(URL + "/dimensions").json()
    assert len(body["dimensions"]) == 17 and "overig" in body["categories"] and "audio:nl" in body["categories"]


def test_echte_meetwaarden_in_score_en_uitleg(db: Any, viewer: Any) -> None:
    source(db, A)
    searches(db, A, ok=90, empty=6, error=3, auth_error=1, category_error=5)
    db.execute("INSERT INTO observations(subject,metric,value,labels) "
               "SELECT %s::text,'search.latency_ms',800,'{}'::jsonb FROM generate_series(1,10)", (A,))
    body = viewer.get(f"{URL}/sources/{A}").json()
    d = dims(body)
    assert len(d) == 17
    assert (d["uptime"]["successes"], d["uptime"]["n"]) == (96, 100)  # categoriefout telt niet tegen de bron
    assert d["uptime"]["sentence"].startswith("Uptime: 96 van 100 zoekvragen beantwoord (96 %)")
    assert (d["api_reliability"]["successes"], d["api_reliability"]["n"]) == (99, 105)
    assert (d["relevance"]["successes"], d["relevance"]["n"]) == (90, 96)
    assert (d["history"]["successes"], d["history"]["n"]) == (96, 100)
    assert d["latency"]["raw"] == 1.0 and "mediane responstijd 800 ms" in d["latency"]["sentence"]
    assert d["category_support"]["raw"] == 1.0
    for key in ("result_quality", "unique_results", "duplicates", "download_success", "api_quota", "cost"):
        assert d[key]["measured"] is False and d[key]["estimate"] is None  # geen verzonnen cijfers
    assert 0 < body["lower"] <= body["estimate"] <= 1 and body["score"] == body["lower"]
    assert body["trial"]["status"] == trial.ESTABLISHED
    assert "Alfa scoort" in body["summary"]
    # zoekmetingen zonder doelgroep tellen alleen in het totaal
    films = dims(viewer.get(f"{URL}/sources/{A}", params={"category": "films"}).json())
    assert films["uptime"]["measured"] is False and films["category_support"]["raw"] == 1.0
    assert films["history"]["n"] == 100  # eigenschap van de bron als geheel


def test_downloads_en_eigen_metingen_per_doelgroep(db: Any, viewer: Any) -> None:
    source(db, A, scopes=["normal"])
    for i in range(3):
        download(A, f"ok{i}", "success", title="Film.2023.2160p.UHD")
    download(A, "nep", "failed", "false_positive")
    download(A, "weg", "failed", "no_retention")
    engine.record(A, "result_quality", 8, 10, category="movies", tags=["4k", "audio:nl", "onzin"])
    engine.record(A, "duplicates", 9, 10, category="tv")
    with pytest.raises(ValueError):
        engine.record(A, "uptime", 1, 1)
    with pytest.raises(ValueError):
        engine.record(A, "duplicates", 3, 2)
    films = dims(viewer.get(f"{URL}/sources/{A}", params={"category": "films"}).json())
    assert (films["download_success"]["successes"], films["download_success"]["n"]) == (3, 5)
    assert (films["failed_downloads"]["successes"], films["file_availability"]["successes"]) == (4, 4)
    assert (films["suspicious"]["successes"], films["suspicious"]["n"]) == (4, 5)
    assert (films["result_quality"]["successes"], films["result_quality"]["n"]) == (8, 10)
    assert films["duplicates"]["measured"] is False
    uhd = dims(viewer.get(f"{URL}/sources/{A}", params={"category": "4k"}).json())
    assert (uhd["download_success"]["successes"], uhd["download_success"]["n"]) == (3, 3)
    assert uhd["result_quality"]["n"] == 10
    per = viewer.get(f"{URL}/sources/{A}").json()["per_category"]
    assert per["audio:nl"]["measured_dimensions"] >= 1 and per["series"]["measured_dimensions"] >= 1
    assert per["animefilms"]["score"] is None  # alleen een instellingsfeit, geen gemeten prestatie
    engine.record(A, "category_accuracy", 5, 5, category="movies-anime")
    per = viewer.get(f"{URL}/sources/{A}").json()["per_category"]
    assert per["animefilms"]["score"] < 0.05 < per["films"]["score"]  # bereik zonder anime drukt die doelgroep
    anime = dims(viewer.get(f"{URL}/sources/{A}", params={"category": "animefilms"}).json())
    assert anime["category_support"]["sentence"].endswith("ondersteunt deze categorie niet.")
    assert viewer.get(f"{URL}/sources/{A}", params={"category": "bestaat-niet"}).status_code == 422
    assert viewer.get(f"{URL}/sources/direct:onbekend").status_code == 404


def test_nieuwe_indexer_krijgt_geen_strafscore(db: Any, viewer: Any) -> None:
    trials_started()
    source(db, A, age_days=200)
    searches(db, A, ok=40, error=60)
    source(db, NEW)
    by = {i["source_id"]: i for i in viewer.get(URL).json()["items"]}
    assert by[NEW]["score"] is None and by[NEW]["verdict"] == "onvoldoende gegevens"
    assert by[NEW]["trial_status"] == trial.TRIAL and "telt niet als een lage score" in by[NEW]["summary"]
    searches(db, NEW, ok=3)
    body = viewer.get(f"{URL}/sources/{NEW}").json()
    assert body["basis"] == "schatting" and body["score"] == body["estimate"] > body["lower"]
    assert "Gebrek aan historie verlaagt de score niet" in body["trial"]["reason"]
    assert dims(body)["uptime"]["sufficient"] is False
    trials = {i["source_id"]: i for i in viewer.get(URL + "/trials").json()["items"]}
    assert trials[NEW]["status"] == trial.TRIAL and trials[NEW]["searches"] == 3
    assert viewer.get(URL + "/trials").json()["budget"] == {"traffic_pct": 10, "max_per_day": 50}


def test_proefbesluit_wordt_een_keer_vastgelegd(db: Any, viewer: Any) -> None:
    assert engine.decide_trials() == {"decided": {}}  # eerste ronde: bestaande bronnen krijgen geen proef
    trials_started()
    source(db, A, age_days=30)
    searches(db, A, ok=70, empty=10)
    source(db, B, age_days=30)
    searches(db, B, ok=10, error=70)
    source(db, NEW, age_days=20)
    searches(db, NEW, ok=5, error=75)
    assert engine.decide_trials() == {"decided": {A: trial.PROMOTED, B: trial.REJECTED}}
    by = {i["source_id"]: i for i in viewer.get(URL + "/trials").json()["items"]}
    assert by[NEW]["status"] == trial.EXTENDED and "uptime" in by[B]["reason"]
    searches(db, A, error=500)  # later slechter: het besluit blijft staan, de score zakt wel
    assert engine.decide_trials() == {"decided": {}}
    after = viewer.get(f"{URL}/sources/{A}").json()
    assert after["trial"]["status"] == trial.PROMOTED and after["basis"] == "ondergrens"
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action='scoring.trial_decided'") == 2


def test_vastgezette_indexer_staat_bovenaan(db: Any, viewer: Any) -> None:
    source(db, A)
    searches(db, A, ok=100)
    source(db, B)
    searches(db, B, ok=20, error=80)
    assert [i["source_id"] for i in viewer.get(URL).json()["items"]] == [A, B]
    db.execute("INSERT INTO settings(key,value) VALUES ('scoring.pinned_sources', %s)", (jsonb([B]),))
    items = viewer.get(URL).json()["items"]
    assert [(i["source_id"], i["pinned"]) for i in items] == [(B, True), (A, False)]
    assert items[0]["score"] < items[1]["score"]  # de score zelf verandert niet door vastzetten


def test_kosten_quotum_gezondheid_en_uursamenvatting(db: Any, viewer: Any) -> None:
    source(db, A, kind="torrent_indexer", private=False)
    source(db, B)
    db.execute("INSERT INTO direct_indexers(slug,kind,label,url,daily_quota) VALUES ('beta','newznab','Beta',"
               "'http://indexer.invalid',200)")
    db.execute("INSERT INTO indexer_usage(source_id,queries) VALUES (%s,50)", (B,))
    db.execute("INSERT INTO services(source_id,kind,label,billing,amount_cents) VALUES (%s,'nzb_indexer','Beta',"
               "'monthly',900)", (B,))
    for i in range(6):
        download(B, f"b{i}", "success")
    for ok in (1.0, 1.0, 1.0, 0.0):
        outcomes.observe(B, "health.ok", ok)
    outcomes.observe(B, "search.false_positive", 1.0, {"reason": "nep"})
    db.execute("INSERT INTO observations_hourly(hour,subject,metric,labels,n,n_values,sum) VALUES "
               "(now() - interval '40 days',%s,'search.ok',%s,20,20,20)", (B, jsonb({"status": "ok"})))
    a, b = (dims(viewer.get(f"{URL}/sources/{sid}").json()) for sid in (A, B))
    assert a["cost"]["sentence"] == "Kosten: gratis bron." and a["api_quota"]["measured"] is False
    assert b["api_quota"]["raw"] == 0.75 and "vandaag 50 van 200 zoekvragen gebruikt" in b["api_quota"]["sentence"]
    assert b["cost"]["detail"] == {"free": False, "monthly_cents": 900, "successes": 6, "per_success_cents": 70}
    assert "€ 9,00 per maand en 6 gelukte downloads" in b["cost"]["sentence"]
    assert (b["maintenance"]["successes"], b["maintenance"]["n"]) == (3, 4)
    assert (b["suspicious"]["successes"], b["suspicious"]["n"]) == (5, 6)
    assert b["history"]["n"] == 20 and b["uptime"]["measured"] is False  # ouder dan het korte venster
