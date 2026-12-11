"use client";

import { CircleHelp, Download, FileCheck2, FlaskConical, Plus, Undo2 } from "lucide-react";
import { useState } from "react";

import { Button, Field, InlineState, Modal, Segmented, StatusChip } from "@/components/mg/primitives";
import { ResourceView, StateView } from "@/components/mg/states";
import { useToast } from "@/components/mg/toast";
import { useAction } from "@/lib/api/actions";
import { useResource } from "@/lib/api/hooks";
import type {
  DefinitionInstallResult, DefinitionOverview, DefinitionValidateResult, ProfileList, Ranking, ScoreDetail, SearchBudget, TrialResult,
} from "@/lib/api/indexerbeheer";
import { useI18n } from "@/lib/i18n";
import { useSession } from "@/lib/session";

/** Score 0–1 → "72 van 100"; zonder meting nooit een getal. */
function Score({ score }: { score: number | null }) {
  const { t, num } = useI18n();
  return score === null ? <StatusChip tone="unknown">{t("ib.nogNietGemeten")}</StatusChip> : <strong className="num">{t("ib.score.van100", { score: num(Math.round(score * 100)) })}</strong>;
}

function ScoreUitleg({ sourceId, category }: { sourceId: string; category: string }) {
  const { t } = useI18n();
  const detail = useResource<ScoreDetail>(`/scoring/sources/${sourceId.split("/").map(encodeURIComponent).join("/")}`, { category });
  return (
    <ResourceView resource={detail} endpoint="GET /api/v1/scoring/sources/{id}" compact>
      {(d) => (
        <div className="stack-sm px-4 py-3" data-testid={`score-uitleg-${sourceId}`}>
          <p className="m-0">{d.explanation.summary}</p>
          {d.explanation.drags.length ? <ul className="m-0 pl-5">{d.explanation.drags.map((x) => <li key={x.sentence}>{x.sentence}</li>)}</ul> : null}
          <details>
            <summary className="focus-ring inline-flex min-h-touch cursor-pointer items-center text-sm font-semibold">{t("ib.score.dimensies")}</summary>
            <ul className="m-0 pl-5 text-sm">{d.explanation.dimensions.map((x) => <li key={x.key}>{x.sentence}</li>)}</ul>
          </details>
          <div>
            <div className="label">{t("ib.score.perCategorie")}</div>
            <dl className="kv">
              {Object.entries(d.per_category).map(([c, s]) => (
                <div key={c} style={{ display: "contents" }}><dt>{c}</dt><dd><Score score={s.score} /> <span className="t-2">{s.score === null ? "" : s.verdict}</span></dd></div>
              ))}
            </dl>
          </div>
        </div>
      )}
    </ResourceView>
  );
}

/** Prestatietabel per doelgroep (Films, Series, Anime, 4K, Oud, Nieuw …) met per indexer "Waarom deze score?". */
export function PrestatiesInhoud() {
  const { t, num } = useI18n();
  const [category, setCategory] = useState("totaal");
  const [open, setOpen] = useState<string | null>(null);
  const ranking = useResource<Ranking>("/scoring", { category });
  const cats = ranking.data?.categories;
  return (
    <>
      {cats ? (
        <div className="px-4 pt-3">
          <Segmented label={t("ib.score.doelgroep")} value={category} onChange={(c) => { setCategory(c); setOpen(null); }}
            options={Object.entries(cats).map(([value, label]) => ({ value, label }))} />
          <p className="mt-1.5 mb-0 text-sm text-muted-foreground">{t("ib.score.venster", { dagen: num(ranking.data?.window_days ?? null) })}</p>
        </div>
      ) : null}
      <ResourceView resource={ranking} endpoint="GET /api/v1/scoring" compact isEmpty={(d) => d.items.length === 0}
        empty={<StateView kind="empty" compact title={t("ib.score.leeg")} body={t("ib.score.leegUitleg")} />}>
        {(d) => (
          <div className="list">
            {d.items.map((i) => (
              <div key={i.source_id} data-testid={`score-${i.source_id}`}>
                <div className="list-row list-row--wrap">
                  <div className="list-main">
                    <div className="list-title row wrap" style={{ gap: 6 }}>{i.label}
                      {i.pinned ? <StatusChip tone="neutral">{t("ib.score.vastgezet")}</StatusChip> : null}
                      {!i.enabled ? <StatusChip tone="neutral" icon={null}>{t("ib.uit")}</StatusChip> : null}
                    </div>
                    <div className="list-sub" style={{ whiteSpace: "normal" }}>{i.summary}</div>
                  </div>
                  <div className="list-aside">
                    <Score score={i.score} />
                    {i.score !== null ? <span className="t-2">{i.verdict} · {i.basis}</span> : null}
                    <Button size="sm" icon={CircleHelp} aria-expanded={open === i.source_id} onClick={() => setOpen(open === i.source_id ? null : i.source_id)}>
                      {t("ib.score.waarom")}<span className="sr-only"> {i.label}</span>
                    </Button>
                  </div>
                </div>
                {open === i.source_id ? <ScoreUitleg sourceId={i.source_id} category={d.category} /> : null}
              </div>
            ))}
          </div>
        )}
      </ResourceView>
    </>
  );
}

