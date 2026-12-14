import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Facts, type FileEntry } from "../api";
import { dateTime, fileSize, orgParts, rupees, untilText } from "../format";
import { Button, Icon, Modal, SectorPill, StatusDot, useToast } from "../ui";

const SOURCE = { llm: "AI", similar: "similar tenders", rules: "keywords" } as Record<string, string>;

export default function TenderDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const detail = useQuery({ queryKey: ["tender", id], queryFn: () => api.tender(id) });
  const [confirm, setConfirm] = useState(false);
  const t = detail.data;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const facts: Facts | null = !t?.facts ? null : typeof t.facts === "string" ? safeJson(t.facts) : t.facts;
  const until = untilText(t?.closes_at);

  const remove = async () => {
    try {
      await api.deleteTenders([id]);
      toast("ok", `Deleted ${id} and its saved files.`);
      queryClient.invalidateQueries();
      onClose();
    } catch (e) {
      toast("error", `Could not delete: ${(e as Error).message}`);
    }
  };

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" aria-label="Tender details">
        <header className="drawer-head">
          <div className="drawer-kicker">
            <span className="mono">{id}</span>
            {t && <StatusDot status={t.download_status} />}
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="x" /></button>
        </header>
        {detail.isLoading && <div className="drawer-body"><span className="spinner" /></div>}
        {detail.isError && <div className="drawer-body"><p className="error">{(detail.error as Error).message}</p></div>}
        {t && (
          <div className="drawer-body">
            <h2 className="drawer-title">{t.title || "Untitled tender"}</h2>
            <div className="org-chain">
              {orgParts(t.organisation_chain).map((p, i) => (
                <span key={i}>{i > 0 && <span className="chev">›</span>}{p}</span>
              ))}
            </div>
            <div className="drawer-tags">
              <SectorPill name={t.sector} />
              {t.sector_source && <span className="muted small">by {SOURCE[t.sector_source] ?? t.sector_source}</span>}
            </div>

            <div className="facts-grid">
              <Fact label="Closes" value={dateTime(t.closes_at) || t.bid_submission_end_date}
                note={until?.text} tone={until?.urgency === "soon" ? "bad" : undefined} />
              <Fact label="EMD" value={t.emd_value !== null ? rupees(t.emd_value) : t.emd_amount} note={t.emd_value !== null ? t.emd_amount ?? undefined : undefined} />
              <Fact label="Tender value" value={t.tender_value ? `₹${t.tender_value}` : null} />
              <Fact label="Published" value={t.published_date} />
              <Fact label="Bid opening" value={t.bid_opening_date} />
              <Fact label="Type" value={[t.tender_type, t.tender_category].filter(Boolean).join(" · ")} />
              <Fact label="Product category" value={t.product_category} />
              <Fact label="Location" value={[t.location, t.pincode].filter(Boolean).join(" ")} />
              <Fact label="Reference" value={t.reference_number} mono />
              <Fact label="First detected" value={dateTime(t.first_seen_at)} />
            </div>

            {t.work_description && (
              <section className="drawer-section">
                <h4>Work description</h4>
                <p>{t.work_description}</p>
              </section>
            )}

            {facts ? <FactsCard facts={facts} /> : (
              <section className="drawer-section ai-note">
                <Icon name="sparkle" />
                <p className="muted small">
                  {t.facts_status === "no_text"
                    ? "The documents are scanned images, so the AI couldn't read them."
                    : "Key facts appear here once the AI reads this tender's documents (needs GEMINI_API_KEY or GROQ_API_KEY)."}
                </p>
              </section>
            )}

            <section className="drawer-section">
              <div className="section-head">
                <h4>Documents</h4>
                {t.pdf_url && (
                  <a className="link small" href={t.pdf_url} target="_blank" rel="noreferrer">
                    Open folder in a new tab <Icon name="external" size={12} />
                  </a>
                )}
              </div>
              {t.download_error && <p className="error small">{t.download_error}</p>}
              {t.documents_folder ? <FileBrowser root={t.documents_folder} /> : (
                <p className="muted small">No documents saved for this tender yet.</p>
              )}
            </section>

            <footer className="drawer-foot">
              <Button kind="ghost" icon="trash" onClick={() => setConfirm(true)}>Delete tender</Button>
            </footer>
          </div>
        )}
      </aside>
      {confirm && (
        <Modal title="Delete this tender?" onClose={() => setConfirm(false)}>
          <p>This permanently deletes {id}, its document records and its saved folder.</p>
          <div className="modal-actions">
            <Button onClick={() => setConfirm(false)}>Cancel</Button>
            <Button kind="danger" icon="trash" onClick={remove}>Delete</Button>
          </div>
        </Modal>
      )}
    </>
  );
}

