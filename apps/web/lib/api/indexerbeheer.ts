/**
 * Typen en pure rekenhulpen voor het indexerbeheer (ontdekking, scoring, definities, zoekorchestrator,
 * Prowlarr-overstap, autopilot en indexerkosten).
 *
 * De vormen van `/discovery`, `/scoring`, `/definitions`, `/search-orchestrator` en `/prowlarr-migration` volgen de
 * routes in apps/core. `/indexer-autopilot` en `/indexer-costs` bestonden bij het schrijven nog niet in de kern:
 * hun vorm hieronder is een AANNAME (alles optioneel) en elk veld wordt verdedigend gelezen. Ontbreekt een route
 * of veld, dan toont de UI "Nog niet gemeten" of "Niet beschikbaar", nooit een verzonnen getal.
 */
import type { IndexerSource } from "@/lib/api/search";

export type Klasse = "K1" | "K2" | "K3" | "K4" | "K5" | "K6" | "K7" | "K8";
export const KLASSEN: Klasse[] = ["K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8"];
export type Stand = "ontdekt" | "wacht_op_jou" | "proef" | "actief" | "quarantaine" | "uit";

export interface CatalogEntry {
  id: string; catalog: string; trust: string; catalog_version?: string | number | null; label: string; adapter: string;
  protocol: "usenet" | "torrent"; url: string | null; access_class: Klasse; class_name: string; class_meaning: string;
  class_reason: string | null; mso_may: unknown; indexer_cost: string; license?: string | null; lifecycle: Stand | null;
  reason: string | null; approved?: boolean; owner_disabled?: boolean; last_error: string | null; last_probe_at: string | null;
  consecutive_failures?: number; trial_until?: string | null;
}
export interface CatalogList { items: CatalogEntry[]; count: number }
export interface DiscoveryStatus {
  preference: string; enabled: boolean; interval_h: number; automation: boolean;
  by_lifecycle: Partial<Record<Stand, number>>; by_class: Partial<Record<Klasse, number>>; waiting: number;
  last_run: { started_at?: string | null; finished_at?: string | null; status?: string | null; [k: string]: unknown } | null;
}
export interface InboxItem { id: number; kind: string; title: string; ask: string; why: string; yields: string; if_ignored: string; created_at: string }
export interface InboxGroup { catalog_id: string; label: string; access_class: Klasse | null; items: InboxItem[] }
export interface Inbox { count: number; groups: InboxGroup[] }

export interface CostRow { id: string; kind: string; label: string; enabled: boolean; billing: string | null; amount_cents: number | null; currency: string | null }
export interface DiscoveryCosts {
  indexers: { what: string; items: CostRow[]; catalog_by_cost: Record<string, number> };
  usenet_providers: { what: string; items: CostRow[]; note: string };
}

export interface ScoreBrief {
  source_id: string; label: string; kind: string; enabled: boolean; pinned: boolean; trial_status: string;
  score: number | null; lower: number | null; estimate: number | null; basis: string; verdict: string;
  measured_dimensions: number; summary: string;
}
export interface Ranking { category: string; categories: Record<string, string>; window_days: number; items: ScoreBrief[] }
export interface ScoreDetail extends ScoreBrief {
  explanation: { summary: string; dimensions: Array<{ key: string; label: string; sentence: string; measured: boolean }>; drags: Array<{ key?: string; sentence: string }> };
  per_category: Record<string, { score: number | null; verdict: string; measured_dimensions: number }>;
}

export interface DefinitionVersion { version: number; state: string; sha256?: string; created_at?: string | null; [k: string]: unknown }
export interface DefinitionItem {
  id: string; register: string; trust: string; confirmed_at: string | null; stale: boolean; versions: DefinitionVersion[];
  changelog: Array<Record<string, unknown> | string>;
}
export interface DefinitionOverview { items: DefinitionItem[]; count: number; schema_version: number | string }

