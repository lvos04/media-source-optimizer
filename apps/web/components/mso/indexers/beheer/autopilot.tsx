"use client";

import { Bot, Calculator, FlaskConical, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button, Card, Field, InlineState, StatusChip, Switch } from "@/components/mg/primitives";
import { ResourceView, StateView } from "@/components/mg/states";
import { InklapbareSectie } from "@/components/mso/inklapbaar";
import { useAction } from "@/lib/api/actions";
import { useResource } from "@/lib/api/hooks";
import {
  AUTOPILOT_MODI, besparingsBereik, KANS_OORDELEN, kostenSoort, type AutopilotActions, type AutopilotStatus, type CostRow, type CostSimulations,
  type CostSources, type CycleResult, type DiscoveryCosts, type IndexerCostsOverview, type Savings,
} from "@/lib/api/indexerbeheer";
import { useI18n } from "@/lib/i18n";
import { useSession } from "@/lib/session";

/**
 * Hoofdschakelaar "Laat MSO mijn indexers automatisch beheren." met daaronder, ingeklapt, de vier modi, een proefronde
 * en de handelingen met terugvalknop. Staat op het Overzicht en bovenaan beide indexerschermen.
 */
export function IndexerAutopilotKaart({ className, id = "autopilot" }: { className?: string; id?: string }) {
  const { t, num, relative } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const ap = useResource<AutopilotStatus>("/indexer-autopilot/status", undefined, 60_000);
  const acties = useResource<AutopilotActions>("/indexer-autopilot/actions", { limit: 20 }, 60_000);
  const [ronde, setRonde] = useState<CycleResult | null>(null);
  const isAdmin = can("admin");
  const aan = ap.data?.auto_manage_indexers;
  const bekend = typeof aan === "boolean";
  const zet = async (body: Record<string, unknown>) => {
    await run("ap", "post", "/indexer-autopilot/settings", body, t("ib.ap.opgeslagen"));
    await ap.reload();
  };
  const geremd = ap.data ? (ap.data.read_only ? "ib.ap.alleenLezen" : ap.data.emergency_stop ? "ib.ap.noodrem" : null) : null;
  return (
    <Card className={className} title={t("ib.ap.titel")} icon={Bot}>
      <div className="flex items-start gap-3" data-testid="indexer-hoofdschakelaar">
        <Switch checked={aan === true} disabled={!isAdmin || !bekend || pending === "ap"} label={t("ib.ap.schakelaar")}
          describedBy={`${id}-uitleg`} onChange={(v) => void zet({ auto_manage_indexers: v })} />
        <div className="min-w-0">
          <div className="text-base font-semibold">{t("ib.ap.schakelaar")}</div>
          <p className="m-0 text-sm text-muted-foreground" id={`${id}-uitleg`}>{t("ib.ap.uitleg")}</p>
          <div className="mt-1.5">
            {ap.loading ? null : bekend ? <StatusChip tone={aan ? "success" : "neutral"}>{t(aan ? "ib.aan" : "ib.uit")}</StatusChip>
              : <StatusChip tone="unknown">{t("status.unknown")}</StatusChip>}
          </div>
        </div>
      </div>
      {!ap.loading && !bekend ? (
        <div className="mt-3"><InlineState tone="unknown" role="status">
          {ap.error && ap.error.kind !== "unavailable" ? t("ib.ophalenMislukt", { message: ap.error.message }) : t("ib.ap.nietBeschikbaar")}
        </InlineState></div>
      ) : null}
      {geremd ? <div className="mt-3"><InlineState tone="warning" role="status">{t(geremd)}</InlineState></div> : null}
      {bekend && !isAdmin ? <div className="mt-3"><InlineState tone="neutral">{t("ib.alleenBeheerder")}</InlineState></div> : null}
      <InklapbareSectie plain id={`${id}.geavanceerd`} className="mt-3" title={t("ib.ap.geavanceerd")}>
        <fieldset className="m-0 border-0 p-0" disabled={!isAdmin || !bekend || pending === "ap"}>
          <legend className="label mb-1.5 text-base font-semibold">{t("ib.ap.modus")}</legend>
          <div className="stack-sm">
            {AUTOPILOT_MODI.map((m) => (
              <label key={m} className="choice accept-box min-h-touch">
                <input type="radio" name={`${id}-modus`} checked={ap.data?.mode === m} onChange={() => void zet({ mode: m })} />
                <span><strong>{t(`ib.ap.modus.${m}`)}</strong><span className="t-2"> {t(`ib.ap.modus.${m}.uitleg`)}</span></span>
              </label>
            ))}
            <label className="choice min-h-touch items-center">
              <input type="checkbox" checked={ap.data?.auto_manage_free_indexers === true} onChange={(e) => void zet({ auto_manage_free_indexers: e.target.checked })} />
              <span>{t("ib.setup.voorkeur")}</span>
            </label>
          </div>
        </fieldset>
        <div className="mt-3">
          <Button size="sm" icon={FlaskConical} disabled={!can("operator") || !bekend} title={!can("operator") ? t("zoeken.operatorOnly") : undefined} pending={pending === "ronde"}
            onClick={() => void run<CycleResult>("ronde", "post", "/indexer-autopilot/run-cycle", { dry_run: true }).then((r) => { if (r) setRonde(r); })}>
            {t("ib.ap.proefronde")}
          </Button>
          <p className="mt-1.5 mb-0 text-sm text-muted-foreground">{t("ib.ap.proefrondeUitleg")}</p>
          {ronde ? (
            <div className="mt-2" role="status" data-testid="autopilot-proefronde"><InlineState tone="neutral">
              {t("ib.ap.proefrondeUitslag", { n: num(ronde.indexers), modus: t(`ib.ap.modus.${ronde.effective_mode}`) })}
              {Object.keys(ronde.counts).length ? ` ${Object.entries(ronde.counts).map(([k, n]) => `${k}: ${num(n)}`).join(" · ")}` : ""}
            </InlineState></div>
          ) : null}
        </div>
        <div className="label mt-4 mb-1.5 text-base font-semibold">{t("ib.ap.acties")}</div>
        {!acties.data ? (acties.loading ? null : <InlineState tone="unknown">{t("ib.nogNietGemeten")}</InlineState>)
          : acties.data.items.length === 0 ? <StateView kind="empty" compact title={t("ib.ap.geenActies")} />
            : (
              <div className="list">
                {acties.data.items.map((a) => (
                  <div key={a.id} className="list-row list-row--wrap" data-testid={`actie-${a.id}`}>
                    <div className="list-main">
                      <div className="list-title">{a.slug}: {a.kind}</div>
                      <div className="list-sub" style={{ whiteSpace: "normal" }}>{[a.reason, a.status, relative(a.created_at)].filter(Boolean).join(" · ")}</div>
                    </div>
                    <div className="list-aside">
                      {a.rollback_status === "teruggedraaid" ? <StatusChip tone="neutral">{t("ib.ap.teruggedraaid")}</StatusChip>
                        : a.status === "uitgevoerd" && a.rollback_status === "mogelijk" ? (
                          <Button size="sm" icon={Undo2} disabled={!isAdmin} title={!isAdmin ? t("ib.alleenBeheerder") : undefined} pending={pending === `rb-${a.id}`}
                            onClick={() => void run(`rb-${a.id}`, "post", `/indexer-autopilot/actions/${a.id}/rollback`, { reason: t("ib.redenEigenaar") }, t("ib.ap.teruggedraaid")).then(() => Promise.all([acties.reload(), ap.reload()]))}>
                            {t("action.rollback")}<span className="sr-only"> {a.slug}: {a.kind}</span>
                          </Button>
                        ) : null}
                    </div>
                  </div>
                ))}
              </div>
            )}
      </InklapbareSectie>
    </Card>
  );
}

