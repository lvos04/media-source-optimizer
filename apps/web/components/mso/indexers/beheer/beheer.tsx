"use client";

import { ArrowRightLeft, BookOpen, Coins, FileCode2, Gauge, Inbox as InboxIcon, ListChecks, Search, ShieldAlert, ShieldCheck } from "lucide-react";

import { InlineState, StatusChip, Switch, type Tone } from "@/components/mg/primitives";
import { ResourceView } from "@/components/mg/states";
import { InklapbareSectie, InklapGroep } from "@/components/mso/inklapbaar";
import { IndexerAutopilotKaart, KostenInhoud } from "@/components/mso/indexers/beheer/autopilot";
import { MigratieInhoud } from "@/components/mso/indexers/beheer/migratie";
import { CatalogusInhoud, InboxInhoud, QuarantaineInhoud } from "@/components/mso/indexers/beheer/ontdekking";
import { DefinitiesInhoud, PrestatiesInhoud, ZoekprofielenInhoud } from "@/components/mso/indexers/beheer/prestaties";
import { useAction } from "@/lib/api/actions";
import { useResource } from "@/lib/api/hooks";
import type { AutopilotStatus, CostSources, Inbox } from "@/lib/api/indexerbeheer";
import type { MgStatus } from "@/lib/api/recovery";
import type { IndexerSource, Protocol } from "@/lib/api/search";
import { useI18n } from "@/lib/i18n";
import { useSession } from "@/lib/session";

/**
 * Per geconfigureerde indexer: gratis of betaald (kostenmodule) en automatisch beheerd of handmatig vergrendeld. Het
 * onderhoud beheert alleen eigen indexers (`direct:<slug>`); een Prowlarr-bron valt er altijd buiten.
 */
function GeconfigureerdInhoud({ items }: { items: IndexerSource[] }) {
  const { t } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const ap = useResource<AutopilotStatus>("/indexer-autopilot/status");
  const kosten = useResource<CostSources>("/indexer-costs/sources");
  const slot = ap.data ? new Set(ap.data.overrides) : null;
  const prijs = kosten.data ? new Map(kosten.data.items.map((r) => [r.source_id, r.paid])) : null;
  const vergrendel = async (slug: string, v: boolean) => {
    await run(`mo-${slug}`, "post", `/indexer-autopilot/overrides/${encodeURIComponent(slug)}`, { locked: v, reason: v ? t("ib.redenEigenaar") : "" }, t(v ? "ib.conf.vergrendeld" : "ib.conf.ontgrendeld"));
    await ap.reload();
  };
  if (items.length === 0) return <div className="px-4 py-3"><InlineState tone="neutral">{t("idx.empty.title")}</InlineState></div>;
  return (
    <>
      {!ap.loading && !slot ? <div className="px-4 pt-3"><InlineState tone="unknown">{t("ib.ap.nietBeschikbaar")}</InlineState></div> : null}
      <div className="table-wrap" tabIndex={0} role="region" aria-label={t("ib.tabelScroll")}>
        <table className="table table--compact table--stack">
          <thead><tr><th>{t("ib.cat.indexer")}</th><th>{t("ib.conf.herkomst")}</th><th>{t("ib.cat.kosten")}</th><th>{t("ib.conf.beheer")}</th><th>{t("ib.conf.vergrendel")}</th></tr></thead>
          <tbody>{items.map((i) => {
            const slug = i.origin === "direct" && i.id.startsWith("direct:") ? i.id.slice(7) : null;
            const soort = prijs?.get(i.id) ?? "onbekend";
            const vast = slug !== null && slot?.has(slug) === true;
            const auto = slug !== null && ap.data?.auto_manage_indexers === true;
            return (
              <tr key={i.id} data-testid={`beheer-${i.id}`}>
                <td className="cell-primary">{i.label}{!i.enabled ? <> <StatusChip tone="neutral" icon={null}>{t("ib.uit")}</StatusChip></> : null}</td>
                <td data-label={t("ib.conf.herkomst")}>{t(`ib.conf.origin.${i.origin}`)}</td>
                <td data-label={t("ib.cat.kosten")}><StatusChip tone={soort === "onbekend" ? "unknown" : "neutral"} icon={soort === "onbekend" ? undefined : null}>{t(`ib.kosten.${soort}`)}</StatusChip></td>
                <td data-label={t("ib.conf.beheer")}>
                  {!slot ? <StatusChip tone="unknown">{t("status.unknown")}</StatusChip>
                    : vast ? <StatusChip tone="neutral">{t("ib.conf.handmatig")}</StatusChip>
                      : <StatusChip tone={auto ? "success" : "neutral"} icon={auto ? undefined : null}>{t(auto ? "ib.conf.automatisch" : "ib.conf.nietBeheerd")}</StatusChip>}
                </td>
                <td data-label={t("ib.conf.vergrendel")}>
                  {slug === null ? <span className="t-2">—</span>
                    : <Switch checked={vast} disabled={!slot || !can("operator") || pending === `mo-${slug}`} label={t("ib.conf.vergrendelLabel", { naam: i.label })} onChange={(v) => void vergrendel(slug, v)} />}
                </td>
              </tr>
            );
          })}</tbody>
        </table>
      </div>
      <p className="m-0 px-4 py-3 text-sm text-muted-foreground">{t("ib.conf.uitleg")}</p>
    </>
  );
}