/** Grens van de kern (parser.MAX_BYTES); een groter bestand wordt niet eens ingelezen. */
const MAX_DEFINITIE_BYTES = 64 * 1024;

/** Eén Cardigann-YAML-definitie plakken of inlezen, droog keuren en daarna installeren en activeren (beheerder). */
function DefinitieToevoegen({ onClose, onInstalled }: { onClose: () => void; onInstalled: () => Promise<void> | void }) {
  const { t } = useI18n();
  const toast = useToast();
  const { run, pending } = useAction();
  const [content, setContent] = useState("");
  const [keuring, setKeuring] = useState<DefinitionValidateResult | null>(null);
  const [fout, setFout] = useState<string | null>(null);
  const wijzig = (tekst: string) => { setContent(tekst); setKeuring(null); setFout(null); };
  const leesBestand = async (f: File | undefined) => {
    if (!f) return;
    if (f.size > MAX_DEFINITIE_BYTES) { setKeuring(null); setFout(t("ib.def.teGroot")); return; }
    wijzig(await f.text());
  };
  const controleer = async () => {
    setKeuring(null);
    const r = await run<DefinitionValidateResult>("controleer", "post", "/definitions/validate", { content });
    if (r) setKeuring(r);
  };
  const installeer = async () => {
    const r = await run<DefinitionInstallResult>("installeer", "post", "/definitions/install", { content, activate: true });
    if (!r) return;
    const wat = { label: r.label || r.id, versie: String(r.version), stand: r.state };
    if (r.state === "quarantaine") toast.push("info", t("ib.def.inQuarantaine", wat), t("ib.def.inQuarantaineUitleg"));
    else toast.push("success", t("ib.def.geinstalleerd", wat));
    await onInstalled();
    onClose();
  };
  const leeg = !content.trim();
  return (
    <Modal open wide onClose={onClose} title={t("ib.def.toevoegen")}
      footer={<>
        <Button onClick={onClose}>{t("action.cancel")}</Button>
        <Button icon={FileCheck2} disabled={leeg || pending === "installeer"} pending={pending === "controleer"} onClick={() => void controleer()}>{t("ib.def.controleren")}</Button>
        <Button variant="primary" icon={Download} disabled={leeg || pending === "controleer" || keuring?.valid === false} pending={pending === "installeer"}
          onClick={() => void installeer()}>{t("ib.def.installeren")}</Button>
      </>}>
      <div className="stack">
        <p className="m-0 t-2">{t("ib.def.toevoegenUitleg")}</p>
        <Field label={t("ib.def.bestand")} htmlFor="def-bestand">
          <input id="def-bestand" type="file" className="input" accept=".yml,.yaml,.txt" onChange={(e) => void leesBestand(e.target.files?.[0])} />
        </Field>
        <Field label={t("ib.def.inhoud")} htmlFor="def-inhoud">
          <textarea id="def-inhoud" className="input mono" rows={14} spellCheck={false} maxLength={MAX_DEFINITIE_BYTES} value={content}
            placeholder={"id: voorbeeld\nname: Voorbeeld\nlinks:\n  - https://voorbeeld.example/\n…"} onChange={(e) => wijzig(e.target.value)} />
        </Field>
        {fout ? <InlineState tone="danger" role="alert">{fout}</InlineState> : null}
        {keuring ? (
          <InlineState tone={keuring.valid ? "success" : "danger"} role="status">
            {keuring.valid ? (
              <>
                <strong>{t("ib.def.geldig", { id: keuring.id ?? "—" })}</strong>
                <dl className="kv mt-1 mb-0">
                  <dt>{t("ib.def.hosts")}</dt><dd className="mono">{keuring.hosts?.join(", ") || "—"}</dd>
                  <dt>{t("ib.def.antwoord")}</dt><dd>{keuring.response ?? "—"}</dd>
                  <dt>{t("ib.def.velden")}</dt><dd>{keuring.fields?.join(", ") || "—"}</dd>
                </dl>
              </>
            ) : (
              <>
                <strong>{t("ib.def.ongeldig", { reden: keuring.reason ?? "—" })}</strong>
                {keuring.message ? <div>{keuring.message}</div> : null}
              </>
            )}
          </InlineState>
        ) : null}
      </div>
    </Modal>
  );
}

