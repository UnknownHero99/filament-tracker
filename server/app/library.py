"""Download / update a public dump library (a git repository) into the dumps folder."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

LIBRARY_DIR = "bambu-library"
GIT_TIMEOUT = 900


def _git(*args: str, cwd: str | None = None) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    res = subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=GIT_TIMEOUT,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"git {args[0]} failed")
    return res.stdout.strip()


class LibrarySync:
    def __init__(self, url: str, dumps_dir: str, on_change: Callable[[], None]):
        self.url = url
        self.path = os.path.join(dumps_dir, LIBRARY_DIR)
        # Hidden while downloading, so the dump scanner never sees a half-cloned folder.
        self.tmp_path = os.path.join(dumps_dir, f".{LIBRARY_DIR}.partial")
        self.on_change = on_change
        self.updating = False
        self.error: str | None = None
        self.last_check: float | None = None
        self._lock = threading.Lock()
        self._commit: dict | None = None
        self._commit_stale = True

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @property
    def present(self) -> bool:
        return os.path.isdir(os.path.join(self.path, ".git"))

    def _read_commit(self) -> dict | None:
        if not self.present:
            return None
        try:
            sha, date, subject = _git("log", "-1", "--format=%h%x00%cI%x00%s", cwd=self.path).split("\0")
            return {"sha": sha, "date": date, "subject": subject}
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
            return None

    def status(self) -> dict:
        # git is only asked once and after each update, not on every request.
        if self._commit is None or self._commit_stale:
            self._commit = self._read_commit()
            self._commit_stale = False
        commit = self._commit
        return {
            "enabled": self.enabled,
            "url": self.url,
            "path": LIBRARY_DIR,
            "present": self.present,
            "updating": self.updating,
            "error": self.error,
            "commit": commit,
            "last_check": self.last_check,
        }

    def update(self) -> bool:
        """Start a download/update in the background. Returns False if one is already running."""
        if not self.enabled:
            return False
        with self._lock:
            if self.updating:
                return False
            self.updating = True
        threading.Thread(target=self._run, daemon=True, name="library-sync").start()
        return True

    def _run(self) -> None:
        self.error = None
        try:
            if self.present:
                log.info("Updating dump library in %s", self.path)
                _git("fetch", "--depth", "1", "origin", "HEAD", cwd=self.path)
                _git("reset", "--hard", "FETCH_HEAD", cwd=self.path)
                _git("clean", "-fdq", cwd=self.path)
            else:
                log.info("Downloading dump library %s", self.url)
                tmp = self.tmp_path
                shutil.rmtree(tmp, ignore_errors=True)
                _git("clone", "--depth", "1", "--single-branch", self.url, tmp)
                shutil.rmtree(self.path, ignore_errors=True)
                os.replace(tmp, self.path)
            self.last_check = time.time()
            self._commit_stale = True
            log.info("Dump library is up to date")
            self.on_change()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            self.error = str(e)
            log.warning("Dump library update failed: %s", e)
        finally:
            self.updating = False
