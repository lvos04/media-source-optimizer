"use client";

import {
  Activity, ArrowRightLeft, Bot, Coins, Gauge, Layers, Lock, PiggyBank, Radar, ShieldCheck, Sparkles, TriangleAlert, Wand2, type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import { KpiCard } from "@/components/mg/domain";
import { InklapbareSectie } from "@/components/mso/inklapbaar";
import { useResource } from "@/lib/api/hooks";
import { indexerStats, type AutopilotStatus, type IndexerCostsOverview, type IndexerEngine } from "@/lib/api/indexerbeheer";
import { useI18n } from "@/lib/i18n";

/**
 * Live indexercijfers op het Overzicht. Elke tegel komt uit een echt antwoord van de kern; ontbreekt de bron of het
 * veld, dan staat er "Onbekend" met "Nog niet gemeten" en nooit een ingevuld getal.
 */
export function IndexerStatsSectie({ className }: { className?: string }) {
  const { t, num, pct, money } = useI18n();
  const overzicht = useResource<{ indexer_engine?: IndexerEngine }>("/overview", undefined, 60_000);
  const autopilot = useResource<AutopilotStatus>("/indexer-autopilot/status", undefined, 60_000);
  const indexerCosts = useResource<IndexerCostsOverview>("/indexer-costs/overview", undefined, 300_000);
  const engine = overzicht.data?.indexer_engine?.available ? overzicht.data.indexer_engine : null;
  const s = indexerStats({ engine, autopilot: autopilot.data, indexerCosts: indexerCosts.data });
  const nog = t("ib.nogNietGemeten");
  const tegel = (key: string, label: string, icon: LucideIcon, waarde: ReactNode | null, loading: boolean, meta?: ReactNode) => (
    <div data-testid={`stat-${key}`} style={{ display: "contents" }}>
      <KpiCard label={label} icon={icon} loading={loading} value={waarde} unavailable={waarde === null} reason={nog} meta={meta} />
    </div>
  );
  const getal = (v: number | null) => (v === null ? null : num(v));
  const mgMode = engine?.mediaguard_sync.mode;
  return (
    <InklapbareSectie className={className} id="overzicht.indexers" icon={Layers} defaultOpen title={t("ib.stat.titel")} sub={t("ib.stat.sub")}>
      <section className="kpi-grid p-4" data-indexertegels aria-label={t("ib.stat.titel")}>
        {tegel("actief", t("ib.stat.actief"), Activity, getal(s.actief), overzicht.loading)}
        {tegel("beheerd", t("ib.stat.beheerd"), Bot, getal(s.beheerd), overzicht.loading)}
        {tegel("gratis", t("ib.stat.gratis"), Sparkles, getal(s.gratis), overzicht.loading)}
        {tegel("betaald", t("ib.stat.betaald"), Coins, getal(s.betaald), overzicht.loading, t("ib.stat.betaaldMeta"))}
        {tegel("problemen", t("ib.stat.problemen"), TriangleAlert, getal(s.problemen), overzicht.loading)}
        {tegel("nieuw", t("ib.stat.nieuw"), Radar, getal(s.nieuw), overzicht.loading)}
        {tegel("zoeksucces", t("ib.stat.zoeksucces"), Gauge, s.zoeksucces === null ? null : pct(s.zoeksucces * 100), overzicht.loading,
          s.zoekBasis ? t("ib.stat.zoekBasis", { n: num(s.zoekBasis) }) : undefined)}
        {tegel("dekking", t("ib.stat.dekking"), Layers, s.dekking === null ? null : pct(s.dekking * 100), overzicht.loading)}
        {tegel("besparing", t("ib.stat.besparing"), PiggyBank, s.besparing ? `${money(s.besparing.laag, "EUR")} – ${money(s.besparing.hoog, "EUR")}` : null,
          indexerCosts.loading, t("ib.stat.besparingMeta"))}
        {tegel("acties", t("ib.stat.acties"), Wand2, getal(s.acties), autopilot.loading)}
        {tegel("mediaguard", t("ib.stat.mediaguard"), ShieldCheck, mgMode ? t(`ib.mg.mode.${mgMode === "connected" || mgMode === "degraded" || mgMode === "standalone" ? mgMode : "onbekend"}`) : null, overzicht.loading)}
        {tegel("prowlarr", t("ib.stat.prowlarr"), engine?.prowlarr.configured ? ArrowRightLeft : Lock, engine ? t(`ib.stat.prowlarr.${engine.prowlarr.dependency}`) : null, overzicht.loading,
          engine?.prowlarr.reason)}
      </section>
    </InklapbareSectie>
  );
}
