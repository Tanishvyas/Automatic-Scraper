"""Local HTTP file server that makes saved tender documents clickable."""

import os
import shutil
import threading
import functools
import urllib.parse
import http.server
import socketserver

import pandas as pd

from .config import DOWNLOAD_DIR, FILE_SERVER_BIND, FILE_SERVER_HOST, FILE_SERVER_PORT
from .once import run_once

# --------------------------------------------------------------------------- #
# Local file server (clickable document links)
# --------------------------------------------------------------------------- #
class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Serve saved tender files, with an in-browser preview for spreadsheets.

    Browsers do not natively render legacy Excel files (.xls). For spreadsheet
    links, show an HTML table preview and provide a separate link to download the
    original file. PDFs and all other files continue through the normal handler.
    """

    EXCEL_EXTENSIONS = {".xls"}
    ARCHIVE_EXTENSIONS = {".rar", ".7z"}
    MAX_PREVIEW_ROWS = 5000

    def log_message(self, *args):  # silence per-request logging
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        file_path = self.translate_path(parsed.path)
        extension = os.path.splitext(file_path)[1].lower()

        if extension in self.EXCEL_EXTENSIONS and os.path.isfile(file_path):
            query = urllib.parse.parse_qs(parsed.query)
            if query.get("download") == ["1"]:
                self._send_original_spreadsheet(file_path)
            else:
                self._send_spreadsheet_preview(file_path, parsed.path)
            return

        if os.path.isfile(file_path) and self._is_openable_archive(parsed.path, extension):
            query = urllib.parse.parse_qs(parsed.query)
            if query.get("download") != ["1"]:
                self._open_archive(file_path, parsed.path)
                return

        super().do_GET()

    def _is_openable_archive(self, request_path, extension):
        """RAR/7z anywhere, and ZIPs that sit inside a tender's documents folder.

        The tender's own bundle ZIP is already unpacked into documents/, so it
        keeps downloading as before.
        """
        if extension in self.ARCHIVE_EXTENSIONS:
            return True
        parts = urllib.parse.unquote(request_path).split("/")
        return extension == ".zip" and "documents" in parts[:-1]

    def _open_archive(self, file_path, request_path):
        """Send the browser to the archive's unpacked folder instead of a download.

        Archives are normally unpacked when the tender is saved; this unpacks
        older ones on the first click.
        """
        import html
        from .downloads import extract_archive

        folder = extract_archive(file_path)
        if folder and os.path.isdir(folder):
            parent_url = request_path.rsplit("/", 1)[0]
            location = parent_url + "/" + urllib.parse.quote(os.path.basename(folder)) + "/"
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        filename = html.escape(os.path.basename(file_path))
        download_href = html.escape(
            urllib.parse.quote(request_path, safe="/%") + "?download=1", quote=True
        )
        page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{filename}</title>
<style>body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
margin: 32px; color: #202124; max-width: 640px; line-height: 1.5; }}
a.download {{ display: inline-block; padding: 9px 13px; border: 1px solid #9aa0a6;
border-radius: 6px; color: #174ea6; text-decoration: none; }}</style></head>
<body><h1>{filename}</h1>
<p>This archive could not be unpacked automatically. It may be password protected or
damaged. Installing <code>unar</code> (<code>brew install unar</code>) lets the dashboard
open more kinds of RAR files.</p>
<p><a class="download" href="{download_href}">Download the archive</a></p>
</body></html>"""
        payload = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_original_spreadsheet(self, file_path):
        """Send the saved spreadsheet as a download when explicitly requested."""
        import mimetypes

        try:
            file_size = os.path.getsize(file_path)
            content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
            filename = os.path.basename(file_path)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + urllib.parse.quote(filename, safe=""),
            )
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            with open(file_path, "rb") as source:
                shutil.copyfileobj(source, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            self.send_error(404, "Spreadsheet is no longer available")

    def _send_spreadsheet_preview(self, file_path, request_path):
        """Render workbook sheets as HTML so clicking an Excel link opens a view."""
        import html

        download_href = html.escape(
            urllib.parse.quote(request_path, safe="/%") + "?download=1",
            quote=True,
        )
        filename = html.escape(os.path.basename(file_path))
        extension = os.path.splitext(file_path)[1].lower()
        engine = "xlrd" if extension == ".xls" else "openpyxl"

        try:
            sheets = pd.read_excel(
                file_path,
                sheet_name=None,
                dtype=object,
                engine=engine,
            )
            if not sheets:
                raise ValueError("No worksheets were found in this file.")

            sheet_html = []
            for sheet_name, frame in sheets.items():
                sheet_title = html.escape(str(sheet_name))
                total_rows = len(frame)
                preview = frame.iloc[: self.MAX_PREVIEW_ROWS]
                table = preview.to_html(
                    index=False,
                    border=0,
                    escape=True,
                    classes="spreadsheet-table",
                    na_rep="",
                )
                note = ""
                if total_rows > self.MAX_PREVIEW_ROWS:
                    note = (
                        f"<p class='note'>Showing the first {self.MAX_PREVIEW_ROWS:,} "
                        f"of {total_rows:,} data rows in this sheet. Download the original "
                        "file to view the remaining rows.</p>"
                    )
                sheet_html.append(
                    f"<section><h2>{sheet_title}</h2>{note}"
                    f"<div class='table-wrap'>{table}</div></section>"
                )
            body = "".join(sheet_html)
        except Exception as exc:
            body = (
                "<p class='error'>The spreadsheet preview could not be generated. "
                "You can still download the original file below.</p>"
                f"<p class='error-detail'>{html.escape(str(exc))}</p>"
            )

        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{filename}</title>
<style>
:root {{ color-scheme: light; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
       margin: 24px; color: #202124; background: #f7f8fa; }}
header {{ display: flex; gap: 16px; justify-content: space-between; align-items: center;
          flex-wrap: wrap; margin-bottom: 22px; }}
h1 {{ font-size: 22px; overflow-wrap: anywhere; margin: 0; }}
.download {{ display: inline-block; padding: 9px 13px; border: 1px solid #9aa0a6;
            border-radius: 6px; color: #174ea6; background: white; text-decoration: none; }}
section {{ margin: 20px 0 28px; }}
h2 {{ font-size: 17px; margin-bottom: 10px; }}
.table-wrap {{ overflow: auto; max-height: 75vh; background: white; border: 1px solid #dadce0;
               border-radius: 6px; }}
table.spreadsheet-table {{ border-collapse: collapse; font-size: 13px; white-space: pre-wrap; }}
table.spreadsheet-table th {{ position: sticky; top: 0; background: #e8f0fe; z-index: 1; }}
table.spreadsheet-table th, table.spreadsheet-table td {{ border: 1px solid #dadce0;
    padding: 7px 10px; text-align: left; vertical-align: top; min-width: 90px; max-width: 420px;
    overflow-wrap: anywhere; }}
.note {{ color: #5f6368; font-size: 13px; }}
.error {{ color: #b3261e; }} .error-detail {{ color: #5f6368; font-size: 12px; overflow-wrap: anywhere; }}
</style>
</head>
<body>
<header><h1>{filename}</h1><a class="download" href="{download_href}">Download original spreadsheet</a></header>
{body}
</body>
</html>"""
        payload = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@run_once
def start_file_server():
    """Serve DOWNLOAD_DIR over HTTP exactly once per process."""
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    handler = functools.partial(_QuietHandler, directory=DOWNLOAD_DIR)
    try:
        httpd = _ThreadingServer((FILE_SERVER_BIND, FILE_SERVER_PORT), handler)
    except OSError:
        # Port already in use (e.g. a previous run) — links still work.
        return None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def build_pdf_url(folder_path):
    """Turn an on-disk tender folder into a clickable file-server URL."""
    if not folder_path:
        return None
    try:
        rel = os.path.relpath(folder_path, DOWNLOAD_DIR)
    except Exception:
        return None
    parts = [urllib.parse.quote(p) for p in rel.split(os.sep) if p not in ("", ".")]
    return f"http://{FILE_SERVER_HOST}:{FILE_SERVER_PORT}/" + "/".join(parts) + "/"
