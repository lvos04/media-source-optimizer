// @vitest-environment jsdom
// Indexerbeheer (G2-4): eerlijke lege staten, inklapbaarheid, hoofdschakelaar en de goedkeuringsstap van de Prowlarr-overstap.
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IndexerAutopilotKaart } from "@/components/mso/indexers/beheer/autopilot";
import { IndexerBeheer } from "@/components/mso/indexers/beheer/beheer";
import { MigratieInhoud } from "@/components/mso/indexers/beheer/migratie";
import { INKLAP_PREFIX, InklapbareSectie, InklapGroep } from "@/components/mso/inklapbaar";
import { IndexerStatsSectie } from "@/components/mso/overview/indexer-stats";
import { AppShell } from "@/components/shell/app-shell";
import { besparingsBereik, indexerStats, kostenSoort } from "@/lib/api/indexerbeheer";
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
      return Response.json({});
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

describe("eerlijke cijfers (indexerStats)", () => {
  it("geeft zonder bronnen nergens een getal", () => {
    const s = indexerStats({});
    for (const [k, v] of Object.entries(s)) if (k !== "zoekBasis") expect(v, k).toBeNull();
  });
  it("geeft bij lege antwoorden een eerlijke 0 en geen verzonnen succes, dekking of besparing", () => {
    const s = indexerStats({
      indexers: [], autopilot: { actions: [], indexers: [] }, indexerCosts: {},
      discovery: { preference: "gratis_zelf", enabled: true, interval_h: 24, automation: true, by_lifecycle: {}, by_class: {}, waiting: 0, last_run: null },
      costs: { indexers: { what: "", items: [], catalog_by_cost: {} }, usenet_providers: { what: "", items: [], note: "" } },
    });
    expect(s).toMatchObject({ actief: 0, beheerd: 0, gratis: 0, betaald: 0, problemen: 0, nieuw: 0, acties: 0, prowlarrBronnen: 0 });
    expect(s.zoeksucces).toBeNull();
    expect(s.dekking).toBeNull();
    expect(s.besparing).toBeNull();
  });
  it("telt alleen wat gemeten is", () => {
    const stats = { last_search_at: "2026-01-01T00:00:00Z" } as NonNullable<IndexerSource["stats"]>;
    const s = indexerStats({ indexers: [
      bron({ id: "ok", stats: { ...stats, last_status: "ok" } }), bron({ id: "stuk", origin: "prowlarr", stats: { ...stats, last_status: "timeout" } }),
      bron({ id: "nooit" }), bron({ id: "uit", enabled: false }), bron({ id: "mso", is_mso: true }),
    ] });
    expect(s).toMatchObject({ actief: 3, problemen: 1, zoeksucces: 0.5, zoekBasis: 2, prowlarrBronnen: 1 });
  });
  it("houdt gratis, betaald en onbekende prijs uit elkaar en toont een besparing alleen met beide grenzen", () => {
    expect(kostenSoort({ billing: null, amount_cents: null })).toBe("onbekend");
    expect(kostenSoort({ billing: "monthly", amount_cents: 0 })).toBe("gratis");
    expect(kostenSoort({ billing: "yearly", amount_cents: 1200 })).toBe("betaald");
    expect(besparingsBereik({ estimate_cents: 500 })).toBeNull();
    expect(besparingsBereik({ low_cents: 900, high_cents: 300 })).toEqual({ laag: 3, hoog: 9, valuta: "EUR" });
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
  it("toont een eerlijke 0 bij lege lijsten en laat ongemeten cijfers ongemeten", async () => {
    antwoorden["/indexers"] = { items: [], prowlarr: null, prowlarr_configured: false };
    antwoorden["/discovery/status"] = { preference: "gratis_zelf", enabled: true, interval_h: 24, automation: true, by_lifecycle: {}, by_class: {}, waiting: 0, last_run: null };
    await toon(<IndexerStatsSectie />);
    expect(perTestId("stat-actief")?.querySelector(".kpi-value")?.textContent).toBe("0");
    expect(perTestId("stat-nieuw")?.querySelector(".kpi-value")?.textContent).toBe("0");
    expect(perTestId("stat-prowlarr")?.textContent).toContain("Niet meer");
    for (const id of ["stat-zoeksucces", "stat-dekking", "stat-besparing", "stat-beheerd", "stat-gratis"]) expect(perTestId(id)?.textContent, id).toContain("Nog niet gemeten");
  });
  it("toont een besparing als bereik met onzekerheidsmarge", async () => {
    antwoorden["/indexer-costs"] = { savings: { low_cents: 200, high_cents: 650, currency: "EUR" } };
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
    antwoorden["/indexer-autopilot"] = { settings: { enabled: false, mode: "advies" }, actions: [] };
    await toon(<IndexerAutopilotKaart id="ap" />);
    expect(document.querySelector('input[type="radio"]')).toBeNull();
    await klik(schakelaar());
    expect(verzonden).toEqual([{ pad: "/indexer-autopilot/settings", body: { enabled: true } }]);
    await klap("ap.geavanceerd", true);
    expect(document.querySelectorAll('input[type="radio"]')).toHaveLength(4);
    expect(document.body.textContent).toContain("MSO heeft nog niets aan je indexers gewijzigd");
  });
});

describe("indexerscherm", () => {
  it("opent met de inbox, houdt lange lijsten dicht en toont lege staten zonder verzonnen inhoud", async () => {
    antwoorden["/discovery/inbox"] = { count: 0, groups: [] };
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
