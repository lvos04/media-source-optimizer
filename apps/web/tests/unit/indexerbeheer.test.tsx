// @vitest-environment jsdom
// Indexerbeheer (G2-4, aansluiting G3A): de antwoorden hieronder hebben exact de vorm van de echte routes in apps/core
// (/indexer-autopilot, /indexer-costs, /overview.indexer_engine). Eerlijke lege staten, inklapbaarheid, hoofdschakelaar en de goedkeuringsstap van de Prowlarr-overstap.
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IndexerAutopilotKaart } from "@/components/mso/indexers/beheer/autopilot";
import { IndexerBeheer } from "@/components/mso/indexers/beheer/beheer";
import { MigratieInhoud } from "@/components/mso/indexers/beheer/migratie";
import { INKLAP_PREFIX, InklapbareSectie, InklapGroep } from "@/components/mso/inklapbaar";
import { IndexerStatsSectie } from "@/components/mso/overview/indexer-stats";
import { AppShell } from "@/components/shell/app-shell";
import { besparingsBereik, indexerStats, kostenSoort, type AutopilotStatus, type IndexerCostsOverview, type IndexerEngine, type Savings } from "@/lib/api/indexerbeheer";
import type { IndexerSource } from "@/lib/api/search";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => router, usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a>,
}));

let root: Root;
/** Antwoorden per pad (zonder /api/v1); wat hier niet staat bestaat niet in de kern (404 "Not Found"). */
let antwoorden: Record<string, unknown>;
let verzonden: Array<{ pad: string; body: unknown }>;
const perTestId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const sectie = (id: string) => document.querySelector<HTMLElement>(`[data-inklap="${id}"]`);

beforeEach(() => {
  antwoorden = {
    "/setup/status": { setup_required: false, admin_exists: true },
    "/auth/me": { user: { username: "proef", role: "admin" } },
    "/system/health": { status: "healthy", components: [] },
    "/system/mode": { mode: "manage", paused: false },
  };
  verzonden = [];
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const pad = url.split("?")[0].replace("/api/v1", "");
    if (init?.method && init.method !== "GET") {
      verzonden.push({ pad, body: init.body ? JSON.parse(String(init.body)) : null });
      return Response.json(antwoorden[`${init.method} ${pad}`] ?? {});
    }
    return pad in antwoorden ? Response.json(antwoorden[pad]) : Response.json({ detail: "Not Found" }, { status: 404 });
  });
  const container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function toon(pagina: ReactNode, pad = "/") {
  window.history.replaceState(null, "", pad);
  await act(async () => { root.render(<AppShell>{pagina}</AppShell>); });
}
/** jsdom klapt <details> niet zelf open bij een klik: zet de stand en meld het zoals de browser dat doet. */
async function klap(id: string, open: boolean) {
  const details = sectie(id)?.querySelector("details");
  if (!details) throw new Error(`Sectie ontbreekt: ${id}`);
  await act(async () => { details.open = open; details.dispatchEvent(new Event("toggle")); });
}
async function klik(el: Element | null | undefined) {
  if (!el) throw new Error("Element ontbreekt");
  await act(async () => { (el as HTMLElement).click(); });
}
const knop = (container: ParentNode, label: string) => [...container.querySelectorAll("button")].find((el) => el.textContent?.startsWith(label));

const bron = (over: Partial<IndexerSource>): IndexerSource => ({
  id: "a", kind: "nzb_indexer", label: "A", origin: "direct", protocol: "usenet", scopes: ["normal"], private: false, enabled: true,
  reliability: null, reliability_detail: null, untagged: false, is_mso: false, stats: null, updated_at: "2026-01-01T00:00:00Z", ...over,
});

