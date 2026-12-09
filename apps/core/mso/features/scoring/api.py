"""Leesroutes van de scoring: ranglijst per doelgroep, uitleg per indexer, proefstanden en de definities."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from mso.auth import Principal, require
from mso.features.scoring import dimensions as D
from mso.features.scoring import engine
from mso.features.scoring import settings as S

# Buiten de OpenAPI-export: het gedeelde exportbestand valt buiten spoor S5 en wordt in golf 2 opnieuw gegenereerd.
router = APIRouter(prefix="/api/v1/scoring", tags=["scoring"], include_in_schema=False)


def _category(result: dict[str, Any], category: str) -> str:
    if category not in result["categories"]:
        raise HTTPException(422, detail=f"Onbekende doelgroep '{category}'")
    return category


def _brief(item: dict[str, Any], category: str) -> dict[str, Any]:
    sc = item["scores"][category]
    return {**{k: item[k] for k in ("source_id", "label", "kind", "enabled", "pinned")},
            "trial_status": item["trial"]["status"],
            **{k: sc[k] for k in ("score", "lower", "estimate", "basis", "verdict", "measured_dimensions",
                                  "summary")}}


@router.get("")
def ranking(category: str = D.TOTAL, _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    result = engine.compute()
    category = _category(result, category)
    return {"category": category, "categories": result["categories"], "window_days": result["window_days"],
            "items": [_brief(i, category) for i in engine.ranked(result, category)]}


@router.get("/dimensions")
def definitions(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    cfg = S.load()
    return {"dimensions": [{"key": d.key, "label": d.label, "kind": d.kind, "counted": d.counted,
                            "source_wide": d.source_wide, "weight": cfg["weights"][d.key]} for d in D.DIMENSIONS],
            "categories": D.categories(engine.languages(cfg)), "min_samples": D.MIN_SAMPLES}


@router.get("/trials")
def trials(_: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    result = engine.compute()
    return {"budget": result["trial_budget"],
            "items": [{"source_id": i["source_id"], "label": i["label"], **i["trial"]} for i in result["items"]]}


@router.get("/sources/{source_id:path}")
def source(source_id: str, category: str = D.TOTAL, _: Principal = Depends(require("viewer"))) -> dict[str, Any]:
    result = engine.compute()
    category = _category(result, category)
    item = next((i for i in result["items"] if i["source_id"] == source_id), None)
    if item is None:
        raise HTTPException(404, detail="Indexer niet gevonden")
    return {**_brief(item, category), "category": category, "window_days": result["window_days"],
            "history_window_days": result["history_window_days"], "trial": item["trial"],
            "explanation": item["scores"][category],
            "per_category": {c: {k: sc[k] for k in ("score", "lower", "estimate", "verdict", "measured_dimensions")}
                             for c, sc in item["scores"].items()}}
