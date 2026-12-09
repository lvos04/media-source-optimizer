"""Free-first Cost Optimizer (§13, spoor G2-3): wat levert elke indexer aantoonbaar op en wat kost dat.

Eerlijkheidsregels:
- alleen werkelijk gemeten downloads en door de beheerder ingevulde bedragen; bij te weinig meetgegevens staat er
  ``onvoldoende_meetgegevens`` met een hoge onzekerheidsmarge, nooit een geschat getal;
- indexerkosten (het vinden van releases) en Usenet-providerkosten (het downloaden van artikelen) blijven gescheiden;
  een gratis indexer geeft nooit gratis toegang tot een betaalde Usenet-provider;
- "mogelijk overbodig" volgt alleen op een gestopte simulatie met voldoende meetgegevens en zonder aangetoond verlies;
- MSO zegt nooit een abonnement op en bevat daar geen koppeling voor: een simulatie is een meetvenster dat niets
  uitzet. Opzeggen doet de eigenaar zelf, buiten MSO.
"""