export interface SearchProfile {
  key: string; label: string; description: string; top_k: number; fanout: number; time_budget_s: number;
  max_requests: number; [k: string]: unknown;
}
export interface ProfileList { default: string; items: SearchProfile[] }
export interface SearchBudget {
  today: { searches: number; requests: number; trial: number }; per_profile: Record<string, Record<string, number>>;
  max_sources_per_search: number;
}
export interface TrialResult {
  dry_run: boolean; profile?: string; plan?: Record<string, unknown>; items?: unknown[];
  sources?: Array<{ source_id: string; label?: string; status: string; count?: number }>;
  budget?: { requests?: { used?: number; max?: number } }; cached?: boolean;
}

export interface MigrationStep { n: number; titel: string; schrijft: string; omkeren: string; klaar?: boolean }
export interface MigrationPlanRow {
  prowlarr_id: number; name: string; slug: string | null; overdraagbaar: boolean; reden?: string | null;
  needs_key?: boolean; sleutel?: string | null; bestond_al?: boolean;
}
export interface MigrationPreview {
  overdraagbaar: MigrationPlanRow[]; niet_overdraagbaar: MigrationPlanRow[];
  wacht_op_jou: Array<{ prowlarr_id: number; name: string; vraag: string; waarom: string; als_je_niets_doet: string }>;
  applicaties: { items: unknown[]; uitleg: string; waarschuwing_dubbele_sync: boolean }; geheimen: string; prowlarr: string;
  afwijkingen?: unknown; schaduw?: unknown;
}
export interface MigrationRun {
  id: number; status: string; step: number; volgende_stap: number | null; stappen: MigrationStep[];
  preview: MigrationPreview | null; shadow: { afwijkingen?: unknown; rapport?: unknown } | null;
  log?: Array<Record<string, unknown>>; finished_at: string | null;
}
export interface MigrationStatus {
  nodig: boolean; prowlarr_gekoppeld: boolean; uitleg: string | null; migratie: MigrationRun | null;
  stappen: MigrationStep[]; prowlarr: string;
}
/** Stappen met eigen invoer van de eigenaar (zie StepBody in prowlarr_migration/api.py). */
export const STAP_SCHADUW = 6, STAP_GOEDKEURING = 7, STAP_DUBBEL_PAD = 10, STAP_PROWLARR_UIT = 11, STAP_OBSERVATIE = 12;

// ------------------------------------------------------------------ AANNAME: /indexer-autopilot en /indexer-costs
export interface AutopilotMode { key: string; label: string; description?: string }
export interface AutopilotAction {
  id: number | string; ts?: string | null; action?: string; summary?: string; source_label?: string | null;
  reversible?: boolean; rolled_back?: boolean;
}
export interface ManagedIndexer { source_id: string; managed?: boolean; manual_override?: boolean }
export interface IndexerAutopilot {
  settings?: { enabled?: boolean; mode?: string; preference?: string };
  modes?: AutopilotMode[];
  stats?: { managed?: number | null; unique_coverage?: number | null; search_success?: number | null; actions_7d?: number | null };
  indexers?: ManagedIndexer[];
  actions?: AutopilotAction[];
  mediaguard_sync?: { status?: string | null; last_sync_at?: string | null; feeds?: number | null; via_prowlarr?: boolean | null };
}
export interface Savings { low_cents?: number | null; high_cents?: number | null; estimate_cents?: number | null; currency?: string | null; confidence?: string | null }
export interface IndexerCosts {
  savings?: Savings | null;
  opportunities?: Array<{ id?: string | number; label: string; explanation?: string; low_cents?: number | null; high_cents?: number | null; currency?: string | null }>;
}
export interface SimulationResult { savings?: Savings | null; notes?: string[]; coverage_change?: number | null }

/** Vier modi als de kern ze (nog) niet zelf opgeeft; de sleutels zijn een aanname, zie de kop van dit bestand. */
export const STANDAARD_MODI = ["uit", "advies", "veilig", "volledig"] as const;

