"""Deleting tender records and their locally saved files."""

import os
import shutil

import psycopg2

from .config import DB_CONFIG, DOWNLOAD_DIR

# --- Tender deletion helpers ------------------------------------------------ #
def clear_download_directory(root_dir):
    """Remove every item inside the download root, preserving the root itself."""
    root = os.path.realpath(root_dir)
    if not os.path.isdir(root):
        return

    failed_items = []
    # Remove top-level organization folders as whole trees, including all nested
    # tender folders/documents. Files and symlinks directly under the root are
    # removed too. The configured download root itself is never removed.
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.remove(entry.path)
            except OSError as exc:
                failed_items.append(f"{entry.name}: {exc}")

    if failed_items:
        details = "; ".join(failed_items[:10])
        if len(failed_items) > 10:
            details += f"; and {len(failed_items) - 10} more item(s)"
        raise OSError(
            "Tender database records were deleted, but some saved files/folders "
            f"could not be removed from {root}: {details}"
        )


def delete_tender_records(tender_ids=None):
    """Delete tender rows and associated local files.

    If tender_ids is None, clear all tender/document records and every item
    inside DOWNLOAD_DIR, including organization folders with orphaned files.
    For selected tenders, filesystem deletion is restricted to paths inside
    DOWNLOAD_DIR.
    """
    root = os.path.realpath(DOWNLOAD_DIR)
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    folders_to_remove = set()
    deleted_count = 0
    try:
        if tender_ids is None:
            cur.execute("SELECT tender_id FROM tenders")
            tender_rows = cur.fetchall()
        else:
            ids = list(dict.fromkeys(str(tid) for tid in tender_ids))
            if not ids:
                conn.rollback()
                return 0
            cur.execute(
                "SELECT tender_id, pdf_path FROM tenders WHERE tender_id = ANY(%s)",
                (ids,),
            )
            tender_rows = cur.fetchall()
            cur.execute(
                "SELECT tender_id, file_path FROM tender_documents WHERE tender_id = ANY(%s)",
                (ids,),
            )
            document_rows = cur.fetchall()

            for _tid, path in tender_rows:
                if path:
                    folders_to_remove.add(os.path.realpath(path))
            for _tid, path in document_rows:
                if path:
                    # The saved documents are kept inside each tender's directory.
                    folders_to_remove.add(os.path.realpath(os.path.dirname(path)))

        if tender_ids is None:
            cur.execute("DELETE FROM tender_documents")
            cur.execute("DELETE FROM tenders")
            deleted_count = len(tender_rows)
        else:
            ids = list(dict.fromkeys(str(tid) for tid in tender_ids))
            cur.execute("DELETE FROM tender_documents WHERE tender_id = ANY(%s)", (ids,))
            cur.execute("DELETE FROM tenders WHERE tender_id = ANY(%s)", (ids,))
            deleted_count = cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    if tender_ids is None:
        # Don't rely on database paths here: folders may remain even when a
        # tender/document row is missing. Empty the full download root directly.
        clear_download_directory(root)
    else:
        # Remove only selected tender folders located below the configured root.
        # Process outer folders first and skip children already covered by a parent.
        safe_folders = []
        for folder in sorted(folders_to_remove, key=len):
            try:
                if os.path.commonpath([root, folder]) != root or folder == root:
                    continue
            except (ValueError, OSError):
                continue
            if any(folder == parent or folder.startswith(parent + os.sep) for parent in safe_folders):
                continue
            safe_folders.append(folder)
        for folder in safe_folders:
            if os.path.isdir(folder) and not os.path.islink(folder):
                shutil.rmtree(folder, ignore_errors=True)
            elif os.path.isfile(folder) or os.path.islink(folder):
                try:
                    os.remove(folder)
                except OSError:
                    pass
    return deleted_count
