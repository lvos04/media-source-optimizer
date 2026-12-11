/**
 * Typen en pure rekenhulpen voor het indexerbeheer (ontdekking, scoring, definities, zoekorchestrator,
 * Prowlarr-overstap, autopilot en indexerkosten).
 *
 * Elke vorm volgt de echte routes in apps/core (`/discovery`, `/scoring`, `/definitions`, `/search-orchestrator`,
 * `/prowlarr-migration`, `/indexer-autopilot`, `/indexer-costs` en het blok `indexer_engine` van `/overview`).
 * Ontbreekt een antwoord, dan toont de UI "Nog niet gemeten" of "Niet beschikbaar", nooit een verzonnen getal.
 */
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
  by_lifecycle: Partial<Record<Stand, number>>; by_class: Partial<Record<Klasse, number>>; examples?: number; waiting: number;
  last_run: { started_at?: string | null; finished_at?: string | null; status?: string | null; [k: string]: unknown } | null;
}
/** `GET /indexer-autopilot/inbox`: vragen van de ontdekking (`d-…`) en toestemmingen van het onderhoud (`a-…`). */
export interface InboxItem {
  item_id: string; source: "ontdekking" | "onderhoud"; slug: string; kind: string; requires: string; label: string;
  access_class: Klasse | null; title: string; ask: string; why: string; if_ignored: string; created_at: string;
  can_approve: boolean; needs_secret: boolean;
}
export interface Inbox { count: number; hidden: number; items: InboxItem[] }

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
  /** Uit de actieve (of nieuwste) versie. */
  label?: string; protocol?: "torrent" | "usenet"; links?: string[]; active_version?: number | null; login_method?: string | null;
}
/** `POST /definitions/validate`: droog keuren zonder iets op te slaan. */
export interface DefinitionValidateResult {
  valid: boolean; id?: string; sha256?: string; hosts?: string[]; response?: string; fields?: string[]; reason?: string; message?: string;
}
/** `POST /definitions/install` (beheerder). */
export interface DefinitionInstallResult {
  id: string; version: number; state: string; sha256: string; protocol: "torrent" | "usenet"; label: string; links: string[];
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

// ------------------------------------------------------------------ /indexer-autopilot
export const AUTOPILOT_MODI = ["alleen_lezen", "advies", "automatisch_veilig", "toestemming_nodig"] as const;
export type AutopilotModus = (typeof AUTOPILOT_MODI)[number];
/** `GET /indexer-autopilot/status` (ook het antwoord van `POST /settings`). */
export interface AutopilotStatus {
  auto_manage_indexers: boolean; auto_manage_free_indexers: boolean; mode: AutopilotModus; effective_mode: AutopilotModus;
  read_only: boolean; emergency_stop: boolean; last_cycle_at: string | null; cooldown_active: boolean;
  pending_inbox_count: number; recent_actions_count: number; overrides: string[]; settings: Record<string, number>;
}
/** Rij van `GET /indexer-autopilot/actions`; terugdraaien kan alleen bij `uitgevoerd` met `rollback_status: mogelijk`. */
export interface AutopilotAction {
  id: number; slug: string; kind: string; status: string; reason: string;
  rollback_status: "mogelijk" | "niet_mogelijk" | "teruggedraaid"; created_at: string;
}
export interface AutopilotActions { items: AutopilotAction[]; count: number }
/** `POST /indexer-autopilot/run-cycle`. */
export interface CycleResult { dry_run: boolean; effective_mode: AutopilotModus; indexers: number; counts: Record<string, number> }

// ------------------------------------------------------------------ /indexer-costs
/** Blok `savings` van `GET /indexer-costs/overview`: bedragen in euro per maand. */
export interface Savings {
  min_monthly_eur: number | null; expected_monthly_eur: number | null; max_monthly_eur: number | null;
  confidence_level: "hoog" | "middel" | "laag" | "onbekend"; sample_days: number; notices: string[]; explanation: string;
}
export interface CostRecommendation { source_id: string; label: string; monthly_eur: number | null; explanation: string[] }
export const KANS_OORDELEN = ["mogelijk_overbodig", "simulatie_nodig", "simulatie_loopt"] as const;
export interface IndexerCostsOverview {
  period_days: number; savings: Savings; recommendations: Record<string, CostRecommendation[]>; notices: string[];
}
/** Rij van `GET /indexer-costs/sources`. */
export interface CostSource { source_id: string; label: string; paid: "gratis" | "betaald" | "onbekend"; monthly_eur: number | null }
export interface CostSources { items: CostSource[]; count: number }
/** Rij van `GET /indexer-costs/simulations`; `result` bestaat pas na het stoppen. */
export interface CostSimulation {
  id: number; source_id: string; label: string | null; status: "loopt" | "gestopt"; planned_days: number; started_at: string;
  result: { conclusion: string; days_run: number } | null;
}
export interface CostSimulations { items: CostSimulation[]; count: number }

// ------------------------------------------------------------------ /overview (blok indexer_engine)
export interface IndexerEngine {
  available: boolean; reason?: string;
  indexers: { total: number; active: number; trial: number; auto_managed: number; native_adapter: number; free: number; paid: number; problem: number; breakers_open: string[] };
  discovery: { new: number; waiting_for_you: number };
  search: { window_h: number; requests: number; with_results: number; success_ratio: number | null };
  coverage: { own_releases: number; unique_releases: number };
  mediaguard_sync: { available: boolean; mode: string; wanted_synced_at: string | null; partial: boolean };
  prowlarr: { configured: boolean; used_for_search: boolean; used_for_feed: boolean; indexers: number; dependency: "geen" | "gedeeltelijk" | "volledig"; reason: string };
}

/** Bereik van een besparing in euro per maand; zonder kandidaten (`onbekend`) of zonder beide grenzen null. */
export function besparingsBereik(s: Savings | null | undefined): { laag: number; hoog: number } | null {
  if (!s || s.confidence_level === "onbekend" || typeof s.min_monthly_eur !== "number" || typeof s.max_monthly_eur !== "number") return null;
  return { laag: s.min_monthly_eur, hoog: s.max_monthly_eur };
}

/** Gratis = prijs 0 of facturering "free"; betaald = prijs > 0; zonder prijs is het onbekend en telt het nergens mee. */
export function kostenSoort(row: Pick<CostRow, "billing" | "amount_cents">): "gratis" | "betaald" | "onbekend" {
  if (typeof row.amount_cents === "number" && row.amount_cents > 0) return "betaald";
  if (row.amount_cents === 0 || row.billing === "free") return "gratis";
  return "onbekend";
}

export interface IndexerStats {
  actief: number | null; beheerd: number | null; gratis: number | null; betaald: number | null; problemen: number | null;
  nieuw: number | null; zoeksucces: number | null; zoekBasis: number; dekking: number | null;
  besparing: ReturnType<typeof besparingsBereik>; acties: number | null; prowlarrBronnen: number | null;
}

/**
 * Dashboardcijfers uit echte antwoorden. Elke waarde is `null` zolang haar bron ontbreekt of de kern het blok niet kon
 * berekenen (`available: false`); een verhouding zonder metingen blijft null. Er staat hier geen enkel vast getal.
 */
export function indexerStats(bron: { engine?: IndexerEngine | null; autopilot?: AutopilotStatus | null; indexerCosts?: IndexerCostsOverview | null }): IndexerStats {
  const e = bron.engine?.available ? bron.engine : null;
  return {
    actief: e?.indexers.active ?? null, beheerd: e?.indexers.auto_managed ?? null, gratis: e?.indexers.free ?? null,
    betaald: e?.indexers.paid ?? null, problemen: e?.indexers.problem ?? null, nieuw: e?.discovery.new ?? null,
    zoeksucces: e?.search.success_ratio ?? null, zoekBasis: e?.search.requests ?? 0,
    dekking: e && e.coverage.own_releases > 0 ? e.coverage.unique_releases / e.coverage.own_releases : null,
    besparing: besparingsBereik(bron.indexerCosts?.savings), acties: bron.autopilot?.recent_actions_count ?? null,
    prowlarrBronnen: e?.prowlarr.indexers ?? null,
  };
}
