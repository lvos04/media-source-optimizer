"""Definities van indexers als gegevens (spoor S3): veilige Cardigann-subset, interpreter met budget en de
Update Manager (architectuur §4.3 en §9, dreigingsmodel §4.6 en §4.10).

Eigen ontwerp (clean-room, GPL-3.0): er is geen code of definitie uit Prowlarr of Jackett overgenomen. Elke
definitie die via de Update Manager binnenkomt, draagt een herkomst- en licentieregel (pariteit §5.3)."""

# De engine eerst: ``parser`` leest constanten uit ``indexer_engine``, en dat pakket meldt bij het laden de adapter
# ``definition`` aan, die op zijn beurt ``parser`` nodig heeft. Zonder deze regel geeft ``parser`` als eerste import
# een kringimport (audit N5, N12).
import mso.features.indexer_engine  # noqa: F401
