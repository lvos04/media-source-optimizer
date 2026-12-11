"use client";

import { PlugZap, Save } from "lucide-react";
import { useState } from "react";

import { Button, Field, InlineState, Modal, Switch } from "@/components/mg/primitives";
import { api, errorMessage } from "@/lib/api/client";
import { useResource } from "@/lib/api/hooks";
import type { DefinitionItem, DefinitionOverview } from "@/lib/api/indexerbeheer";
import type { AccessClass, AdapterName, DirectIndexer, IndexerTestResult, Protocol } from "@/lib/api/search";
import { useI18n, type MessageKey } from "@/lib/i18n";

type Kind = DirectIndexer["kind"];
type Scope = "normal" | "anime";

const ADAPTERS: Record<Protocol, AdapterName[]> = {
  torrent: ["definition", "torznab", "rss", "http_json", "http_xml", "html"],
  usenet: ["newznab", "spotweb", "rss", "definition"],
};
const ACCESS_CLASSES: AccessClass[] = ["K1", "K2", "K3", "K4", "K5", "K6", "K7"];
const API_ADAPTERS: AdapterName[] = ["newznab", "torznab", "spotweb"];
const MAPPED_ADAPTERS: AdapterName[] = ["http_json", "http_xml", "html"];
const MAPPING_EXAMPLE = '{\n  "items": "data.results.*",\n  "fields": { "title": "name", "magnet": "magnet", "size": "size", "seeders": "seeders", "date": "added" },\n  "path": "/search",\n  "query_param": "q"\n}';

/** A definition can be chosen when it has an active version (the core sets active_version; older answers only the state). */
export const isActiveDefinition = (d: DefinitionItem) => d.active_version != null || d.versions.some((v) => v.state === "actief");

/** `mapping` text → object; "" = none, anything but a JSON object is an error. */
export function parseMapping(text: string): { ok: true; value: Record<string, unknown> | null } | { ok: false } {
  if (!text.trim()) return { ok: true, value: null };
  try {
    const v: unknown = JSON.parse(text);
    return v && typeof v === "object" && !Array.isArray(v) ? { ok: true, value: v as Record<string, unknown> } : { ok: false };
  } catch {
    return { ok: false };
  }
}

/** Add/edit a direct indexer (admin) with any engine adapter: Newznab/Torznab/Spotweb API, a definition, an RSS feed or
 * an own JSON/XML/HTML source with a field mapping. Test uses the unsaved values; the API key is write-only. */