function safeJson(text: string): Facts | null {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function Fact({ label, value, note, mono, tone }: { label: string; value: string | null | undefined; note?: string; mono?: boolean; tone?: "bad" }) {
  if (!value) return null;
  return (
    <div className="fact">
      <div className="fact-label">{label}</div>
      <div className={`fact-value${mono ? " mono" : ""}`}>{value}</div>
      {note && <div className={`fact-note${tone ? ` tone-${tone}` : ""}`}>{note}</div>}
    </div>
  );
}

function FactsCard({ facts }: { facts: Facts }) {
  const rows: [string, string | undefined][] = [
    ["Minimum turnover", facts.min_annual_turnover],
    ["Similar work", facts.similar_work_experience],
    ["Completion period", facts.completion_period],
    ["Work location", facts.work_location],
    ["EMD exemption", facts.emd_exemption],
    ["Performance security", facts.performance_security],
    ["Payment terms", facts.payment_terms],
    ["Pre-bid meeting", facts.pre_bid_meeting],
    ["Bid validity", facts.bid_validity],
    ["Contact", facts.contact],
  ];
  if (facts.joint_venture_allowed !== undefined && facts.joint_venture_allowed !== null) {
    rows.push(["Joint ventures", facts.joint_venture_allowed ? "Allowed" : "Not allowed"]);
  }
  const lists: [string, string[] | undefined][] = [
    ["Scope", facts.scope_items],
    ["Other eligibility", facts.other_eligibility],
    ["Documents to submit", facts.required_documents],
    ["Watch out for", facts.notable_conditions],
  ];
  return (
    <section className="drawer-section facts-card">
      <h4><Icon name="sparkle" size={14} /> Key facts from the documents</h4>
      {facts.summary && <p className="facts-summary">{facts.summary}</p>}
      <dl className="facts-list">
        {rows.filter(([, v]) => v).map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
        ))}
      </dl>
      {lists.filter(([, v]) => v && v.length).map(([k, v]) => (
        <div key={k} className={`facts-bullets${k === "Watch out for" ? " is-warning" : ""}`}>
          <h5>{k}</h5>
          <ul>{v!.map((item, i) => <li key={i}>{item}</li>)}</ul>
        </div>
      ))}
      <p className="muted small">Read by AI from the downloaded documents. Check the documents before bidding.</p>
    </section>
  );
}

/** Browse a tender's saved folder. Archives (.rar/.7z/.zip) open as the folder they unpack into. */
export function FileBrowser({ root }: { root: string }) {
  const toast = useToast();
  const [path, setPath] = useState(root);
  const [unpacking, setUnpacking] = useState<string | null>(null);
  const listing = useQuery({ queryKey: ["files", path], queryFn: () => api.files(path) });
  useEffect(() => setPath(root), [root]);

  const crumbs = path.startsWith(root) ? path.slice(root.length).split("/").filter(Boolean) : [];
  const openEntry = async (e: FileEntry) => {
    if (e.kind === "folder") return setPath(e.path);
    if (e.kind === "archive") {
      if (e.unpacked) return setPath(e.unpacked);
      setUnpacking(e.path);
      try {
        const res = await api.unpack(e.path);
        setPath(res.folder);
      } catch (err) {
        toast("error", (err as Error).message);
      } finally {
        setUnpacking(null);
      }
      return;
    }
    window.open(e.url, "_blank", "noopener");
  };

  return (
    <div className="files">
      <div className="files-crumbs">
        <button className="crumb" onClick={() => setPath(root)}><Icon name="folder" size={14} /> documents</button>
        {crumbs.map((c, i) => (
          <span key={i}>
            <span className="chev">›</span>
            <button className="crumb" onClick={() => setPath([root, ...crumbs.slice(0, i + 1)].join("/"))}>{c}</button>
          </span>
        ))}
      </div>
      {listing.isLoading && <div className="files-empty"><span className="spinner" /></div>}
      {listing.isError && <div className="files-empty error small">{(listing.error as Error).message}</div>}
      {listing.data && listing.data.entries.length === 0 && <div className="files-empty muted small">This folder is empty.</div>}
      <ul className="files-list">
        {listing.data?.entries.map((e) => (
          <li key={e.path}>
            <button className="file-row" onClick={() => openEntry(e)}>
              <span className={`file-icon file-${e.kind} ext-${e.ext ?? ""}`}>
                <Icon name={e.kind === "folder" ? "folder" : e.kind === "archive" ? "archive" : "doc"} size={15} />
              </span>
              <span className="file-name">{e.name}</span>
              {e.kind === "archive" && <span className="tag">{unpacking === e.path ? "unpacking…" : e.unpacked ? "open folder" : "unpack"}</span>}
              {e.ext && e.kind === "file" && <span className="file-ext">{e.ext}</span>}
              <span className="file-size muted small">{fileSize(e.size)}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