/** Definitie-updates: versies met hun fase (quarantaine, staged, canary, actief), wijzigingslog, vrijgeven en terugdraaien. */
export function DefinitiesInhoud() {
  const { t, num } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const lijst = useResource<DefinitionOverview>("/definitions");
  const [toevoegen, setToevoegen] = useState(false);
  const doe = async (key: string, path: string, body: unknown, ok: string) => { await run(key, "post", path, body, ok); await lijst.reload(); };
  const isAdmin = can("admin");
  const toevoegKnop = isAdmin ? <Button size="sm" icon={Plus} onClick={() => setToevoegen(true)}>{t("ib.def.toevoegen")}</Button> : undefined;
  return (
    <>
      {toevoegen ? <DefinitieToevoegen onClose={() => setToevoegen(false)} onInstalled={lijst.reload} /> : null}
      <ResourceView resource={lijst} endpoint="GET /api/v1/definitions" compact isEmpty={(d) => d.items.length === 0}
        empty={<StateView kind="empty" compact title={t("ib.def.leeg")} body={t("ib.def.leegUitleg")} action={toevoegKnop} />}>
        {(d) => (
          <>
            {toevoegKnop ? <div className="flex justify-end px-4 pt-3">{toevoegKnop}</div> : null}
            <div className="list">
              {d.items.map((item) => {
                const pad = `/definitions/${encodeURIComponent(item.id)}`;
                return (
                  <div key={item.id} className="list-row list-row--wrap" style={{ alignItems: "flex-start" }} data-testid={`definitie-${item.id}`}>
                    <div className="list-main">
                      <div className="list-title row wrap" style={{ gap: 6 }}>{item.label || item.id}
                        {item.protocol ? <StatusChip tone="neutral" icon={null} outline>{item.protocol}</StatusChip> : null}
                        {item.stale ? <StatusChip tone="stale">{t("ib.def.verouderd")}</StatusChip> : null}</div>
                      <div className="list-sub">{item.label ? <span className="mono">{item.id} · </span> : null}{t("ib.def.register", { register: item.register, trust: item.trust || "—" })}</div>
                      {item.links?.[0] ? <div className="list-sub mono">{item.links[0]}</div> : null}
                      <ul className="mt-1.5 mb-0 list-none p-0">
                        {item.versions.map((v) => (
                          <li key={v.version} className="flex flex-wrap items-center gap-2 py-0.5">
                            <span className="num">{t("ib.def.versie", { n: num(v.version) })}</span>
                            <StatusChip tone={v.state === "quarantaine" ? "warning" : "neutral"} icon={v.state === "quarantaine" ? undefined : null}>{v.state}</StatusChip>
                            {v.state === "quarantaine" ? (
                              <Button size="sm" disabled={!isAdmin} pending={pending === `rel-${item.id}-${v.version}`}
                                onClick={() => void doe(`rel-${item.id}-${v.version}`, `${pad}/versions/${v.version}/release`, undefined, t("ib.def.vrijgegeven"))}>{t("ib.def.vrijgeven")}</Button>
                            ) : v.state === "staged" || v.state === "canary" ? (
                              <Button size="sm" disabled={!isAdmin} pending={pending === `pro-${item.id}-${v.version}`}
                                onClick={() => void doe(`pro-${item.id}-${v.version}`, `${pad}/versions/${v.version}/promote`, undefined, t("ib.def.doorgezet"))}>{t("ib.def.doorzetten")}</Button>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                      {item.changelog.length ? (
                        <details className="mt-1">
                          <summary className="focus-ring inline-flex min-h-touch cursor-pointer items-center text-sm font-semibold">{t("ib.def.changelog", { n: num(item.changelog.length) })}</summary>
                          <ul className="m-0 pl-5 text-sm">{item.changelog.map((c, i) => <li key={i}>{typeof c === "string" ? c : Object.values(c).filter((x) => typeof x === "string" || typeof x === "number").join(" · ")}</li>)}</ul>
                        </details>
                      ) : null}
                    </div>
                    <div className="list-aside">
                      <Button size="sm" icon={Undo2} disabled={!isAdmin || item.versions.length < 2} title={!isAdmin ? t("ib.alleenBeheerder") : undefined} pending={pending === `rb-${item.id}`}
                        onClick={() => void doe(`rb-${item.id}`, `${pad}/rollback`, { reason: t("ib.redenEigenaar") }, t("ib.def.teruggedraaid"))}>
                        {t("action.rollback")}<span className="sr-only"> {item.id}</span>
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </ResourceView>
    </>
  );
}

/** De zoekprofielen van de orchestrator, het API-quotum van vandaag en een zoekproef (echt of alleen het plan). */
export function ZoekprofielenInhoud() {
  const { t, num } = useI18n();
  const { can } = useSession();
  const { run, pending } = useAction();
  const profielen = useResource<ProfileList>("/search-orchestrator/profiles");
  const budget = useResource<SearchBudget>("/search-orchestrator/budget", undefined, 60_000);
  const [profiel, setProfiel] = useState("");
  const [q, setQ] = useState("");
  const [droog, setDroog] = useState(true);
  const [uitslag, setUitslag] = useState<TrialResult | null>(null);
  const proef = async () => {
    setUitslag(null);
    const r = await run<TrialResult>("proef", "post", "/search-orchestrator/trial-search", { q, profile: profiel || undefined, dry_run: droog });
    if (r) { setUitslag(r); await budget.reload(); }
  };
  const today = budget.data?.today;
  return (
    <div className="stack px-4 py-3">
      <div>
        <div className="label">{t("ib.zoek.quotum")}</div>
        {today ? <p className="m-0" data-testid="zoek-quotum">{t("ib.zoek.quotumVandaag", { zoek: num(today.searches), verzoeken: num(today.requests), proef: num(today.trial), max: num(budget.data?.max_sources_per_search ?? null) })}</p>
          : budget.loading ? null : <InlineState tone="unknown">{t("ib.nogNietGemeten")}</InlineState>}
      </div>
      <ResourceView resource={profielen} endpoint="GET /api/v1/search-orchestrator/profiles" compact>
        {(d) => (
          <>
            <div className="table-wrap" tabIndex={0} role="region" aria-label={t("ib.tabelScroll")}>
              <table className="table table--compact table--stack">
                <thead><tr><th>{t("ib.zoek.profiel")}</th><th className="num">{t("ib.zoek.bronnen")}</th><th className="num">{t("ib.zoek.tijd")}</th><th className="num">{t("ib.zoek.verzoeken")}</th><th className="num">{t("ib.zoek.vandaag")}</th></tr></thead>
                <tbody>{d.items.map((p) => (
                  <tr key={p.key} data-testid={`profiel-${p.key}`}>
                    <td className="cell-primary">{p.label}{p.key === d.default ? <> <StatusChip tone="neutral" icon={null}>{t("ib.zoek.standaard")}</StatusChip></> : null}<div className="t-2">{p.description}</div></td>
                    <td data-label={t("ib.zoek.bronnen")} className="num">{num(p.top_k)}</td>
                    <td data-label={t("ib.zoek.tijd")} className="num">{num(p.time_budget_s)} s</td>
                    <td data-label={t("ib.zoek.verzoeken")} className="num">{num(p.max_requests)}</td>
                    <td data-label={t("ib.zoek.vandaag")} className="num">{budget.data ? num(budget.data.per_profile[p.key]?.searches ?? 0) : "—"}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
            <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void proef(); }}>
              <Field label={t("ib.zoek.zoekterm")} htmlFor="zoekproef-q"><input id="zoekproef-q" className="input" maxLength={300} value={q} onChange={(e) => setQ(e.target.value)} /></Field>
              <Field label={t("ib.zoek.profiel")} htmlFor="zoekproef-profiel">
                <select id="zoekproef-profiel" className="select" value={profiel || d.default} onChange={(e) => setProfiel(e.target.value)}>
                  {d.items.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
                </select>
              </Field>
              <label className="choice min-h-touch items-center"><input type="checkbox" checked={droog} onChange={(e) => setDroog(e.target.checked)} /><span>{t("ib.zoek.droog")}</span></label>
              <Button type="submit" icon={FlaskConical} disabled={!can("operator") || !q.trim()} title={!can("operator") ? t("zoeken.operatorOnly") : undefined} pending={pending === "proef"}>{t("ib.zoek.proef")}</Button>
            </form>
          </>
        )}
      </ResourceView>
      {uitslag ? (
        <div role="status" data-testid="zoekproef-uitslag">
          <InlineState tone="neutral">
            {uitslag.dry_run ? t("ib.zoek.planKlaar") : t("ib.zoek.uitslag", { n: num(uitslag.items?.length ?? 0), verzoeken: num(uitslag.budget?.requests?.used ?? null) })}
            {uitslag.sources?.length ? <ul className="mt-1 mb-0 pl-5">{uitslag.sources.map((s) => <li key={s.source_id}>{s.label ?? s.source_id}: {s.status}{typeof s.count === "number" ? ` (${num(s.count)})` : ""}</li>)}</ul> : null}
            {uitslag.plan ? <pre className="mt-1 mb-0 max-h-64 overflow-auto text-sm whitespace-pre-wrap">{JSON.stringify(uitslag.plan, null, 2)}</pre> : null}
          </InlineState>
        </div>
      ) : null}
    </div>
  );
}