const MG_TONE: Record<string, Tone> = { connected: "linked", degraded: "warning", standalone: "unlinked" };

/** MediaGuard krijgt zijn bronnen via de eigen Newznab/Torznab-feeds van MSO; Prowlarr is daarvoor niet nodig. */
function MediaGuardSyncInhoud({ prowlarrConfigured, viaProwlarr }: { prowlarrConfigured: boolean; viaProwlarr: number }) {
  const { t, num, relative } = useI18n();
  const mg = useResource<MgStatus>("/mediaguard/status", undefined, 60_000);
  return (
    <ResourceView resource={mg} endpoint="GET /api/v1/mediaguard/status" compact>
      {(d) => (
        <dl className="kv px-4 py-3" data-testid="mediaguard-sync">
          <dt>{t("ib.mg.koppeling")}</dt>
          <dd><StatusChip tone={MG_TONE[d.mode] ?? "unknown"} title={d.reason || undefined}>{t(`ib.mg.mode.${d.mode in MG_TONE ? d.mode as "connected" | "degraded" | "standalone" : "onbekend"}`)}</StatusChip>
            {d.reason ? <span className="t-2"> · {d.reason}</span> : null}</dd>
          <dt>{t("ib.mg.gecontroleerd")}</dt><dd>{d.checked_at ? relative(d.checked_at) : t("ib.nogNietGemeten")}</dd>
          <dt>{t("ib.mg.feeds")}</dt><dd>{t("ib.mg.feedsUitleg")}</dd>
          <dt>{t("ib.mg.prowlarr")}</dt>
          <dd>{prowlarrConfigured ? t("ib.mg.prowlarrNog", { n: num(viaProwlarr) }) : t("ib.mg.prowlarrGeen")}</dd>
        </dl>
      )}
    </ResourceView>
  );
}

/**
 * Al het indexerbeheer op het NZB- en het torrentscherm: bovenaan de hoofdschakelaar, daaronder inklapbare secties
 * (stand onthouden per sectie) met "Alles inklappen/uitklappen", zodat lange lijsten niet eindeloos doorlopen.
 */
export function IndexerBeheer({ protocol, items, prowlarrConfigured, onChanged }: {
  protocol: Protocol; items: IndexerSource[]; prowlarrConfigured: boolean; onChanged?: () => Promise<void> | void;
}) {
  const { t, num } = useI18n();
  const inbox = useResource<Inbox>("/indexer-autopilot/inbox", undefined, 60_000);
  const s = "span-12";
  return (
    <>
      <IndexerAutopilotKaart className={s} id={`autopilot-${protocol}`} />
      <InklapGroep label={t("ib.beheer")}>
        <InklapbareSectie className={s} id="ib.inbox" icon={InboxIcon} defaultOpen title={t("ib.inbox.titel")} sub={t("ib.inbox.sub")} count={inbox.data ? num(inbox.data.count) : undefined}>
          <InboxInhoud inbox={inbox} />
        </InklapbareSectie>
        <InklapbareSectie className={s} id="ib.catalogus" icon={BookOpen} title={t("ib.cat.titel")} sub={t("ib.cat.sub")}><CatalogusInhoud protocol={protocol} onChanged={onChanged} /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.geconfigureerd" icon={ListChecks} title={t("ib.conf.titel")} sub={t("ib.conf.sub")} count={num(items.length)}><GeconfigureerdInhoud items={items} /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.prestaties" icon={Gauge} title={t("ib.score.titel")} sub={t("ib.score.sub")}><PrestatiesInhoud /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.quarantaine" icon={ShieldAlert} title={t("ib.quarantaine.titel")} sub={t("ib.quarantaine.sub")}><QuarantaineInhoud protocol={protocol} onChanged={onChanged} /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.definities" icon={FileCode2} title={t("ib.def.titel")} sub={t("ib.def.sub")}><DefinitiesInhoud /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.zoekprofielen" icon={Search} title={t("ib.zoek.titel")} sub={t("ib.zoek.sub")}><ZoekprofielenInhoud /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.kosten" icon={Coins} title={t("ib.kosten.titel")} sub={t("ib.kosten.sub")}><KostenInhoud /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.migratie" icon={ArrowRightLeft} title={t("ib.mig.titel")} sub={t("ib.mig.sub")}><MigratieInhoud /></InklapbareSectie>
        <InklapbareSectie className={s} id="ib.mediaguard" icon={ShieldCheck} title={t("ib.mg.titel")} sub={t("ib.mg.sub")}>
          <MediaGuardSyncInhoud prowlarrConfigured={prowlarrConfigured} viaProwlarr={items.filter((i) => i.origin === "prowlarr" && i.enabled).length} />
        </InklapbareSectie>
      </InklapGroep>
    </>
  );
}
