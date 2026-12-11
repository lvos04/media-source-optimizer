"""Koppelen op id (architectuur §7.4), normalisatie van resultaten en ontdubbeling. Zuiver: geen netwerk of database.

Volgorde per bron: zoeken op een id dat de bron ondersteunt → anders titel (+ jaar of seizoen/aflevering). Een
resultaat met een **ander** id dan gevraagd wordt verworpen; bij terugval op titel zakt de zekerheid.
IMDb, TMDb en TVDb gaan mee in de vraag aan de bron; AniDB en TVmaze kent het S1-zoekcontract niet als parameter en
worden daarom alleen gebruikt om resultaten te controleren.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace

from mso.domain.release import NormalizedRelease, ParsedTitle, parse_title
from mso.features.indexer_engine.contract import SearchQuery as EngineQuery
from mso.features.search_orchestrator.models import Indexer, SearchRequest

ID_PARAMS = {"imdbid": "imdb_id", "tmdbid": "tmdb_id", "tvdbid": "tvdb_id"}  # capability → veld in de vraag
NUMERIC_IDS = ("tmdb_id", "tvdb_id", "anidb_id", "tvmaze_id")
CONFIDENCE = {"id": 1.0, "titel_jaar": 0.8, "titel": 0.6}
_IMDB = re.compile(r"^(?:tt)?(\d{1,10})$", re.I)
_HEX = re.compile(r"^[0-9a-f]+$")


def imdb(value: object) -> str | None:
    """``tt`` + minstens zeven cijfers; iets anders is geen IMDb-id."""
    m = _IMDB.match(str(value).strip()) if value not in (None, "") else None
    return f"tt{int(m.group(1)):07d}" if m and int(m.group(1)) > 0 else None


def clean_request(req: SearchRequest) -> SearchRequest:
    """Ids in vaste vorm; een onleesbaar id is een fout van de vrager, geen stille titelzoekvraag."""
    if req.imdb_id is not None and imdb(req.imdb_id) is None:
        raise ValueError("ongeldig IMDb-id")
    for name in NUMERIC_IDS:
        value = getattr(req, name)
        if value is not None and (type(value) is not int or value <= 0):
            raise ValueError(f"ongeldig id: {name}")
    return replace(req, imdb_id=imdb(req.imdb_id), titles=tuple(t.strip() for t in req.titles if t.strip()))


def tokens(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", plain)


def query_for(req: SearchRequest, indexer: Indexer) -> tuple[EngineQuery, str] | None:
    """De vraag voor déze bron en de basis van de koppeling, of ``None`` als de bron de vraag niet kan dragen."""
    limit = min(req.limit, 100)
    episode = req.episode if req.episode is not None or req.season is not None else req.absolute_episode
    ids = {field: getattr(req, field) for cap, field in ID_PARAMS.items()
           if cap in indexer.id_params and getattr(req, field)}
    if ids and req.kind != "search" and req.kind in indexer.search_modes:
        return EngineQuery(kind=req.kind, categories=req.categories, season=req.season,  # type: ignore[arg-type]
                           episode=episode, limit=limit, **ids), "id"
    if not req.titles:
        return None
    q, basis = req.titles[0], "titel"
    if req.kind == "movie" and req.year:
        q, basis = f"{q} {req.year}", "titel_jaar"
    # een vorm die alleen op id zoekt (bijv. EZTV op IMDb-nummer) krijgt nooit een loze tekstvraag
    texts = indexer.search_modes if indexer.text_modes is None else indexer.text_modes
    if req.kind in texts:
        return EngineQuery(kind=req.kind, q=q, categories=req.categories, season=req.season,  # type: ignore[arg-type]
                           episode=episode, limit=limit), basis
    if "search" not in texts:
        return None
    if req.season is not None:
        q += f" S{req.season:02d}" + (f"E{req.episode:02d}" if req.episode is not None else "")
    return EngineQuery(kind="search", q=q, categories=req.categories, limit=limit), basis


def verify(r: NormalizedRelease, req: SearchRequest, basis: str) -> tuple[str | None, str]:
    """``(reden van verwerping of None, definitieve basis)``."""
    confirmed = False
    pairs = [(req.imdb_id, imdb(r.imdb_id)), (req.tmdb_id, r.tmdb_id), (req.tvdb_id, r.tvdb_id),
             (req.anidb_id, r.anidb_id), (req.tvmaze_id, r.extra.get("tvmaze_id"))]
    for wanted, got in pairs:
        if wanted and got:
            if wanted != got:
                return "ander_id", basis
            confirmed = True
    p = r.parsed
    if req.season is not None and p.season is not None and p.season != req.season:
        return "andere_aflevering", basis
    if req.episode is not None and p.episodes and req.episode not in p.episodes and not p.full_season:
        return "andere_aflevering", basis
    if confirmed or basis == "id":
        return None, "id"  # de bron zocht op id: een vertaalde of afwijkende titel is dan geen bezwaar
    if req.kind != "search":  # vrije tekst uit de UI blijft aan de bron; alleen film/serie wordt nagerekend
        have = set(tokens(r.title))
        if req.titles and not any(set(tokens(t)) <= have for t in req.titles):
            return "andere_titel", basis
        if req.kind == "movie" and req.year and p.year and abs(p.year - req.year) > 1:
            return "ander_jaar", basis
    return None, basis


def normalise(r: NormalizedRelease, indexer: Indexer, req: SearchRequest) -> NormalizedRelease | None:
    """Zet een resultaat in vaste vorm; ``None`` = onbruikbaar (geen titel of guid, of het verkeerde protocol)."""
    r.title = (r.title or "").strip()
    if not r.title or not r.guid or (r.protocol and r.protocol != indexer.protocol):
        return None
    r.protocol, r.source_id = indexer.protocol, indexer.source_id
    for name, length in (("infohash_v1", 40), ("infohash_v2", 64)):
        value = (getattr(r, name) or "").strip().lower()
        setattr(r, name, value if len(value) == length and _HEX.match(value) else None)
    r.imdb_id = imdb(r.imdb_id)
    if r.size_bytes is not None and r.size_bytes <= 0:
        r.size_bytes = None
    r.media_category = r.media_category or req.media_category
    if r.parsed == ParsedTitle():
        r.parsed = parse_title(r.title)
    return r


def identity(r: NormalizedRelease) -> tuple[str | None, str | None]:
    """``(protocolidentiteit, titel+grootte)``. De eerste is infohash, message-id of NZB-id; een guid telt niet,
    want die is per bron anders. De tweede bestaat alleen met een bekende grootte."""
    key = r.release_key
    strong = None if key.startswith("guid:") else key
    weak = f"{r.protocol}:{' '.join(tokens(r.title))}:{r.size_bytes}" if r.size_bytes else None
    return strong, weak


def dedupe(results: list[NormalizedRelease]) -> list[NormalizedRelease]:
    """Ontdubbel op release (message-id/NZB-id), infohash en als laatste titel + exacte grootte. De eerste (hoogst
    gerangschikte) blijft staan en onthoudt de andere bronnen. Titel + grootte voegt nooit twee resultaten samen
    die elk een eigen, verschillende protocolidentiteit hebben."""
    by_strong: dict[str, NormalizedRelease] = {}
    by_weak: dict[str, NormalizedRelease] = {}
    strong_of: dict[int, str | None] = {}
    out: list[NormalizedRelease] = []
    for r in results:
        strong, weak = identity(r)
        cur = by_strong.get(strong) if strong else None
        if cur is None and weak and (cand := by_weak.get(weak)) is not None \
                and not (strong and strong_of[id(cand)]):
            cur = cand
        if cur is None:
            r.extra.setdefault("also_from", [])
            out.append(r)
            strong_of[id(r)] = strong
            cur = r
        else:
            if r.source_id != cur.source_id and r.source_id not in cur.extra["also_from"]:
                cur.extra["also_from"].append(r.source_id)
            cur.seeders = max(cur.seeders or 0, r.seeders or 0) or cur.seeders
            cur.confidence = max(cur.confidence, r.confidence)
            strong_of[id(cur)] = strong_of[id(cur)] or strong
        if strong:
            by_strong.setdefault(strong, cur)
        if weak:
            by_weak.setdefault(weak, cur)
    return out
