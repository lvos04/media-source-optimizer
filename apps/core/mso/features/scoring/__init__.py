"""Multidimensionale scoring van indexers (INDEXER_ENGINE_ARCHITECTURE.md §6, spoor S5).

Zeventien meetdimensies per indexer, een score per doelgroep (films, series, anime, 4K, oud, nieuw, audiotalen,
overig) naast het totaal, Bayesiaanse krimp met Wilson-ondergrens, een gecontroleerde proefperiode en een
deterministische Nederlandse uitleg. Alleen gemeten waarden: een dimensie zonder waarnemingen telt niet mee en
krijgt nooit een verzonnen getal.

Bouwsteen van golf 1: leest bestaande tabellen en biedt ``measure.record`` voor latere schrijvers. De bestaande
zoekdienst gebruikt deze scores nog niet.
"""
