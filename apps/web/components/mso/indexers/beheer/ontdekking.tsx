"use client";

import { KeyRound, Radar } from "lucide-react";
import { useState } from "react";

import { Button, Field, InlineState, StatusChip, type Tone } from "@/components/mg/primitives";
import { ResourceView, StateView } from "@/components/mg/states";
import { useAction } from "@/lib/api/actions";
import { useResource, type Resource } from "@/lib/api/hooks";
import { KLASSEN, type CatalogEntry, type CatalogList, type DiscoveryStatus, type Inbox, type Klasse, type Stand } from "@/lib/api/indexerbeheer";
import type { Protocol } from "@/lib/api/search";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { useSession } from "@/lib/session";

// Stand is een levensfase, geen gemeten gezondheid: alleen quarantaine krijgt de waarschuwingsvorm (Peil §4).
const STAND_TONE: Record<Stand, Tone> = { ontdekt: "info", wacht_op_jou: "approval", proef: "accent", actief: "success", quarantaine: "warning", uit: "neutral" };

export function KlasseChip({ klasse, naam }: { klasse: Klasse | null; naam?: string }) {
  if (!klasse) return null;
  return <StatusChip tone={klasse === "K8" ? "danger" : "neutral"} icon={klasse === "K8" ? undefined : null} title={naam}>{klasse}{naam ? ` · ${naam}` : ""}</StatusChip>;
}

function StandChip({ stand }: { stand: Stand | null }) {
  const { t } = useI18n();
  if (!stand) return <StatusChip tone="unknown">{t("status.unknown")}</StatusChip>;
  return <StatusChip tone={STAND_TONE[stand] ?? "neutral"} icon={stand === "actief" || stand === "quarantaine" ? undefined : null}>{t(`ib.stand.${stand}` as MessageKey)}</StatusChip>;
}

/** Eén handeling op een catalogusregel; alleen een beheerder mag dit (de kern dwingt het ook af). */
function useRegelActie(reload: () => Promise<void> | void) {
  const { t } = useI18n();
  const { run, pending } = useAction();
  const doe = async (id: string, actie: "choose" | "activate" | "disable" | "reactivate") => {
    await run(`${actie}-${id}`, "post", `/discovery/entries/${encodeURIComponent(id)}/${actie}`,
      actie === "disable" ? { reason: t("ib.redenEigenaar") } : undefined, t(`ib.cat.gedaan.${actie}`));
    await reload();
  };
  return { doe, pending };
}

function RegelKnoppen({ e, reload }: { e: Pick<CatalogEntry, "id" | "label" | "lifecycle" | "access_class">; reload: () => Promise<void> | void }) {
  const { t } = useI18n();
  const { can } = useSession();
  const { doe, pending } = useRegelActie(reload);
  if (e.access_class === "K8") return <span className="t-2">{t("ib.cat.geblokkeerd")}</span>;
  const acties: Array<"choose" | "activate" | "disable" | "reactivate"> = e.lifecycle === "ontdekt" || e.lifecycle === null ? ["choose"]
    : e.lifecycle === "wacht_op_jou" ? ["activate", "disable"] : e.lifecycle === "proef" ? ["activate", "disable"]
      : e.lifecycle === "actief" ? ["disable"] : ["reactivate"];
  return (
    <span className="flex flex-wrap gap-2">
      {acties.map((a) => (
        <Button key={a} size="sm" variant={a === "disable" ? "ghost" : "secondary"} disabled={!can("admin")} title={!can("admin") ? t("ib.alleenBeheerder") : undefined}
          pending={pending === `${a}-${e.id}`} onClick={() => void doe(e.id, a)}>
          {t(`ib.cat.actie.${a}`)}<span className="sr-only"> {e.label}</span>
        </Button>
      ))}
    </span>
  );
}

/**
 * "Wacht op jou": vragen van de ontdekking (account, sleutel, akkoord) en toestemmingen die het indexeronderhoud vraagt.
 * Elk besluit gaat naar `POST /indexer-autopilot/inbox/{id}/decide`; alleen een beheerder mag beslissen.
 */
