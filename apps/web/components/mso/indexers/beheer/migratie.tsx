"use client";

import { Check, KeyRound, Play, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button, Field, InlineState, StatusChip } from "@/components/mg/primitives";
import { ErrorState, StateView } from "@/components/mg/states";
import { InklapbareSectie } from "@/components/mso/inklapbaar";
import { useAction } from "@/lib/api/actions";
import { useResource } from "@/lib/api/hooks";
import {
  STAP_DUBBEL_PAD, STAP_GOEDKEURING, STAP_OBSERVATIE, STAP_PROWLARR_UIT, STAP_SCHADUW, type MigrationPlanRow, type MigrationRun,
  type MigrationStatus,
} from "@/lib/api/indexerbeheer";
import { useI18n } from "@/lib/i18n";
import { useSession } from "@/lib/session";
import { cn } from "@/lib/utils";

const leesbaar = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));

function PlanLijst({ rows, leeg }: { rows: MigrationPlanRow[]; leeg: string }) {
  const { t } = useI18n();
  if (rows.length === 0) return <StateView kind="empty" compact title={leeg} />;
  return (
    <div className="list">
      {rows.map((p) => (
        <div key={p.prowlarr_id} className="list-row list-row--wrap">
          <div className="list-main"><div className="list-title">{p.name}</div>{p.reden ? <div className="list-sub" style={{ whiteSpace: "normal" }}>{p.reden}</div> : null}</div>
          <div className="list-aside">
            {p.bestond_al ? <StatusChip tone="neutral" icon={null}>{t("ib.mig.bestondAl")}</StatusChip> : null}
            {p.sleutel ? <StatusChip tone={p.sleutel === "ingesteld" ? "success" : "approval"}>{t(p.sleutel === "ingesteld" ? "ib.mig.sleutelIngesteld" : "ib.mig.sleutelLeeg")}</StatusChip> : null}
          </div>
        </div>
      ))}
    </div>
  );
}

