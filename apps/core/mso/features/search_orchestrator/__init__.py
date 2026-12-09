"""Intelligent Search Orchestrator, spoor S6 (``INDEXER_ENGINE_ARCHITECTURE.md`` §7).

Kiest per zoekvraag en zoekprofiel welke indexers worden bevraagd (S5-scores per doelgroep), bewaakt het zoekbudget,
de gelijktijdigheid en het quotum, ontdubbelt en koppelt resultaten op id, en weigert kringen. De indexers zelf
lopen via het adaptercontract van S1 (stroomonderbreker, limiter, time-outs).

Bouwsteen van golf 1: de bestaande zoekdienst en de Recovery Engine roepen dit pakket nog niet aan (aansluiting is
golf 2, één schrijver). MediaGuard houdt altijd de eindbeslissing over mediakwaliteit; dit pakket verstuurt en
importeert niets.
"""
