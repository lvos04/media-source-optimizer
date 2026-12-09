"""S5-2: krimp en Wilson-ondergrens (A §6.3). Bekende waarden en randgevallen n=0 en s=n."""

from __future__ import annotations

import pytest

from mso.features.scoring import intervals


def test_bekende_waarden() -> None:
    assert intervals.wilson_lower(0.5, 10) == pytest.approx(0.2692557, abs=1e-6)
    est, low = intervals.bounds(45, 50, 0.5)  # (45 + 5) / (50 + 10)
    assert est == pytest.approx(50 / 60)
    assert low == pytest.approx(0.7402050, abs=1e-6)


def test_geen_metingen_geeft_het_groepsgemiddelde() -> None:
    est, low = intervals.bounds(0, 0, 0.9)
    assert est == pytest.approx(0.9)
    assert 0 < low < est


def test_alles_gelukt_blijft_onder_een() -> None:
    est, low = intervals.bounds(20, 20, 0.5)
    assert est == pytest.approx(25 / 30)
    assert low < est < 1
    assert intervals.wilson_lower(1.0, 20) == pytest.approx(0.8808235, abs=1e-6)
    assert intervals.wilson_lower(0.0, 10) == 0.0
    assert intervals.wilson_lower(0.5, 0) == 0.0


def test_meer_metingen_bij_gelijke_verhouding_tillen_de_ondergrens() -> None:
    lows = [intervals.bounds(9 * k, 10 * k, 0.9)[1] for k in (1, 10, 100, 1000)]
    assert lows == sorted(lows) and lows[-1] < 0.9


@pytest.mark.parametrize("s,n,prior", [(-1, 5, 0.5), (6, 5, 0.5), (1, 5, 1.5), (1, -1, 0.5)])
def test_ongeldige_invoer_wordt_geweigerd(s: float, n: float, prior: float) -> None:
    with pytest.raises(ValueError):
        intervals.shrink(s, n, prior)
