// Shared building blocks: toasts, icons, buttons, chips, tables.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { sectorHue } from "./format";

/* ---------------------------------- toasts --------------------------------- */
type Toast = { id: number; kind: "ok" | "error" | "info"; text: string };
const ToastContext = createContext<(kind: Toast["kind"], text: string) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const next = useRef(1);
  const push = useCallback((kind: Toast["kind"], text: string) => {
    const id = next.current++;
    setToasts((t) => [...t, { id, kind, text }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 8000 : 4500);
  }, []);
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            <Icon name={t.kind === "error" ? "alert" : t.kind === "ok" ? "check" : "info"} />
            <span>{t.text}</span>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);

/* ---------------------------------- icons ---------------------------------- */
const paths: Record<string, string> = {
  search: "M11 19a8 8 0 1 1 0-16 8 8 0 0 1 0 16Zm10 2-4.35-4.35",
  list: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
  radar: "M12 12 19 5M12 3a9 9 0 1 0 9 9M12 7a5 5 0 1 0 5 5",
  chart: "M3 3v18h18M7 15l4-4 3 3 5-6",
  tools: "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4 2.5-2.5Z",
  bell: "M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0",
  play: "M7 4v16l13-8L7 4Z",
  stop: "M6 6h12v12H6z",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z",
  file: "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6Zm0 0v6h6",
  archive: "M21 8v13H3V8M1 3h22v5H1zM10 12h4",
  x: "M18 6 6 18M6 6l12 12",
  check: "M20 6 9 17l-5-5",
  alert: "M12 9v4m0 4h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z",
  info: "M12 16v-4m0-4h.01M12 22a10 10 0 1 1 0-20 10 10 0 0 1 0 20Z",
  external: "M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6",
  sparkle: "M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3Z",
  trash: "M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14",
  back: "M15 18l-6-6 6-6",
  bookmark: "M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z",
  clock: "M12 7v5l3 2M12 22a10 10 0 1 1 0-20 10 10 0 0 1 0 20Z",
  doc: "M9 13h6M9 17h6M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6Z",
  chevron: "M6 9l6 6 6-6",
  refresh: "M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5",
  up: "M12 19V5M6 11l6-6 6 6",
  moon: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z",
  sun: "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10ZM12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4",
};

export function Icon({ name, size = 16 }: { name: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="icon">
      <path d={paths[name] || paths.info} />
    </svg>
  );
}

/* --------------------------------- controls -------------------------------- */
export function Button({
  children, onClick, kind = "default", icon, disabled, busy, title, type = "button", small,
}: {
  children?: ReactNode; onClick?: () => void; kind?: "default" | "primary" | "danger" | "ghost" | "go";
  icon?: string; disabled?: boolean; busy?: boolean; title?: string; type?: "button" | "submit"; small?: boolean;
}) {
  return (
    <button type={type} className={`btn btn-${kind}${small ? " btn-sm" : ""}`} onClick={onClick}
      disabled={disabled || busy} title={title}>
      {busy ? <span className="spinner" /> : icon ? <Icon name={icon} /> : null}
      {children}
    </button>
  );
}

export function Switch({ checked, onChange, label, disabled }: {
  checked: boolean; onChange: (v: boolean) => void; label: ReactNode; disabled?: boolean;
}) {
  return (
    <label className={`switch${disabled ? " is-disabled" : ""}`}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch-track"><span className="switch-thumb" /></span>
      <span>{label}</span>
    </label>
  );
}

export function ChipGroup({ options, value, onChange, emptyLabel }: {
  options: string[]; value: string[]; onChange: (v: string[]) => void; emptyLabel?: string;
}) {
  const toggle = (o: string) => onChange(value.includes(o) ? value.filter((v) => v !== o) : [...value, o]);
  return (
    <div className="chips">
      {emptyLabel && (
        <button type="button" className={`chip${value.length === 0 ? " is-on" : ""}`} onClick={() => onChange([])}>
          {emptyLabel}
        </button>
      )}
      {options.map((o) => (
        <button type="button" key={o} className={`chip${value.includes(o) ? " is-on" : ""}`} onClick={() => toggle(o)}>
          {value.includes(o) && <Icon name="check" size={13} />}
          {o}
        </button>
      ))}
    </div>
  );
}

/** A row of mutually exclusive options, like the theme picker and the page tabs. */
export function Segmented<T extends string>({ options, value, onChange, label, className = "" }: {
  options: { value: T; label: ReactNode; icon?: string; extra?: ReactNode }[];
  value: T; onChange: (v: T) => void; label: string; className?: string;
}) {
  return (
    <div className={`segmented ${className}`} role="group" aria-label={label}>
      {options.map((o) => (
        <button type="button" key={o.value} className={o.value === value ? "on" : ""} aria-pressed={o.value === value}
          onClick={() => onChange(o.value)}>
          {o.icon && <Icon name={o.icon} size={15} />}
          <span>{o.label}</span>
          {o.extra}
        </button>
      ))}
    </div>
  );
}

export function SectorPill({ name }: { name: string | null }) {
  if (!name) return <span className="pill pill-muted">Uncategorized</span>;
  const h = sectorHue(name);
  return (
    <span className="pill pill-sector" style={{ "--h": h } as CSSProperties}>
      {name}
    </span>
  );
}

export function StatusDot({ status }: { status: string | null }) {
  const s = (status || "pending").toLowerCase();
  const tone = s === "complete" || s === "completed" ? "ok" : s === "failed" || s === "crashed" ? "bad" : s === "no_documents" ? "muted" : "warn";
  return <span className={`dot dot-${tone}`} title={s}>{s.replace(/_/g, " ")}</span>;
}

export function Card({ title, actions, children, className = "", subtitle }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; subtitle?: ReactNode;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          <div>
            {title && <h3>{title}</h3>}
            {subtitle && <p className="muted small">{subtitle}</p>}
          </div>
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function Empty({ icon = "info", title, children }: { icon?: string; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-icon"><Icon name={icon} size={22} /></div>
      <strong>{title}</strong>
      {children && <p className="muted">{children}</p>}
    </div>
  );
}

/** A plain table for review lists (duplicates, recent, hashes). */
export function DataTable({ rows, columns }: {
  rows: Record<string, unknown>[]; columns: { key: string; label: string; render?: (v: unknown, row: Record<string, unknown>) => ReactNode }[];
}) {
  return (
    <div className="table-scroll">
      <table className="table">
        <thead><tr>{columns.map((c) => <th key={c.key}>{c.label}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c.key}>{c.render ? c.render(row[c.key], row) : String(row[c.key] ?? "")}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal" role="dialog" aria-label={title} onMouseDown={(e) => e.stopPropagation()}>
        <header className="modal-head">
          <h3>{title}</h3>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="x" /></button>
        </header>
        {children}
      </div>
    </div>
  );
}
