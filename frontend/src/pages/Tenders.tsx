import { useEffect, useMemo, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Tender, type TenderQuery } from "../api";
import { orgParts, parseRupees, rupees, shortDate, untilText } from "../format";
import { Button, ChipGroup, Empty, Icon, Modal, SectorPill, StatusDot, Switch, useDebounced, useToast } from "../ui";
import TenderDrawer from "./TenderDrawer";

export const DEFAULT_QUERY: TenderQuery = {
  query: "", smart: true, strictness: 0.55, organisation: "All", sectors: [], category: "All",
  closing: "Any time", emd: "Any", my_turnover: null, max_months: null, sort: null, descending: true,
  offset: 0, limit: 50,
};

const STORE_KEY = "tender-search";

/** Open the Tenders page with this search filled in (used by saved searches). */
export function openSearch(partial: Partial<TenderQuery>) {
  localStorage.setItem(STORE_KEY, JSON.stringify({ ...DEFAULT_QUERY, ...partial }));
  window.location.hash = "#/tenders";
  window.dispatchEvent(new Event("tender-search"));
}

function loadQuery(): TenderQuery {
  try {
    return { ...DEFAULT_QUERY, ...JSON.parse(localStorage.getItem(STORE_KEY) || "{}"), offset: 0 };
  } catch {
    return DEFAULT_QUERY;
  }
}

const COLUMNS: { key: string; label: string; sortable?: boolean; className?: string }[] = [
  { key: "title", label: "Tender", sortable: true, className: "col-title" },
  { key: "sector", label: "Sector", sortable: true },
  { key: "emd_value", label: "EMD", sortable: true, className: "num" },
  { key: "tender_value", label: "Value", className: "num" },
  { key: "closes_at", label: "Closes", sortable: true },
  { key: "download_status", label: "Docs", sortable: true },
];

