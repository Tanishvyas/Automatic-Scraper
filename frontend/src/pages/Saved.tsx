import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SavedSearch, type TenderQuery } from "../api";
import { ago, dateTime, orgParts, rupees } from "../format";
import { Button, Empty, Icon, Modal, SectorPill, useToast } from "../ui";
import { openSearch } from "./Tenders";

/** Saved filters use the server's filter names; turn them back into a Tenders search. */
function toQuery(s: SavedSearch): Partial<TenderQuery> {
  const f = s.filters as Record<string, unknown>;
  return {
    query: s.query || "",
    smart: f.smart !== false,
    strictness: typeof f.strictness === "number" ? f.strictness : 0.55,
    organisation: (f.org as string) || "All",
    sectors: (f.sector_choice as string[]) || [],
    category: (f.portal_category as string) || "All",
    closing: (f.closing as string) || "Any time",
    emd: (f.emd_band as string) || "Any",
    my_turnover: (f.my_turnover as number) || null,
    max_months: (f.max_months as number) || null,
  };
}

function describe(s: SavedSearch): string[] {
  const f = s.filters as Record<string, unknown>;
  const out: string[] = [];
  if (f.org && f.org !== "All") out.push(orgParts(f.org as string)[0]);
  if (Array.isArray(f.sector_choice) && f.sector_choice.length) out.push((f.sector_choice as string[]).join(", "));
  if (f.portal_category && f.portal_category !== "All") out.push(String(f.portal_category));
  if (f.closing && f.closing !== "Any time") out.push(`closing ${String(f.closing).toLowerCase()}`);
  if (f.emd_band && f.emd_band !== "Any") out.push(`EMD ${f.emd_band}`);
  if (f.my_turnover) out.push(`turnover up to ${rupees(f.my_turnover as number)}`);
  if (f.max_months) out.push(`within ${f.max_months} months`);
  return out;
}

export default function SavedPage() {
  const saved = useQuery({ queryKey: ["saved"], queryFn: api.savedSearches });
  const list = saved.data?.searches ?? [];
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Saved searches</h1>
          <p className="muted">After every scan, new tenders matching these searches are flagged here{saved.data?.smtp_configured ? " and emailed where an address is set" : ""}.</p>
        </div>
      </header>
      {saved.data?.error && <div className="banner banner-warn"><Icon name="alert" /> {saved.data.error}</div>}
      {saved.data && list.length === 0 ? (
        <Empty icon="bookmark" title="No saved searches yet">
          On the Tenders page, type a search or pick filters, then press Save search.
        </Empty>
      ) : (
        <div className="saved-list">
          {list.map((s) => <SavedItem key={s.id} s={s} />)}
        </div>
      )}
    </div>
  );
}

function SavedItem({ s }: { s: SavedSearch }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const newCount = Number(s.new_matches || 0);
  const [open, setOpen] = useState(newCount > 0);
  const [confirm, setConfirm] = useState(false);
  const matches = useQuery({ queryKey: ["saved-new", s.id], queryFn: () => api.savedNew(s.id), enabled: open && newCount > 0 });
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["saved"] });
    queryClient.invalidateQueries({ queryKey: ["saved-new", s.id] });
  };
  const chips = describe(s);

  return (
    <article className={`saved${newCount ? " has-new" : ""}`}>
      <header className="saved-head">
        <button className="saved-title" onClick={() => setOpen(!open)}>
          <Icon name="bookmark" />
          <div>
            <strong>{s.name}</strong>
            <div className="muted small">
              {s.query ? <>“{s.query}”</> : "filters only"}
              {chips.map((c) => <span key={c} className="tag">{c}</span>)}
            </div>
          </div>
        </button>
        <div className="saved-stats">
          <span className={`count${newCount ? " is-new" : ""}`}>{newCount} new</span>
          <span className="muted small">{s.all_matches} total · checked {ago(s.last_checked_at)}</span>
          {s.email && <span className="muted small"><Icon name="bell" size={12} /> {s.email}</span>}
        </div>
        <div className="saved-actions">
          <Button small onClick={() => openSearch(toQuery(s))} icon="search">Open in Tenders</Button>
          {newCount > 0 && (
            <Button small icon="check" onClick={async () => { await api.markSeen(s.id); refresh(); toast("ok", "Marked as seen."); }}>
              Mark seen
            </Button>
          )}
          <button className="icon-btn" title="Delete saved search" onClick={() => setConfirm(true)}><Icon name="trash" /></button>
        </div>
      </header>
      {open && newCount > 0 && (
        <div className="saved-matches">
          {matches.isLoading && <span className="spinner" />}
          {matches.data?.map((m) => (
            <div className="match-row" key={String(m.tender_id)}>
              <div>
                <div className="t-title">{String(m.title ?? "")}</div>
                <div className="t-meta">
                  <span className="mono">{String(m.tender_id)}</span><span className="sep" />
                  <span>{orgParts(m.organisation_chain as string)[0]}</span><span className="sep" />
                  <span>closes {dateTime(m.closes_at as string)}</span>
                </div>
                {m.facts_summary && <div className="t-facts"><Icon name="sparkle" size={12} /> {String(m.facts_summary)}</div>}
              </div>
              <div className="match-side">
                <SectorPill name={m.sector as string | null} />
                {m.pdf_url && <a className="link small" href={String(m.pdf_url)} target="_blank" rel="noreferrer">Documents <Icon name="external" size={12} /></a>}
              </div>
            </div>
          ))}
        </div>
      )}
      {confirm && (
        <Modal title={`Delete "${s.name}"?`} onClose={() => setConfirm(false)}>
          <p>The saved search and its match history are removed. Tenders are not affected.</p>
          <div className="modal-actions">
            <Button onClick={() => setConfirm(false)}>Cancel</Button>
            <Button kind="danger" icon="trash" onClick={async () => { await api.deleteSaved(s.id); refresh(); setConfirm(false); }}>Delete</Button>
          </div>
        </Modal>
      )}
    </article>
  );
}