// Vormen van de kern: AUTOPILOT.status(), overview.indexer_engine_block() en indexer_costs.overview().
const status = (over: Partial<AutopilotStatus> = {}): AutopilotStatus => ({
  auto_manage_indexers: false, auto_manage_free_indexers: false, mode: "advies", effective_mode: "advies", read_only: false,
  emergency_stop: false, last_cycle_at: null, cooldown_active: false, pending_inbox_count: 0, recent_actions_count: 0, overrides: [],
  settings: { min_samples: 10, window_h: 24, transient_ratio_pct: 50, permanent_after_h: 24, cooldown_min: 120, max_changes_per_window: 3,
    retest_interval_min: 60, recover_ok: 2, quota_guard_pct: 90, unsafe_max_pct: 20, experiment_eval_h: 24, experiment_min_drop_pct: 10 },
  ...over,
});
const engine = (over: Partial<IndexerEngine> = {}): IndexerEngine => ({
  available: true,
  indexers: { total: 0, active: 0, trial: 0, auto_managed: 0, native_adapter: 0, free: 0, paid: 0, problem: 0, breakers_open: [] },
  discovery: { new: 0, waiting_for_you: 0 },
  search: { window_h: 24, requests: 0, with_results: 0, success_ratio: null },
  coverage: { own_releases: 0, unique_releases: 0 },
  mediaguard_sync: { available: false, mode: "standalone", wanted_synced_at: null, partial: false },
  prowlarr: { configured: false, used_for_search: false, used_for_feed: false, indexers: 0, dependency: "geen", reason: "Prowlarr wordt niet gebruikt voor zoeken; MSO zoekt met eigen indexers" },
  ...over,
});
const besparing = (over: Partial<Savings> = {}): Savings => ({
  min_monthly_eur: 0, expected_monthly_eur: 0, max_monthly_eur: 0, confidence_level: "onbekend", sample_days: 0, notices: [], explanation: "", ...over,
});
const kostenOverzicht = (over: Partial<IndexerCostsOverview> = {}): IndexerCostsOverview => ({
  period_days: 30, savings: besparing(), notices: [],
  recommendations: { mogelijk_overbodig: [], simulatie_nodig: [], simulatie_loopt: [], aantoonbare_unieke_waarde: [], gratis_aanvullende_dekking: [], onvoldoende_meetgegevens: [] },
  ...over,
});

describe("eerlijke cijfers (indexerStats)", () => {
  it("geeft zonder bronnen nergens een getal", () => {
    const s = indexerStats({});
    for (const [k, v] of Object.entries(s)) if (k !== "zoekBasis") expect(v, k).toBeNull();
  });
  it("geeft geen getal als de kern het blok niet kon berekenen", () => {
    expect(indexerStats({ engine: { ...engine(), available: false, reason: "Indexergegevens konden niet worden gelezen" } }).actief).toBeNull();
  });
  it("geeft bij lege antwoorden een eerlijke 0 en geen verzonnen succes, dekking of besparing", () => {
    const s = indexerStats({ engine: engine(), autopilot: status(), indexerCosts: kostenOverzicht() });
    expect(s).toMatchObject({ actief: 0, beheerd: 0, gratis: 0, betaald: 0, problemen: 0, nieuw: 0, acties: 0, prowlarrBronnen: 0 });
    expect(s.zoeksucces).toBeNull();
    expect(s.dekking).toBeNull();
    expect(s.besparing).toBeNull();
  });
  it("neemt de gemeten waarden van de kern over", () => {
    const e = engine();
    const s = indexerStats({
      engine: { ...e, indexers: { ...e.indexers, total: 5, active: 4, auto_managed: 3, free: 3, paid: 1, problem: 1 }, discovery: { new: 2, waiting_for_you: 1 },
        search: { window_h: 24, requests: 40, with_results: 30, success_ratio: 0.75 }, coverage: { own_releases: 20, unique_releases: 5 },
        prowlarr: { ...e.prowlarr, configured: true, indexers: 2, dependency: "gedeeltelijk" } },
      autopilot: status({ recent_actions_count: 6 }),
    });
    expect(s).toMatchObject({ actief: 4, beheerd: 3, gratis: 3, betaald: 1, problemen: 1, nieuw: 2, zoeksucces: 0.75, zoekBasis: 40, dekking: 0.25, acties: 6, prowlarrBronnen: 2 });
  });
  it("houdt gratis, betaald en onbekende prijs uit elkaar en toont een besparing alleen met kandidaten", () => {
    expect(kostenSoort({ billing: null, amount_cents: null })).toBe("onbekend");
    expect(kostenSoort({ billing: "monthly", amount_cents: 0 })).toBe("gratis");
    expect(kostenSoort({ billing: "yearly", amount_cents: 1200 })).toBe("betaald");
    expect(besparingsBereik(besparing())).toBeNull();
    expect(besparingsBereik(besparing({ min_monthly_eur: 3, max_monthly_eur: 9, confidence_level: "laag" }))).toEqual({ laag: 3, hoog: 9 });
  });
});

