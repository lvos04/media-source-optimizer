"""Native Indexer Engine: adaptercontract, veilige ophaallaag, limiter, stroomonderbreker, gezondheid (S1) en de
adapters (S2, plus ``definition`` van S3).

Aangesloten in golf 2: bij het laden van dit pakket staan alle adapters in ``contract.ADAPTERS``; de zoekdienst
(``search/native.py``) en de gezondheidsroute kiezen daaruit per indexer (``health.bind``). Ontwerp:
``INDEXER_ENGINE_ARCHITECTURE.md`` §4, dreigingen: ``INDEXER_SECURITY_THREAT_MODEL.md``."""

from mso.features.indexer_engine import adapters
from mso.features.indexer_engine.adapters import definition  # noqa: F401 - meldt de adapter ``definition`` aan

adapters.register_all()