function Bereik({ savings }: { savings: Savings | null | undefined }) {
  const { t, money } = useI18n();
  const b = besparingsBereik(savings);
  if (!b) return <StatusChip tone="unknown">{t("ib.nogNietGemeten")}</StatusChip>;
  return (
    <span data-testid="besparing-bereik">
      <strong className="num">{money(b.laag, "EUR")} – {money(b.hoog, "EUR")}</strong> {t("ib.kosten.perMaand")}
      <span className="t-2"> · {t("ib.kosten.marge")} ({t("ib.kosten.zekerheid", { niveau: savings?.confidence_level ?? "" })})</span>
    </span>
  );
}

function KostenBlok({ titel, wat, rows, leeg }: { titel: string; wat: string; rows: CostRow[]; leeg: string }) {
  const { t, money } = useI18n();
  return (
    <div className="min-w-0">
      <h4 className="m-0 text-base font-semibold">{titel}</h4>
      <p className="mt-0.5 mb-2 text-sm text-muted-foreground">{wat}</p>
      {rows.length === 0 ? <StateView kind="empty" compact title={leeg} /> : (
        <div className="list">
          {rows.map((r) => {
            const soort = kostenSoort(r);
            return (
              <div key={r.id} className="list-row list-row--wrap">
                <div className="list-main"><div className="list-title">{r.label}</div></div>
                <div className="list-aside">
                  {soort === "betaald" ? <span className="num">{money((r.amount_cents ?? 0) / 100, r.currency ?? "EUR")}</span> : null}
                  <StatusChip tone={soort === "onbekend" ? "unknown" : "neutral"} icon={soort === "onbekend" ? undefined : null}>{t(`ib.kosten.${soort}`)}</StatusChip>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Eén formulier om het zelf betaalde bedrag van een indexer vast te leggen (boekhouding; MSO sluit of beëindigt niets). */
function BedragFormulier({ bronnen, klaar }: { bronnen: CostSources; klaar: () => Promise<unknown> }) {
  const { t } = useI18n();
  const { run, pending } = useAction();
  const [bron, setBron] = useState("");
  const [bedrag, setBedrag] = useState("");
  const [periode, setPeriode] = useState<"maand" | "jaar">("maand");
  const centen = Math.round(Number(bedrag.replace(",", ".")) * 100);
  const geldig = bron !== "" && bedrag.trim() !== "" && Number.isFinite(centen) && centen >= 0 && centen <= 1_000_000;
  return (
    <form className="flex flex-wrap items-end gap-2" data-testid="kosten-bedrag" onSubmit={(e) => {
      e.preventDefault();
      void run("bedrag", "post", "/indexer-costs/subscriptions", { source_id: bron, amount_cents: centen, billing_period: periode }, t("ib.kosten.bedragOpgeslagen")).then((r) => { if (r) { setBedrag(""); return klaar(); } });
    }}>
      <Field label={t("ib.cat.indexer")} htmlFor="kosten-bron">
        <select id="kosten-bron" className="select" value={bron} onChange={(e) => setBron(e.target.value)}>
          <option value="">—</option>
          {bronnen.items.map((s) => <option key={s.source_id} value={s.source_id}>{s.label} ({t(`ib.kosten.${s.paid}`)})</option>)}
        </select>
      </Field>
      <Field label={t("ib.kosten.bedrag")} htmlFor="kosten-bedrag-eur"><input id="kosten-bedrag-eur" className="input" inputMode="decimal" maxLength={10} value={bedrag} onChange={(e) => setBedrag(e.target.value)} /></Field>
      <Field label={t("ib.kosten.periode")} htmlFor="kosten-periode">
        <select id="kosten-periode" className="select" value={periode} onChange={(e) => setPeriode(e.target.value as "maand" | "jaar")}>
          <option value="maand">{t("ib.kosten.perMaand")}</option><option value="jaar">{t("ib.kosten.perJaar")}</option>
        </select>
      </Field>
      <Button type="submit" disabled={!geldig} pending={pending === "bedrag"}>{t("ib.kosten.bedragOpslaan")}</Button>
    </form>
  );
}

/** Indexerkosten en Usenet-providerkosten naast elkaar (nooit opgeteld), besparingen met marge en schaduwsimulaties. */
export function KostenInhoud() {
  const { t, money, relative } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const kosten = useResource<DiscoveryCosts>("/discovery/costs");
  const besparing = useResource<IndexerCostsOverview>("/indexer-costs/overview");
  const bronnen = useResource<CostSources>("/indexer-costs/sources");
  const sims = useResource<CostSimulations>("/indexer-costs/simulations");
  const herlaad = () => Promise.all([kosten.reload(), besparing.reload(), bronnen.reload(), sims.reload()]);
  const magSimuleren = can("operator");
  const kansen = besparing.data ? KANS_OORDELEN.flatMap((v) => (besparing.data?.recommendations[v] ?? []).map((k) => ({ ...k, oordeel: v }))) : null;
  return (
    <div className="stack px-4 py-3">
      <InlineState tone="info">{t("ib.kosten.nooitOpzeggen")}</InlineState>
      <ResourceView resource={kosten} endpoint="GET /api/v1/discovery/costs" compact>
        {(d) => (
          <div className="grid gap-4 md:grid-cols-2" data-testid="kosten-gescheiden">
            <KostenBlok titel={t("ib.kosten.indexers")} wat={d.indexers.what} rows={d.indexers.items} leeg={t("ib.kosten.geenIndexers")} />
            <KostenBlok titel={t("ib.kosten.providers")} wat={d.usenet_providers.what} rows={d.usenet_providers.items} leeg={t("ib.kosten.geenProviders")} />
            <p className="m-0 text-sm text-muted-foreground md:col-span-2">{t("ib.kosten.geenTotaal")} {d.usenet_providers.note}</p>
          </div>
        )}
      </ResourceView>
      {can("admin") && bronnen.data?.items.length ? <BedragFormulier bronnen={bronnen.data} klaar={herlaad} /> : null}
      <div>
        <h4 className="m-0 text-base font-semibold">{t("ib.kosten.besparingen")}</h4>
        <p className="mt-1 mb-2">{besparing.loading ? null : <Bereik savings={besparing.data?.savings} />}</p>
        {kansen?.length ? (
          <div className="list">
            {kansen.map((k) => (
              <div key={k.source_id} className="list-row list-row--wrap" data-testid={`kans-${k.source_id}`}>
                <div className="list-main"><div className="list-title">{k.label}</div><div className="list-sub" style={{ whiteSpace: "normal" }}>{k.explanation.join(" ")}</div></div>
                <div className="list-aside">
                  {typeof k.monthly_eur === "number" ? <span className="num">{money(k.monthly_eur, "EUR")} {t("ib.kosten.perMaand")}</span> : null}
                  <StatusChip tone="neutral" icon={null}>{t(`ib.kosten.oordeel.${k.oordeel}`)}</StatusChip>
                  {k.oordeel === "simulatie_nodig" ? (
                    <Button size="sm" icon={Calculator} disabled={!magSimuleren} title={!magSimuleren ? t("zoeken.operatorOnly") : undefined} pending={pending === `sim-${k.source_id}`}
                      onClick={() => void run(`sim-${k.source_id}`, "post", "/indexer-costs/simulations", { source_id: k.source_id, action: "start", days: 30 }, t("ib.kosten.simulatieGestart")).then(herlaad)}>
                      {t("ib.kosten.simuleer")}<span className="sr-only"> {k.label}</span>
                    </Button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        ) : kansen ? <StateView kind="empty" compact title={t("ib.kosten.geenKansen")} /> : null}
        <p className="mt-1.5 mb-0 text-sm text-muted-foreground">{t("ib.kosten.simuleerUitleg")}</p>
      </div>
      {sims.data?.items.length ? (
        <div>
          <h4 className="m-0 text-base font-semibold">{t("ib.kosten.simulaties")}</h4>
          <div className="list">
            {sims.data.items.map((s) => (
              <div key={s.id} className="list-row list-row--wrap" data-testid={`simulatie-${s.id}`}>
                <div className="list-main">
                  <div className="list-title">{s.label ?? s.source_id}</div>
                  <div className="list-sub">{t("ib.kosten.simulatieSub", { dagen: s.planned_days, sinds: relative(s.started_at) })}</div>
                </div>
                <div className="list-aside">
                  {s.status === "loopt" ? (
                    <Button size="sm" disabled={!magSimuleren} title={!magSimuleren ? t("zoeken.operatorOnly") : undefined} pending={pending === `stop-${s.id}`}
                      onClick={() => void run(`stop-${s.id}`, "post", `/indexer-costs/simulations/${s.id}/stop`, undefined, t("ib.kosten.simulatieGestopt")).then(herlaad)}>
                      {t("ib.kosten.simulatieStop")}<span className="sr-only"> {s.label ?? s.source_id}</span>
                    </Button>
                  ) : <StatusChip tone="neutral" icon={null}>{s.result?.conclusion ?? s.status}</StatusChip>}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}