describe("InklapbareSectie", () => {
  const drie = (
    <InklapGroep>
      <InklapbareSectie id="t.een" title="Een"><p>inhoud een</p></InklapbareSectie>
      <InklapbareSectie id="t.twee" title="Twee" defaultOpen><p>inhoud twee</p></InklapbareSectie>
    </InklapGroep>
  );
  it("bouwt een dichte sectie niet op en onthoudt alleen de stand, geen inhoud", async () => {
    await act(async () => { root.render(drie); });
    expect(document.body.textContent).not.toContain("inhoud een");
    expect(document.body.textContent).toContain("inhoud twee");
    await klap("t.een", true);
    expect(document.body.textContent).toContain("inhoud een");
    expect(window.localStorage.getItem(`${INKLAP_PREFIX}t.een`)).toBe("1");
    expect(Object.entries({ ...window.localStorage })).toEqual([[`${INKLAP_PREFIX}t.een`, "1"]]);
  });
  it("klapt alles in en weer uit, en herstelt de onthouden stand", async () => {
    await act(async () => { root.render(drie); });
    await klik(knop(document, "Alles inklappen"));
    expect(document.body.textContent).not.toMatch(/inhoud (een|twee)/);
    expect(window.localStorage.getItem(`${INKLAP_PREFIX}t.twee`)).toBe("0");
    await klik(knop(document, "Alles uitklappen"));
    expect(document.body.textContent).toContain("inhoud een");
    await act(async () => root.unmount());
    window.localStorage.setItem(`${INKLAP_PREFIX}t.twee`, "0");
    root = createRoot(document.body.appendChild(document.createElement("div")));
    await act(async () => { root.render(drie); });
    expect(document.body.textContent).not.toContain("inhoud twee");
  });
  it("heeft een kop van minstens 44 px als klikvlak", async () => {
    await act(async () => { root.render(drie); });
    expect(sectie("t.een")?.querySelector("summary")?.className).toContain("min-h-touch");
  });
});

describe("Overzicht: live indexercijfers", () => {
  it("toont zonder kerngegevens overal 'Nog niet gemeten' en geen enkel getal", async () => {
    await toon(<IndexerStatsSectie />);
    const tegels = [...document.querySelectorAll('[data-testid^="stat-"]')];
    expect(tegels).toHaveLength(12);
    for (const tegel of tegels) {
      expect(tegel.textContent, tegel.getAttribute("data-testid") ?? "").toContain("Nog niet gemeten");
      expect(tegel.querySelector(".kpi-value")?.textContent).not.toMatch(/\d/);
    }
  });
  it("toont een eerlijke 0 bij een leeg kernblok en laat ongemeten cijfers ongemeten", async () => {
    antwoorden["/overview"] = { indexer_engine: engine() };
    await toon(<IndexerStatsSectie />);
    expect(perTestId("stat-actief")?.querySelector(".kpi-value")?.textContent).toBe("0");
    expect(perTestId("stat-nieuw")?.querySelector(".kpi-value")?.textContent).toBe("0");
    expect(perTestId("stat-prowlarr")?.textContent).toContain("Niet meer");
    expect(perTestId("stat-mediaguard")?.textContent).toContain("Niet gekoppeld");
    for (const id of ["stat-zoeksucces", "stat-dekking", "stat-besparing", "stat-acties"]) expect(perTestId(id)?.textContent, id).toContain("Nog niet gemeten");
  });
  it("toont een besparing als bereik met onzekerheidsmarge", async () => {
    antwoorden["/indexer-costs/overview"] = kostenOverzicht({ savings: besparing({ min_monthly_eur: 2, expected_monthly_eur: 4, max_monthly_eur: 6.5, confidence_level: "middel" }) });
    await toon(<IndexerStatsSectie />);
    expect(perTestId("stat-besparing")?.querySelector(".kpi-value")?.textContent).toMatch(/2,00.*–.*6,50/);
    expect(perTestId("stat-besparing")?.textContent).toContain("onzekerheidsmarge");
  });
});

