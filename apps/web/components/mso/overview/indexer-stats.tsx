"use client";

import {
  Activity, ArrowRightLeft, Bot, Coins, Gauge, Layers, Lock, PiggyBank, Radar, ShieldCheck, Sparkles, TriangleAlert, Wand2, type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import { KpiCard } from "@/components/mg/domain";
import { InklapbareSectie } from "@/components/mso/inklapbaar";
import { useResource } from "@/lib/api/hooks";
import { indexerStats, type DiscoveryCosts, type DiscoveryStatus, type IndexerAutopilot, type IndexerCosts } from "@/lib/api/indexerbeheer";
import type { MgStatus } from "@/lib/api/recovery";
import type { IndexerList } from "@/lib/api/search";
import { useI18n } from "@/lib/i18n";

/**
 * Live indexercijfers op het Overzicht. Elke tegel komt uit een echt antwoord van de kern; ontbreekt de bron of het
 * veld, dan staat er "Onbekend" met "Nog niet gemeten" en nooit een ingevuld getal.
 */
export function IndexerStatsSectie({ className }: { className?: string }) {
  const { t, num, pct, money } = useI18n();
  const indexers = useResource<IndexerList>("/indexers", undefined, 60_000);
  const discovery = useResource<DiscoveryStatus>("/discovery/status", undefined, 60_000);
  const costs = useResource<DiscoveryCosts>("/discovery/costs", undefined, 300_000);
  const autopilot = useResource<IndexerAutopilot>("/indexer-autopilot", undefined, 60_000);
  const indexerCosts = useResource<IndexerCosts>("/indexer-costs", undefined, 300_000);
  const mg = useResource<MgStatus>("/mediaguard/status", undefined, 60_000);
  const s = indexerStats({ indexers: indexers.data?.items, discovery: discovery.data, costs: costs.data, autopilot: autopilot.data, indexerCosts: indexerCosts.data });
  const nog = t("ib.nogNietGemeten");
  const tegel = (key: string, label: string, icon: LucideIcon, waarde: ReactNode | null, loading: boolean, meta?: ReactNode) => (
    <div data-testid={`stat-${key}`} style={{ display: "contents" }}>
      <KpiCard label={label} icon={icon} loading={loading} value={waarde} unavailable={waarde === null} reason={nog} meta={meta} />
    </div>
  );
  const getal = (v: number | null) => (v === null ? null : num(v));
  const prowlarr = indexers.data ? (indexers.data.prowlarr_configured ? t("ib.stat.prowlarrNog") : t("ib.stat.prowlarrGeen")) : null;
  return (
    <InklapbareSectie className={className} id="overzicht.indexers" icon={Layers} defaultOpen title={t("ib.stat.titel")} sub={t("ib.stat.sub")}>
      <section className="kpi-grid p-4" aria-label={t("ib.stat.titel")}>
        {tegel("actief", t("ib.stat.actief"), Activity, getal(s.actief), indexers.loading)}
        {tegel("beheerd", t("ib.stat.beheerd"), Bot, getal(s.beheerd), autopilot.loading)}
        {tegel("gratis", t("ib.stat.gratis"), Sparkles, getal(s.gratis), costs.loading, s.prijsOnbekend ? t("ib.stat.prijsOnbekend", { n: num(s.prijsOnbekend) }) : undefined)}
        {tegel("betaald", t("ib.stat.betaald"), Coins, getal(s.betaald), costs.loading, t("ib.stat.betaaldMeta"))}
        {tegel("problemen", t("ib.stat.problemen"), TriangleAlert, getal(s.problemen), indexers.loading || discovery.loading)}
        {tegel("nieuw", t("ib.stat.nieuw"), Radar, getal(s.nieuw), discovery.loading)}
        {tegel("zoeksucces", t("ib.stat.zoeksucces"), Gauge, s.zoeksucces === null ? null : pct(s.zoeksucces * 100), indexers.loading && autopilot.loading,
          s.zoekBasis ? t("ib.stat.zoekBasis", { n: num(s.zoekBasis) }) : undefined)}
        {tegel("dekking", t("ib.stat.dekking"), Layers, s.dekking === null ? null : pct(s.dekking * 100), autopilot.loading)}
        {tegel("besparing", t("ib.stat.besparing"), PiggyBank, s.besparing ? `${money(s.besparing.laag, s.besparing.valuta)} – ${money(s.besparing.hoog, s.besparing.valuta)}` : null,
          indexerCosts.loading, t("ib.stat.besparingMeta"))}
        {tegel("acties", t("ib.stat.acties"), Wand2, getal(s.acties), autopilot.loading)}
        {tegel("mediaguard", t("ib.stat.mediaguard"), ShieldCheck, mg.data ? t(`ib.mg.mode.${["connected", "degraded", "standalone"].includes(mg.data.mode) ? mg.data.mode as "connected" | "degraded" | "standalone" : "onbekend"}`) : null,
          mg.loading, mg.data?.reason || undefined)}
        {tegel("prowlarr", t("ib.stat.prowlarr"), indexers.data?.prowlarr_configured ? ArrowRightLeft : Lock, prowlarr, indexers.loading,
          s.prowlarrBronnen !== null && indexers.data?.prowlarr_configured ? t("ib.mg.prowlarrNog", { n: num(s.prowlarrBronnen) }) : undefined)}
      </section>
    </InklapbareSectie>
  );
}
