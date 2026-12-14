import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { ago } from "./format";
import { Icon } from "./ui";
import TendersPage from "./pages/Tenders";
import ScannerPage from "./pages/Scanner";
import InsightsPage from "./pages/Insights";
import ToolsPage from "./pages/Tools";
import SavedPage from "./pages/Saved";

const PAGES = [
  { id: "tenders", label: "Tenders", icon: "list" },
  { id: "saved", label: "Saved searches", icon: "bell" },
  { id: "scanner", label: "Scanner", icon: "radar" },
  { id: "insights", label: "Insights & AI", icon: "chart" },
  { id: "tools", label: "Data tools", icon: "tools" },
] as const;
type PageId = (typeof PAGES)[number]["id"];

function pageFromHash(): PageId {
  const id = window.location.hash.replace("#/", "").split("?")[0];
  return (PAGES.find((p) => p.id === id)?.id ?? "tenders") as PageId;
}

export default function App() {
  const [page, setPage] = useState<PageId>(pageFromHash);
  const queryClient = useQueryClient();
  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const status = useQuery({
    queryKey: ["status"],
    queryFn: api.status,
    refetchInterval: (q) => (q.state.data?.running || q.state.data?.job?.running ? 1500 : 5000),
  });
  const saved = useQuery({ queryKey: ["saved"], queryFn: api.savedSearches, refetchInterval: 30000 });
  const running = !!status.data?.running;
  const jobRunning = !!status.data?.job?.running;

  // While the scraper or a job is working, keep the numbers and the table fresh.
  useEffect(() => {
    if (!running && !jobRunning) {
      queryClient.invalidateQueries({ queryKey: ["stats"] });
      queryClient.invalidateQueries({ queryKey: ["tenders"] });
      queryClient.invalidateQueries({ queryKey: ["saved"] });
      return;
    }
    const t = setInterval(() => {
      queryClient.invalidateQueries({ queryKey: ["stats"] });
      queryClient.invalidateQueries({ queryKey: ["tenders"] });
    }, 6000);
    return () => clearInterval(t);
  }, [running, jobRunning, queryClient]);

  const newMatches = (saved.data?.searches ?? []).reduce((n, s) => n + Number(s.new_matches || 0), 0);
  const go = (id: PageId) => {
    window.location.hash = `#/${id}`;
  };

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">T</div>
          <div>
            <div className="brand-name">Tender Command</div>
            <div className="brand-sub">CPPP data center</div>
          </div>
        </div>
        <nav className="nav">
          {PAGES.map((p) => (
            <button key={p.id} className={`nav-item${page === p.id ? " is-active" : ""}`} onClick={() => go(p.id)}>
              <Icon name={p.icon} />
              <span>{p.label}</span>
              {p.id === "saved" && newMatches > 0 && <span className="nav-badge">{newMatches}</span>}
              {p.id === "scanner" && running && <span className="live-dot" title="Scanning" />}
            </button>
          ))}
        </nav>
        <button className={`scan-widget${running ? " is-running" : ""}`} onClick={() => go("scanner")}>
          <div className="scan-widget-row">
            <span className={`pulse${running ? " on" : ""}`} />
            <strong>{running ? "Scanning portals" : status.isError ? "Server offline" : "Scanner idle"}</strong>
          </div>
          <div className="scan-widget-sub">
            {running
              ? (status.data?.logs.at(-1) ?? "").replace(/^\[[^\]]+\]\s*/, "").slice(0, 70)
              : status.data?.auto.enabled && status.data.auto.next_run
                ? `Next check ${new Date(status.data.auto.next_run).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`
                : status.data?.last_run
                  ? `Last scan ${ago(status.data.last_run.finished_at || status.data.last_run.started_at)}, ${status.data.last_run.new_tender_count} new`
                  : "No scans yet"}
          </div>
        </button>
      </aside>
      <main className="main">
        {status.isError && (
          <div className="banner banner-error">
            <Icon name="alert" /> Can't reach the tender server. Start it with <code>python app.py</code>.
          </div>
        )}
        {page === "tenders" && <TendersPage />}
        {page === "saved" && <SavedPage />}
        {page === "scanner" && <ScannerPage />}
        {page === "insights" && <InsightsPage />}
        {page === "tools" && <ToolsPage />}
      </main>
    </div>
  );
}