export function DirectIndexerDialog({ protocol, existing, initialKind, onClose, onSaved }: {
  protocol: Protocol; existing?: DirectIndexer | null; initialKind?: Kind; onClose: () => void; onSaved: () => void | Promise<void>;
}) {
  const { t, num } = useI18n();
  const defs = useResource<DefinitionOverview>("/definitions");
  const definitions = (defs.data?.items ?? []).filter((d) => d.protocol === protocol && isActiveDefinition(d));
  // usenet only offers "definition" when such definitions exist; an existing indexer always keeps its own adapter
  const adapters = ADAPTERS[protocol].filter((a) => protocol === "torrent" || a !== "definition" || definitions.length > 0);
  const startAdapter: AdapterName = existing?.adapter ?? existing?.kind
    ?? (initialKind && ADAPTERS[protocol].includes(initialKind) ? initialKind : ADAPTERS[protocol][protocol === "torrent" ? 1 : 0]);
  const [adapter, setAdapter] = useState<AdapterName>(startAdapter);
  const kind: Kind = protocol === "torrent" ? "torznab" : adapter === "spotweb" ? "spotweb" : "newznab";
  const [label, setLabel] = useState(existing?.label ?? (startAdapter === "spotweb" && !existing ? "Spotweb" : ""));
  const [url, setUrl] = useState(existing?.url ?? "");
  const [apiPath, setApiPath] = useState(existing?.api_path ?? (startAdapter === "spotweb" ? "/index.php?page=newznabapi" : "/api"));
  const [apiKey, setApiKey] = useState("");
  const [definitionId, setDefinitionId] = useState(existing?.definition_id ?? "");
  const initialMapping = existing?.mapping ? JSON.stringify(existing.mapping, null, 2) : "";
  const [mapping, setMapping] = useState(initialMapping);
  const [accessClass, setAccessClass] = useState<AccessClass>(existing?.access_class ?? "K7");
  const [scopes, setScopes] = useState<Scope[]>(existing?.scopes ?? ["normal", "anime"]);
  const [priv, setPriv] = useState(existing?.private ?? protocol === "usenet");
  const [enabled, setEnabled] = useState(existing?.enabled ?? true);
  const [rate, setRate] = useState(String(existing?.rate_per_min ?? 30));
  const [quota, setQuota] = useState(String(existing?.daily_quota ?? 0));
  const [timeout, setTimeoutS] = useState(String(existing?.timeout_s ?? 15));
  const [pending, setPending] = useState<"test" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<IndexerTestResult | null>(null);

  const hasApiPath = API_ADAPTERS.includes(adapter);
  const hasMapping = MAPPED_ADAPTERS.includes(adapter);
  const hasKey = hasApiPath || adapter === "definition";
  const chosenDef = definitions.find((d) => d.id === definitionId);

  const toggleScope = (s: Scope) => setScopes((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]));
  const changeAdapter = (a: AdapterName) => {
    setAdapter(a);
    if (a === "spotweb" && apiPath === "/api") setApiPath("/index.php?page=newznabapi");
    if (a !== "spotweb" && apiPath === "/index.php?page=newznabapi") setApiPath("/api");
    // a public definition is open (K1); everything entered by hand stays the admin's own service (K7) until chosen otherwise
    if (!existing) setAccessClass(a === "definition" ? (priv ? "K6" : "K1") : "K7");
  };
  const changeDefinition = (id: string) => {
    const next = definitions.find((d) => d.id === id);
    // only overwrite label/url that are empty or still came from the previous definition
    if (next?.label && (!label.trim() || label === (chosenDef?.label ?? ""))) setLabel(next.label);
    if (next?.links?.[0] && (!url.trim() || url === (chosenDef?.links?.[0] ?? ""))) setUrl(next.links[0]);
    setDefinitionId(id);
  };

  /** Adapter fields for test and save; null when the mapping is not valid JSON (error already shown). */
  const adapterFields = () => {
    const m = hasMapping ? parseMapping(mapping) : { ok: true as const, value: null };
    if (!m.ok) { setError(t("idx.form.mappingInvalid")); return null; }
    if (adapter === "definition" && !definitionId) { setError(t("idx.form.definitionRequired")); return null; }
    if (hasMapping && !m.value) { setError(t("idx.form.mappingRequired")); return null; }
    return {
      adapter, access_class: accessClass,
      ...(adapter === "definition" ? { definition_id: definitionId } : {}),
      ...(hasMapping ? { mapping: m.value } : {}),
    };
  };
  /** On edit only the setup fields that changed (the core merges them with the stored row and re-checks the setup
   * only when one is sent), so a label or on/off change never fails on a definition that is no longer active. */
  const changedOnly = (extra: Record<string, unknown>) => {
    if (!existing) return extra;
    const before: Record<string, unknown> = {
      adapter: existing.adapter ?? existing.kind, access_class: existing.access_class ?? "K7",
      definition_id: existing.definition_id ?? null, mapping: existing.mapping ?? null,
    };
    // mapping: compare with the text the dialog started with, so a key order from the core is no change
    const same = (k: string) => k === "mapping" ? mapping === initialMapping : JSON.stringify(extra[k] ?? null) === JSON.stringify(before[k]);
    return Object.fromEntries(Object.entries(extra).filter(([k]) => !same(k)));
  };

  const test = async () => {
    setError(null);
    setResult(null);
    const extra = adapterFields();
    if (!extra) return;
    setPending("test");
    try {
      setResult(await api.post<IndexerTestResult>("/indexers/direct/test", {
        kind, url: url.trim(), ...(hasApiPath ? { api_path: apiPath } : {}), api_key: (hasKey && apiKey) || undefined, slug: existing?.slug, ...extra,
      }));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setPending(null);
    }
  };

  const save = async () => {
    if (!scopes.length) { setError(t("idx.form.scopeRequired")); return; }
    setError(null);
    const extra = adapterFields();
    if (!extra) return;
    setPending("save");
    const body = {
      label: label.trim() || url.trim(), url: url.trim(), ...(hasApiPath ? { api_path: apiPath } : {}), scopes, private: priv, enabled,
      rate_per_min: Number(rate) || 30, daily_quota: Number(quota) || 0, timeout_s: Number(timeout) || 15,
      ...(hasKey && apiKey ? { api_key: apiKey } : {}), ...changedOnly(extra),
    };
    try {
      if (existing) await api.patch(`/indexers/direct/${encodeURIComponent(existing.slug)}`, body);
      else await api.post("/indexers/direct", { kind, ...body });
      await onSaved();
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setPending(null);
    }
  };

  return (
    <Modal open onClose={onClose} title={existing ? t("idx.edit") : t("idx.add")}
      footer={<>
        <Button onClick={onClose}>{t("action.cancel")}</Button>
        <Button icon={PlugZap} pending={pending === "test"} disabled={!url.trim() || pending === "save"} onClick={() => void test()}>{t("action.test")}</Button>
        <Button variant="primary" icon={Save} pending={pending === "save"} disabled={!url.trim() || pending === "test"} onClick={() => void save()}>{t("action.store")}</Button>
      </>}>
      <div className="stack">
        {!existing ? (
          <Field label={t("idx.form.kind")} htmlFor="ix-kind">
            <select id="ix-kind" className="select" value={adapter} onChange={(e) => changeAdapter(e.target.value as AdapterName)}>
              {adapters.map((a) => <option key={a} value={a}>{t(`idx.form.adapter.${protocol}.${a}` as MessageKey)}</option>)}
            </select>
          </Field>
        ) : <p className="t-2 m-0">{t("idx.form.kind")}: {t(`idx.form.adapter.${protocol}.${adapter}` as MessageKey)}</p>}
        {adapter === "spotweb" && !existing ? <InlineState tone="info">{t("idx.form.spotwebHint")}</InlineState> : null}
        {adapter === "definition" ? (
          definitions.length || existing ? (
            <Field label={t("idx.form.definition")} hint={chosenDef?.login_method ? t("idx.form.definitionLogin", { method: chosenDef.login_method }) : t("idx.form.definitionHint")} htmlFor="ix-def">
              <select id="ix-def" className="select" value={definitionId} onChange={(e) => changeDefinition(e.target.value)}>
                <option value="">{t("idx.form.definitionChoose")}</option>
                {existing?.definition_id && !chosenDef ? <option value={existing.definition_id}>{existing.definition_id}</option> : null}
                {definitions.map((d) => <option key={d.id} value={d.id}>{d.label ? `${d.label} (${d.id})` : d.id}</option>)}
              </select>
            </Field>
          ) : <InlineState tone="info">{defs.loading ? t("state.loading") : t("idx.form.definitionNone")}</InlineState>
        ) : null}
        <Field label={t("idx.form.label")} htmlFor="ix-label">
          <input id="ix-label" className="input" value={label} maxLength={80} onChange={(e) => setLabel(e.target.value)} />
        </Field>
        <Field label={t("idx.form.url")} hint={t("idx.form.urlHint")} htmlFor="ix-url">
          <input id="ix-url" className="input mono" value={url} inputMode="url" autoComplete="off" spellCheck={false} onChange={(e) => setUrl(e.target.value)} />
        </Field>
        {hasApiPath ? (
          <Field label={t("idx.form.apiPath")} hint={t("idx.form.apiPathHint")} htmlFor="ix-path">
            <input id="ix-path" className="input mono" value={apiPath} onChange={(e) => setApiPath(e.target.value)} />
          </Field>
        ) : null}
        {hasKey ? (
          <Field label={adapter === "definition" ? t("idx.form.apiKeyOptional") : t("idx.form.apiKey")} htmlFor="ix-key">
            <input id="ix-key" type="password" className="input" autoComplete="new-password" value={apiKey}
              placeholder={existing?.api_key === "ingesteld" ? t("idx.form.apiKeySet") : t("idx.form.apiKeyEmpty")} onChange={(e) => setApiKey(e.target.value)} />
          </Field>
        ) : null}
        {hasMapping ? (
          <Field label={t("idx.form.mapping")} hint={t("idx.form.mappingHint")} htmlFor="ix-mapping">
            <textarea id="ix-mapping" className="input mono" rows={8} spellCheck={false} value={mapping} placeholder={MAPPING_EXAMPLE}
              onChange={(e) => setMapping(e.target.value)} />
          </Field>
        ) : null}
        <Field label={t("idx.form.accessClass")} hint={t("idx.form.accessClassHint")} htmlFor="ix-class">
          <select id="ix-class" className="select" value={accessClass} onChange={(e) => setAccessClass(e.target.value as AccessClass)}>
            {ACCESS_CLASSES.map((k) => <option key={k} value={k}>{t(`idx.form.class.${k}` as MessageKey)}</option>)}
          </select>
        </Field>
        <fieldset className="stack-sm" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="label">{t("idx.form.scopes")}</legend>
          <div className="row wrap" style={{ gap: 14 }}>
            {(["normal", "anime"] as Scope[]).map((s) => (
              <label key={s} className="row" style={{ gap: 6 }}>
                <input type="checkbox" className="check" checked={scopes.includes(s)} onChange={() => toggleScope(s)} />{t(`idx.scope.${s}`)}
              </label>
            ))}
          </div>
          <p className="hint">{t("idx.form.scopesHint")}</p>
        </fieldset>
        <div className="row wrap" style={{ gap: 12 }}>
          <Field label={t("idx.form.rate")} htmlFor="ix-rate"><input id="ix-rate" className="input" inputMode="numeric" style={{ width: 100 }} value={rate} onChange={(e) => setRate(e.target.value)} /></Field>
          <Field label={t("idx.form.quota")} htmlFor="ix-quota"><input id="ix-quota" className="input" inputMode="numeric" style={{ width: 120 }} value={quota} onChange={(e) => setQuota(e.target.value)} /></Field>
          <Field label={t("idx.form.timeout")} htmlFor="ix-timeout"><input id="ix-timeout" className="input" inputMode="numeric" style={{ width: 90 }} value={timeout} onChange={(e) => setTimeoutS(e.target.value)} /></Field>
        </div>
        <label className="row t-2"><Switch checked={priv} onChange={(v) => { setPriv(v); if (!existing && adapter === "definition") setAccessClass(v ? "K6" : "K1"); }} label={t("idx.form.private")} />{t("idx.form.private")}</label>
        <label className="row t-2"><Switch checked={enabled} onChange={setEnabled} label={t("idx.form.enabled")} />{t("idx.form.enabled")}</label>
        {result ? (
          <InlineState tone={result.ok ? "success" : "danger"} role="status">
            <strong>{result.ok ? t("connector.testOk") : t("connector.testFailed")}</strong>
            <div>{result.message}</div>
            {result.latency_ms !== undefined && result.latency_ms !== null ? <div className="t-2">{t("connector.latency")} {num(result.latency_ms)} ms</div> : null}
          </InlineState>
        ) : null}
        {error ? <InlineState tone="danger" role="alert">{error}</InlineState> : null}
      </div>
    </Modal>
  );
}