function Lopend({ m, reload }: { m: MigrationRun; reload: () => Promise<void> }) {
  const { t, num } = useI18n();
  const { run, pending } = useAction();
  const [vink, setVink] = useState({ approve: false, accept_gaps: false, prowlarr_stopped: false, finish_observation: false });
  const [zoek, setZoek] = useState("");
  const [sleutels, setSleutels] = useState<Record<number, string>>({});
  const [reden, setReden] = useState("");
  const [behoud, setBehoud] = useState(false);
  const [laatste, setLaatste] = useState<{ title: string; result: unknown } | null>(null);
  const n = m.volgende_stap;
  const pad = `/prowlarr-migration/${m.id}`;
  const stap = async () => {
    if (!n) return;
    const body = n === STAP_SCHADUW && zoek.trim() ? { queries: [{ q: zoek.trim(), category: "movies" }] }
      : n === STAP_GOEDKEURING ? { approve: vink.approve, accept_gaps: vink.accept_gaps }
        : n === STAP_DUBBEL_PAD ? { prowlarr_stopped: vink.prowlarr_stopped }
          : n === STAP_OBSERVATIE ? { finish_observation: vink.finish_observation } : {};
    const r = await run<{ title: string; result: unknown }>("stap", "post", `${pad}/steps/${n}`, body, t("ib.mig.stapUitgevoerd", { n: num(n) }));
    if (r) setLaatste(r);
    await reload();
  };
  const sleutel = async (id: number) => {
    if (await run(`sl-${id}`, "post", `${pad}/indexers/${id}/secret`, { value: sleutels[id] }, t("ib.inbox.sleutelOpgeslagen"))) {
      setSleutels((s) => ({ ...s, [id]: "" }));
      await reload();
    }
  };
  const vinkje = (key: keyof typeof vink, label: string) => (
    <label className="choice accept-box min-h-touch"><input type="checkbox" checked={vink[key]} onChange={(e) => setVink((v) => ({ ...v, [key]: e.target.checked }))} /><span>{label}</span></label>
  );
  const bezig = m.status === "bezig";
  return (
    <div className="stack">
      <ol className="m-0 list-none p-0" aria-label={t("ib.mig.stappen")} data-testid="migratie-stappen">
        {m.stappen.map((s) => (
          <li key={s.n} className={cn("flex flex-wrap items-baseline gap-x-2 border-b border-border py-1.5", s.n === n && "font-semibold")} aria-current={s.n === n ? "step" : undefined}>
            <span className="num w-7 shrink-0">{s.klaar ? <Check className="ico size-4" aria-label={t("ib.mig.stapKlaar")} /> : `${s.n}.`}</span>
            <span>{s.titel}</span>
            <span className="t-2 text-sm font-normal">{t("ib.mig.schrijftOmkeren", { schrijft: s.schrijft, omkeren: s.omkeren })}</span>
          </li>
        ))}
      </ol>

      {bezig && n ? (
        <div className="stack-sm" data-testid="migratie-volgende">
          {n === STAP_SCHADUW ? <Field label={t("ib.mig.schaduwZoek")} htmlFor="mig-zoek" hint={t("ib.mig.schaduwHint")}><input id="mig-zoek" className="input" maxLength={100} value={zoek} onChange={(e) => setZoek(e.target.value)} /></Field> : null}
          {n === STAP_GOEDKEURING ? <>{vinkje("approve", t("ib.mig.keurGoed"))}{vinkje("accept_gaps", t("ib.mig.accepteerAfwijkingen"))}</> : null}
          {n === STAP_DUBBEL_PAD ? vinkje("prowlarr_stopped", t("ib.mig.prowlarrSyncUit")) : null}
          {n === STAP_PROWLARR_UIT ? <InlineState tone="info">{t("ib.mig.prowlarrUitUitleg")}</InlineState> : null}
          {n === STAP_OBSERVATIE ? vinkje("finish_observation", t("ib.mig.observatieInkorten")) : null}
          <div><Button variant="primary" icon={Play} pending={pending === "stap"} disabled={n === STAP_GOEDKEURING && !vink.approve} onClick={() => void stap()}>
            {t("ib.mig.voerStapUit", { n: num(n), titel: m.stappen[n - 1]?.titel ?? "" })}
          </Button></div>
        </div>
      ) : <InlineState tone="neutral">{t("ib.mig.status", { status: m.status })}</InlineState>}
      {laatste ? <div role="status"><InlineState tone="success"><strong>{laatste.title}</strong><pre className="mt-1 mb-0 max-h-48 overflow-auto text-sm whitespace-pre-wrap">{leesbaar(laatste.result)}</pre></InlineState></div> : null}

      {m.preview ? (
        <InklapbareSectie plain id="migratie.preview" title={t("ib.mig.preview")} count={num(m.preview.overdraagbaar.length + m.preview.niet_overdraagbaar.length)}>
          <div className="stack-sm">
            <InlineState tone="info">{m.preview.geheimen}</InlineState>
            {m.preview.applicaties.waarschuwing_dubbele_sync ? <InlineState tone="neutral">{m.preview.applicaties.uitleg}</InlineState> : null}
            <div className="label">{t("ib.mig.overdraagbaar")}</div>
            <PlanLijst rows={m.preview.overdraagbaar} leeg={t("ib.mig.geenOverdraagbaar")} />
            <div className="label">{t("ib.mig.nietOverdraagbaar")}</div>
            <PlanLijst rows={m.preview.niet_overdraagbaar} leeg={t("ib.mig.geenNietOverdraagbaar")} />
          </div>
        </InklapbareSectie>
      ) : null}

      {m.preview?.wacht_op_jou.length ? (
        <div data-testid="migratie-sleutels">
          <div className="label">{t("ib.mig.eigenSleutels")}</div>
          {m.preview.wacht_op_jou.map((w) => (
            <form key={w.prowlarr_id} className="flex flex-wrap items-end gap-2 border-b border-border py-2" onSubmit={(e) => { e.preventDefault(); void sleutel(w.prowlarr_id); }}>
              <Field label={t("ib.mig.sleutelVoor", { naam: w.name })} htmlFor={`mig-sleutel-${w.prowlarr_id}`} hint={`${w.waarom} ${w.als_je_niets_doet}`}>
                <input id={`mig-sleutel-${w.prowlarr_id}`} type="password" className="input" autoComplete="off" value={sleutels[w.prowlarr_id] ?? ""}
                  onChange={(e) => setSleutels((s) => ({ ...s, [w.prowlarr_id]: e.target.value }))} />
              </Field>
              <Button type="submit" icon={KeyRound} disabled={!bezig || !sleutels[w.prowlarr_id]} pending={pending === `sl-${w.prowlarr_id}`}>{t("ib.inbox.sleutelOpslaan")}</Button>
            </form>
          ))}
        </div>
      ) : null}

      {m.shadow?.rapport || m.shadow?.afwijkingen ? (
        <InklapbareSectie plain id="migratie.schaduw" title={t("ib.mig.schaduw")}>
          <pre className="m-0 max-h-80 overflow-auto text-sm whitespace-pre-wrap">{leesbaar({ afwijkingen: m.shadow.afwijkingen ?? null, rapport: m.shadow.rapport ?? null })}</pre>
        </InklapbareSectie>
      ) : null}

      <InklapbareSectie plain id="migratie.terugval" title={t("ib.mig.terugval")}>
        <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); void run("terug", "post", `${pad}/rollback`, { reason: reden.trim(), keep_indexers: behoud }, t("ib.mig.teruggezet")).then(reload); }}>
          <p className="m-0 text-sm text-muted-foreground">{t("ib.mig.terugvalUitleg")}</p>
          <Field label={t("ib.mig.reden")} htmlFor="mig-reden"><input id="mig-reden" className="input" maxLength={300} value={reden} onChange={(e) => setReden(e.target.value)} /></Field>
          <label className="choice min-h-touch items-center"><input type="checkbox" checked={behoud} onChange={(e) => setBehoud(e.target.checked)} /><span>{t("ib.mig.behoudIndexers")}</span></label>
          <div><Button type="submit" variant="danger" icon={Undo2} disabled={!reden.trim()} pending={pending === "terug"}>{t("ib.mig.terugvalKnop")}</Button></div>
        </form>
      </InklapbareSectie>
    </div>
  );
}

