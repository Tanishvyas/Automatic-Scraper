// Small display helpers: rupees, dates, sizes.

const lakh = 100_000;
const crore = 10_000_000;

export function rupees(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "";
  if (value === 0) return "Nil";
  if (value >= crore) return `₹${trim(value / crore)} Cr`;
  if (value >= lakh) return `₹${trim(value / lakh)} L`;
  return `₹${Math.round(value).toLocaleString("en-IN")}`;
}

function trim(n: number) {
  return n.toFixed(n >= 100 ? 0 : 2).replace(/\.?0+$/, "");
}

export function parseRupees(text: string | null | undefined): number | null {
  if (!text) return null;
  const match = String(text).replace(/,/g, "").match(/\d+(\.\d+)?/);
  return match ? Number(match[0]) : null;
}

export function dateTime(value: string | null | undefined): string {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
}

export function shortDate(value: string | null | undefined): string {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

/** "in 3 days", "in 5 hours", "closed" */
export function untilText(value: string | null | undefined): { text: string; urgency: "closed" | "soon" | "week" | "later" } | null {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  const hours = (d.getTime() - Date.now()) / 36e5;
  if (hours <= 0) return { text: "closed", urgency: "closed" };
  if (hours < 24) return { text: `in ${Math.max(1, Math.round(hours))} h`, urgency: "soon" };
  const days = Math.round(hours / 24);
  return { text: `in ${days} day${days === 1 ? "" : "s"}`, urgency: days <= 3 ? "soon" : days <= 7 ? "week" : "later" };
}

export function ago(value: string | null | undefined): string {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const minutes = (Date.now() - d.getTime()) / 60000;
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${Math.round(minutes)} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  const days = Math.round(minutes / 1440);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}

export function fileSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

/** "Indian Railways||Northern Railway" -> ["Indian Railways", "Northern Railway"] */
export function orgParts(chain: string | null | undefined): string[] {
  return (chain || "").split("||").map((s) => s.trim()).filter(Boolean);
}

export function sectorHue(name: string | null | undefined): number {
  if (!name) return 0;
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}
