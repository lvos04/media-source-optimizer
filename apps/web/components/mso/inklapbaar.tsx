"use client";

import { ChevronRight, ChevronsDownUp, ChevronsUpDown, type LucideIcon } from "lucide-react";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

import { Button } from "@/components/mg/primitives";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/** In localStorage staat alleen "1" (open) of "0" (dicht) per sectie-id: nooit inhoud, nooit een geheim. */
export const INKLAP_PREFIX = "mso.inklap.";

function lees(id: string): boolean | null {
  try {
    const v = window.localStorage.getItem(INKLAP_PREFIX + id);
    return v === "1" ? true : v === "0" ? false : null;
  } catch { return null; } // privémodus of geblokkeerde opslag: de standaard blijft gelden
}
function bewaar(id: string, open: boolean) {
  try { window.localStorage.setItem(INKLAP_PREFIX + id, open ? "1" : "0"); } catch { /* alleen deze sessie */ }
}

/** Sein van "Alles in-/uitklappen": `n` telt op zodat twee keer dezelfde kant ook werkt. */
const GroepSein = createContext<{ open: boolean; n: number } | null>(null);

/** Groep met de knoppen "Alles uitklappen" en "Alles inklappen" voor alle secties erin. */
export function InklapGroep({ children, label }: { children: ReactNode; label?: string }) {
  const { t } = useI18n();
  const [sein, setSein] = useState<{ open: boolean; n: number } | null>(null);
  const geef = (open: boolean) => setSein((s) => ({ open, n: (s?.n ?? 0) + 1 }));
  return (
    <GroepSein.Provider value={sein}>
      <div className="span-12 flex flex-wrap items-center justify-between gap-2" role="group" aria-label={label ?? t("ib.inklap.groep")}>
        {label ? <h2 className="text-xl font-bold leading-snug">{label}</h2> : <span />}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" icon={ChevronsUpDown} onClick={() => geef(true)}>{t("ib.inklap.allesUit")}</Button>
          <Button size="sm" icon={ChevronsDownUp} onClick={() => geef(false)}>{t("ib.inklap.allesIn")}</Button>
        </div>
      </div>
      {children}
    </GroepSein.Provider>
  );
}

/**
 * Inklapbare sectie op een native <details>: toetsenbord en schermlezer werken zonder eigen ARIA. De kop is een
 * klikvlak van minstens 44 px. De inhoud wordt pas opgebouwd als de sectie open is, dus een dichte sectie haalt
 * ook niets op. De stand wordt per `id` onthouden.
 */
export function InklapbareSectie({ id, title, sub, count, icon: Icon, defaultOpen = false, plain = false, className, children }: {
  id: string; title: ReactNode; sub?: ReactNode; count?: ReactNode; icon?: LucideIcon; defaultOpen?: boolean;
  /** Zonder kaartrand: voor een sectie binnen een bestaande kaart. */
  plain?: boolean; className?: string; children: ReactNode;
}) {
  const sein = useContext(GroepSein);
  const [open, setOpen] = useState(defaultOpen);
  // na het hydrateren, zodat server- en eerste clientweergave gelijk blijven
  useEffect(() => { const v = lees(id); if (v !== null) setOpen(v); }, [id]);
  useEffect(() => { if (sein) { setOpen(sein.open); bewaar(id, sein.open); } }, [sein, id]);
  return (
    <section className={cn("[overflow-wrap:anywhere]", !plain && "card min-w-0 rounded-lg border border-border bg-card text-card-foreground", className)} data-inklap={id}>
      <details open={open} onToggle={(e) => { const v = e.currentTarget.open; if (v !== open) { setOpen(v); bewaar(id, v); } }}>
        <summary className={cn("focus-ring flex min-h-touch cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-1 rounded-lg py-2 [&::-webkit-details-marker]:hidden", !plain && "px-4")}>
          <ChevronRight className={cn("ico size-5 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none", open && "rotate-90")} aria-hidden="true" />
          {Icon ? <Icon className="ico size-5 shrink-0 text-muted-foreground" aria-hidden="true" /> : null}
          <h3 className={cn("m-0 font-semibold leading-snug", plain ? "text-base" : "text-lg")}>{title}</h3>
          {count !== undefined && count !== null ? <span className="cijfers rounded-full bg-muted px-2 text-sm text-foreground">{count}</span> : null}
          {sub ? <span className="basis-full pl-7 text-sm font-normal text-muted-foreground sm:basis-auto sm:pl-0">{sub}</span> : null}
        </summary>
        {open ? <div className={cn(!plain && "border-t border-border")}>{children}</div> : null}
      </details>
    </section>
  );
}
