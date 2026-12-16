"""Keep the computer and its screen awake while a browser sync runs.

Browsers pause or unload background pages when the screen turns off, which stops the script
in the iCloud tab. macOS uses `caffeinate`; Linux uses `systemd-inhibit` when present. Other
systems are left alone. The helper process is tied to ours, so it never outlives the server.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading


def _command() -> list[str] | None:
    pid = str(os.getpid())
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        # -d display, -i idle sleep, -w end when this process ends
        return ["caffeinate", "-d", "-i", "-w", pid]
    if sys.platform.startswith("linux") and shutil.which("systemd-inhibit"):
        return ["systemd-inhibit", "--what=idle:sleep", "--who=PartingClouds",
                "--why=Syncing albums", "--mode=block",
                "sh", "-c", f"while kill -0 {pid} 2>/dev/null; do sleep 30; done"]
    return None


class KeepAwake:
    """start() is safe to call repeatedly; the hold also ends after `idle_seconds` without a poke."""

    def __init__(self, idle_seconds: float = 15 * 60, popen=subprocess.Popen) -> None:
        self.idle_seconds = idle_seconds
        self.popen = popen
        self.proc = None
        self.timer: threading.Timer | None = None
        self.lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        with self.lock:
            if not self.active:
                command = _command()
                if command:
                    try:
                        self.proc = self.popen(command, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except OSError:
                        self.proc = None
            self._arm()

    def poke(self) -> None:
        """Note activity; extends the hold only if one is running."""
        with self.lock:
            if self.active:
                self._arm()

    def stop(self) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.proc is not None:
                if self.proc.poll() is None:
                    self.proc.terminate()
                self.proc = None

    def _arm(self) -> None:
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(self.idle_seconds, self.stop)
        self.timer.daemon = True
        self.timer.start()
