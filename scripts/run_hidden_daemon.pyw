"""Zero-window Windows background daemon launcher for LocalAI-Basalt and LocalAI-Magnitude.

Launched via `pythonw.exe` (GUI subsystem -> zero console flash) and spawns the target
CLI server with `CREATE_NO_WINDOW` so both the server and all child processes inherit
an invisible headless console. A Job Object (`KILL_ON_JOB_CLOSE`) ensures stopping the
Scheduled Task terminates the entire process tree cleanly.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

LOG_DIR = Path(r"C:\dev\local-kit\.lk_state\logs")
BASALT_DIR = Path(r"D:\models\basalt\app\basalt-v0.9.0-ada.1-windows-x64")
BASALT_EXE = BASALT_DIR / "bin" / "basalt.exe"
BASALT_PY = BASALT_DIR / ".venv" / "Scripts" / "python.exe"
BASALT_CFG = Path(r"D:\models\basalt\basalt_config.json")
MAGNITUDE_DEFAULT = Path(r"C:\Users\Sur0n\AppData\Local\Programs\Magnitude CLI\magnitude.exe")


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _attach_kill_on_close_job(pid: int):
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        proc_h = k32.OpenProcess(0x1F0FFF, False, pid)
        if proc_h:
            k32.AssignProcessToJobObject(job, proc_h)
            k32.CloseHandle(proc_h)
        return job
    except Exception:
        return None


def _resolve_target(name: str) -> tuple[list[str], str | None, Path]:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if name == "basalt":
        cmd = [
            str(BASALT_EXE),
            "serve",
            "--config", str(BASALT_CFG),
            "--python", str(BASALT_PY),
            "--media-cache",
            "--gbnf-grammar", "on",
            "--lazy",
        ]
        return cmd, str(BASALT_DIR), LOG_DIR / "basalt_daemon.log"
    if name == "magnitude":
        mag = str(MAGNITUDE_DEFAULT) if MAGNITUDE_DEFAULT.exists() else (shutil.which("magnitude.exe") or "magnitude.exe")
        return [mag, "serve"], None, LOG_DIR / "magnitude_daemon.log"
    raise ValueError(f"Unknown daemon target: {name!r} (expected 'basalt' or 'magnitude')")


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    target = sys.argv[1].strip().lower()
    cmd, cwd, log_path = _resolve_target(target)

    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE

    with open(log_path, "ab", buffering=0) as logf:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            startupinfo=si,
        )
        _job = _attach_kill_on_close_job(proc.pid)
        return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