/** Bereik van een besparing: alleen als de kern beide grenzen gaf; anders null ("Nog niet gemeten"). */
export function besparingsBereik(s: Savings | null | undefined): { laag: number; hoog: number; valuta: string } | null {
  if (!s || typeof s.low_cents !== "number" || typeof s.high_cents !== "number") return null;
  return { laag: Math.min(s.low_cents, s.high_cents) / 100, hoog: Math.max(s.low_cents, s.high_cents) / 100, valuta: s.currency || "EUR" };
}

/** Gratis = prijs 0 of facturering "free"; betaald = prijs > 0; zonder prijs is het onbekend en telt het nergens mee. */
export function kostenSoort(row: Pick<CostRow, "billing" | "amount_cents">): "gratis" | "betaald" | "onbekend" {
  if (typeof row.amount_cents === "number" && row.amount_cents > 0) return "betaald";
  if (row.amount_cents === 0 || row.billing === "free") return "gratis";
  return "onbekend";
}

export interface IndexerStats {
  actief: number | null; beheerd: number | null; gratis: number | null; betaald: number | null; prijsOnbekend: number | null;
  problemen: number | null; nieuw: number | null; zoeksucces: number | null; zoekBasis: number; dekking: number | null;
  besparing: ReturnType<typeof besparingsBereik>; acties: number | null; prowlarrBronnen: number | null;
}

const BEANTWOORD: Array<string | null> = ["ok", "empty", null];

/**
 * Dashboardcijfers uit echte antwoorden. Elke waarde is `null` zolang haar bron ontbreekt: een lege lijst geeft een
 * eerlijke 0, een ontbrekende bron nooit. Er staat hier geen enkel vast getal.
 */
export function indexerStats(bron: {
  indexers?: IndexerSource[] | null; discovery?: DiscoveryStatus | null; costs?: DiscoveryCosts | null;
  autopilot?: IndexerAutopilot | null; indexerCosts?: IndexerCosts | null;
}): IndexerStats {
  const eigen = bron.indexers ? bron.indexers.filter((i) => !i.is_mso) : null;
  const bevraagd = eigen ? eigen.filter((i) => i.stats?.last_search_at) : [];
  const soorten = bron.costs ? bron.costs.indexers.items.map(kostenSoort) : null;
  const tel = (soort: string) => (soorten ? soorten.filter((s) => s === soort).length : null);
  const st = bron.autopilot?.stats;
  const getal = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const haperend = eigen ? eigen.filter((i) => i.enabled && i.stats?.last_search_at && !BEANTWOORD.includes(i.stats.last_status ?? null)).length : null;
  const quarantaine = bron.discovery ? bron.discovery.by_lifecycle.quarantaine ?? 0 : null;
  return {
    actief: eigen ? eigen.filter((i) => i.enabled).length : null,
    beheerd: getal(st?.managed) ?? (bron.autopilot?.indexers ? bron.autopilot.indexers.filter((i) => i.managed !== false && !i.manual_override).length : null),
    gratis: tel("gratis"), betaald: tel("betaald"), prijsOnbekend: tel("onbekend"),
    problemen: haperend === null && quarantaine === null ? null : (haperend ?? 0) + (quarantaine ?? 0),
    nieuw: bron.discovery ? bron.discovery.by_lifecycle.ontdekt ?? 0 : null,
    zoeksucces: getal(st?.search_success) ?? (bevraagd.length ? bevraagd.filter((i) => BEANTWOORD.includes(i.stats?.last_status ?? null)).length / bevraagd.length : null),
    zoekBasis: bevraagd.length,
    dekking: getal(st?.unique_coverage),
    besparing: besparingsBereik(bron.indexerCosts?.savings),
    acties: getal(st?.actions_7d) ?? (bron.autopilot?.actions ? bron.autopilot.actions.length : null),
    prowlarrBronnen: eigen ? eigen.filter((i) => i.origin === "prowlarr" && i.enabled).length : null,
  };
}