describe("hoofdschakelaar", () => {
  const schakelaar = () => perTestId("indexer-hoofdschakelaar")?.querySelector<HTMLButtonElement>('[role="switch"]');
  it("is onbekend en vergrendeld zolang de kern het automatisch beheer niet meldt", async () => {
    await toon(<IndexerAutopilotKaart />);
    expect(schakelaar()?.getAttribute("aria-label")).toBe("Laat MSO mijn indexers automatisch beheren.");
    expect(schakelaar()).toHaveProperty("disabled", true);
    expect(schakelaar()?.getAttribute("aria-checked")).toBe("false");
    expect(perTestId("indexer-hoofdschakelaar")?.textContent).toContain("Onbekend");
  });
  it("stuurt de keuze naar de kern en houdt de geavanceerde instellingen ingeklapt", async () => {
    antwoorden["/indexer-autopilot/status"] = status();
    antwoorden["/indexer-autopilot/actions"] = { items: [], count: 0 };
    await toon(<IndexerAutopilotKaart id="ap" />);
    expect(document.querySelector('input[type="radio"]')).toBeNull();
    await klik(schakelaar());
    expect(verzonden).toEqual([{ pad: "/indexer-autopilot/settings", body: { auto_manage_indexers: true } }]);
    await klap("ap.geavanceerd", true);
    expect(document.querySelectorAll('input[type="radio"]')).toHaveLength(4);
    expect(document.querySelector<HTMLInputElement>('input[type="radio"]:checked')?.parentElement?.textContent).toContain("Advies.");
    expect(document.body.textContent).toContain("MSO heeft nog niets aan je indexers gewijzigd");
  });
  it("draait een uitgevoerde handeling terug met een reden en vraagt een proefronde zonder wijziging aan", async () => {
    antwoorden["/indexer-autopilot/status"] = status({ auto_manage_indexers: true, mode: "automatisch_veilig", effective_mode: "automatisch_veilig" });
    antwoorden["/indexer-autopilot/actions"] = { count: 2, items: [
      { id: 7, slug: "voorbeeld", kind: "uitschakelen", status: "uitgevoerd", reason: "24 uur onbereikbaar", rollback_status: "mogelijk", created_at: "2026-01-01T00:00:00Z" },
      { id: 6, slug: "ander", kind: "overlap", status: "advies", reason: "Zelfde host", rollback_status: "niet_mogelijk", created_at: "2026-01-01T00:00:00Z" },
    ] };
    antwoorden["POST /indexer-autopilot/run-cycle"] = { dry_run: true, trigger: "handmatig", mode: "automatisch_veilig", effective_mode: "automatisch_veilig",
      emergency_stop: false, read_only: false, indexers: 2, counts: { advies: 1 }, results: [] };
    await toon(<IndexerAutopilotKaart id="ap" />);
    await klap("ap.geavanceerd", true);
    expect(knop(perTestId("actie-6")!, "Terugdraaien")).toBeUndefined();
    await klik(knop(perTestId("actie-7")!, "Terugdraaien"));
    await klik(knop(document, "Proefronde draaien"));
    expect(verzonden).toEqual([
      { pad: "/indexer-autopilot/actions/7/rollback", body: { reason: "Door de eigenaar gedaan in de web-UI" } },
      { pad: "/indexer-autopilot/run-cycle", body: { dry_run: true } },
    ]);
    expect(perTestId("autopilot-proefronde")?.textContent).toContain("2 indexers beoordeeld in de modus Automatisch veilig.");
    expect(perTestId("autopilot-proefronde")?.textContent).toContain("advies: 1");
  });
});

