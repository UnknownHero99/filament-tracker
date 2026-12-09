"""Download the printed .3mf from a Bambu printer over implicit FTPS (port 990)."""
from __future__ import annotations

import ftplib
import io
import logging
import os
import ssl

log = logging.getLogger(__name__)


class ImplicitFTP_TLS(ftplib.FTP_TLS):
    """FTP_TLS with implicit TLS and TLS session reuse on the data channel (required by Bambu printers)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # printers use a self-signed certificate
    return ctx


def candidate_paths(gcode_file: str | None, subtask_name: str | None) -> list[str]:
    out: list[str] = []
    if gcode_file and gcode_file.lower().endswith(".3mf"):
        base = os.path.basename(gcode_file)
        out += [gcode_file if gcode_file.startswith("/") else "/" + gcode_file, f"/cache/{base}", f"/{base}"]
    if subtask_name:
        for d in ("/cache", ""):
            out += [f"{d}/{subtask_name}.gcode.3mf", f"{d}/{subtask_name}.3mf"]
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


NO_FILES = (
    "the printer has no print files stored - most likely there's no microSD card in it. "
    "Insert one so the printer keeps a copy of each print and the tracker can read the exact grams."
)


def fetch_3mf(host: str, access_code: str, gcode_file: str | None, subtask_name: str | None) -> tuple[bytes | None, str]:
    """Returns (file contents, "") or (None, why it couldn't be downloaded)."""
    ftp = ImplicitFTP_TLS(context=_context(), timeout=30)
    try:
        ftp.connect(host, 990)
        ftp.login("bblp", access_code)
        ftp.prot_p()
        paths = candidate_paths(gcode_file, subtask_name)
        listed: dict[str, list[str]] = {}
        for d in ("/cache", "/"):
            try:
                listed[d] = ftp.nlst(d)
            except ftplib.all_errors:
                listed[d] = []
        # Also look for a file named after the job in the usual folders.
        if subtask_name:
            for d, names in listed.items():
                for name in names:
                    base = os.path.basename(name)
                    if base.lower().endswith(".3mf") and base.startswith(subtask_name):
                        full = name if name.startswith("/") else f"{d.rstrip('/')}/{base}"
                        if full not in paths:
                            paths.append(full)
        for path in paths:
            buf = io.BytesIO()
            try:
                ftp.retrbinary(f"RETR {path}", buf.write)
            except ftplib.all_errors:
                continue
            if buf.tell():
                log.info("Downloaded %s (%d bytes)", path, buf.tell())
                return buf.getvalue(), ""
        if not any(listed.values()):
            log.warning("No files on the printer (no SD card?)")
            return None, NO_FILES
        log.warning("Could not find the .3mf on the printer (tried %s)", paths)
        return None, f"the print file wasn't found on the printer (looked for {', '.join(paths) or 'nothing to look for'})"
    except ftplib.all_errors as e:
        log.warning("FTPS download failed: %s", e)
        return None, f"couldn't download the print file from the printer over FTPS ({e})"
    finally:
        try:
            ftp.close()
        except Exception:
            pass
