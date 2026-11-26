#!/usr/bin/env python3
"""Automated benchmark for Central's hitbox history.

    python bench/autobench.py                          # Current and Ref, default sizes
    python bench/autobench.py --rig r6                 # articulated R6 character rigs (6 parts/Model)
    python bench/autobench.py --rig r15 --players 1,10,25  # 1, 10 and 25 R15 characters (15, 150, 375 parts)
    python bench/autobench.py --impl Current,Union     # pick implementations (see bench/Implementations.luau)
    python bench/autobench.py --repeats 3 --jobs 2     # 2 Studio processes in parallel, best of 3 launches
    python bench/autobench.py --label "after hoisting params reads"
    python bench/autobench.py --baseline bench/results/<file>.json

What it does, per implementation, each in a FRESH Studio process:
  1. builds a place with Rojo from the working tree (lib/, bench/, tests/, Packages/)
  2. opens it in Roblox Studio on an off-screen Win32 desktop, where a temporary plugin runs bench/auto/AutoRun.luau
  3. reads the results back out of Studio's log file and closes that Studio process

By default (--window-mode desktop), Studio is spawned onto an isolated off-screen Win32 desktop
(CreateDesktopW), so no splash screen, main window, or taskbar tab ever appears on your desktop and
nothing steals focus. Pass --show-studio (or --window-mode visible) if you want to watch it run.

Then it writes bench/results/<time>_<branch>_<commit>.json and prints a summary, with the change
against the previous matching result (or --baseline).

One implementation per Studio process is deliberate. Measured back to back in one session, whichever
implementation ran last at 400 hitboxes reported per-query costs several times too high.

Parallel Studio processes (--jobs N / -j N):
  * Default is --jobs 1 (serial), which gives the cleanest single-core Turbo Boost and L3 cache
    conditions for microsecond timings.
  * --jobs 2 or --jobs 3 overlaps Studio's ~10s boot/plugin startup across workers for much faster
    wall-clock turnaround, at the cost of extra CPU/cache contention when two timing loops overlap.
    Pair --jobs 2+ with --repeats 3 so min-of-N strips contention spikes.

The first launch also runs the differential harness (Current vs Ref) plus OwnedHitboxTest and
GroupHitboxTest as correctness gates. Mismatches or failures fail the run.

Expect noise. Two identical runs differ by up to ~15% on some cells (and more at 10 hitboxes,
where UpdateFrame is only ~10 us). --repeats N launches each implementation N times and keeps the
lowest figure per cell, which is the standard way to strip interference from a timing.

Everything runs in Studio's edit mode, in the plugin's thread. Numbers are comparable with each
other and across runs of this script, NOT with figures measured in a Play session.

Requirements: Windows, Roblox Studio installed and signed in, `rojo` on PATH, and `wally install`
already run in this repo (the place needs Packages/).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
import datetime
import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTO = os.path.join(ROOT, "bench", "auto")
WORK = os.path.join(AUTO, ".work")
RESULTS = os.path.join(ROOT, "bench", "results")

PLUGIN_NAME = "CentralAutoBench.rbxm"
MARKER = "CENTRAL_BENCH|"

RIG_PARTS = {
    "r6": 6,
    "r15": 15,
}

# Stagger concurrent Studio launches slightly so simultaneous startups do not contend on Studio's
# shared %LOCALAPPDATA%\Roblox\LocalStorage / settings files in their first second.
LAUNCH_STAGGER_S = 1.5

# (key in a result row, column heading)
METRICS = [
    ("updateFrameUs", "UpdateFrame"),
    ("rayHitUs", "ray hit"),
    ("rayMissUs", "ray miss"),
    ("shapeHitUs", "shape hit"),
    ("shapeMissUs", "shape miss"),
]


class BenchError(Exception):
    pass


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kwargs)


def git(*args: str) -> str:
    result = run(["git", *args])
    return result.stdout.strip() if result.returncode == 0 else ""


def local_app_data() -> str:
    path = os.environ.get("LOCALAPPDATA")
    if not path:
        raise BenchError("LOCALAPPDATA is not set; this script only runs on Windows")
    return path


def find_studio() -> str:
    candidates = glob.glob(os.path.join(local_app_data(), "Roblox", "Versions", "*", "RobloxStudioBeta.exe"))
    if not candidates:
        raise BenchError("Roblox Studio not found under %LOCALAPPDATA%\\Roblox\\Versions")
    return max(candidates, key=os.path.getmtime)


# ============================ Win32 window isolation ============================

SW_SHOWMINNOACTIVE = 7
STARTF_USESHOWWINDOW = 0x00000001
GENERIC_ALL = 0x10000000
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
DWMWA_CLOAK = 13


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32),
        ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32),
        ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16),
        ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p),
        ("hStdError", ctypes.c_void_p),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", ctypes.c_void_p),
        ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32),
        ("dwThreadId", ctypes.c_uint32),
    ]


if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    _user32.CreateDesktopW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    _user32.CreateDesktopW.restype = ctypes.c_void_p
    _user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    _user32.CloseDesktop.restype = ctypes.c_bool

    _kernel32.CreateProcessW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.POINTER(STARTUPINFOW),
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    _kernel32.CreateProcessW.restype = ctypes.c_bool
    _kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_bool
    _kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
    _kernel32.SetThreadExecutionState.restype = ctypes.c_uint32

    _user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _dwmapi.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
    _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_int32


class HiddenDesktop:
    """Off-screen Win32 desktop on the current window station (WinSta0).

    Processes created with STARTUPINFOW.lpDesktop pointed at this desktop run with full Win32/D3D11
    GUI support, while zero windows, splash banners or taskbar tabs ever appear on the user's
    Default desktop. Note: CPython's subprocess.Popen ignores STARTUPINFO.lpDesktop, so
    DesktopProcess invokes kernel32.CreateProcessW directly.
    """

    def __init__(self) -> None:
        self.name: str | None = None
        self._handle: int | None = None

    def __enter__(self) -> HiddenDesktop:
        if os.name != "nt":
            return self
        candidate = f"CentralAutoBench_{os.getpid()}"
        handle = _user32.CreateDesktopW(candidate, None, None, 0, GENERIC_ALL, None)
        if handle:
            self.name = candidate
            self._handle = handle
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle:
            _user32.CloseDesktop(self._handle)
            self._handle = None
            self.name = None


class DesktopProcess:
    """Minimal Popen-shaped handle around a CreateProcessW child on a named Win32 desktop."""

    def __init__(self, args: list[str], desktop: str | None, show_window: int | None) -> None:
        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(STARTUPINFOW)
        if desktop:
            si.lpDesktop = desktop
        if show_window is not None:
            si.dwFlags |= STARTF_USESHOWWINDOW
            si.wShowWindow = show_window

        pi = PROCESS_INFORMATION()
        cmd_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
        ok = _kernel32.CreateProcessW(
            args[0],
            cmd_buf,
            None,
            None,
            False,
            0,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            err = ctypes.get_last_error()
            raise BenchError(f"CreateProcessW failed (WinError {err})")

        _kernel32.CloseHandle(pi.hThread)
        self._handle: int | None = pi.hProcess
        self.pid: int = int(pi.dwProcessId)

    def poll(self) -> int | None:
        if not self._handle:
            return 0
        res = _kernel32.WaitForSingleObject(self._handle, 0)
        return 0 if res == WAIT_OBJECT_0 else None

    def wait(self, timeout: float = 15.0) -> None:
        if not self._handle:
            return
        ms = max(0, int(timeout * 1000))
        res = _kernel32.WaitForSingleObject(self._handle, ms)
        if res == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(cmd="RobloxStudioBeta.exe", timeout=timeout)

    def close(self) -> None:
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None


def sweep_studio_windows(pids: set[int], cloak: bool) -> None:
    """Minimizes (and optionally DWM-cloaks + strips taskbar tabs from) windows owned by `pids`."""
    if os.name != "nt" or not pids:
        return

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    cloak_val = ctypes.c_int(1)

    def visit(hwnd, _) -> bool:
        owner = ctypes.c_ulong()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value not in pids:
            return True
        if cloak:
            _dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_CLOAK, ctypes.byref(cloak_val), ctypes.sizeof(cloak_val))
            ex_style = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            desired = (ex_style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            if desired != ex_style:
                _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, desired)
        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
        return True

    _user32.EnumWindows(enum_proc(visit), 0)


class WindowWatcher:
    """High-frequency background sweeper for 'cloak' and 'minimized' modes on the Default desktop."""

    def __init__(self, mode: str) -> None:
        self._mode = mode
        self._pids: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if os.name != "nt" or self._mode not in ("cloak", "minimized"):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def register(self, pid: int) -> None:
        with self._lock:
            self._pids.add(pid)

    def unregister(self, pid: int) -> None:
        with self._lock:
            self._pids.discard(pid)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        cloak = self._mode == "cloak"
        while not self._stop.is_set():
            with self._lock:
                snapshot = set(self._pids)
            if snapshot:
                sweep_studio_windows(snapshot, cloak=cloak)
            self._stop.wait(0.015)


# ============================ Rojo & Studio runner ============================


def rojo_build(project: str, output: str) -> None:
    if not shutil.which("rojo"):
        raise BenchError("`rojo` is not on PATH")
    result = run(["rojo", "build", project, "-o", output])
    if result.returncode != 0:
        raise BenchError(f"rojo build failed for {os.path.relpath(project, ROOT)}:\n{result.stderr.strip()}")


class LogTail:
    """Follows every Studio log file written since it was created, yielding marker lines."""

    def __init__(self, token: str):
        self.directory = os.path.join(local_app_data(), "Roblox", "logs")
        self.prefix = f"{MARKER}{token}|"
        self.started = time.time()
        self.offsets: dict[str, int] = {}

    def poll(self) -> list[tuple[str, dict]]:
        messages = []
        for path in glob.glob(os.path.join(self.directory, "*Studio*.log")):
            try:
                if os.path.getmtime(path) < self.started - 5:
                    continue
                with open(path, "rb") as handle:
                    handle.seek(self.offsets.get(path, 0))
                    chunk = handle.read()
            except OSError:
                continue

            # only consume whole lines; a partial one is picked up on the next poll
            end = chunk.rfind(b"\n")
            if end < 0:
                continue
            self.offsets[path] = self.offsets.get(path, 0) + end + 1

            for line in chunk[: end + 1].decode("utf-8", errors="replace").splitlines():
                at = line.find(self.prefix)
                if at < 0:
                    continue
                kind, _, payload = line[at + len(self.prefix):].partition("|")
                try:
                    messages.append((kind, json.loads(payload)))
                except json.JSONDecodeError:
                    messages.append(("error", {"message": f"unreadable result line: {line[at:at + 200]}"}))
        return messages


class RunnerContext:
    def __init__(
        self,
        studio: str,
        window_mode: str,
        desktop_name: str | None,
        watcher: WindowWatcher,
    ) -> None:
        self.studio = studio
        self.window_mode = window_mode
        self.desktop_name = desktop_name
        self.watcher = watcher
        self.build_lock = threading.Lock()
        self.launch_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.pids_lock = threading.Lock()
        self.active_pids: set[int] = set()
        self._last_launch = 0.0

    def log(self, text: str) -> None:
        with self.print_lock:
            print(text, flush=True)

    def build_place(self, config: dict) -> str:
        token = config["token"]
        place = os.path.join(WORK, f"autobench-{token}.rbxl")
        # place.project.json points at .work/RunConfig.json; hold build_lock across writing it and
        # running `rojo build` (~80ms) so parallel jobs each bake their own RunConfig into their .rbxl.
        with self.build_lock:
            os.makedirs(WORK, exist_ok=True)
            with open(os.path.join(WORK, "RunConfig.json"), "w", encoding="utf-8") as handle:
                json.dump(config, handle, indent=2)
            rojo_build(os.path.join(AUTO, "place.project.json"), place)
        return place

    def spawn_studio(self, place: str) -> DesktopProcess | subprocess.Popen:
        with self.launch_lock:
            wait_s = self._last_launch + LAUNCH_STAGGER_S - time.time()
            if wait_s > 0:
                time.sleep(wait_s)
            self._last_launch = time.time()

            if os.name == "nt":
                show = None if self.window_mode == "visible" else SW_SHOWMINNOACTIVE
                desktop = self.desktop_name if self.window_mode == "desktop" else None
                proc: DesktopProcess | subprocess.Popen = DesktopProcess([self.studio, place], desktop, show)
            else:
                proc = subprocess.Popen([self.studio, place])

        with self.pids_lock:
            self.active_pids.add(proc.pid)
        self.watcher.register(proc.pid)
        return proc

    def cleanup_process(self, proc: DesktopProcess | subprocess.Popen, place: str) -> None:
        self.watcher.unregister(proc.pid)
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        if isinstance(proc, DesktopProcess):
            proc.close()
        with self.pids_lock:
            self.active_pids.discard(proc.pid)
        for leftover in (place, place + ".lock"):
            try:
                os.remove(leftover)
            except OSError:
                pass

    def kill_remaining(self) -> None:
        with self.pids_lock:
            leftover = list(self.active_pids)
            self.active_pids.clear()
        for pid in leftover:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def run_in_studio(
    ctx: RunnerContext,
    job_tag: str,
    config: dict,
    timeout: float,
    max_attempts: int = 2,
) -> list[tuple[str, dict]]:
    """Builds a place around `config`, runs it in a fresh Studio, returns the messages it emitted."""
    last_error: BenchError | None = None
    for attempt in range(1, max_attempts + 1):
        attempt_cfg = config if attempt == 1 else dict(config, token=uuid.uuid4().hex[:12])
        token = attempt_cfg["token"]
        place = ctx.build_place(attempt_cfg)

        tail = LogTail(token)
        process = ctx.spawn_studio(place)
        messages: list[tuple[str, dict]] = []
        deadline = time.time() + timeout
        try:
            while True:
                for message in tail.poll():
                    messages.append(message)
                    kind, payload = message
                    if kind == "row":
                        ctx.log(f"    {job_tag} {payload['implementation']} @ {payload['hitboxes']} hitboxes")
                    if kind == "done":
                        return messages
                if process.poll() is not None:
                    raise BenchError(f"{job_tag} Studio closed before the benchmark finished")
                if time.time() > deadline:
                    raise BenchError(
                        f"{job_tag} no result from Studio after {timeout:.0f}s. Re-run with --show-studio to check "
                        "whether Studio is waiting on a login/update dialog or plugin prompt."
                    )
                time.sleep(0.25)
        except BenchError as err:
            last_error = err
            if attempt < max_attempts:
                ctx.log(f"    {job_tag} retrying in a fresh Studio after: {err}")
        finally:
            ctx.cleanup_process(process, place)

    assert last_error is not None
    raise last_error


def fmt(value) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "-"


def delta(new, old) -> str:
    if not isinstance(new, (int, float)) or not isinstance(old, (int, float)) or old == 0:
        return ""
    return f" ({(new - old) / old * 100:+.0f}%)"


def summarize(result: dict, baseline: dict | None) -> str:
    lines = []
    meta = result["meta"]
    cfg = meta.get("config", {})
    state = " (uncommitted changes)" if meta["dirty"] else ""
    rig = cfg.get("rigPreset")
    rig_note = f" [rig: {rig}]" if rig else ""
    jobs_note = f" [jobs: {meta.get('jobs', 1)}]" if meta.get("jobs", 1) > 1 else ""
    lines.append(
        f"Central benchmark: {meta['branch']} @ {meta['commit']}{state}{rig_note}{jobs_note}"
        + (f" - {meta['label']}" if meta["label"] else "")
    )

    differential = result.get("differential")
    if differential:
        verdict = "PASS" if differential["mismatches"] == 0 else "FAIL"
        lines.append(
            f"Differential (Current vs Ref): {verdict}, {differential['mismatches']} mismatches "
            f"in {differential['queries']} queries over {differential['frames']} frames"
        )
        for text in differential.get("first", []):
            lines.append(f"    {text}")

    owned = result.get("owned")
    if owned:
        verdict = "PASS" if not owned["failures"] else "FAIL"
        lines.append(f"Owned hitboxes: {verdict}, {len(owned['failures'])} failures in {owned['checks']} checks")
        for text in owned["failures"]:
            lines.append(f"    {text}")

    group = result.get("group")
    if group:
        verdict = "PASS" if not group["failures"] else "FAIL"
        lines.append(f"Group hitboxes: {verdict}, {len(group['failures'])} failures in {group['checks']} checks")
        for text in group["failures"]:
            lines.append(f"    {text}")

    old_rows = {}
    if baseline:
        old_meta = baseline["meta"]
        lines.append(
            f"Change is against: {old_meta['branch']} @ {old_meta['commit']}, {old_meta['timestamp']}"
            + (f" - {old_meta['label']}" if old_meta.get("label") else "")
        )
        old_rows = {(row["implementation"], row["hitboxes"]): row for row in baseline["rows"]}

    lines.append("")
    lines.append("All figures in microseconds: UpdateFrame per frame, the rest per query.")
    lines.append("")
    lines.append("| implementation | hitboxes | " + " | ".join(heading for _, heading in METRICS) + " |")
    lines.append("|---|---|" + "---|" * len(METRICS))
    parts_per_rig = RIG_PARTS.get(rig) if rig else None
    for row in result["rows"]:
        old = old_rows.get((row["implementation"], row["hitboxes"]), {})
        cells = [fmt(row.get(key)) + delta(row.get(key), old.get(key)) for key, _ in METRICS]
        hb = row["hitboxes"]
        if parts_per_rig and hb > 0 and hb % parts_per_rig == 0:
            hb_label = f"{hb} ({hb // parts_per_rig}x{rig})"
        else:
            hb_label = str(hb)
        lines.append(f"| {row['implementation']} | {hb_label} | " + " | ".join(cells) + " |")

    notes = [note for row in result["rows"] for note in row.get("notes") or []]
    if notes:
        lines.append("")
        lines.append("Notes from the harness (a case that did not behave as labelled):")
        lines.extend(f"    {note}" for note in notes)

    sheet_queries = cfg.get("sheetQueryCounts")
    if sheet_queries:
        case_labels = [
            ("rayHit", "Raycast (hit)"),
            ("rayMiss", "Raycast (miss)"),
            ("shapeHit", "SimpleShapecast (hit)"),
            ("shapeMiss", "SimpleShapecast (miss)"),
        ]
        impls_seen = list(dict.fromkeys(row["implementation"] for row in result["rows"]))
        lines.append("")
        lines.append("Whole-frame cost sheets (% of one 60 Hz step = 16667 us):")
        for impl in impls_seen:
            impl_rows = [row for row in result["rows"] if row["implementation"] == impl and row.get("cellsPct")]
            if not impl_rows:
                continue
            for case_key, case_title in case_labels:
                lines.append("")
                lines.append(f"**{impl} -- {case_title}**")
                lines.append("")
                lines.append("| hitboxes | " + " | ".join(str(q) for q in sheet_queries) + " |")
                lines.append("|---|" + "---|" * len(sheet_queries))
                for row in impl_rows:
                    hb = row["hitboxes"]
                    hb_label = f"{hb} ({hb // parts_per_rig}x{rig})" if (parts_per_rig and hb > 0 and hb % parts_per_rig == 0) else str(hb)
                    case_cells = row["cellsPct"].get(case_key, {})
                    formatted = []
                    for q in sheet_queries:
                        val = case_cells.get(str(q))
                        formatted.append(f"{val:.2f}%" if isinstance(val, (int, float)) else str(val or "-"))
                    lines.append(f"| {hb_label} | " + " | ".join(formatted) + " |")

    return "\n".join(lines)


def config_signature(cfg: dict) -> tuple:
    return (
        cfg.get("rigPreset"),
        cfg.get("groupSize", 0),
        cfg.get("groupLayout", "grid"),
        tuple(cfg.get("hitboxCounts") or ()),
        cfg.get("movingFraction", 1.0),
        bool(cfg.get("withParams", False)),
    )


def latest_result(exclude: str, target_config: dict) -> dict | None:
    files = sorted(glob.glob(os.path.join(RESULTS, "*.json")))
    files = [path for path in files if os.path.abspath(path) != os.path.abspath(exclude)]
    if not files:
        return None

    target_sig = config_signature(target_config)
    loaded_last: dict | None = None
    for path in reversed(files):
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except OSError:
            continue
        if loaded_last is None:
            loaded_last = data
        cand_cfg = data.get("meta", {}).get("config", {})
        if config_signature(cand_cfg) == target_sig:
            return data
    return loaded_last


def int_list(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated benchmark for Central's hitbox history.")
    parser.add_argument("--impl", default="Current,Ref", help="comma-separated implementations from bench/Implementations.luau (default: Current,Ref)")
    parser.add_argument("--rig", "--preset", dest="rig", choices=["r6", "r15"], default=None, help="character rig preset: 'r6' (6 articulated parts/Model) or 'r15' (15 articulated parts/Model). Overrides --group-size and --group-layout.")
    parser.add_argument("--players", default=None, type=int_list, help="with --rig: character counts to test, multiplied by 6 (r6) or 15 (r15) into hitbox counts (e.g. --players 1,10,25)")
    parser.add_argument("--hitboxes", default=None, type=int_list, help="hitbox counts (default: 10,100,400 unless --players is set)")
    parser.add_argument("--queries", default=500, type=int, help="queries per frame the per-query cost is measured at (default: 500)")
    parser.add_argument("--sheets", action="store_true", help="also measure and print full hitboxCount x queryCount '%% of 60 Hz step' sheets")
    parser.add_argument("--sheet-queries", default="0,1,10,100,1000", type=int_list, help="query counts for --sheets (default: 0,1,10,100,1000)")
    parser.add_argument("--moving", default=1.0, type=float, help="share of hitboxes (or rigs, with --rig) that move each frame, 0..1 (default: 1, the worst case; the rest stay put). Results at different values are not comparable.")
    parser.add_argument("--group-size", default=0, type=int, help="register every N consecutive grid parts as one group (a Model), 0 = each part on its own (default). Ignored when --rig is set.")
    parser.add_argument("--group-layout", default="grid", choices=["grid", "cluster"], help="with --group-size: 'grid' groups N consecutive grid parts, each still moving on its own (default); 'cluster' puts a group's parts together and moves them as one.")
    parser.add_argument("--params", action="store_true", help="pass RaycastParams (an exclude list and a collision group) to every query, to measure filtering. Results with and without are not comparable.")
    parser.add_argument("--label", default="", help="free text stored with the result, e.g. what this iteration changed")
    parser.add_argument("--baseline", help="result file to compare against (default: most recent matching run in bench/results)")
    parser.add_argument("--no-differential", action="store_true", help="skip the Current-vs-Ref correctness gate")
    parser.add_argument("--differential-frames", default=1500, type=int, help="frames the correctness gate runs (default: 1500)")
    parser.add_argument("--repeats", default=1, type=int, help="launches per implementation; the lowest figure per cell is kept (default: 1)")
    parser.add_argument("-j", "--jobs", default=1, type=int, help="number of Studio processes to run in parallel (default: 1 for cleanest timings; 2-3 speeds up wall-clock time at the cost of some CPU/cache contention)")
    parser.add_argument("--no-isolate", action="store_true", help="run every implementation in one Studio process (faster, less trustworthy)")
    parser.add_argument("--timeout", default=300, type=float, help="seconds to wait for each Studio process (default: 300)")
    parser.add_argument("--no-save", action="store_true", help="print the summary without writing result files in bench/results")
    parser.add_argument("--output", help="optional extra path to write the result JSON to")
    parser.add_argument("--md", help="optional extra path to write the Markdown summary to")
    parser.add_argument(
        "--window-mode",
        default="desktop",
        choices=["desktop", "cloak", "minimized", "visible"],
        help="how Studio windows are hidden: 'desktop' (default) runs Studio on an off-screen Win32 desktop so nothing ever appears on screen or taskbar; 'cloak' DWM-cloaks and hides taskbar tabs; 'minimized' uses SW_SHOWMINNOACTIVE; 'visible' leaves Studio visible",
    )
    parser.add_argument("--show-studio", action="store_true", help="alias for --window-mode visible")
    args = parser.parse_args()

    if args.players is not None and not args.rig:
        parser.error("--players requires --rig r6 or --rig r15")
    if args.players is not None and args.hitboxes is not None:
        parser.error("pass either --players or --hitboxes, not both")

    if args.players is not None:
        hitbox_counts = [p * RIG_PARTS[args.rig] for p in args.players]
    elif args.hitboxes is not None:
        hitbox_counts = args.hitboxes
    else:
        hitbox_counts = [10, 100, 400]

    implementations = [name.strip() for name in args.impl.split(",") if name.strip()]
    if not implementations:
        parser.error("--impl needs at least one implementation")

    jobs = max(1, args.jobs)
    window_mode = "visible" if args.show_studio else args.window_mode

    if not os.path.isdir(os.path.join(ROOT, "Packages")):
        raise BenchError("Packages/ is missing; run `wally install` in the repo first")

    studio = find_studio()
    plugin_path = os.path.join(local_app_data(), "Roblox", "Plugins", PLUGIN_NAME)
    os.makedirs(os.path.dirname(plugin_path), exist_ok=True)

    base_config: dict = {
        "hitboxCounts": hitbox_counts,
        "queryCount": args.queries,
        "movingFraction": args.moving,
        "groupSize": 0 if args.rig else args.group_size,
        "groupLayout": args.group_layout,
        "withParams": args.params,
        "differentialFrames": args.differential_frames,
        # see bench/RunBenchmarkSheets.luau's consumer notes for why these values
        "warmupFrames": 171,
        "framesPerBatch": 20,
        "numBatches": 7,
        "stepBudgetUs": 16667,
        "timeoutMultiple": 50,
    }
    if args.rig:
        base_config["rigPreset"] = args.rig
    if args.sheets:
        base_config["sheetQueryCounts"] = args.sheet_queries

    groups = [implementations] if args.no_isolate else [[name] for name in implementations]
    # repeats are interleaved (A B C, A B C) rather than batched (A A, B B), so a slow spell on the
    # machine lands on every implementation instead of on one
    groups = groups * max(1, args.repeats)
    samples: dict[tuple[str, int], list[dict]] = {}
    differential = None
    owned = None
    group_test = None
    errors: list[str] = []

    rojo_build(os.path.join(AUTO, "plugin.project.json"), plugin_path)
    if os.name == "nt":
        _kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        with HiddenDesktop() as hidden_desktop:
            effective_mode = window_mode
            if effective_mode == "desktop" and os.name == "nt" and not hidden_desktop.name:
                print("note: CreateDesktopW unavailable; falling back to --window-mode cloak", file=sys.stderr)
                effective_mode = "cloak"

            watcher = WindowWatcher(effective_mode)
            watcher.start()
            ctx = RunnerContext(studio, effective_mode, hidden_desktop.name, watcher)
            try:
                def execute_task(index: int, group: list[str]) -> tuple[int, list[tuple[str, dict]]]:
                    wants_differential = index == 0 and not args.no_differential
                    tag = f"[{index + 1}/{len(groups)}]"
                    ctx.log(f"{tag} {', '.join(group)}" + (" (+ differential gate)" if wants_differential else ""))
                    config = dict(
                        base_config,
                        token=uuid.uuid4().hex[:12],
                        implementations=group,
                        differential=wants_differential,
                    )
                    return index, run_in_studio(ctx, tag, config, args.timeout)

                task_outputs: list[tuple[int, list[tuple[str, dict]]]] = []
                if jobs == 1 or len(groups) == 1:
                    for index, group in enumerate(groups):
                        task_outputs.append(execute_task(index, group))
                else:
                    with ThreadPoolExecutor(max_workers=min(jobs, len(groups))) as pool:
                        futures = [pool.submit(execute_task, index, group) for index, group in enumerate(groups)]
                        for future in as_completed(futures):
                            task_outputs.append(future.result())

                task_outputs.sort(key=lambda item: item[0])
                for _, messages in task_outputs:
                    for kind, payload in messages:
                        if kind == "row":
                            samples.setdefault((payload["implementation"], payload["hitboxes"]), []).append(payload)
                        elif kind == "differential":
                            differential = payload
                        elif kind == "owned":
                            owned = payload
                        elif kind == "group":
                            group_test = payload
                        elif kind == "error":
                            errors.append(payload.get("message", "unknown error"))
            finally:
                ctx.kill_remaining()
                watcher.stop()
    finally:
        if os.name == "nt":
            _kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        try:
            os.remove(plugin_path)
        except OSError:
            pass

    # one row per (implementation, hitbox count) in deterministic order: lowest figure per metric
    rows: list[dict] = []
    ordered_keys = [(impl, hb) for impl in implementations for hb in hitbox_counts if (impl, hb) in samples]
    for key_pair in samples:
        if key_pair not in ordered_keys:
            ordered_keys.append(key_pair)

    for (implementation, hitboxes) in ordered_keys:
        seen = samples[(implementation, hitboxes)]
        row: dict = {"implementation": implementation, "hitboxes": hitboxes, "samples": len(seen)}
        for key, _ in METRICS:
            values = [sample[key] for sample in seen if isinstance(sample.get(key), (int, float))]
            if values:
                row[key] = min(values)
        if args.sheets:
            merged_cells: dict[str, dict[str, float | str]] = {}
            for case_key in ("rayHit", "rayMiss", "shapeHit", "shapeMiss"):
                merged_q: dict[str, float | str] = {}
                for q in args.sheet_queries:
                    qk = str(q)
                    q_vals = [
                        sample["cellsPct"][case_key][qk]
                        for sample in seen
                        if isinstance(sample.get("cellsPct"), dict)
                        and isinstance(sample["cellsPct"].get(case_key), dict)
                        and qk in sample["cellsPct"][case_key]
                    ]
                    nums = [v for v in q_vals if isinstance(v, (int, float))]
                    if nums:
                        merged_q[qk] = min(nums)
                    elif q_vals:
                        merged_q[qk] = q_vals[0]
                if merged_q:
                    merged_cells[case_key] = merged_q
            if merged_cells:
                row["cellsPct"] = merged_cells
        row["notes"] = sorted({note for sample in seen for note in sample.get("notes") or []})
        rows.append(row)

    now = datetime.datetime.now()
    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    branch = git("rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    result = {
        "meta": {
            "timestamp": now.isoformat(timespec="seconds"),
            "branch": branch,
            "commit": commit,
            "dirty": dirty,
            "label": args.label,
            "studio": os.path.basename(os.path.dirname(studio)),
            "isolated": not args.no_isolate,
            "repeats": max(1, args.repeats),
            "jobs": jobs,
            "windowMode": window_mode,
            "config": base_config,
        },
        "differential": differential,
        "owned": owned,
        "group": group_test,
        "rows": rows,
        "errors": errors,
    }

    rig_tag = f"_{args.rig}" if args.rig else ""
    name = f"{now:%Y%m%d-%H%M%S}_{branch.replace('/', '-')}_{commit}{rig_tag}{'_dirty' if dirty else ''}.json"
    path = os.path.join(RESULTS, name)

    if args.baseline:
        baseline_path = args.baseline if os.path.exists(args.baseline) else os.path.join(ROOT, args.baseline)
        with open(baseline_path, encoding="utf-8") as handle:
            baseline = json.load(handle)
    else:
        baseline = latest_result(exclude=path, target_config=base_config)

    summary_text = summarize(result, baseline)
    print()
    print(summary_text)

    if not args.no_save and rows:
        os.makedirs(RESULTS, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2)
        md_path = os.path.splitext(path)[0] + ".md"
        with open(md_path, "w", encoding="utf-8") as handle:
            handle.write("# " + summary_text + "\n")
        print(f"\nSaved {os.path.relpath(path, ROOT)} and {os.path.relpath(md_path, ROOT)}")

    if args.output and rows:
        out_dir = os.path.dirname(os.path.abspath(args.output))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2)

    if args.md and rows:
        md_dir = os.path.dirname(os.path.abspath(args.md))
        if md_dir:
            os.makedirs(md_dir, exist_ok=True)
        with open(args.md, "w", encoding="utf-8") as handle:
            handle.write("# " + summary_text + "\n")
        print(f"Saved Markdown to {args.md}")

    for message in errors:
        print(f"ERROR in Studio: {message}", file=sys.stderr)
    if errors or not rows:
        return 1
    if owned and owned["failures"]:
        print("FAILED: the owned-hitbox test failed; do not trust these numbers.", file=sys.stderr)
        return 2
    if group_test and group_test["failures"]:
        print("FAILED: the group-hitbox test failed; do not trust these numbers.", file=sys.stderr)
        return 2
    if differential and differential["mismatches"] > 0:
        print("FAILED: the differential gate found mismatches; do not trust these numbers.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BenchError as error:
        print(f"autobench: {error}", file=sys.stderr)
        sys.exit(1)