describe("indexerscherm", () => {
  it("opent met de inbox, houdt lange lijsten dicht en toont lege staten zonder verzonnen inhoud", async () => {
    antwoorden["/indexer-autopilot/inbox"] = { count: 0, hidden: 0, items: [] };
    antwoorden["/discovery/catalog"] = { items: [], count: 0 };
    await toon(<div className="grid"><IndexerBeheer protocol="usenet" items={[]} prowlarrConfigured={false} /></div>, "/nzb-indexers");
    expect(sectie("ib.inbox")?.textContent).toContain("Niets wacht op jou");
    for (const id of ["ib.catalogus", "ib.geconfigureerd", "ib.prestaties", "ib.quarantaine", "ib.definities", "ib.zoekprofielen", "ib.kosten", "ib.migratie", "ib.mediaguard"]) {
      expect(sectie(id)?.querySelector("details")?.open, id).toBe(false);
    }
    await klap("ib.catalogus", true);
    expect(sectie("ib.catalogus")?.textContent).toContain("Geen indexers in de catalogus");
    expect(knop(sectie("ib.catalogus")!, "Nu ontdekken")).toBeTruthy();
    await klap("ib.kosten", true);
    expect(sectie("ib.kosten")?.textContent).toContain("MSO zegt nooit zelf een abonnement op");
    expect(sectie("ib.kosten")?.textContent).toContain("Nog niet gemeten");
  });
  it("beslist een inbox-vraag, vergrendelt een eigen indexer en start en stopt een schaduwsimulatie op de echte routes", async () => {
    antwoorden["/indexer-autopilot/inbox"] = { count: 2, hidden: 0, items: [
      { item_id: "a-3", source: "onderhoud", slug: "voorbeeld", kind: "uitschakelen", requires: "toestemming", label: "voorbeeld", access_class: null,
        title: "Toestemming gevraagd: uitschakelen voor voorbeeld", ask: "Mag MSO dit uitvoeren?", why: "24 uur onbereikbaar", if_ignored: "Er verandert niets.",
        created_at: "2026-01-01T00:00:00Z", can_approve: true, needs_secret: false },
      { item_id: "d-9", source: "ontdekking", slug: "geblokkeerd", kind: "challenge_gevraagd", requires: "keuze", label: "Geblokkeerd", access_class: "K8",
        title: "Challenge", ask: "Deze bron vraagt een challenge.", why: "MSO lost die niet op.", if_ignored: "De bron blijft uit.",
        created_at: "2026-01-01T00:00:00Z", can_approve: false, needs_secret: false },
    ] };
    antwoorden["/indexer-autopilot/status"] = status({ auto_manage_indexers: true, overrides: ["vast"] });
    antwoorden["/indexer-costs/sources"] = { count: 1, items: [{ source_id: "direct:los", label: "Los", paid: "betaald", monthly_eur: 5 }] };
    antwoorden["/indexer-costs/overview"] = kostenOverzicht({
      savings: besparing({ max_monthly_eur: 5, confidence_level: "laag" }),
      recommendations: { ...kostenOverzicht().recommendations, simulatie_nodig: [{ source_id: "direct:los", label: "Los", monthly_eur: 5, explanation: ["Nog geen simulatie gedraaid."] }] },
    });
    antwoorden["/indexer-costs/simulations"] = { count: 1, items: [{ id: 12, source_id: "direct:oud", label: "Oud", status: "loopt", planned_days: 30, started_at: "2026-01-01T00:00:00Z", result: null }] };
    const items = [bron({ id: "direct:los", label: "Los" }), bron({ id: "direct:vast", label: "Vast" }), bron({ id: "prowlarr:4", label: "Via Prowlarr", origin: "prowlarr" })];
    await toon(<div className="grid"><IndexerBeheer protocol="usenet" items={items} prowlarrConfigured /></div>, "/nzb-indexers");
    expect(knop(perTestId("inbox-d-9")!, "Goedkeuren")).toBeUndefined();
    await klik(knop(perTestId("inbox-a-3")!, "Goedkeuren"));
    await klap("ib.geconfigureerd", true);
    expect(perTestId("beheer-direct:los")?.textContent).toContain("Automatisch beheerd");
    expect(perTestId("beheer-direct:los")?.textContent).toContain("Betaald");
    expect(perTestId("beheer-direct:vast")?.textContent).toContain("Handmatig vergrendeld");
    expect(perTestId("beheer-prowlarr:4")?.textContent).toContain("Niet beheerd");
    expect(perTestId("beheer-prowlarr:4")?.querySelector('[role="switch"]')).toBeNull();
    await klik(perTestId("beheer-direct:los")?.querySelector('[role="switch"]'));
    await klap("ib.kosten", true);
    await klik(knop(perTestId("kans-direct:los")!, "Schaduwsimulatie starten"));
    await klik(knop(perTestId("simulatie-12")!, "Stoppen en beoordelen"));
    expect(verzonden).toEqual([
      { pad: "/indexer-autopilot/inbox/a-3/decide", body: { decision: "approve" } },
      { pad: "/indexer-autopilot/overrides/los", body: { locked: true, reason: "Door de eigenaar gedaan in de web-UI" } },
      { pad: "/indexer-costs/simulations", body: { source_id: "direct:los", action: "start", days: 30 } },
      { pad: "/indexer-costs/simulations/12/stop", body: {} },
    ]);
  });
});

