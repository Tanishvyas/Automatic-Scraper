import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { ago, dateTime, orgParts, sectorHue } from "../format";
import { Button, Card, DataTable, Empty, Icon, SectorPill, StatusDot, useToast } from "../ui";

export default function InsightsPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const meta = useQuery({ queryKey: ["meta"], queryFn: api.meta, staleTime: 60000 });
  const status = useQuery({ queryKey: ["status"], queryFn: api.status });
  const recent = useQuery({ queryKey: ["recent"], queryFn: api.recent });
  const job = status.data?.job;
  const jobRunning = !!job?.running;
  const llm = !!meta.data?.llm_available;
  const factsOn = !!meta.data?.facts_available;

  const run = async (fn: () => Promise<unknown>, started: string) => {
    try {
      await fn();
      toast("info", started);
      queryClient.invalidateQueries({ queryKey: ["status"] });
    } catch (e) {
      toast("error", (e as Error).message);
    }
  };

  const sectors = stats.data?.sectors ?? [];
  const max = Math.max(1, ...sectors.map((s) => s.count));
  const sources = stats.data?.sector_sources ?? [];
  const sourceTotal = sources.reduce((n, s) => n + s.count, 0) || 1;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Insights &amp; AI</h1>
          <p className="muted">How your tenders break down, and the AI that sorts and reads them.</p>
        </div>
      </header>

      <div className="insights-grid">
        <Card title="Tenders by sector" subtitle={`${stats.data?.total ?? 0} tenders`}>
          {sectors.length === 0 ? <Empty title="No sectors yet">Run Categorize &amp; index now.</Empty> : (
            <div className="bars">
              {sectors.map((s) => {
                const h = sectorHue(s.name === "Not yet categorized" ? null : s.name);
                return (
                  <div className="bar-row" key={s.name}>
                    <div className="bar-label">{s.name}</div>
                    <div className="bar-track">
                      <div className="bar-fill" style={{
                        width: `${(s.count / max) * 100}%`,
                        background: s.name === "Not yet categorized" ? "var(--line-strong)" : `hsl(${h} 42% 56%)`,
                      }} />
                    </div>
                    <div className="bar-count mono">{s.count}</div>
                  </div>
                );
              })}
            </div>
          )}
          {sources.length > 0 && (
            <div className="source-split">
              <div className="muted small">Categorized by</div>
              <div className="split-bar">
                {sources.map((s, i) => (
                  <div key={s.name} className={`split-seg seg-${i}`} style={{ width: `${(s.count / sourceTotal) * 100}%` }} title={`${s.name}: ${s.count}`} />
                ))}
              </div>
              <div className="split-legend">
                {sources.map((s, i) => <span key={s.name}><i className={`seg-${i}`} />{s.name} {s.count}</span>)}
              </div>
            </div>
          )}
        </Card>

        <Card title={<><Icon name="sparkle" /> AI tools</>}
          subtitle={`Categories: ${llm ? meta.data?.ai_sectors : "local keyword rules only"} · Document facts: ${factsOn ? meta.data?.ai_facts : "off"} · Smart search: ${meta.data?.embeddings_available ? "on" : "off (pip install sentence-transformers)"}`}>
          {job && (
            <div className={`job${job.running ? " is-running" : job.error ? " is-error" : " is-done"}`}>
              {job.running ? <span className="spinner" /> : <Icon name={job.error ? "alert" : "check"} />}
              <div>
                <strong>{job.name}</strong>
                <div className="muted small">
                  {job.running ? `started ${ago(job.started_at)}, progress shows in the Scanner console`
                    : job.error ? job.error : `finished ${ago(job.finished_at)}`}
                </div>
              </div>
            </div>
          )}
          <div className="ai-actions">
            <AiAction title="Categorize & index now" text="Gives new tenders a sector and indexes titles for smart search. Also runs after every scan."
              button="Run" disabled={jobRunning} onClick={() => run(api.enrich, "Categorizing and indexing tenders...")} />
            <AiAction title="Re-check local categories with AI" text="Asks the AI model again for tenders that were labelled by keywords or similarity."
              button="Re-check" disabled={jobRunning || !llm} onClick={() => run(api.relabel, "Asking the AI to re-check categories...")} />
            <AiAction title="Read document facts now" text={`The AI model reads downloaded documents for turnover, completion period, eligibility and more. ${stats.data?.facts_read ?? 0} read so far.`}
              button="Read" disabled={jobRunning || !factsOn} onClick={() => run(api.readFacts, "Reading tender documents with AI...")} />
            <AiAction title="Retry failed documents" text="Queues tenders whose facts could not be read so the next run tries again."
              button="Retry" disabled={jobRunning} onClick={async () => {
                try {
                  const res = await api.retryFacts();
                  toast("ok", `${res.reset} tender(s) will be read again.`);
                } catch (e) {
                  toast("error", (e as Error).message);
                }
              }} />
          </div>
          {!llm && <p className="hint">AI features need <code>GEMINI_API_KEY</code> or <code>GROQ_API_KEY</code> in .env. Restart the app after adding one.</p>}
        </Card>
      </div>

      <Card title="Detected in the last 7 days" subtitle={recent.data ? `${recent.data.length} tenders` : undefined}>
        {recent.data && recent.data.length === 0 ? <p className="muted small">No newly detected tenders in the last 7 days.</p> : (
          <DataTable rows={recent.data ?? []} columns={[
            { key: "first_seen_at", label: "Detected", render: (v) => <span title={dateTime(v as string)}>{ago(v as string)}</span> },
            { key: "title", label: "Title", render: (v, r) => <><div>{String(v ?? "")}</div><div className="mono muted small">{String(r.tender_id)}</div></> },
            { key: "organisation_chain", label: "Organisation", render: (v) => orgParts(v as string)[0] },
            { key: "sector", label: "Sector", render: (v) => <SectorPill name={v as string | null} /> },
            { key: "download_status", label: "Docs", render: (v) => <StatusDot status={v as string} /> },
          ]} />
        )}
      </Card>
    </div>
  );
}

function AiAction({ title, text, button, onClick, disabled }: { title: string; text: string; button: string; onClick: () => void; disabled?: boolean }) {
  return (
    <div className="ai-action">
      <div>
        <strong>{title}</strong>
        <p className="muted small">{text}</p>
      </div>
      <Button small onClick={onClick} disabled={disabled}>{button}</Button>
    </div>
  );
}
