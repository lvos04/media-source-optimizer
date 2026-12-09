"""Krimp naar het gemiddelde en Wilson-ondergrens (A §6.3). Gesloten rekenwerk, alleen standaardbibliotheek."""

from __future__ import annotations

from math import sqrt

Z = 1.645  # eenzijdig 95 %
PRIOR_WEIGHT = 10.0  # α₀ + β₀


def shrink(s: float, n: float, prior_mean: float, weight: float = PRIOR_WEIGHT) -> float:
    """Geschatte waarde ``(s + α₀) / (n + α₀ + β₀)`` met ``α₀ = prior_mean × weight``."""
    if n < 0 or s < 0 or s > n:
        raise ValueError("verwacht 0 <= s <= n")
    if not 0.0 <= prior_mean <= 1.0 or weight <= 0:
        raise ValueError("voorverdeling buiten bereik")
    return (s + prior_mean * weight) / (n + weight)


def wilson_lower(p: float, m: float, z: float = Z) -> float:
    """Ondergrens voor aandeel ``p`` bij ``m`` (pseudo)waarnemingen."""
    if m <= 0:
        return 0.0
    low = (p + z * z / (2 * m) - z * sqrt(p * (1 - p) / m + z * z / (4 * m * m))) / (1 + z * z / m)
    return min(1.0, max(0.0, low))


def bounds(s: float, n: float, prior_mean: float, weight: float = PRIOR_WEIGHT) -> tuple[float, float]:
    """(schatting, ondergrens) voor ``s`` successen uit ``n`` waarnemingen."""
    p = shrink(s, n, prior_mean, weight)
    return p, wilson_lower(p, n + weight)