describe("Prowlarr-overstap", () => {
  const stappen = Array.from({ length: 13 }, (_, i) => ({ n: i + 1, titel: `Stap ${i + 1}`, schrijft: "MSO", omkeren: "—", klaar: i < 6 }));
  it("vraagt bij stap 7 een uitdrukkelijke goedkeuring en meldt dat Prowlarr nooit vanzelf verdwijnt", async () => {
    antwoorden["/prowlarr-migration"] = {
      nodig: true, prowlarr_gekoppeld: true, uitleg: null, stappen, prowlarr: "Prowlarr blijft staan.",
      migratie: { id: 4, status: "bezig", step: 6, volgende_stap: 7, stappen, preview: null, shadow: null, finished_at: null },
    };
    await toon(<MigratieInhoud />);
    expect(document.body.textContent).toContain("MSO verwijdert Prowlarr nooit automatisch.");
    expect(perTestId("migratie-stappen")?.querySelectorAll("li")).toHaveLength(13);
    expect(perTestId("migratie-stappen")?.querySelector('[aria-current="step"]')?.textContent).toContain("Stap 7");
    const uitvoeren = knop(perTestId("migratie-volgende")!, "Voer stap 7 uit");
    expect(uitvoeren).toHaveProperty("disabled", true);
    await klik(perTestId("migratie-volgende")?.querySelector('input[type="checkbox"]'));
    expect(uitvoeren).toHaveProperty("disabled", false);
    await klik(uitvoeren);
    expect(verzonden).toEqual([{ pad: "/prowlarr-migration/4/steps/7", body: { approve: true, accept_gaps: false } }]);
  });
  it("biedt zonder gekoppelde Prowlarr geen overstap aan", async () => {
    antwoorden["/prowlarr-migration"] = { nodig: false, prowlarr_gekoppeld: false, uitleg: "Prowlarr is niet gekoppeld.", stappen, prowlarr: "", migratie: null };
    await toon(<MigratieInhoud />);
    expect(document.body.textContent).toContain("Er is niets over te zetten");
    expect(perTestId("migratie-start")).toBeNull();
  });
});
