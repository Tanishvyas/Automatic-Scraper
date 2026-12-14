import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { orgParts } from "../format";
import { Button, Card, DataTable, Icon, StatusDot, useToast } from "../ui";

export default function ToolsPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["status"], queryFn: api.status });
  const dups = useQuery({ queryKey: ["duplicates"], queryFn: api.duplicates });
  const archives = useQuery({ queryKey: ["archive-dups"], queryFn: api.archiveDuplicates, refetchInterval: status.data?.job?.running ? 4000 : false });
  const [purging, setPurging] = useState(false);
  const [confirmText, setConfirmText] = useState("");
  const [deleting, setDeleting] = useState(false);
  const job = status.data?.job;

  const purge = async () => {
    setPurging(true);
    try {
      const res = await api.purgeExpired();
      toast("ok", `Removed ${res.removed} expired tender(s).`);
      queryClient.invalidateQueries();
    } catch (e) {
      toast("error", (e as Error).message);
    } finally {
      setPurging(false);
    }
  };

  const hash = async () => {
    try {
      await api.hashArchives();
      toast("info", "Calculating hashes for saved archives...");
      queryClient.invalidateQueries({ queryKey: ["status"] });
    } catch (e) {
      toast("error", (e as Error).message);
    }
  };

  const deleteAll = async () => {
    setDeleting(true);
    try {
      const res = await api.deleteAll(confirmText);
      toast("ok", `Deleted all tender data (${res.removed} tenders).`);
      setConfirmText("");
      queryClient.invalidateQueries();
    } catch (e) {
      toast("error", (e as Error).message);
    } finally {
      setDeleting(false);
    }
  };

  const hashResult = job && job.name.startsWith("Hashing") && !job.running && job.result as Record<string, number> | null;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Data tools</h1>
          <p className="muted">Housekeeping: expired tenders, duplicates and deleting data.</p>
        </div>
      </header>

      <Card title="Expired tenders" subtitle={`Tenders whose bid window has closed are removed automatically when the app starts (${status.data?.auto_removed_on_start ?? 0} this time).`}
        actions={<Button icon="refresh" busy={purging} onClick={purge}>Purge expired now</Button>}>
        <></>
      </Card>

      <Card title="Possible duplicate tenders"
        subtitle="Rows with the same normalized ID, or the same reference, organisation and title. Nothing is merged or deleted automatically.">
        {dups.data && dups.data.length === 0 ? (
          <p className="ok-line"><Icon name="check" /> No likely duplicate tender rows detected.</p>
        ) : (
          <DataTable rows={dups.data ?? []} columns={[
            { key: "tender_id", label: "Tender ID", render: (v) => <span className="mono">{String(v)}</span> },
            { key: "title", label: "Title" },
            { key: "organisation_chain", label: "Organisation", render: (v) => orgParts(v as string)[0] },
            { key: "reference_number", label: "Reference" },
            { key: "duplicate_match", label: "Why", render: (v) => <span className="tag">{String(v)}</span> },
            { key: "download_status", label: "Docs", render: (v) => <StatusDot status={v as string} /> },
          ]} />
        )}
      </Card>

      <Card title="Identical downloaded archives (SHA-256)"
        subtitle="Matching hashes mean the archives are byte-for-byte identical. Files are kept; nothing is deleted automatically."
        actions={<Button onClick={hash} disabled={!!job?.running}>Hash existing archives (up to 500)</Button>}>
        {job?.running && job.name.startsWith("Hashing") && <p className="muted small"><span className="spinner spinner-inline" /> Hashing archives...</p>}
        {hashResult && (
          <p className="muted small">
            Hashed {hashResult.hashed} archive(s). Missing files: {hashResult.missing}; read errors: {hashResult.failed}; still to hash: {hashResult.remaining}.
          </p>
        )}
        {archives.isError && <p className="error small">{(archives.error as Error).message}</p>}
        {archives.data && archives.data.length === 0 ? (
          <p className="muted small">No identical archive hashes recorded. Use the button to include archives saved before hashing existed.</p>
        ) : (
          <DataTable rows={archives.data ?? []} columns={[
            { key: "file_sha256", label: "SHA-256", render: (v) => <span className="mono small">{String(v).slice(0, 16)}…</span> },
            { key: "copies", label: "Copies" },
            { key: "tender_ids", label: "Tenders" },
            { key: "filenames", label: "Files" },
          ]} />
        )}
      </Card>

      <Card title="Delete all tender data" className="danger-zone"
        subtitle="Permanently deletes every tender, every document record and every folder under tender_downloads.">
        <div className="danger-row">
          <label className="field">
            <span>Type DELETE ALL to confirm</span>
            <input value={confirmText} onChange={(e) => setConfirmText(e.target.value)} placeholder="DELETE ALL" />
          </label>
          <Button kind="danger" icon="trash" busy={deleting} disabled={confirmText !== "DELETE ALL"} onClick={deleteAll}>
            Delete all tender data
          </Button>
        </div>
        <p className="muted small">To delete a few tenders, tick them in the Tenders table, or open one and press Delete tender.</p>
      </Card>
    </div>
  );
}
