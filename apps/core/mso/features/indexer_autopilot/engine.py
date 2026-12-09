"""De onderhoudscyclus: beoordelen, beslissen, vastleggen, uitvoeren en terugdraaien.

Volgorde van de grenzen bij elke beslissing: handmatige keuze → afkoeling en wijzigingsvenster → al een open
voorstel → modus. Uitvoeren, goedkeuren en terugdraaien zijn geblokkeerd in de alleen-lezen stand en bij de noodstop
(pauze of noodrem). Elke uitgevoerde handeling bewaart de stand van vóór de wijziging en een auditregel.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException

from mso.features.indexer_autopilot import policy as P
from mso.features.indexer_autopilot import settings

ORDER = "zoekvolgorde"      # stand en handmatige keuze van de prioriteiten als geheel
DEFINITIONS = "definities"  # idem voor het bijwerken van definities
OPEN = ("advies", "wacht_op_toestemming")
EXEMPT_FROM_FLAP_GUARD = ("blokkeren", "overlap")  # veiligheid wacht niet op afkoeling; advies wijzigt niets
# soort inbox-item uit de ontdekking → wat de eigenaar moet doen
REQUIRES = {"account_nodig": "account", "sleutel_verlopen": "api_key", "betaling_overwegen": "betaling",
            "voorwaarden": "voorwaarden", "keuze_nodig": "keuze", "quarantaine_beoordelen": "beoordeling",
            "challenge_gevraagd": "geen"}
NEEDS_SECRET = ("account_nodig", "sleutel_verlopen")
CHOICE = ("keuze_nodig", "voorwaarden", "betaling_overwegen")


def _live_flags() -> dict[str, bool]:
    from mso import state
    return {"read_only": state.mode() not in ("manage", "autopilot"), "stopped": state.paused() or bool(state.hold())}


def _live_audit(actor: str, action: str, summary: str, target: str, detail: dict[str, Any]) -> None:
    from mso.audit import audit
    audit(actor, action, summary, target=target, detail=detail)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass
class _Run:
    cfg: dict[str, Any]
    now: datetime
    mode: str
    actor: str
    dry_run: bool
    writable: bool
    states: dict[str, dict[str, Any]] = field(default_factory=dict)
    results: list[dict[str, Any]] = field(default_factory=list)

    def note(self, slug: str, kind: str, outcome: str, reason: str, **extra: Any) -> None:
        self.results.append({"slug": slug, "kind": kind, "outcome": outcome, "reason": reason, **extra})


class Autopilot:
    def __init__(self, store: Any, ports: Any, *, cfg: Callable[[], dict[str, Any]] = settings.load,
                 flags: Callable[[], dict[str, bool]] = _live_flags, audit: Callable[..., None] = _live_audit,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.store, self.ports, self.cfg, self.flags, self.audit, self.clock = store, ports, cfg, flags, audit, clock

    # ------------------------------------------------------------------ grenzen
    def blocked(self) -> str | None:
        flags = self.flags()
        if flags["read_only"]:
            return "MSO staat in de alleen-lezen stand"
        return "De noodstop (pauze of noodrem) is actief" if flags["stopped"] else None

    def _require_writable(self) -> None:
        reason = self.blocked()
        if reason:
            raise HTTPException(409, detail=f"{reason}; er is niets gewijzigd")

    def _action(self, action_id: int) -> dict[str, Any]:
        action = self.store.action(action_id)
        if action is None:
            raise HTTPException(404, detail="Onbekende beslissing")
        return action

    # ------------------------------------------------------------------ cyclus
    def run_cycle(self, actor: str = "systeem", *, dry_run: bool = False, trigger: str = "handmatig") -> dict[str, Any]:
        cfg, flags = self.cfg(), self.flags()
        mode = P.effective_mode(cfg["mode"], read_only=flags["read_only"], stopped=flags["stopped"],
                                master=bool(cfg["auto_manage_indexers"]))
        run = _Run(cfg, self.clock(), mode, actor, dry_run, not (flags["read_only"] or flags["stopped"]))
        indexers = self.ports.indexers()
        self._evaluate_experiments(indexers, run)  # vóór het inlezen van de standen: terugdraaien wijzigt ze
        for ix in indexers:
            run.states[ix["slug"]] = self._observe(ix, run)
        decisions: list[dict[str, Any]] = []
        for ix in indexers:
            decisions += self._judge(ix, run.states[ix["slug"]], indexers, run)
        decisions += self._overlaps(indexers) + self._priority(indexers, run) + self._candidates(run)
        decisions += self._definitions()
        for decision in decisions:
            self._dispose(decision, run)
        counts: dict[str, int] = {}
        for r in run.results:
            counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
        out = {"dry_run": dry_run, "trigger": trigger, "mode": cfg["mode"], "effective_mode": mode,
               "emergency_stop": flags["stopped"], "read_only": flags["read_only"], "indexers": len(indexers),
               "counts": counts, "results": run.results}
        if not dry_run:
            self.store.add_cycle({"trigger": trigger, "actor": actor, "mode": mode, "started_at": run.now,
                                  "finished_at": self.clock(), "summary": {"indexers": len(indexers), **counts}})
        return out

    def _observe(self, ix: dict[str, Any], run: _Run) -> dict[str, Any]:
        """Een bron die buiten MSO om is aan- of uitgezet is een handmatige keuze: vergrendelen."""
        st = self.store.state(ix["slug"])
        expected = st["expected_enabled"]
        if expected is None or bool(ix["enabled"]) == expected or st["manual_override"]:
            return st
        st.update(manual_override=True, override_reason="buiten MSO om gewijzigd", override_by="eigenaar",
                  expected_enabled=None, status="normaal" if ix["enabled"] else st["status"])
        run.note(ix["slug"], "handmatige_keuze", "vergrendeld", st["override_reason"])
        if not run.dry_run:
            self.store.save_state(st)
            self.audit("systeem", "indexer_autopilot.override", f"{ix['slug']}: handmatige keuze herkend",
                       ix["slug"], {"enabled": bool(ix["enabled"])})
        return st

    def _judge(self, ix: dict[str, Any], st: dict[str, Any], indexers: list[dict[str, Any]],
               run: _Run) -> list[dict[str, Any]]:
        slug, cfg, now = ix["slug"], run.cfg, run.now
        if st["status"] == "geblokkeerd":
            return []
        if ix.get("unsafe"):
            return [_decision(slug, "blokkeren", f"onveilige resultaten: {ix['unsafe']}", {"unsafe": ix["unsafe"]})]
        if st["status"] == "uit":
            return self._retest(slug, st, run)
        if not ix["enabled"]:
            return []
        health = ix.get("health") or {}
        verdict = P.classify(health, cfg, now)
        evidence = {"oordeel": verdict, "n": health.get("n", 0), "failures": health.get("failures", 0),
                    "failing_since": _iso(health.get("failing_since"))}
        if verdict == "permanent":
            if not any(o["enabled"] and o["protocol"] == ix["protocol"] and o["slug"] != slug for o in indexers):
                run.note(slug, "uitschakelen", "overgeslagen", "laatste werkende bron van dit protocol blijft aan")
                return []
            return [_decision(slug, "uitschakelen", "permanente uitval: ononderbroken storing sinds "
                              f"{evidence['failing_since']}", evidence)]
        if st["spared_until"] and st["spared_until"] > now:
            return []
        if verdict == "tijdelijk":
            until = now + timedelta(minutes=int(cfg["cooldown_min"]))
            return [_decision(slug, "ontzien", "tijdelijke storing: de bron wordt ontzien, niet uitgeschakeld",
                              evidence, {"spared_until": _iso(until)})]
        if P.quota_pressure(ix.get("quota"), cfg):
            midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            return [_decision(slug, "ontzien", "dagquotum bijna op: de bron wordt tot middernacht ontzien",
                              {"quota": ix["quota"]}, {"spared_until": _iso(midnight)})]
        return []

    def _retest(self, slug: str, st: dict[str, Any], run: _Run) -> list[dict[str, Any]]:
        """Periodiek hertesten van een door het onderhoud uitgeschakelde bron (alleen lezen)."""
        if st["next_retest_at"] and st["next_retest_at"] > run.now:
            return []
        if run.dry_run:
            run.note(slug, "hertesten", "gepland", "de hertest loopt alleen in een echte cyclus")
            return []
        try:
            ok = bool(self.ports.probe(slug))
        except Exception:
            ok = False
        st["ok_retests"] = st["ok_retests"] + 1 if ok else 0
        st["next_retest_at"] = run.now + timedelta(minutes=int(run.cfg["retest_interval_min"]))
        self.store.save_state(st)
        run.note(slug, "hertesten", "goed" if ok else "mislukt", f"{st['ok_retests']} goede hertests op rij")
        if st["ok_retests"] < int(run.cfg["recover_ok"]):
            return []
        return [_decision(slug, "heractiveren", f"hersteld: {st['ok_retests']} goede hertests op rij",
                          {"ok_retests": st["ok_retests"]})]

    def _overlaps(self, indexers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for ix in indexers:
            if ix["enabled"] and ix.get("overlap_key"):
                groups.setdefault(ix["overlap_key"], []).append(ix)
        out = []
        for key, group in groups.items():
            best, *rest = sorted(group, key=lambda ix: (-(ix.get("score") or -1.0), ix["slug"]))
            out += [_decision(ix["slug"], "overlap", f"overlapt met {best['slug']} (zelfde bron: {key})",
                              {"overlapt_met": best["slug"], "sleutel": key}) for ix in rest]
        return out

    def _running_experiments(self) -> list[dict[str, Any]]:
        # shortcut: leest de laatste 500 uitgevoerde beslissingen; een eigen query zodra dat log groter wordt
        return [a for a in self.store.actions(500, ("uitgevoerd",)) if a["evaluate_after"] and not a["outcome"]]

    def _priority(self, indexers: list[dict[str, Any]], run: _Run) -> list[dict[str, Any]]:
        """Zoekvolgorde op score als één gecontroleerd experiment: hooguit één tegelijk, met basislijn."""
        ranked = sorted((ix for ix in indexers if ix["enabled"] and ix.get("score") is not None
                         and run.states[ix["slug"]]["status"] == "normaal"
                         and not run.states[ix["slug"]]["manual_override"]),
                        key=lambda ix: (-ix["score"], ix["slug"]))
        new = {ix["slug"]: rank for rank, ix in enumerate(ranked, 1)}
        if not new or new == {s: run.states[s]["priority"] for s in new} or self._running_experiments():
            return []
        undone = next((a for a in self.store.actions(500, ("teruggedraaid",)) if a["kind"] == "prioriteit"), None)
        if undone and undone["change"]["priorities"] == new:
            return []  # dezelfde volgorde is al eens slechter gebleken of teruggedraaid: niet opnieuw proberen
        return [_decision(ORDER, "prioriteit", "zoekvolgorde aangepast aan de scores (experiment met nameting)",
                          {"scores": {ix["slug"]: ix["score"] for ix in ranked}, "baseline": _total(ranked)},
                          {"priorities": new})]

    def _evaluate_experiments(self, indexers: list[dict[str, Any]], run: _Run) -> None:
        for action in self._running_experiments():
            if action["evaluate_after"] > run.now:
                continue
            current = _total([ix for ix in indexers if ix["slug"] in action["change"]["priorities"]])
            verdict = P.experiment_verdict(action["evidence"]["baseline"], current, run.cfg)
            if run.dry_run:
                run.note(ORDER, "experiment", "gepland", f"nameting: {verdict}", action_id=action["id"])
            elif verdict == "onvoldoende_data":
                action["evaluate_after"] = run.now + timedelta(hours=int(run.cfg["experiment_eval_h"]))
                self.store.save_action(action)
                run.note(ORDER, "experiment", "verlengd", "te weinig metingen voor een oordeel", action_id=action["id"])
            elif verdict == "behouden":
                action.update(outcome="behouden", evidence={**action["evidence"], "nameting": current})
                self.store.save_action(action)
                run.note(ORDER, "experiment", "behouden", "niet slechter dan de basislijn", action_id=action["id"])
            elif not run.writable or self.store.state(ORDER)["manual_override"]:
                run.note(ORDER, "experiment", "overgeslagen", "slechter, maar terugdraaien is nu niet toegestaan "
                         "(alleen-lezen, noodstop of handmatige keuze)", action_id=action["id"])
            else:
                self._rollback(action, "systeem", "automatisch teruggedraaid: prestaties verslechterd na het "
                               "experiment", automatic=True, evidence={"nameting": current})
                run.note(ORDER, "experiment", "teruggedraaid", "prestaties verslechterd", action_id=action["id"])

    def _candidates(self, run: _Run) -> list[dict[str, Any]]:
        if not run.cfg["auto_manage_free_indexers"]:
            return []
        out = []
        for c in self.ports.candidates():
            risk = P.activation_risk(c)
            if risk is None or not c.get("ready"):
                continue  # K8, K5, K6 en bronnen zonder keuze van de eigenaar: nooit, ook niet als advies
            out.append({**_decision(c["id"], "activeren", f"proef goed doorlopen ({c['access_class']})",
                                    {"access_class": c["access_class"], "label": c.get("label")}), "risk": risk})
        return out

    def _definitions(self) -> list[dict[str, Any]]:
        stale = self.ports.stale_definitions()
        if not stale:
            return []
        return [_decision(DEFINITIONS, "definitie_bijwerken", f"{len(stale)} verouderde definitie(s)",
                          {"definities": stale})]

    # ------------------------------------------------------------------ beslissen
    def _open_exists(self, slug: str, kind: str, run: _Run) -> bool:
        """Een wachtend verzoek, of een advies of afwijzing binnen het venster, voor dezelfde bron en handeling."""
        start = run.now - timedelta(hours=int(run.cfg["window_h"]))
        return any(a["slug"] == slug and a["kind"] == kind
                   and (a["status"] == "wacht_op_toestemming" or a["created_at"] >= start)
                   for a in self.store.actions(500, (*OPEN, "afgewezen")))

    def _dispose(self, d: dict[str, Any], run: _Run) -> None:
        slug, kind = d["slug"], d["kind"]
        st = run.states.setdefault(slug, self.store.state(slug))
        skip = None
        if st["manual_override"] and kind != "blokkeren":
            skip = "handmatige keuze van de eigenaar"
        elif st["manual_override"]:  # onveilig blijft zichtbaar, maar MSO wijzigt de bron niet
            d = {**d, "risk": "advies", "reason": d["reason"] + " (handmatige keuze: MSO wijzigt niets zelf)"}
        elif kind not in EXEMPT_FROM_FLAP_GUARD:
            skip = P.flap_guard(st, run.cfg, run.now)
        if skip is None and self._open_exists(slug, kind, run):
            skip = "er ligt al een voorstel of een recente afwijzing"
        outcome = P.disposition(d["risk"], run.mode)
        if skip is not None or outcome == "waargenomen" or run.dry_run:
            run.note(slug, kind, "overgeslagen" if skip else outcome, skip or d["reason"])
            return
        action = self.store.add_action({
            **d, "mode": run.mode, "actor": run.actor, "created_at": run.now,
            "status": "wacht_op_toestemming" if outcome == "wacht_op_toestemming" else "advies"})
        if outcome == "uitvoeren":
            action = self._execute(action, st, run.actor)
        else:
            self.audit(run.actor, "indexer_autopilot.proposed", f"{slug}: {kind} ({action['status']})", slug,
                       {"action_id": action["id"], "reden": d["reason"]})
        run.note(slug, kind, action["status"], action["error"] or d["reason"], action_id=action["id"])

    # ------------------------------------------------------------------ uitvoeren en terugdraaien
    def _stamp(self, st: dict[str, Any], now: datetime) -> None:
        st["last_change_at"] = now
        st["changes"] = [*st["changes"][-49:], now.isoformat()]
        self.store.save_state(st)

    def _set_priorities(self, priorities: dict[str, int | None]) -> dict[str, int | None]:
        before = {}
        for slug, priority in priorities.items():
            other = self.store.state(slug)
            before[slug], other["priority"] = other["priority"], priority
            self.store.save_state(other)
        return before

    def _apply(self, action: dict[str, Any], st: dict[str, Any], actor: str, by_person: bool,
               now: datetime) -> tuple[dict[str, Any], bool]:
        """Voer één handeling uit; geeft de stand van vóór de wijziging en of terugdraaien mogelijk is."""
        kind, slug, change = action["kind"], action["slug"], action["change"]
        retest = now + timedelta(minutes=int(self.cfg()["retest_interval_min"]))
        if kind == "ontzien":
            snapshot = {"spared_until": _iso(st["spared_until"])}
            st["spared_until"] = _dt(change["spared_until"])
        elif kind in ("uitschakelen", "blokkeren"):
            snapshot = {"status": st["status"]}
            self.ports.set_enabled(slug, False)
            st.update(status="uit" if kind == "uitschakelen" else "geblokkeerd", expected_enabled=False,
                      ok_retests=0, next_retest_at=retest)
        elif kind == "heractiveren":
            snapshot = {"status": st["status"]}
            self.ports.set_enabled(slug, True)
            st.update(status="normaal", expected_enabled=True, ok_retests=0, next_retest_at=None)
        elif kind == "prioriteit":
            snapshot = {"priorities": self._set_priorities(change["priorities"])}
        elif kind == "activeren":
            # opnieuw toetsen op het moment van uitvoeren: de klasse kan intussen strenger zijn geworden
            risk = P.activation_risk(next((c for c in self.ports.candidates() if c["id"] == slug), None))
            if risk is None or (risk == "toestemming_nodig" and not by_person):
                raise PermissionError("deze bron mag niet (meer) zonder toestemming worden geactiveerd")
            self.ports.activate(slug, actor)
            snapshot = {"catalog_id": slug}
            st["expected_enabled"] = True
        elif kind == "definitie_bijwerken":
            self.ports.trigger_definition_update(actor)
            return {}, False
        else:
            raise ValueError(f"'{kind}' is alleen een advies en kan niet worden uitgevoerd")
        return snapshot, True

    def _execute(self, action: dict[str, Any], st: dict[str, Any], actor: str, *,
                 by_person: bool = False) -> dict[str, Any]:
        now = self.clock()
        try:
            snapshot, reversible = self._apply(action, st, actor, by_person, now)
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            action.update(status="mislukt", error=str(detail)[:300], decided_by=actor if by_person else None)
            self.store.save_action(action)
            self._stamp(st, now)  # ook een mislukte poging telt: pas na de afkoeling opnieuw
            self.audit(actor, "indexer_autopilot.failed", f"{action['slug']}: {action['kind']} mislukt",
                       action["slug"], {"action_id": action["id"], "fout": action["error"]})
            return action
        self._stamp(st, now)
        action.update(status="uitgevoerd", snapshot=snapshot, decided_by=actor if by_person else None,
                      rollback_status="mogelijk" if reversible else "niet_mogelijk")
        if action["kind"] == "prioriteit":
            action["evaluate_after"] = now + timedelta(hours=int(self.cfg()["experiment_eval_h"]))
        self.store.save_action(action)
        self.audit(actor, "indexer_autopilot.applied", f"{action['slug']}: {action['kind']} ({action['reason']})",
                   action["slug"], {"action_id": action["id"], "wijziging": action["change"], "vooraf": snapshot})
        return action

    def rollback(self, action_id: int, actor: str, reason: str) -> dict[str, Any]:
        """Een beheerder draait een eerdere wijziging terug; dat geldt daarna als handmatige keuze voor die bron."""
        return self._rollback(self._action(action_id), actor, reason, automatic=False)

    def _rollback(self, action: dict[str, Any], actor: str, reason: str, *, automatic: bool,
                  evidence: dict[str, Any] | None = None) -> dict[str, Any]:
        if action["status"] != "uitgevoerd" or action["rollback_status"] != "mogelijk":
            raise HTTPException(409, detail="Deze beslissing is niet (meer) terug te draaien")
        self._require_writable()
        now, kind, slug, snapshot = self.clock(), action["kind"], action["slug"], action["snapshot"]
        st = self.store.state(slug)
        if kind == "ontzien":
            st["spared_until"] = _dt(snapshot["spared_until"])
        elif kind in ("uitschakelen", "blokkeren"):
            enabled = snapshot["status"] == "normaal"  # was de bron al uit, dan blijft zij uit
            self.ports.set_enabled(slug, enabled)
            st.update(status=snapshot["status"], expected_enabled=enabled, next_retest_at=None)
        elif kind == "heractiveren":
            self.ports.set_enabled(slug, False)
            st.update(status=snapshot["status"], expected_enabled=False, next_retest_at=None)
        elif kind == "prioriteit":
            self._set_priorities(snapshot["priorities"])
        elif kind == "activeren":
            self.ports.deactivate(slug, actor, reason)
            st["expected_enabled"] = False
        if not automatic:
            st.update(manual_override=True, override_reason=f"teruggedraaid: {reason}", override_by=actor)
        self._stamp(st, now)
        action.update(status="teruggedraaid", rollback_status="teruggedraaid", rollback_reason=reason,
                      rolled_back_by=actor, rolled_back_at=now, evidence={**action["evidence"], **(evidence or {})},
                      outcome="teruggedraaid" if action["evaluate_after"] else action["outcome"])
        self.store.save_action(action)
        self.audit(actor, "indexer_autopilot.rolled_back", f"{slug}: {kind} teruggedraaid ({reason})", slug,
                   {"action_id": action["id"], "automatisch": automatic, "hersteld": snapshot})
        return action

    def decide_action(self, action_id: int, decision: str, actor: str) -> dict[str, Any]:
        """``approve`` voert een open voorstel uit (een mens beslist); ``dismiss`` wijst het af."""
        action = self._action(action_id)
        if action["status"] not in OPEN:
            raise HTTPException(409, detail="Deze beslissing staat niet meer open")
        if decision == "dismiss":
            action.update(status="afgewezen", decided_by=actor)
            self.store.save_action(action)
            self.audit(actor, "indexer_autopilot.dismissed", f"{action['slug']}: {action['kind']} afgewezen",
                       action["slug"], {"action_id": action_id})
            return action
        if action["kind"] == "overlap":
            raise HTTPException(409, detail="Dit is alleen een advies; er valt niets uit te voeren")
        self._require_writable()
        action = self._execute(action, self.store.state(action["slug"]), actor, by_person=True)
        if action["status"] == "mislukt":
            raise HTTPException(409, detail=f"Uitvoeren mislukt: {action['error']}")
        return action

    def set_override(self, slug: str, locked: bool, reason: str, actor: str) -> dict[str, Any]:
        st = self.store.state(slug)
        st.update(manual_override=locked, override_reason=reason if locked else "",
                  override_by=actor if locked else None, expected_enabled=None)
        self.store.save_state(st)
        self.audit(actor, "indexer_autopilot.override", f"{slug}: handmatige keuze "
                   f"{'vergrendeld' if locked else 'ontgrendeld'}", slug, {"locked": locked, "reden": reason})
        return st

    # ------------------------------------------------------------------ inbox "Wacht op jou"
    def _items(self) -> list[dict[str, Any]]:
        items = [{
            "item_id": f"d-{r['id']}", "source": "ontdekking", "slug": r["catalog_id"], "kind": r["kind"],
            "requires": REQUIRES.get(r["kind"], "keuze"), "label": r.get("label") or r["catalog_id"],
            "access_class": r.get("access_class"), "title": r["title"], "ask": r["ask"], "why": r["why"],
            "if_ignored": r["if_ignored"], "created_at": r["created_at"],
            "can_approve": r["kind"] != "challenge_gevraagd" and r.get("access_class") != "K8",
            "needs_secret": r["kind"] in NEEDS_SECRET,
        } for r in self.ports.discovery_inbox()]
        items += [{
            "item_id": f"a-{a['id']}", "source": "onderhoud", "slug": a["slug"], "kind": a["kind"],
            "requires": "toestemming", "label": a["slug"], "access_class": a["evidence"].get("access_class"),
            "title": f"Toestemming gevraagd: {a['kind']} voor {a['slug']}", "ask": "Mag MSO dit uitvoeren?",
            "why": a["reason"], "if_ignored": "Er verandert niets.", "created_at": a["created_at"],
            "can_approve": True, "needs_secret": False,
        } for a in self.store.actions(500, ("wacht_op_toestemming",))]
        return items

    def inbox(self) -> dict[str, Any]:
        now, marks = self.clock(), self.store.marks()

        def hidden(item: dict[str, Any]) -> bool:
            mark = marks.get(item["item_id"])
            return mark is not None and (mark["status"] != "gesluimerd" or mark["snooze_until"] > now)

        items = self._items()
        visible = [i for i in items if not hidden(i)]
        return {"count": len(visible), "hidden": len(items) - len(visible), "items": visible}

    def decide_inbox(self, item_id: str, decision: str, actor: str, *, snooze_hours: int = 24,
                     secret: str | None = None) -> dict[str, Any]:
        item = next((i for i in self._items() if i["item_id"] == item_id), None)
        if item is None:
            raise HTTPException(404, detail="Dit inbox-item bestaat niet (meer)")
        if decision == "snooze":
            mark = {"status": "gesluimerd", "snooze_until": self.clock() + timedelta(hours=snooze_hours)}
        elif decision == "dismiss":
            if item["source"] == "onderhoud":
                self.decide_action(int(item_id[2:]), "dismiss", actor)
            mark = {"status": "weggezet", "snooze_until": None}
        else:
            self._approve_item(item, actor, secret)
            mark = {"status": "goedgekeurd", "snooze_until": None}
        self.store.put_mark(item_id, {**mark, "decided_by": actor})
        self.audit(actor, "indexer_autopilot.inbox", f"{item['title']}: {mark['status']}", item["slug"],
                   {"item_id": item_id, "besluit": decision})
        return {"item_id": item_id, "decision": decision, **mark}

    def _approve_item(self, item: dict[str, Any], actor: str, secret: str | None) -> None:
        if not item["can_approve"]:
            raise HTTPException(409, detail="Dit item is niet goed te keuren: MSO lost geen challenge op en "
                                            "activeert geen geblokkeerde bron")
        if item["source"] == "onderhoud":
            self.decide_action(int(item["item_id"][2:]), "approve", actor)
            return
        self._require_writable()
        if item["needs_secret"]:
            if not secret:
                raise HTTPException(422, detail="Voer de sleutel van je eigen account in; MSO maakt geen account aan")
            self.ports.set_secret(item["slug"], secret, actor)
        elif item["kind"] in CHOICE:
            self.ports.choose(item["slug"], actor)  # de eigenaar kiest zelf; MSO betaalt of aanvaardt nooit iets
        else:
            self.ports.reactivate(item["slug"], actor)

    # ------------------------------------------------------------------ lezen
    def status(self) -> dict[str, Any]:
        cfg, flags, now = self.cfg(), self.flags(), self.clock()
        last = self.store.last_cycle()
        cooldown, window = timedelta(minutes=int(cfg["cooldown_min"])), timedelta(hours=int(cfg["window_h"]))
        return {
            "auto_manage_indexers": bool(cfg["auto_manage_indexers"]),
            "auto_manage_free_indexers": bool(cfg["auto_manage_free_indexers"]),
            "mode": cfg["mode"],
            "effective_mode": P.effective_mode(cfg["mode"], read_only=flags["read_only"], stopped=flags["stopped"],
                                               master=bool(cfg["auto_manage_indexers"])),
            "read_only": flags["read_only"],
            "emergency_stop": flags["stopped"],
            "last_cycle_at": last["finished_at"] if last else None,
            "cooldown_active": any(s["last_change_at"] and now - s["last_change_at"] < cooldown
                                   for s in self.store.states()),
            "pending_inbox_count": self.inbox()["count"],
            "recent_actions_count": sum(1 for a in self.store.actions(500) if a["created_at"] >= now - window),
            "overrides": sorted(s["slug"] for s in self.store.states() if s["manual_override"]),
            "settings": {k: v for k, v in cfg.items() if k not in ("auto_manage_indexers",
                                                                   "auto_manage_free_indexers", "mode")},
        }

    def search_hints(self) -> dict[str, dict[str, Any]]:
        """Voor de zoekorchestrator (aansluiting is spoor G2-1): prioriteit, ontzien en uit per bron."""
        now = self.clock()
        return {s["slug"]: {"priority": s["priority"], "spared": bool(s["spared_until"] and s["spared_until"] > now),
                            "off": s["status"] != "normaal"} for s in self.store.states()}


def _decision(slug: str, kind: str, reason: str, evidence: dict[str, Any],
              change: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"slug": slug, "kind": kind, "risk": P.RISK[kind], "reason": reason, "evidence": evidence,
            "change": change or {}}


def _total(indexers: list[dict[str, Any]]) -> dict[str, int]:
    return {"n": sum(int((ix.get("health") or {}).get("n") or 0) for ix in indexers),
            "failures": sum(int((ix.get("health") or {}).get("failures") or 0) for ix in indexers)}
