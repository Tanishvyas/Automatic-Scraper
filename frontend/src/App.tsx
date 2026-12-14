import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { ago } from "./format";
import { Icon, Segmented } from "./ui";
import { useTheme } from "./theme";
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

  const [theme, setTheme] = useTheme();
  const [showTop, setShowTop] = useState(false);
  useEffect(() => {
    const onScroll = () => setShowTop(window.scrollY > 500);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  const scanLine = running
    ? (status.data?.logs.at(-1) ?? "").replace(/^\[[^\]]+\]\s*/, "").slice(0, 90)
    : status.data?.auto.enabled && status.data.auto.next_run
      ? `Next check ${new Date(status.data.auto.next_run).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`
      : status.data?.last_run
        ? `Last scan ${ago(status.data.last_run.finished_at || status.data.last_run.started_at)}, ${status.data.last_run.new_tender_count} new`
        : "No scans yet";

  return (
    <div className="app">
      <button className={`band${running ? " is-running" : ""}`} onClick={() => go("scanner")} title="Open the scanner">
        <span className={`pulse${running ? " on" : ""}`} />
        <strong>{running ? "Scanning portals" : status.isError ? "Server offline" : "Scanner idle"}</strong>
        <span className="band-sub">{scanLine}</span>
      </button>

      <header className="topbar">
        <div className="brand">
          <svg className="brand-mark" viewBox="0 0 52 52" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true">
            <rect x="2" y="18" width="16" height="16" rx="3" /><rect x="2" y="34" width="16" height="16" rx="3" />
            <rect x="18" y="34" width="16" height="16" rx="3" /><rect x="30" y="2" width="18" height="18" rx="3" />
          </svg>
          <div>
            <div className="brand-name">Tender Command</div>
            <div className="brand-sub">CPPP data center</div>
          </div>
        </div>
        <Segmented
          className="nav"
          label="Pages"
          value={page}
          onChange={go}
          options={PAGES.map((p) => ({
            value: p.id,
            label: p.label,
            icon: p.icon,
            extra: p.id === "saved" && newMatches > 0
              ? <span className="nav-badge">{newMatches}</span>
              : p.id === "scanner" && running ? <span className="live-dot" title="Scanning" /> : undefined,
          }))}
        />
        <Segmented
          className="theme"
          label="Theme"
          value={theme}
          onChange={setTheme}
          options={[{ value: "dark", label: "Dark", icon: "moon" }, { value: "beige", label: "Beige", icon: "sun" }]}
        />
      </header>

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

      <footer className="footer">
        <span>Tender Command</span>
        <span>Data from the Central Public Procurement Portal</span>
      </footer>

      {showTop && (
        <button className="to-top" aria-label="Back to top" onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}>
          <Icon name="up" size={18} />
        </button>
      )}
    </div>
  );
}