export function InboxInhoud({ inbox }: { inbox: Resource<Inbox> }) {
  const { t } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  // de sleutel leeft alleen in dit veld tot het versturen; hij wordt nergens bewaard of teruggelezen
  const [sleutels, setSleutels] = useState<Record<string, string>>({});
  const besluit = async (id: string, decision: "approve" | "dismiss" | "snooze") => {
    const secret = decision === "approve" ? sleutels[id] || undefined : undefined;
    const ok = await run(`${decision}-${id}`, "post", `/indexer-autopilot/inbox/${encodeURIComponent(id)}/decide`, { decision, ...(secret ? { secret } : {}) }, t(`ib.inbox.gedaan.${decision}`));
    if (ok) { setSleutels((s) => ({ ...s, [id]: "" })); await inbox.reload(); }
  };
  const isAdmin = can("admin");
  return (
    <ResourceView resource={inbox} endpoint="GET /api/v1/indexer-autopilot/inbox" compact isEmpty={(d) => d.items.length === 0}
      empty={<StateView kind="empty" compact title={t("ib.inbox.leeg")} body={t("ib.inbox.leegUitleg")} />}>
      {(d) => (
        <div className="list">
          {d.items.map((i) => (
            <div key={i.item_id} className="list-row list-row--wrap" style={{ alignItems: "flex-start" }} data-testid={`inbox-${i.item_id}`}>
              <div className="list-main">
                <div className="list-title row wrap" style={{ gap: 6 }}>{i.label}<KlasseChip klasse={i.access_class} /></div>
                <dl className="kv" style={{ marginTop: 6 }}>
                  <dt>{t("ib.inbox.vraag")}</dt><dd><strong>{i.title}</strong> {i.ask}</dd>
                  <dt>{t("ib.inbox.waarom")}</dt><dd>{i.why}</dd>
                  <dt>{t("ib.inbox.nietsDoen")}</dt><dd>{i.if_ignored}</dd>
                </dl>
                {!isAdmin ? <div className="mt-2"><InlineState tone="neutral">{t("ib.alleenBeheerder")}</InlineState></div>
                  : i.needs_secret && i.can_approve ? (
                    <div className="mt-2">
                      <Field label={t("ib.inbox.sleutel")} htmlFor={`sleutel-${i.item_id}`} hint={t("ib.inbox.sleutelHint")}>
                        <input id={`sleutel-${i.item_id}`} type="password" className="input" autoComplete="off" maxLength={4000} value={sleutels[i.item_id] ?? ""}
                          onChange={(e) => setSleutels((s) => ({ ...s, [i.item_id]: e.target.value }))} />
                      </Field>
                    </div>
                  ) : null}
              </div>
              <div className="list-aside">
                {!i.can_approve ? <span className="t-2">{t("ib.inbox.nietGoedTeKeuren")}</span> : (
                  <Button size="sm" icon={i.needs_secret ? KeyRound : undefined} disabled={!isAdmin || (i.needs_secret && !sleutels[i.item_id])} pending={pending === `approve-${i.item_id}`} onClick={() => void besluit(i.item_id, "approve")}>
                    {t(i.needs_secret ? "ib.inbox.sleutelOpslaan" : "ib.inbox.goedkeuren")}<span className="sr-only"> {i.label}</span>
                  </Button>
                )}
                <Button size="sm" variant="ghost" disabled={!isAdmin} pending={pending === `snooze-${i.item_id}`} onClick={() => void besluit(i.item_id, "snooze")}>{t("ib.inbox.later")}<span className="sr-only"> {i.label}</span></Button>
                <Button size="sm" variant="ghost" disabled={!isAdmin} pending={pending === `dismiss-${i.item_id}`} onClick={() => void besluit(i.item_id, "dismiss")}>{t("ib.inbox.wegzetten")}<span className="sr-only"> {i.label}</span></Button>
              </div>
            </div>
          ))}
        </div>
      )}
    </ResourceView>
  );
}

