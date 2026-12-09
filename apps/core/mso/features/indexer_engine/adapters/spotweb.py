"""Spotweb-adapter: de Newznab-compatibele API van Spotweb (alleen Usenet) op ``/index.php?page=newznabapi``,
met de eigen categorienamen en de eigen foutbeelden: een webpagina in plaats van de API (pad fout of API uit)
en een inlogpagina (sleutel of account fout)."""

from __future__ import annotations

from typing import Any

from mso.domain.release import NormalizedRelease
from mso.features.indexer_engine.adapters.common import CATEGORY_NAMES
from mso.features.indexer_engine.adapters.newznab import NewznabAdapter
from mso.features.indexer_engine.contract import RawPage
from mso.features.indexer_engine.errors import EngineError

# Hoofd- en subcategorieën zoals Spotweb ze noemt. "beeld" alleen is film óf serie en blijft dus 8000.
SPOTWEB_CATEGORIES = {"geluid": 3000, "sound": 3000, "applications": 4000,
                      "beeld/film": 2000, "beeld/serie": 5000, "beeld/series": 5000, "beeld/boek": 7000,
                      "beeld/erotiek": 6000, "beeld/anime": 5070}


class SpotwebAdapter(NewznabAdapter):
    name = "spotweb"
    origin = "spotweb"
    default_api_path = "/index.php?page=newznabapi"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.category_map = {k: v for k, v in SPOTWEB_CATEGORIES.items() if k not in CATEGORY_NAMES} \
            | self.category_map

    def _root(self, raw: RawPage) -> Any:
        head = raw.body[:2048].lstrip().lower()
        if raw.content_type == "text/html" or head.startswith((b"<!doctype html", b"<html")):
            login = b"loginform" in head or b'type="password"' in head or b"page=login" in head
            raise EngineError("auth_error" if login else "error",
                              "Spotweb vraagt om in te loggen; controleer de sleutel en de rechten van het account"
                              if login else "Spotweb gaf een webpagina in plaats van de API; controleer het API-pad")
        return super()._root(raw)

    def parse(self, raw: RawPage) -> list[NormalizedRelease]:
        out = super().parse(raw)
        for release in out:                          # de guid van een spot is het message-id van het bericht
            guid = release.guid.strip("<>")
            if "@" in guid and "/" not in guid and " " not in guid:
                release.message_id = guid
        return out
