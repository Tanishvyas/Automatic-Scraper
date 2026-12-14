import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ScanSettings } from "../api";
import { ago, dateTime } from "../format";
import { Button, Card, ChipGroup, DataTable, Icon, StatusDot, Switch, useToast } from "../ui";

export default function ScannerPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["status"], queryFn: api.status });
  const meta = useQuery({ queryKey: ["meta"], queryFn: api.meta, staleTime: 60000 });
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: status.data?.running ? 5000 : 30000 });
  const [busy, setBusy] = useState(false);
  const [scan, setScan] = useState<ScanSettings | null>(null);
  const [searches, setSearches] = useState<number | null>(null);
  const s = status.data;
  const running = !!s?.running;

  useEffect(() => {
    if (s && scan === null) setScan(s.scan_settings);
  }, [s, scan]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["status"] });
  const startStop = async () => {
    setBusy(true);
    try {
      if (running) {
        await api.stop();
        toast("info", "Stopping after the current tender...");
      } else {
        const res = await api.start();
        if (!res.started) toast("info", "A scan is already running.");
      }
      await refresh();
    } catch (e) {
      toast("error", (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const updateScan = async (next: ScanSettings) => {
    setScan(next);
    try {
      const res = await api.setScan(next);
      setSearches(res.searches_per_scan);
      refresh();
    } catch (e) {
      toast("error", `Could not save scan choices: ${(e as Error).message}`);
    }
  };

  const setAuto = async (enabled: boolean, interval: number) => {
    try {
      await api.setAuto(enabled, interval);
      refresh();
      if (enabled && !s?.auto.enabled) toast("ok", "Automatic checks are on. The first scan starts now.");
    } catch (e) {
      toast("error", (e as Error).message);
    }
  };

  const perScan = searches ?? s?.searches_per_scan ?? 0;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Scanner</h1>
          <p className="muted">Searches the procurement portals, opens every new tender and downloads its documents.</p>
        </div>
      </header>

      <div className="scanner-grid">
        <div className="scanner-left">
          <section className={`hero-status${running ? " is-running" : ""}`}>
            <div className="hero-status-main">
              <div className={`radar${running ? " on" : ""}`}><span /><span /><Icon name="radar" size={26} /></div>
              <div>
                <div className="hero-state">{running ? "Scanning now" : "Idle"}</div>
                <div className="muted small">
                  {s?.last_run
                    ? <>Last scan {ago(s.last_run.finished_at || s.last_run.started_at)} · <StatusDot status={s.last_run.status} /> · {s.last_run.new_tender_count} new · {s.last_run.trigger_source}</>
                    : "No scans yet"}
                </div>
              </div>
            </div>
            <Button kind={running ? "danger" : "go"} icon={running ? "stop" : "play"} busy={busy} onClick={startStop}>
              {running ? "Stop" : "Start scan"}
            </Button>
          </section>

          <Card title="Automatic new-tender detection"
            subtitle="Starts a scan straight away, then checks again after each interval while this app is running.">
            <div className="auto-row">
              <Switch checked={!!s?.auto.enabled} onChange={(v) => setAuto(v, s?.auto.interval_minutes ?? 60)} label="Check automatically" />
              <select value={s?.auto.interval_minutes ?? 60} onChange={(e) => setAuto(!!s?.auto.enabled, Number(e.target.value))}
                aria-label="Check interval">
                {(meta.data?.auto_intervals ?? [15, 30, 60, 120, 240, 360]).map((m) => (
                  <option key={m} value={m}>Every {m >= 60 ? `${m / 60} hour${m > 60 ? "s" : ""}` : `${m} minutes`}</option>
                ))}
              </select>
            </div>
            {s?.auto.enabled && s.auto.next_run && (
              <p className="muted small"><Icon name="clock" size={13} /> Next automatic scan {dateTime(s.auto.next_run)}</p>
            )}
            <p className="hint">The scraper browser runs hidden. Set SCRAPER_HEADLESS=false in .env to watch it.</p>
          </Card>

          <Card title="What to scan" subtitle={<>Each scan runs <strong>{perScan}</strong> search{perScan === 1 ? "" : "es"}. Every search solves one CAPTCHA.</>}>
            {scan && meta.data && (
              <div className="scan-groups">
                <ScanGroup label="Portals" help="None picked means etenders.gov.in" options={meta.data.portals}
                  value={scan.portals} onChange={(v) => updateScan({ ...scan, portals: v })} empty="Default" />
                <ScanGroup label="Tender type" help="None picked means Open Tender" options={meta.data.tender_types}
                  value={scan.types} onChange={(v) => updateScan({ ...scan, types: v })} empty="Default" />
                <ScanGroup label="Tender category" options={meta.data.tender_categories}
                  value={scan.categories} onChange={(v) => updateScan({ ...scan, categories: v })} empty="All" />
                <ScanGroup label="Product category" options={meta.data.product_categories}
                  value={scan.products} onChange={(v) => updateScan({ ...scan, products: v })} empty="All" collapsible />
              </div>
            )}
          </Card>
        </div>

        <div className="scanner-right">
          <Console lines={s?.logs ?? []} running={running} />
        </div>
      </div>

      <Card title="Scan history">
        {runs.data && runs.data.length > 0 ? (
          <DataTable rows={runs.data} columns={[
            { key: "started_at", label: "Started", render: (v) => dateTime(v as string) },
            { key: "finished_at", label: "Finished", render: (v) => (v ? dateTime(v as string) : <span className="muted">running</span>) },
            { key: "trigger_source", label: "Trigger" },
            { key: "status", label: "Status", render: (v) => <StatusDot status={v as string} /> },
            { key: "new_tender_count", label: "New tenders" },
            { key: "error_message", label: "Error", render: (v) => <span className="error small">{(v as string) || ""}</span> },
          ]} />
        ) : <p className="muted small">No scans recorded yet.</p>}
      </Card>
    </div>
  );
}

function ScanGroup({ label, help, options, value, onChange, empty, collapsible }: {
  label: string; help?: string; options: string[]; value: string[]; onChange: (v: string[]) => void; empty: string; collapsible?: boolean;
}) {
  const [open, setOpen] = useState(!collapsible || value.length > 0);
  return (
    <div className="scan-group">
      <div className="scan-group-head">
        <strong>{label}</strong>
        {help && <span className="muted small">{help}</span>}
        {collapsible && (
          <button className="link-btn" onClick={() => setOpen(!open)}>
            {open ? "Hide" : value.length ? `${value.length} picked` : `Show ${options.length}`}
          </button>
        )}
      </div>
      {open && <ChipGroup options={options} value={value} onChange={onChange} emptyLabel={empty} />}
    </div>
  );
}

function Console({ lines, running }: { lines: string[]; running: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [follow, setFollow] = useState(true);
  useEffect(() => {
    if (follow && ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [lines, follow]);
  return (
    <section className="console">
      <header className="console-head">
        <div className="console-dots"><span /><span /><span /></div>
        <span>Live console</span>
        {running && <span className="console-live"><span className="pulse on" /> live</span>}
        <label className="console-follow">
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> follow
        </label>
      </header>
      <div className="console-body" ref={ref}>
        {lines.length === 0 ? (
          <div className="console-line muted">Idle. Press Start scan to begin.</div>
        ) : lines.map((line, i) => {
          const m = line.match(/^\[([^\]]+)\]\s?(.*)$/);
          const msg = m ? m[2] : line;
          const tone = /crash|fail|error|could not/i.test(msg) ? "bad" : /complete|added|saved|downloaded|categorized/i.test(msg) ? "ok" : /captcha|retry|stop|warning|limit/i.test(msg) ? "warn" : "";
          return (
            <div key={i} className={`console-line ${tone}`}>
              {m && <span className="console-time">{m[1]}</span>}
              <span>{msg}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}
