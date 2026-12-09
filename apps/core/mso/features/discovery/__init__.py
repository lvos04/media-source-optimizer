"""Ontdekking en beheer van gratis indexers (architectuur §5, spoor S4).

MSO ontdekt alleen binnen vertrouwde catalogi: geen zoekmachine, geen crawlen, geen CAPTCHA-oplossing, geen
omzeiling van toegangscontrole en geen registratie van accounts namens de eigenaar. Wat een mens moet doen (account,
sleutel, betaling, voorwaarden) komt als inbox-item in ``discovery_inbox``; de aansluiting op "Wacht op jou" is golf 2.
"""

from mso.features.discovery import settings as settings
