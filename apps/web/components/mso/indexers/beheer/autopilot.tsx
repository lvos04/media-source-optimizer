"use client";

import { Bot, Calculator, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button, Card, InlineState, StatusChip, Switch } from "@/components/mg/primitives";
import { ResourceView, StateView } from "@/components/mg/states";
import { InklapbareSectie } from "@/components/mso/inklapbaar";
import { useAction } from "@/lib/api/actions";
import { useResource } from "@/lib/api/hooks";
import {
  besparingsBereik, kostenSoort, STANDAARD_MODI, type AutopilotMode, type CostRow, type DiscoveryCosts, type IndexerAutopilot,
  type IndexerCosts, type Savings, type SimulationResult,
} from "@/lib/api/indexerbeheer";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { useSession } from "@/lib/session";

/**
 * Hoofdschakelaar "Laat MSO mijn indexers automatisch beheren." met daaronder, ingeklapt, de vier modi en de
 * handelingen met terugvalknop. Staat op het Overzicht en bovenaan beide indexerschermen.
 */
export function IndexerAutopilotKaart({ className, id = "autopilot" }: { className?: string; id?: string }) {
  const { t, relative } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const ap = useResource<IndexerAutopilot>("/indexer-autopilot", undefined, 60_000);
  const isAdmin = can("admin");
  const aan = ap.data?.settings?.enabled;
  const bekend = typeof aan === "boolean";
  const zet = async (body: Record<string, unknown>) => {
    await run("ap", "post", "/indexer-autopilot/settings", body, t("ib.ap.opgeslagen"));
    await ap.reload();
  };
  const modi: AutopilotMode[] = ap.data?.modes?.length ? ap.data.modes
    : STANDAARD_MODI.map((k) => ({ key: k, label: t(`ib.ap.modus.${k}` as MessageKey), description: t(`ib.ap.modus.${k}.uitleg` as MessageKey) }));
  const acties = ap.data?.actions;
  return (
    <Card className={className} title={t("ib.ap.titel")} icon={Bot}>
      <div className="flex items-start gap-3" data-testid="indexer-hoofdschakelaar">
        <Switch checked={aan === true} disabled={!isAdmin || !bekend || pending === "ap"} label={t("ib.ap.schakelaar")}
          describedBy={`${id}-uitleg`} onChange={(v) => void zet({ enabled: v })} />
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
      {bekend && !isAdmin ? <div className="mt-3"><InlineState tone="neutral">{t("ib.alleenBeheerder")}</InlineState></div> : null}
      <InklapbareSectie plain id={`${id}.geavanceerd`} className="mt-3" title={t("ib.ap.geavanceerd")}>
        <fieldset className="m-0 border-0 p-0" disabled={!isAdmin || !bekend || pending === "ap"}>
          <legend className="label mb-1.5 text-base font-semibold">{t("ib.ap.modus")}</legend>
          <div className="stack-sm">
            {modi.map((m) => (
              <label key={m.key} className="choice accept-box min-h-touch">
                <input type="radio" name={`${id}-modus`} checked={ap.data?.settings?.mode === m.key} onChange={() => void zet({ mode: m.key })} />
                <span><strong>{m.label}</strong>{m.description ? <span className="t-2"> {m.description}</span> : null}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="label mt-4 mb-1.5 text-base font-semibold">{t("ib.ap.acties")}</div>
        {acties === undefined ? <InlineState tone="unknown">{t("ib.nogNietGemeten")}</InlineState>
          : acties.length === 0 ? <StateView kind="empty" compact title={t("ib.ap.geenActies")} />
            : (
              <div className="list">
                {acties.map((a) => (
                  <div key={a.id} className="list-row list-row--wrap">
                    <div className="list-main">
                      <div className="list-title">{a.summary ?? a.action ?? String(a.id)}</div>
                      <div className="list-sub">{[a.source_label, a.ts ? relative(a.ts) : null].filter(Boolean).join(" · ")}</div>
                    </div>
                    <div className="list-aside">
                      {a.rolled_back ? <StatusChip tone="neutral">{t("ib.ap.teruggedraaid")}</StatusChip>
                        : a.reversible ? (
                          <Button size="sm" icon={Undo2} disabled={!isAdmin} pending={pending === `rb-${a.id}`}
                            onClick={() => void run(`rb-${a.id}`, "post", `/indexer-autopilot/actions/${encodeURIComponent(String(a.id))}/rollback`, undefined, t("ib.ap.teruggedraaid")).then(() => ap.reload())}>
                            {t("action.rollback")}<span className="sr-only"> {a.summary ?? a.action}</span>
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
      <strong className="num">{money(b.laag, b.valuta)} – {money(b.hoog, b.valuta)}</strong> {t("ib.kosten.perMaand")}
      <span className="t-2"> · {t("ib.kosten.marge")}{savings?.confidence ? ` (${savings.confidence})` : ""}</span>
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

/** Indexerkosten en Usenet-providerkosten naast elkaar (nooit opgeteld), besparingen met marge en de Free-first-proef. */
export function KostenInhoud() {
  const { t, pct } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const kosten = useResource<DiscoveryCosts>("/discovery/costs");
  const besparing = useResource<IndexerCosts>("/indexer-costs");
  const [proef, setProef] = useState<SimulationResult | null>(null);
  const kansen = besparing.data?.opportunities;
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
      <div>
        <h4 className="m-0 text-base font-semibold">{t("ib.kosten.besparingen")}</h4>
        <p className="mt-1 mb-2">{besparing.loading ? null : <Bereik savings={besparing.data?.savings} />}</p>
        {kansen?.length ? (
          <div className="list">
            {kansen.map((k, i) => (
              <div key={k.id ?? i} className="list-row list-row--wrap">
                <div className="list-main"><div className="list-title">{k.label}</div>{k.explanation ? <div className="list-sub" style={{ whiteSpace: "normal" }}>{k.explanation}</div> : null}</div>
                <div className="list-aside"><Bereik savings={k} /></div>
              </div>
            ))}
          </div>
        ) : kansen ? <StateView kind="empty" compact title={t("ib.kosten.geenKansen")} /> : null}
      </div>
      <div>
        <Button icon={Calculator} disabled={!can("operator")} title={!can("operator") ? t("zoeken.operatorOnly") : undefined} pending={pending === "sim"}
          onClick={() => void run<SimulationResult>("sim", "post", "/indexer-costs/simulate", { strategy: "free_first" }).then((r) => { if (r) setProef(r); })}>
          {t("ib.kosten.simuleer")}
        </Button>
        <p className="mt-1.5 text-sm text-muted-foreground">{t("ib.kosten.simuleerUitleg")}</p>
        {proef ? (
          <div className="mt-2" role="status">
            <InlineState tone="neutral">
              <strong>{t("ib.kosten.simulatie")}:</strong> <Bereik savings={proef.savings} />
              {typeof proef.coverage_change === "number" ? <> · {t("ib.kosten.dekkingsverschil", { waarde: pct(proef.coverage_change * 100, 1) })}</> : null}
              {proef.notes?.length ? <ul className="mt-1 mb-0 pl-5">{proef.notes.map((n) => <li key={n}>{n}</li>)}</ul> : null}
            </InlineState>
          </div>
        ) : null}
      </div>
    </div>
  );
}
