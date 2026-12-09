"""Autonoom indexeronderhoud en de inbox "Wacht op jou" (architectuur §12 en §5.5/§6, golf 2 spoor G2-2).

Eén cyclus beoordeelt elke indexer (tijdelijke storing of permanente uitval, quotum, score, onveilige resultaten),
legt elke beslissing met reden en terugdraai-momentopname vast en voert alleen uit wat de modus, de hoofdschakelaar,
de alleen-lezen stand en de noodrem toelaten. Een handmatige keuze per indexer (``manual_override``) gaat altijd voor.

Indeling: ``policy`` (zuiver beleid), ``engine`` (cyclus, uitvoeren, terugdraaien, inbox), ``store`` (geheugen of
PostgreSQL), ``ports`` (koppeling met registry, ontdekking S4, scoring S5 en definities S3), ``api`` (routes en taak).
"""

from mso.features.indexer_autopilot import settings as settings
