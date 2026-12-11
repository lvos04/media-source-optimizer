// @vitest-environment jsdom
// Torrent-indexers zonder Prowlarr: elke adapter (definitie, Torznab, RSS, eigen JSON/XML/HTML) toevoegen en testen vanuit de
// dialoog, en een definitie droog keuren en installeren in het definitiepaneel. De antwoorden volgen het API-contract.
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IndexerBeheer } from "@/components/mso/indexers/beheer/beheer";
import { DefinitiesInhoud } from "@/components/mso/indexers/beheer/prestaties";
import { DirectIndexerDialog, parseMapping } from "@/components/mso/indexers/direct-dialog";
import { AppShell } from "@/components/shell/app-shell";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => router, usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} {...rest}>{children}</a>,
}));

let root: Root;
let antwoorden: Record<string, unknown>;
let verzonden: Array<{ pad: string; body: unknown }>;
let opgehaald: string[];

const definitie = (id: string, extra: Record<string, unknown>) => ({
  id, register: "standaard", trust: "beheerder", confirmed_at: null, stale: false, versions: [{ version: 1, state: "actief" }], changelog: [], ...extra,
});

beforeEach(() => {
  antwoorden = {
    "/setup/status": { setup_required: false, admin_exists: true },
    "/auth/me": { user: { username: "proef", role: "admin" } },
    "/system/health": { status: "healthy", components: [] },
    "/system/mode": { mode: "manage", paused: false },
    "/definitions": { count: 4, schema_version: 1, items: [
      definitie("nyaa-si", { label: "Nyaa", protocol: "torrent", links: ["https://nyaa.si/"], active_version: 1 }),
      definitie("eztv", { label: "EZTV", protocol: "torrent", links: ["https://eztv.example/"], active_version: 1 }),
      definitie("nzb-def", { label: "NZB-definitie", protocol: "usenet", links: ["https://nzb.example/"], active_version: 1 }),
      definitie("nieuw", { label: "Nog in quarantaine", protocol: "torrent", active_version: null, versions: [{ version: 1, state: "quarantaine" }] }),
    ] },
  };
  verzonden = [];
  opgehaald = [];
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const pad = url.split("?")[0].replace("/api/v1", "");
    if (init?.method && init.method !== "GET") {
      verzonden.push({ pad, body: init.body ? JSON.parse(String(init.body)) : null });
      const antwoord = antwoorden[`${init.method} ${pad}`];
      return antwoord instanceof Response ? antwoord : Response.json(antwoord ?? {});
    }
    opgehaald.push(pad);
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

async function toon(pagina: ReactNode, pad = "/torrent-indexers") {
  window.history.replaceState(null, "", pad);
  await act(async () => { root.render(<AppShell>{pagina}</AppShell>); });
}
const veld = <T extends HTMLElement = HTMLInputElement>(id: string) => document.getElementById(id) as T | null;
const knop = (label: string) => [...document.querySelectorAll("button")].find((el) => el.textContent?.startsWith(label));
async function klik(el: Element | null | undefined) {
  if (!el) throw new Error("Element ontbreekt");
  await act(async () => { (el as HTMLElement).click(); });
}
/** Zet een waarde zoals een gebruiker: via de native setter, anders ziet React de wijziging niet. */
async function vul(id: string, waarde: string) {
  const el = veld<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(id);
  if (!el) throw new Error(`Veld ontbreekt: ${id}`);
  const proto = Object.getPrototypeOf(el) as object;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, waarde);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}
const dialoog = (onSaved = vi.fn()) => <DirectIndexerDialog protocol="torrent" onClose={() => undefined} onSaved={onSaved} />;

describe("parseMapping", () => {
  it("accepteert alleen een JSON-object en laat leeg leeg", () => {
    expect(parseMapping("")).toEqual({ ok: true, value: null });
    expect(parseMapping('{"items": "a.*"}')).toEqual({ ok: true, value: { items: "a.*" } });
    expect(parseMapping("[1]").ok).toBe(false);
    expect(parseMapping("{oeps").ok).toBe(false);
  });
});

describe("DirectIndexerDialog (torrent)", () => {
  it("toont alleen actieve torrent-definities, vult naam en adres in, test en bewaart als definitie", async () => {
    antwoorden["POST /indexers/direct/test"] = { ok: true, status: "ok", message: "12 resultaten", latency_ms: 80 };
    const onSaved = vi.fn();
    await toon(dialoog(onSaved));
    await vul("ix-kind", "definition");
    const opties = [...veld<HTMLSelectElement>("ix-def")!.options].map((o) => o.value);
    expect(opties).toEqual(["", "nyaa-si", "eztv"]);
    await vul("ix-def", "nyaa-si");
    expect(veld("ix-label")?.value).toBe("Nyaa");
    expect(veld("ix-url")?.value).toBe("https://nyaa.si/");
    expect(veld("ix-path")).toBeNull();
    expect(veld("ix-mapping")).toBeNull();
    expect(veld<HTMLSelectElement>("ix-class")?.value).toBe("K1");
    // een andere definitie vervangt wat van de vorige kwam, maar nooit eigen invoer
    await vul("ix-def", "eztv");
    expect(veld("ix-label")?.value).toBe("EZTV");
    expect(veld("ix-url")?.value).toBe("https://eztv.example/");
    await vul("ix-label", "Mijn EZTV");
    await vul("ix-def", "nyaa-si");
    expect(veld("ix-label")?.value).toBe("Mijn EZTV");
    expect(veld("ix-url")?.value).toBe("https://nyaa.si/");
    await klik(knop("Test"));
    expect(document.body.textContent).toContain("12 resultaten");
    await klik(knop("Bewaar"));
    expect(verzonden).toEqual([
      { pad: "/indexers/direct/test", body: { kind: "torznab", url: "https://nyaa.si/", adapter: "definition", access_class: "K1", definition_id: "nyaa-si" } },
      { pad: "/indexers/direct", body: {
        kind: "torznab", label: "Mijn EZTV", url: "https://nyaa.si/", scopes: ["normal", "anime"], private: false, enabled: true,
        rate_per_min: 30, daily_quota: 0, timeout_s: 15, adapter: "definition", access_class: "K1", definition_id: "nyaa-si",
      } },
    ]);
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it("verbergt bij een RSS-feed het API-pad en de sleutel en bewaart als rss", async () => {
    await toon(dialoog());
    expect(veld("ix-path")).not.toBeNull();
    await vul("ix-kind", "rss");
    expect(veld("ix-path")).toBeNull();
    expect(veld("ix-key")).toBeNull();
    await vul("ix-url", "https://feed.example/rss");
    await klik(knop("Bewaar"));
    expect(verzonden).toHaveLength(1);
    expect(verzonden[0].pad).toBe("/indexers/direct");
    expect(verzonden[0].body).toMatchObject({ kind: "torznab", adapter: "rss", url: "https://feed.example/rss", access_class: "K7" });
    expect(verzonden[0].body).not.toHaveProperty("api_path");
    expect(verzonden[0].body).not.toHaveProperty("definition_id");
  });

  it("vraagt bij een eigen JSON-bron een veldtoewijzing en weigert ongeldige JSON zonder iets te versturen", async () => {
    await toon(dialoog());
    await vul("ix-kind", "http_json");
    expect(veld<HTMLTextAreaElement>("ix-mapping")?.placeholder).toContain('"items"');
    await vul("ix-url", "https://bron.example/");
    await klik(knop("Bewaar"));
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("Vul een veldtoewijzing in");
    await vul("ix-mapping", "{oeps");
    await klik(knop("Test"));
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("geen geldig JSON-object");
    expect(verzonden).toEqual([]);
    await vul("ix-mapping", '{"items": "data.*", "fields": {"title": "name"}}');
    await klik(knop("Bewaar"));
    expect(verzonden[0].body).toMatchObject({ kind: "torznab", adapter: "http_json", mapping: { items: "data.*", fields: { title: "name" } } });
    expect(verzonden[0].body).not.toHaveProperty("api_path");
  });

  it("stuurt bij bewerken de inrichting alleen mee als die echt gewijzigd is", async () => {
    const bestaand = {
      slug: "oud", source_id: "direct:oud", kind: "torznab", protocol: "torrent", label: "Oude definitie", url: "https://oud.example/",
      api_path: "/api", enabled: true, scopes: ["normal"], private: false, rate_per_min: 30, daily_quota: 0, timeout_s: 15, status: "ok",
      last_error: null, consecutive_failures: 0, backoff_until: null, caps_checked_at: null,
      caps: { server: null, searching: null, limits: null, category_count: 0 }, api_key: "leeg", queries_today: 0, created_at: "", updated_at: "",
      adapter: "definition", definition_id: "niet-meer-actief", access_class: "K1", mapping: null,
    } as const;
    await toon(<DirectIndexerDialog protocol="torrent" existing={{ ...bestaand, scopes: ["normal"] }} onClose={() => undefined} onSaved={() => undefined} />);
    await vul("ix-label", "Nieuwe naam");
    await klik(knop("Bewaar"));
    expect(verzonden).toHaveLength(1);
    expect(verzonden[0].pad).toBe("/indexers/direct/oud");
    expect(verzonden[0].body).toMatchObject({ label: "Nieuwe naam", enabled: true });
    for (const veldnaam of ["adapter", "definition_id", "access_class", "mapping"]) expect(verzonden[0].body).not.toHaveProperty(veldnaam);
    // een echte wijziging van de klasse gaat wel mee, maar alleen dat veld
    await vul("ix-class", "K6");
    await klik(knop("Bewaar"));
    expect(verzonden[1].body).toMatchObject({ access_class: "K6" });
    for (const veldnaam of ["adapter", "definition_id", "mapping"]) expect(verzonden[1].body).not.toHaveProperty(veldnaam);
  });

  it("biedt op usenet een definitie alleen aan als er een actieve usenet-definitie is", async () => {
    await toon(<DirectIndexerDialog protocol="usenet" onClose={() => undefined} onSaved={() => undefined} />, "/nzb-indexers");
    expect([...veld<HTMLSelectElement>("ix-kind")!.options].map((o) => o.value)).toEqual(["newznab", "spotweb", "rss", "definition"]);
    await vul("ix-kind", "definition");
    expect([...veld<HTMLSelectElement>("ix-def")!.options].map((o) => o.value)).toEqual(["", "nzb-def"]);
  });
});

describe("DefinitiesInhoud", () => {
  it("toont label, protocol en adres, keurt een definitie droog en installeert haar daarna", async () => {
    antwoorden["POST /definitions/validate"] = { valid: false, reason: "onbekend_veld", message: "Het veld 'x' kent MSO niet." };
    antwoorden["POST /definitions/install"] = { id: "nyaa-si", version: 2, state: "actief", sha256: "a".repeat(64), protocol: "torrent", label: "Nyaa", links: ["https://nyaa.si/"] };
    await toon(<DefinitiesInhoud />);
    const rij = document.querySelector('[data-testid="definitie-nyaa-si"]');
    expect(rij?.textContent).toContain("Nyaa");
    expect(rij?.textContent).toContain("torrent");
    expect(rij?.textContent).toContain("https://nyaa.si/");
    await klik(knop("Definitie toevoegen"));
    const installeer = () => knop("Installeren & activeren") as HTMLButtonElement;
    expect(installeer().disabled).toBe(true);
    await vul("def-inhoud", "id: nyaa-si\nname: Nyaa\n");
    await klik(knop("Controleren"));
    expect(document.body.textContent).toContain("Geweigerd: onbekend_veld");
    expect(document.body.textContent).toContain("Het veld 'x' kent MSO niet.");
    expect(installeer().disabled).toBe(true);
    antwoorden["POST /definitions/validate"] = { valid: true, id: "nyaa-si", sha256: "a".repeat(64), hosts: ["nyaa.si"], response: "html", fields: ["title", "magnet"] };
    await klik(knop("Controleren"));
    expect(document.body.textContent).toContain("Geldige definitie: nyaa-si");
    expect(document.body.textContent).toContain("title, magnet");
    const voor = opgehaald.filter((p) => p === "/definitions").length;
    await klik(installeer());
    expect(verzonden).toEqual([
      { pad: "/definitions/validate", body: { content: "id: nyaa-si\nname: Nyaa\n" } },
      { pad: "/definitions/validate", body: { content: "id: nyaa-si\nname: Nyaa\n" } },
      { pad: "/definitions/install", body: { content: "id: nyaa-si\nname: Nyaa\n", activate: true } },
    ]);
    expect(opgehaald.filter((p) => p === "/definitions").length).toBe(voor + 1);
    expect(veld("def-inhoud")).toBeNull();
    expect(document.body.textContent).toContain("Nyaa versie 2 geïnstalleerd");
  });

  it("biedt de knop ook bij een lege lijst en leest een .yml-bestand in", async () => {
    antwoorden["/definitions"] = { items: [], count: 0, schema_version: 1 };
    await toon(<DefinitiesInhoud />);
    expect(document.body.textContent).toContain("Geen definities");
    await klik(knop("Definitie toevoegen"));
    const input = veld("def-bestand")!;
    expect(input.getAttribute("accept")).toBe(".yml,.yaml,.txt");
    const bestand = new File(["id: eztv\n"], "eztv.yml", { type: "text/yaml" });
    Object.defineProperty(input, "files", { value: [bestand] });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    await act(async () => { await Promise.resolve(); });
    expect(veld<HTMLTextAreaElement>("def-inhoud")?.value).toBe("id: eztv\n");
  });

  it("toont een 422 met {reason, message} als leesbare melding en sluit het venster niet", async () => {
    antwoorden["POST /definitions/install"] = Response.json(
      { detail: { reason: "naamkaping", message: "Het id in het bestand hoort bij een ander register" } }, { status: 422 });
    await toon(<DefinitiesInhoud />);
    await klik(knop("Definitie toevoegen"));
    await vul("def-inhoud", "id: nyaa-si\n");
    await klik(knop("Installeren & activeren"));
    expect(document.body.textContent).toContain("Het id in het bestand hoort bij een ander register");
    expect(document.body.textContent).not.toContain("[object Object]");
    expect(veld("def-inhoud")).not.toBeNull();
  });

  it("meldt een installatie die in quarantaine belandt als quarantaine, niet als geïnstalleerd", async () => {
    antwoorden["POST /definitions/install"] = { id: "nyaa-si", version: 3, state: "quarantaine", sha256: "b".repeat(64), protocol: "torrent", label: "Nyaa", links: [] };
    await toon(<DefinitiesInhoud />);
    await klik(knop("Definitie toevoegen"));
    await vul("def-inhoud", "id: nyaa-si\n");
    await klik(knop("Installeren & activeren"));
    expect(document.body.textContent).toContain("Nyaa versie 3 staat in quarantaine");
    expect(document.body.textContent).toContain("Geef de versie hieronder vrij");
    expect(document.body.textContent).not.toContain("versie 3 geïnstalleerd");
  });

  it("weigert een bestand boven 64 KiB zonder het in te lezen", async () => {
    await toon(<DefinitiesInhoud />);
    await klik(knop("Definitie toevoegen"));
    const input = veld("def-bestand")!;
    const groot = new File(["x".repeat(64 * 1024 + 1)], "groot.yml", { type: "text/yaml" });
    Object.defineProperty(input, "files", { value: [groot] });
    await act(async () => { input.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("groter dan 64 KiB");
    expect(veld<HTMLTextAreaElement>("def-inhoud")?.value).toBe("");
    expect(verzonden).toEqual([]);
  });

  it("toont een kijker geen knop om definities toe te voegen", async () => {
    antwoorden["/auth/me"] = { user: { username: "kijker", role: "viewer" } };
    await toon(<DefinitiesInhoud />);
    expect(knop("Definitie toevoegen")).toBeUndefined();
  });
});

describe("catalogus activeren", () => {
  it("ververst ook de hoofdlijst van indexers", async () => {
    antwoorden["/indexer-autopilot/inbox"] = { count: 0, hidden: 0, items: [] };
    antwoorden["/discovery/catalog"] = { count: 1, items: [{
      id: "nyaa", catalog: "standaard", trust: "hoog", label: "Nyaa", adapter: "definition", protocol: "torrent", url: "https://nyaa.si/",
      access_class: "K1", class_name: "Open", class_meaning: "publiek", class_reason: null, mso_may: null, indexer_cost: "gratis",
      lifecycle: "wacht_op_jou", reason: null, last_error: null, last_probe_at: null,
    }] };
    const onChanged = vi.fn();
    await toon(<div className="grid"><IndexerBeheer protocol="torrent" items={[]} prowlarrConfigured={false} onChanged={onChanged} /></div>);
    const details = document.querySelector('[data-inklap="ib.catalogus"] details') as HTMLDetailsElement;
    await act(async () => { details.open = true; details.dispatchEvent(new Event("toggle")); });
    await klik(knop("Activeren"));
    expect(verzonden).toEqual([{ pad: "/discovery/entries/nyaa/activate", body: {} }]);
    expect(onChanged).toHaveBeenCalledOnce();
  });
});
