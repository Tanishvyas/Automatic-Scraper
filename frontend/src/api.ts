// Typed calls to the Python server (tender_scraper/api.py).

export type ScanSettings = { portals: string[]; types: string[]; categories: string[]; products: string[] };

export type Meta = {
  portals: string[];
  tender_types: string[];
  tender_categories: string[];
  product_categories: string[];
  closing_windows: string[];
  emd_bands: string[];
  sectors: string[];
  auto_intervals: number[];
  llm_available: boolean;
  facts_available: boolean;
  ai_sectors: string;
  ai_facts: string;
  embeddings_available: boolean;
  file_server: string;
};

export type Run = {
  id: number;
  trigger_source: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  new_tender_count: number;
  error_message: string | null;
};

export type Job = {
  name: string;
  running: boolean;
  started_at: string;
  finished_at: string | null;
  result: unknown;
  error: string | null;
};

export type Status = {
  running: boolean;
  auto: { enabled: boolean; interval_minutes: number; next_run: string | null };
  scan_settings: ScanSettings;
  searches_per_scan: number;
  last_run: Run | null;
  job: Job | null;
  logs: string[];
  auto_removed_on_start: number;
};

export type Stats = {
  total: number;
  organisations: number;
  tender_types: number;
  downloads_to_retry: number;
  new_24h: number;
  facts_read: number;
  sectors: { name: string; count: number }[];
  sector_sources: { name: string; count: number }[];
};

export type Tender = {
  tender_id: string;
  title: string | null;
  match_score?: number | null;
  sector: string | null;
  sector_source: string | null;
  organisation_chain: string | null;
  emd_value: number | null;
  emd_amount: string | null;
  tender_value: string | null;
  closes_at: string | null;
  bid_submission_end_date: string | null;
  tender_category: string | null;
  product_category: string | null;
  location: string | null;
  tender_type: string | null;
  reference_number: string | null;
  published_date: string | null;
  first_seen_at: string | null;
  download_status: string | null;
  pdf_url: string | null;
  facts_summary: string | null;
  facts_status: string | null;
  min_turnover: number | null;
  completion_months: number | null;
};

export type Facts = Partial<{
  summary: string;
  scope_items: string[];
  work_location: string;
  completion_period: string;
  min_annual_turnover: string;
  similar_work_experience: string;
  other_eligibility: string[];
  required_documents: string[];
  emd_exemption: string;
  performance_security: string;
  payment_terms: string;
  pre_bid_meeting: string;
  bid_validity: string;
  joint_venture_allowed: boolean | null;
  notable_conditions: string[];
  contact: string;
}>;

export type TenderDetail = Tender & {
  facts: Facts | string | null;
  documents_folder: string | null;
  work_description?: string | null;
  bid_opening_date?: string | null;
  pincode?: string | null;
  download_error?: string | null;
  source_url?: string | null;
};

export type TenderQuery = {
  query: string;
  smart: boolean;
  strictness: number;
  organisation: string;
  sectors: string[];
  category: string;
  closing: string;
  emd: string;
  my_turnover: number | null;
  max_months: number | null;
  sort: string | null;
  descending: boolean;
  offset: number;
  limit: number;
};

export type QueryResult = {
  total_all: number;
  total: number;
  rows: Tender[];
  smart_used: boolean;
  smart_ready: boolean;
  warning: string | null;
  organisations: string[];
  categories: string[];
  sectors: string[];
};

export type FileEntry = {
  name: string;
  path: string;
  kind: "folder" | "file" | "archive";
  ext?: string;
  size: number | null;
  url: string;
  unpacked?: string | null;
};

export type Listing = { path: string; parent: string | null; entries: FileEntry[]; url: string };

export type SavedSearch = {
  id: number;
  name: string;
  query: string;
  filters: Record<string, unknown>;
  email: string | null;
  created_at: string;
  last_checked_at: string | null;
  new_matches: number;
  all_matches: number;
};

export type Row = Record<string, string | number | null>;

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const data = await response.json();
      if (data?.detail) detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

const get = <T,>(url: string) => request<T>("GET", url);
const post = <T,>(url: string, body: unknown = {}) => request<T>("POST", url, body);

export const api = {
  meta: () => get<Meta>("/api/meta"),
  status: () => get<Status>("/api/status"),
  stats: () => get<Stats>("/api/stats"),
  runs: () => get<Run[]>("/api/runs?limit=25"),
  start: () => post<{ started: boolean }>("/api/scan/start"),
  stop: () => post("/api/scan/stop"),
  setAuto: (enabled: boolean, interval_minutes: number) =>
    request<Status>("PUT", "/api/auto", { enabled, interval_minutes }),
  setScan: (settings: ScanSettings) =>
    request<{ scan_settings: ScanSettings; searches_per_scan: number }>("PUT", "/api/scan-settings", settings),
  query: (q: TenderQuery) => post<QueryResult>("/api/tenders/query", q),
  tender: (id: string) => get<TenderDetail>(`/api/tender?id=${encodeURIComponent(id)}`),
  files: (path: string) => get<Listing>(`/api/files?path=${encodeURIComponent(path)}`),
  unpack: (path: string) => post<{ folder: string }>("/api/files/unpack", { path }),
  recent: () => get<Row[]>("/api/recent?days=7"),
  duplicates: () => get<Row[]>("/api/duplicates"),
  archiveDuplicates: () => get<Row[]>("/api/archive-duplicates"),
  hashArchives: () => post("/api/archive-hashes"),
  purgeExpired: () => post<{ removed: number }>("/api/maintenance/purge-expired"),
  enrich: () => post("/api/ai/enrich"),
  relabel: () => post("/api/ai/relabel"),
  readFacts: () => post("/api/facts/refresh"),
  retryFacts: () => post<{ reset: number }>("/api/facts/retry-failed"),
  deleteTenders: (ids: string[]) => post<{ removed: number }>("/api/tenders/delete", { ids }),
  deleteAll: (confirm: string) => post<{ removed: number }>("/api/tenders/delete", { all: true, confirm }),
  savedSearches: () => get<{ searches: SavedSearch[]; smtp_configured: boolean; error?: string }>("/api/saved-searches"),
  saveSearch: (name: string, email: string | null, search: TenderQuery) =>
    post<{ id: number }>("/api/saved-searches", { name, email, search }),
  savedNew: (id: number) => get<Row[]>(`/api/saved-searches/${id}/new`),
  markSeen: (id: number) => post(`/api/saved-searches/${id}/seen`),
  deleteSaved: (id: number) => request("DELETE", `/api/saved-searches/${id}`),
};