export default function TendersPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [q, setQ] = useState<TenderQuery>(loadQuery);
  const [text, setText] = useState(q.query);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openId, setOpenId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [moreFilters, setMoreFilters] = useState(!!(q.my_turnover || q.max_months));
  const debounced = useDebounced(text, 350);

  useEffect(() => {
    const onOpen = () => {
      const next = loadQuery();
      setQ(next);
      setText(next.query);
    };
    window.addEventListener("tender-search", onOpen);
    return () => window.removeEventListener("tender-search", onOpen);
  }, []);
  useEffect(() => {
    setQ((prev) => (prev.query === debounced ? prev : { ...prev, query: debounced, offset: 0 }));
  }, [debounced]);
  useEffect(() => {
    localStorage.setItem(STORE_KEY, JSON.stringify(q));
  }, [q]);

  const set = (patch: Partial<TenderQuery>) => setQ((prev) => ({ ...prev, offset: 0, ...patch }));
  const meta = useQuery({ queryKey: ["meta"], queryFn: api.meta, staleTime: 60000 });
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const result = useQuery({ queryKey: ["tenders", q], queryFn: () => api.query(q), placeholderData: keepPreviousData });
  const data = result.data;
  const rows = data?.rows ?? [];
  const smartReady = !!data?.smart_ready;
  const filtersActive = q.organisation !== "All" || q.sectors.length > 0 || q.category !== "All" ||
    q.closing !== "Any time" || q.emd !== "Any" || !!q.my_turnover || !!q.max_months;

  const sortBy = (key: string) => {
    if (q.sort === key) set({ descending: !q.descending });
    else set({ sort: key, descending: key !== "title" && key !== "closes_at" ? true : false });
  };

  const allOnPage = rows.length > 0 && rows.every((r) => selected.has(r.tender_id));
  const toggleAll = () => {
    const next = new Set(selected);
    rows.forEach((r) => (allOnPage ? next.delete(r.tender_id) : next.add(r.tender_id)));
    setSelected(next);
  };

  const deleteSelected = async () => {
    try {
      const res = await api.deleteTenders([...selected]);
      toast("ok", `Deleted ${res.removed} tender(s) and their saved files.`);
      setSelected(new Set());
      setConfirmDelete(false);
      queryClient.invalidateQueries();
    } catch (e) {
      toast("error", `Could not delete: ${(e as Error).message}`);
    }
  };

  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / q.limit));
  const pageNo = Math.floor(q.offset / q.limit) + 1;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Tenders</h1>
          <p className="muted">Everything the scanner has found on the portals, searchable by meaning.</p>
        </div>
      </header>

      <div className="kpis">
        <Kpi label="Tracked tenders" value={stats.data?.total} />
        <Kpi label="New in last 24 h" value={stats.data?.new_24h} accent />
        <Kpi label="Organisations" value={stats.data?.organisations} />
        <Kpi label="Documents read by AI" value={stats.data?.facts_read} />
        <Kpi label="Downloads to retry" value={stats.data?.downloads_to_retry} warn={!!stats.data?.downloads_to_retry} />
      </div>

      <section className="search-panel">
        <div className="search-row">
          <div className={`search-box${q.smart && smartReady ? " is-smart" : ""}`}>
            <Icon name="search" size={18} />
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && set({ query: text })}
              placeholder="Describe what you supply, e.g. solar street lights, or paste a tender ID"
              aria-label="Search tenders"
            />
            {text && <button className="icon-btn" onClick={() => setText("")} aria-label="Clear search"><Icon name="x" /></button>}
          </div>
          <button className="ask" onClick={() => set({ query: text })}>
            <Icon name={q.smart && smartReady ? "sparkle" : "search"} size={17} /> Search
          </button>
          <Switch
            checked={q.smart && smartReady}
            disabled={!smartReady}
            onChange={(v) => set({ smart: v })}
            label={<span className="smart-label"><Icon name="sparkle" size={14} /> Smart search</span>}
          />
        </div>
        {!smartReady && data && (
          <p className="hint">Smart search turns on after tenders are indexed (Insights &amp; AI, then Categorize &amp; index now).</p>
        )}
        {q.smart && smartReady && q.query && (
          <div className="strictness">
            <span className="muted small">Looser</span>
            <input type="range" min={0.4} max={0.8} step={0.01} value={q.strictness}
              onChange={(e) => set({ strictness: Number(e.target.value) })} aria-label="Match strictness" />
            <span className="muted small">Stricter</span>
            <span className="mono small">{q.strictness.toFixed(2)}</span>
          </div>
        )}

        <div className="filters">
          <label className="field">
            <span>Organisation</span>
            <input list="org-list" value={q.organisation === "All" ? "" : q.organisation} placeholder="All organisations"
              onChange={(e) => set({ organisation: e.target.value.trim() ? e.target.value : "All" })} />
            <datalist id="org-list">{(data?.organisations ?? []).map((o) => <option key={o} value={o} />)}</datalist>
          </label>
          <label className="field">
            <span>Portal category</span>
            <select value={q.category} onChange={(e) => set({ category: e.target.value })}>
              <option>All</option>
              {(data?.categories ?? []).map((c) => <option key={c}>{c}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Closing</span>
            <select value={q.closing} onChange={(e) => set({ closing: e.target.value })}>
              {(meta.data?.closing_windows ?? ["Any time"]).map((c) => <option key={c}>{c}</option>)}
            </select>
          </label>
          <label className="field">
            <span>EMD</span>
            <select value={q.emd} onChange={(e) => set({ emd: e.target.value })}>
              {(meta.data?.emd_bands ?? ["Any"]).map((c) => <option key={c}>{c}</option>)}
            </select>
          </label>
          <button className={`link-btn${moreFilters ? " is-open" : ""}`} onClick={() => setMoreFilters(!moreFilters)}>
            Eligibility filters <Icon name="chevron" size={14} />
          </button>
          {filtersActive && (
            <button className="link-btn" onClick={() => { set({ ...DEFAULT_QUERY, query: q.query, smart: q.smart }); }}>
              Clear filters
            </button>
          )}
        </div>

        {moreFilters && (
          <div className="filters filters-more">
            <label className="field">
              <span>My annual turnover (₹ lakh)</span>
              <input type="number" min={0} step={10} placeholder="Don't filter"
                value={q.my_turnover ? q.my_turnover / 100000 : ""}
                onChange={(e) => set({ my_turnover: e.target.value ? Number(e.target.value) * 100000 : null })} />
            </label>
            <label className="field">
              <span>Finish within (months)</span>
              <input type="number" min={0} step={1} placeholder="Don't filter" value={q.max_months ?? ""}
                onChange={(e) => set({ max_months: e.target.value ? Number(e.target.value) : null })} />
            </label>
            <p className="hint grow">
              Turnover and completion period come from the tender documents ({stats.data?.facts_read ?? 0} of {stats.data?.total ?? 0} read so far).
              Tenders whose documents haven't been read are always shown.
            </p>
          </div>
        )}

        {(data?.sectors.length ?? 0) > 0 && (
          <div className="sector-filter">
            <span className="muted small">Sectors</span>
            <ChipGroup options={data!.sectors} value={q.sectors} onChange={(v) => set({ sectors: v })} emptyLabel="All" />
          </div>
        )}
      </section>

      {data?.warning && <div className="banner banner-warn"><Icon name="alert" /> {data.warning}</div>}

      <div className="results-bar">
        <div>
          <strong>{data ? data.total.toLocaleString("en-IN") : "…"}</strong>
          <span className="muted"> of {data?.total_all.toLocaleString("en-IN") ?? "…"} tenders</span>
          {data?.smart_used && <span className="tag tag-smart"><Icon name="sparkle" size={12} /> ranked by meaning</span>}
          {result.isFetching && <span className="spinner spinner-inline" />}
        </div>
        <div className="results-actions">
          {selected.size > 0 && (
            <>
              <span className="muted small">{selected.size} selected</span>
              <Button small onClick={() => setSelected(new Set())}>Clear</Button>
              <Button small kind="danger" icon="trash" onClick={() => setConfirmDelete(true)}>Delete</Button>
            </>
          )}
          <Button small icon="bookmark" onClick={() => setSaving(true)} disabled={!q.query && !filtersActive}
            title={!q.query && !filtersActive ? "Type a search or pick a filter first" : "Get alerts for new matches"}>
            Save search
          </Button>
        </div>
      </div>

      {data && data.total_all === 0 ? (
        <Empty icon="radar" title="No tenders yet">
          Open the Scanner and press Start to collect tenders from the portals.
        </Empty>
      ) : data && rows.length === 0 ? (
        <Empty icon="search" title="Nothing matches">Try fewer words, a looser match, or clear the filters.</Empty>
      ) : (
        <div className="table-wrap">
          <table className="table tenders-table">
            <thead>
              <tr>
                <th className="col-check"><input type="checkbox" checked={allOnPage} onChange={toggleAll} aria-label="Select all on this page" /></th>
                {data?.smart_used && <th className="num">Match</th>}
                {COLUMNS.map((c) => (
                  <th key={c.key} className={c.className}>
                    {c.sortable ? (
                      <button className={`sort${q.sort === c.key ? " is-on" : ""}`} onClick={() => sortBy(c.key)}>
                        {c.label}
                        {q.sort === c.key && <span className="sort-arrow">{q.descending ? "↓" : "↑"}</span>}
                      </button>
                    ) : c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((t) => (
                <TenderRow key={t.tender_id} t={t} smart={!!data?.smart_used} checked={selected.has(t.tender_id)}
                  active={openId === t.tender_id}
                  onCheck={() => {
                    const next = new Set(selected);
                    if (next.has(t.tender_id)) next.delete(t.tender_id); else next.add(t.tender_id);
                    setSelected(next);
                  }}
                  onOpen={() => setOpenId(t.tender_id)} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {pages > 1 && (
        <div className="pager">
          <Button small onClick={() => set({ offset: Math.max(0, q.offset - q.limit) })} disabled={pageNo <= 1}>Previous</Button>
          <span className="muted small">Page {pageNo} of {pages}</span>
          <Button small onClick={() => set({ offset: q.offset + q.limit })} disabled={pageNo >= pages}>Next</Button>
          <select value={q.limit} onChange={(e) => set({ limit: Number(e.target.value) })} aria-label="Rows per page">
            {[25, 50, 100, 200].map((n) => <option key={n} value={n}>{n} per page</option>)}
          </select>
        </div>
      )}

      {openId && <TenderDrawer id={openId} onClose={() => setOpenId(null)} />}
      {saving && <SaveSearchModal q={q} onClose={() => setSaving(false)} />}
      {confirmDelete && (
        <Modal title={`Delete ${selected.size} tender(s)?`} onClose={() => setConfirmDelete(false)}>
          <p>This permanently deletes the selected tenders, their document records and their saved folders under tender_downloads.</p>
          <div className="modal-actions">
            <Button onClick={() => setConfirmDelete(false)}>Cancel</Button>
            <Button kind="danger" icon="trash" onClick={deleteSelected}>Delete {selected.size}</Button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Kpi({ label, value, accent, warn }: { label: string; value: number | undefined; accent?: boolean; warn?: boolean }) {
  return (
    <div className={`kpi${accent ? " kpi-accent" : ""}${warn ? " kpi-warn" : ""}`}>
      <div className="kpi-value">{value === undefined ? "–" : value.toLocaleString("en-IN")}</div>
      <div className="kpi-label">{label}</div>
    </div>
  );
}

function TenderRow({ t, smart, checked, active, onCheck, onOpen }: {
  t: Tender; smart: boolean; checked: boolean; active: boolean; onCheck: () => void; onOpen: () => void;
}) {
  const until = untilText(t.closes_at);
  const org = orgParts(t.organisation_chain);
  const value = useMemo(() => parseRupees(t.tender_value), [t.tender_value]);
  return (
    <tr className={`${active ? "is-active " : ""}${checked ? "is-checked" : ""}`} onClick={onOpen}>
      <td className="col-check" onClick={(e) => e.stopPropagation()}>
        <input type="checkbox" checked={checked} onChange={onCheck} aria-label={`Select ${t.tender_id}`} />
      </td>
      {smart && (
        <td className="num">
          <MatchBar score={t.match_score ?? 0} />
        </td>
      )}
      <td className="col-title">
        <div className="t-title">{t.title || "Untitled tender"}</div>
        <div className="t-meta">
          <span className="mono">{t.tender_id}</span>
          <span className="sep" />
          <span title={org.join(" › ")}>{org[0] || "Unknown organisation"}</span>
          {t.location && <><span className="sep" /><span>{t.location}</span></>}
        </div>
        {t.facts_summary && <div className="t-facts"><Icon name="sparkle" size={12} /> {t.facts_summary}</div>}
      </td>
      <td><SectorPill name={t.sector} /></td>
      <td className="num mono">{t.emd_value === null ? <span className="muted">{t.emd_amount || ""}</span> : rupees(t.emd_value)}</td>
      <td className="num mono">{value !== null ? rupees(value) : <span className="muted">{t.tender_value || ""}</span>}</td>
      <td>
        {until ? (
          <div className={`closes closes-${until.urgency}`}>
            <span>{until.text}</span>
            <small>{shortDate(t.closes_at)}</small>
          </div>
        ) : <span className="muted small">{t.bid_submission_end_date}</span>}
      </td>
      <td>
        <StatusDot status={t.download_status} />
      </td>
    </tr>
  );
}

function MatchBar({ score }: { score: number }) {
  const exact = score >= 2;
  const pct = Math.max(0, Math.min(1, exact ? 1 : score));
  return (
    <div className="match" title={exact ? "Exact words match" : `Meaning match ${score.toFixed(2)}`}>
      <div className="match-track"><div className={`match-fill${exact ? " exact" : ""}`} style={{ width: `${pct * 100}%` }} /></div>
      <span className="mono small">{exact ? "exact" : score.toFixed(2)}</span>
    </div>
  );
}

function SaveSearchModal({ q, onClose }: { q: TenderQuery; onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [name, setName] = useState(q.query.slice(0, 60));
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const saved = useQuery({ queryKey: ["saved"], queryFn: api.savedSearches });
  const save = async () => {
    setBusy(true);
    try {
      await api.saveSearch(name, email || null, q);
      toast("ok", "Saved. Tenders found from now on that match it will be flagged.");
      queryClient.invalidateQueries({ queryKey: ["saved"] });
      onClose();
    } catch (e) {
      toast("error", `Could not save the search: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title="Save this search" onClose={onClose}>
      <p className="muted">After every scan, new tenders that match this search are flagged under Saved searches.</p>
      <label className="field">
        <span>Name</span>
        <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Solar lighting in UP" />
      </label>
      <label className="field">
        <span>Email new matches to (optional)</span>
        <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" />
      </label>
      {email && saved.data && !saved.data.smtp_configured && (
        <p className="hint">Email isn't set up yet (SMTP settings in .env), so new matches only show here for now.</p>
      )}
      <div className="modal-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button kind="primary" icon="bookmark" busy={busy} disabled={!name.trim() && !q.query} onClick={save}>Save search</Button>
      </div>
    </Modal>
  );
}