function CatalogusTabel({ items, reload }: { items: CatalogEntry[]; reload: () => Promise<void> | void }) {
  const { t, relative } = useI18n();
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label={t("ib.tabelScroll")}>
      <table className="table table--compact table--stack">
        <thead><tr>
          <th>{t("ib.cat.indexer")}</th><th>{t("ib.cat.toegang")}</th><th>{t("ib.cat.kosten")}</th><th>{t("ib.cat.herkomst")}</th>
          <th>{t("ib.cat.stand")}</th><th>{t("ib.cat.handeling")}</th>
        </tr></thead>
        <tbody>{items.map((e) => (
          <tr key={e.id} data-testid={`catalogus-${e.id}`}>
            <td className="cell-primary">{e.label}<div className="t-2">{e.adapter} · {e.protocol}</div></td>
            <td data-label={t("ib.cat.toegang")}><KlasseChip klasse={e.access_class} naam={e.class_name} /><div className="t-2">{e.class_reason ?? e.class_meaning}</div></td>
            <td data-label={t("ib.cat.kosten")}>{e.indexer_cost}</td>
            <td data-label={t("ib.cat.herkomst")}>{e.catalog}<div className="t-2">{t("ib.cat.vertrouwen", { trust: e.trust || "—" })}{e.license ? ` · ${e.license}` : ""}</div></td>
            <td data-label={t("ib.cat.stand")}><StandChip stand={e.lifecycle} />
              {e.reason || e.last_error ? <div className="t-2">{e.reason ?? e.last_error}</div> : null}
              {e.last_probe_at ? <div className="t-2">{t("ib.cat.beproefd", { age: relative(e.last_probe_at) })}</div> : null}</td>
            <td data-label={t("ib.cat.handeling")}><RegelKnoppen e={e} reload={reload} /></td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

/** Ontdekking en catalogus: stand van de laatste ronde, "Nu ontdekken" en de catalogus met toegangsklasse K1–K8. */
export function CatalogusInhoud({ protocol, onChanged }: { protocol: Protocol; onChanged?: () => Promise<void> | void }) {
  const { t, num, relative } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const [klasse, setKlasse] = useState<Klasse | "">("");
  const status = useResource<DiscoveryStatus>("/discovery/status", undefined, 60_000);
  const lijst = useResource<CatalogList>("/discovery/catalog", { protocol, access_class: klasse });
  const ontdek = async () => {
    if (await run("ontdek", "post", "/discovery/run", undefined, t("ib.cat.rondeGestart"))) await Promise.all([status.reload(), lijst.reload()]);
  };
  const laatste = status.data?.last_run;
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3 px-4 py-3">
        <div className="text-sm text-muted-foreground" role="status">
          {status.data ? (
            <>{t(status.data.enabled ? "ib.cat.periodiekAan" : "ib.cat.periodiekUit", { uren: num(status.data.interval_h) })} · {laatste?.started_at ? t("ib.cat.laatsteRonde", { age: relative(laatste.finished_at ?? laatste.started_at) }) : t("ib.cat.nogGeenRonde")}</>
          ) : status.loading ? null : t("ib.cat.statusOnbekend")}
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <Field label={t("ib.cat.filter")} htmlFor={`klasse-${protocol}`}>
            <select id={`klasse-${protocol}`} className="select" value={klasse} onChange={(e) => setKlasse(e.target.value as Klasse | "")}>
              <option value="">{t("ib.cat.alleKlassen")}</option>
              {KLASSEN.map((k) => <option key={k} value={k}>{k}{status.data ? ` (${num(status.data.by_class[k] ?? 0)})` : ""}</option>)}
            </select>
          </Field>
          <Button variant="primary" icon={Radar} disabled={!can("operator")} title={!can("operator") ? t("zoeken.operatorOnly") : undefined}
            pending={pending === "ontdek"} onClick={() => void ontdek()}>{t("ib.cat.nuOntdekken")}</Button>
        </div>
      </div>
      <ResourceView resource={lijst} endpoint="GET /api/v1/discovery/catalog" compact isEmpty={(d) => d.items.length === 0}
        empty={<StateView kind="empty" compact title={t("ib.cat.leeg")} body={t("ib.cat.leegUitleg")} />}>
        {(d) => <CatalogusTabel items={d.items} reload={async () => { await Promise.all([lijst.reload(), onChanged?.()]); }} />}
      </ResourceView>
    </>
  );
}

/** Quarantaine: bronnen die MSO uit voorzorg heeft stilgezet, met de reden en een knop om terug te zetten. */
export function QuarantaineInhoud({ protocol, onChanged }: { protocol: Protocol; onChanged?: () => Promise<void> | void }) {
  const { t } = useI18n();
  const lijst = useResource<CatalogList>("/discovery/catalog", { protocol, lifecycle: "quarantaine" });
  return (
    <ResourceView resource={lijst} endpoint="GET /api/v1/discovery/catalog" compact isEmpty={(d) => d.items.length === 0}
      empty={<StateView kind="empty" compact title={t("ib.quarantaine.leeg")} />}>
      {(d) => <CatalogusTabel items={d.items} reload={async () => { await Promise.all([lijst.reload(), onChanged?.()]); }} />}
    </ResourceView>
  );
}