/**
 * Prowlarr-overstap in dertien stappen: verbinding, inventaris, preview, eigen sleutels, schaduwvergelijking,
 * goedkeuring, Prowlarr uitzetten en terugval. Alleen voor een beheerder; elke stap is één uitdrukkelijke klik.
 */
export function MigratieInhoud() {
  const { t } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const isAdmin = can("admin");
  const status = useResource<MigrationStatus>(isAdmin ? "/prowlarr-migration" : null);
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const start = async () => {
    if (await run("start", "post", "/prowlarr-migration/start", { url: url.trim() || undefined, api_key: key || undefined }, t("ib.mig.gestart"))) {
      setKey("");
      await status.reload();
    }
  };
  const d = status.data;
  return (
    <div className="stack px-4 py-3">
      <InlineState tone="info"><strong>{t("ib.mig.nooitVerwijderd")}</strong>{d?.prowlarr ? <> {d.prowlarr}</> : null}</InlineState>
      {!isAdmin ? <InlineState tone="neutral">{t("ib.alleenBeheerder")}</InlineState>
        : status.loading ? <StateView kind="loading" compact />
          : !d ? (status.error ? <ErrorState error={status.error} onRetry={() => void status.reload()} endpoint="GET /api/v1/prowlarr-migration" compact /> : null)
            : (
              <>
                {!d.nodig && !d.migratie ? <StateView kind="empty" compact title={t("ib.mig.nietNodig")} body={d.uitleg ?? undefined} /> : null}
                {d.migratie ? <Lopend m={d.migratie} reload={status.reload} /> : null}
                {d.nodig && d.migratie?.status !== "bezig" ? (
                  <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); void start(); }} data-testid="migratie-start">
                    {!d.migratie ? (
                      <ol className="m-0 pl-6 text-sm text-muted-foreground" aria-label={t("ib.mig.stappen")}>{d.stappen.map((s) => <li key={s.n}>{s.titel}</li>)}</ol>
                    ) : null}
                    <Field label={t("ib.mig.url")} htmlFor="mig-url" hint={t("ib.mig.urlHint")}><input id="mig-url" className="input" maxLength={300} value={url} onChange={(e) => setUrl(e.target.value)} /></Field>
                    <Field label={t("ib.mig.apiKey")} htmlFor="mig-key" hint={t("ib.mig.apiKeyHint")}><input id="mig-key" type="password" className="input" autoComplete="off" maxLength={200} value={key} onChange={(e) => setKey(e.target.value)} /></Field>
                    <div><Button type="submit" variant="primary" icon={Play} pending={pending === "start"}>{t("ib.mig.start")}</Button></div>
                  </form>
                ) : null}
              </>
            )}
    </div>
  );
}
