#!/usr/bin/env python3
"""Runs the full Central benchmark suite and auto-generates a complete Markdown report.

    python bench/generate_report.py                         # full run -> bench/results/LATEST_BENCHMARKS.md (+ timestamped .md)
    python bench/generate_report.py --out BENCHMARKS.md     # also write to a custom Markdown file
    python bench/generate_report.py --repeats 3             # best of 3 Studio launches per suite
    python bench/generate_report.py --repeats 2 -j 2        # run repeats in parallel (faster, slight contention)
    python bench/generate_report.py --skip-sensitivity      # only Ungrouped + R6 + R15 sheets (faster)
    python bench/generate_report.py --from-dir <json_dir>   # render Markdown from an existing folder of suite JSONs

Suites executed (each in fresh off-screen Studio processes via bench/autobench.py):
  1. ungrouped_sheets      -- 0, 1, 10, 100, 400 hitboxes x 0..1000 queries (+ correctness gates)
  2. r6_sheets             -- 6, 30, 60, 150, 360, 400 hitboxes (1..60 R6 players) x 0..1000 queries
  3. r15_sheets            -- 15, 75, 150, 300, 375, 400 hitboxes (1..25 R15 players) x 0..1000 queries
  4. ungrouped_resting     -- 100, 400 hitboxes @ 0% moving
  5. ungrouped_half_moving -- 100, 400 hitboxes @ 50% moving
  6. ungrouped_params      -- 100, 400 hitboxes @ 100% moving + RaycastParams
  7. r15_resting           -- 10, 25 R15 players (150, 375 hitboxes) @ 0% moving
  8. r15_half_moving       -- 10, 25 R15 players (150, 375 hitboxes) @ 50% moving
  9. r15_params            -- 10, 25 R15 players (150, 375 hitboxes) @ 100% moving + RaycastParams
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTOBENCH = os.path.join(ROOT, "bench", "autobench.py")
RESULTS_DIR = os.path.join(ROOT, "bench", "results")
SETTINGS_LUAU = os.path.join(ROOT, "lib", "Settings.luau")

CASES = [
    ("rayHit", "Raycast (hit)"),
    ("rayMiss", "Raycast (miss)"),
    ("shapeHit", "SimpleShapecast (hit)"),
    ("shapeMiss", "SimpleShapecast (miss)"),
]

RIG_PARTS = {"r6": 6, "r15": 15}


def read_central_settings() -> dict[str, str]:
    info = {
        "stepHz": "60",
        "frameCap": "64",
        "padding": "1",
        "buckets": "4",
        "frameRange": "1",
        "preferNearest": "true",
    }
    if not os.path.isfile(SETTINGS_LUAU):
        return info
    try:
        with open(SETTINGS_LUAU, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return info

    patterns = {
        "stepHz": r"Enum\.StepFrequency\.Hz(\d+)",
        "frameCap": r"local\s+FRAME_CAP\s*=\s*(\d+)",
        "padding": r"AABB_PADDING\s*=\s*([0-9.eE+-]+)",
        "buckets": r"TEMPORAL_BUCKETS\s*=\s*(\d+)",
        "frameRange": r"local\s+RAYCAST_FRAME_RANGE\s*=\s*(\d+)",
        "preferNearest": r"PREFER_NEAREST_FRAME\s*=\s*(true|false)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text)
        if match:
            info[key] = match.group(1)
    return info


def fmt_us(val: float | None) -> str:
    return f"{val:.2f}" if isinstance(val, (int, float)) else "—"


def pct_delta(new: float | None, base: float | None) -> str:
    if not isinstance(new, (int, float)) or not isinstance(base, (int, float)) or base == 0:
        return "—"
    diff = (new - base) / base * 100.0
    return f"{diff:+.0f}%"


def nice_ceil(value: float, step: int = 50) -> int:
    if value <= 0:
        return step
    return int(math.ceil((value * 1.12) / step) * step)


def row_map(suite: dict | None, impl: str) -> dict[int, dict]:
    if not suite:
        return {}
    return {
        int(row["hitboxes"]): row
        for row in suite.get("rows", [])
        if row.get("implementation") == impl
    }


def format_hb_label(hb: int, rig: str | None) -> str:
    if rig and rig in RIG_PARTS:
        parts = RIG_PARTS[rig]
        if hb > 0 and hb % parts == 0:
            return f"`{hb}` (`{hb // parts}×{rig}`)"
        if hb > 0:
            rigs = math.ceil(hb / parts)
            return f"`{hb}` *({rigs} rigs)*"
    return f"`{hb}`"


def render_section_sheets(
    lines: list[str],
    suite: dict,
    impl: str,
    rig: str | None,
) -> None:
    rows = [r for r in suite.get("rows", []) if r.get("implementation") == impl]
    cfg = suite.get("meta", {}).get("config", {})
    queries = cfg.get("sheetQueryCounts") or [0, 1, 10, 100, 1000]
    parts_per_rig = RIG_PARTS.get(rig) if rig else None

    lines.append("### Per-Call Microseconds")
    lines.append("")
    if parts_per_rig:
        lines.append("| Hitboxes (Players) | `UpdateFrame` (µs) | `UpdateFrame` / Player | `UpdateFrame` / Part | Ray hit (µs) | Ray miss (µs) | Shape hit (µs) | Shape miss (µs) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    else:
        lines.append("| Hitboxes | `UpdateFrame` (µs) | `UpdateFrame` / Part | Ray hit (µs) | Ray miss (µs) | Shape hit (µs) | Shape miss (µs) |")
        lines.append("|---:|---:|---:|---:|---:|---:|---:|")

    for r in rows:
        hb = int(r["hitboxes"])
        upd = r.get("updateFrameUs")
        per_part = f"`{upd / hb:.2f} µs`" if isinstance(upd, (int, float)) and hb > 0 else "—"
        cells = [
            f"`{fmt_us(upd)}`",
            per_part,
            f"`{fmt_us(r.get('rayHitUs'))}`",
            f"`{fmt_us(r.get('rayMissUs'))}`",
            f"`{fmt_us(r.get('shapeHitUs'))}`",
            f"`{fmt_us(r.get('shapeMissUs'))}`",
        ]
        if parts_per_rig:
            per_plr = (
                f"`{upd / (hb // parts_per_rig):.2f} µs`"
                if isinstance(upd, (int, float)) and hb > 0 and hb % parts_per_rig == 0
                else "—"
            )
            cells.insert(1, per_plr)
        lines.append(f"| {format_hb_label(hb, rig)} | " + " | ".join(cells) + " |")

    if any(r.get("cellsPct") for r in rows):
        budget = cfg.get("stepBudgetUs", 16667)
        step_hz = round(1_000_000 / budget) if budget else 60
        lines.append("")
        lines.append(f"### Whole-Frame Cost Sheets (`%` of one {step_hz} Hz step = `{budget:,} µs`)")
        for case_key, case_title in CASES:
            lines.append("")
            lines.append(f"#### {case_title}")
            q_headers = " | ".join(f"`{q}`" for q in queries)
            align = "|---|" if parts_per_rig else "|---:|"
            lines.append(f"| Hitboxes \\ Queries | {q_headers} |")
            lines.append(align + "---:|" * len(queries))
            for r in rows:
                hb = int(r["hitboxes"])
                hb_col = f"`{hb}` (`{hb // parts_per_rig}×{rig}`)" if (parts_per_rig and hb > 0 and hb % parts_per_rig == 0) else f"`{hb}`"
                c_map = (r.get("cellsPct") or {}).get(case_key, {})
                q_vals = []
                for q in queries:
                    v = c_map.get(str(q))
                    q_vals.append(f"{v:.2f}%" if isinstance(v, (int, float)) else str(v or "—"))
                lines.append(f"| {hb_col} | " + " | ".join(q_vals) + " |")


def render_markdown(suites: dict[str, dict], settings: dict[str, str], impl: str) -> str:
    ungrouped = suites["ungrouped_sheets"]
    r6 = suites["r6_sheets"]
    r15 = suites["r15_sheets"]

    meta = ungrouped.get("meta", {})
    cfg = meta.get("config", {})
    branch = meta.get("branch", "unknown")
    commit = meta.get("commit", "unknown")
    dirty_note = " (uncommitted changes)" if meta.get("dirty") else ""
    studio_ver = meta.get("studio", "unknown")
    repeats = meta.get("repeats", 1)
    jobs = meta.get("jobs", 1)
    timestamp = meta.get("timestamp", datetime.datetime.now().isoformat(timespec="seconds"))
    budget_us = int(cfg.get("stepBudgetUs", 16667))
    warmup = cfg.get("warmupFrames", 171)
    batches = cfg.get("numBatches", 7)
    fpb = cfg.get("framesPerBatch", 20)

    lines: list[str] = []
    lines.append(f"# Central (`{impl}`) — Full Benchmark Sheets")
    lines.append("")
    lines.append(f"Generated on `{timestamp}` for branch `{branch}` @ `{commit}`{dirty_note}.")
    lines.append("")
    lines.append("> [!NOTE]")
    lines.append(
        f"> **Methodology**: Studio `{studio_ver}` (Edit Mode plugin thread, off-screen Win32 desktop), "
        f"`-j {jobs}`, **best of `{repeats}` isolated Studio launch(es) per suite**, `{warmup}` warmup frames, "
        f"median of `{batches}` batches × `{fpb}` timed frames per cell "
        f"(`FRAME_CAP = {settings['frameCap']}`, `AABB_PADDING = {settings['padding']}`, "
        f"`TEMPORAL_BUCKETS = {settings['buckets']}`, `frameRange = {settings['frameRange']}`, "
        f"`PREFER_NEAREST_FRAME = {settings['preferNearest']}`, {settings['stepHz']} Hz step budget = `{budget_us:,} µs`). "
        "Part/rig motion stays outside the timed region."
    )
    lines.append("")

    # Correctness gates
    diff = ungrouped.get("differential")
    owned = ungrouped.get("owned")
    group = ungrouped.get("group")
    all_notes = [
        f"{name}: {note}"
        for name, s in suites.items()
        for r in s.get("rows", [])
        for note in (r.get("notes") or [])
    ]

    lines.append("### Correctness Gate Summary")
    if diff:
        verdict = "PASS" if diff.get("mismatches", 0) == 0 else "FAIL"
        lines.append(
            f"- **Differential (`{impl}` vs `Ref`)**: **{verdict}** — "
            f"`{diff.get('mismatches', 0)}` mismatches in `{diff.get('queries', 0):,}` queries across `{diff.get('frames', 0):,}` frames"
        )
    if owned:
        o_fail = len(owned.get("failures") or [])
        verdict = "PASS" if o_fail == 0 else "FAIL"
        lines.append(f"- **Owned Hitboxes (newest-frame path)**: **{verdict}** — `{o_fail}` failures in `{owned.get('checks', 0)}` checks")
    if group:
        g_fail = len(group.get("failures") or [])
        verdict = "PASS" if g_fail == 0 else "FAIL"
        lines.append(f"- **Tagged-Model Groups**: **{verdict}** — `{g_fail}` failures in `{group.get('checks', 0)}` checks")
    lines.append(f"- **Hit/Miss Geometry Probes**: `{len(all_notes)}` anomalies across all `{len(suites)}` suites")
    for n in all_notes:
        lines.append(f"  - `{n}`")
    lines.append("")
    lines.append("---")
    lines.append("")

    # Overview @ 400 + 25 players
    u_map = row_map(ungrouped, impl)
    r6_map = row_map(r6, impl)
    r15_map = row_map(r15, impl)

    lines.append("## Overview: Layout Comparison at Scale (100% Moving)")
    lines.append("")

    u400 = u_map.get(400)
    r6_400 = r6_map.get(400)
    r15_400 = r15_map.get(400)
    if u400 and r6_400 and r15_400:
        vals = [
            float(u400.get("updateFrameUs") or 0),
            float(r6_400.get("updateFrameUs") or 0),
            float(r15_400.get("updateFrameUs") or 0),
        ]
        y_top = nice_ceil(max(vals), 50)
        lines.append("```mermaid")
        lines.append("xychart-beta")
        lines.append('    title "UpdateFrame Cost at 400 Hitboxes (microseconds, lower is better)"')
        lines.append('    x-axis ["Ungrouped (400 leaves)", "R6 Rigs (67 leaves)", "R15 Rigs (27 leaves)"]')
        lines.append(f'    y-axis "Microseconds per {settings["stepHz"]} Hz frame" 0 --> {y_top}')
        lines.append(f"    bar [{vals[0]:.2f}, {vals[1]:.2f}, {vals[2]:.2f}]")
        lines.append("```")
        lines.append("")

    lines.append(f"| Layout | Hitboxes | Tree Leaves | `UpdateFrame` | Share of {settings['stepHz']} Hz Step | Ray hit | Ray miss | Shape hit | Shape miss |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")

    base_upd = u400.get("updateFrameUs") if u400 else None
    base_ray = u400.get("rayHitUs") if u400 else None

    overview_entries = [
        ("Ungrouped", 400, 400, u400, None),
        ("R6 Rigs", 400, math.ceil(400 / 6), r6_400, None),
        ("R15 Rigs", 400, math.ceil(400 / 15), r15_400, None),
        ("25× R6 Players", 150, 25, r6_map.get(150), 25),
        ("25× R15 Players", 375, 25, r15_map.get(375), 25),
    ]
    for label, hb, leaves, row, plr_count in overview_entries:
        if not row:
            continue
        upd = row.get("updateFrameUs")
        step_pct = f"`{upd / budget_us * 100:.2f}%`" if isinstance(upd, (int, float)) else "—"
        if plr_count and isinstance(upd, (int, float)):
            upd_cell = f"**`{upd:.2f} µs`** (`{upd / plr_count:.2f} µs/plr`)"
            ray_cell = f"`{fmt_us(row.get('rayHitUs'))} µs`"
        elif hb == 400 and label != "Ungrouped":
            upd_cell = f"**`{fmt_us(upd)} µs`** (`{pct_delta(upd, base_upd)}`)"
            ray_cell = f"**`{fmt_us(row.get('rayHitUs'))} µs`** (`{pct_delta(row.get('rayHitUs'), base_ray)}`)"
        else:
            upd_cell = f"`{fmt_us(upd)} µs`"
            ray_cell = f"`{fmt_us(row.get('rayHitUs'))} µs`"

        lines.append(
            f"| **{label}** | `{hb}` | `{leaves}` | {upd_cell} | {step_pct} | "
            f"{ray_cell} | `{fmt_us(row.get('rayMissUs'))} µs` | "
            f"`{fmt_us(row.get('shapeHitUs'))} µs` | `{fmt_us(row.get('shapeMissUs'))} µs` |"
        )

    if u400 and r6_400 and r15_400:
        upd_r6_d = pct_delta(r6_400.get("updateFrameUs"), base_upd)
        upd_r15_d = pct_delta(r15_400.get("updateFrameUs"), base_upd)
        ray_r6_d = pct_delta(r6_400.get("rayHitUs"), base_ray)
        ray_r15_d = pct_delta(r15_400.get("rayHitUs"), base_ray)
        lines.append("")
        lines.append("> [!TIP]")
        lines.append(
            f"> At `400` hitboxes, grouping character `Model`s changes `UpdateFrame` by **{upd_r6_d}** (R6) to **{upd_r15_d}** (R15) "
            f"and `Raycast (hit)` by **{ray_r15_d}** to **{ray_r6_d}** because the temporal tree maintains and traverses one leaf per character "
            "instead of 6–15 overlapping limb leaves. `SimpleShapecast (hit)` is higher on vertical character rigs because a `2×2×2` box "
            "sweeping up a character's column enters the group AABB and evaluates GJK across multiple vertically stacked limbs to find the closest hit."
        )

    lines.append("")
    lines.append("---")
    lines.append("")

    # Sections 1..3
    lines.append("## 1. Ungrouped Parts (`--hitboxes 0,1,10,100,400`, 100% Moving)")
    lines.append("")
    render_section_sheets(lines, ungrouped, impl, rig=None)
    lines.append("")
    lines.append("---")
    lines.append("")

    lines.append("## 2. Articulated R6 Character Rigs (`--rig r6`, 6 Parts/Character, 100% Moving)")
    lines.append("")
    render_section_sheets(lines, r6, impl, rig="r6")
    lines.append("")
    lines.append("---")
    lines.append("")

    lines.append("## 3. Articulated R15 Character Rigs (`--rig r15`, 15 Parts/Character, 100% Moving)")
    lines.append("")
    render_section_sheets(lines, r15, impl, rig="r15")

    # Section 4: Sensitivity (optional)
    u_rest = row_map(suites.get("ungrouped_resting"), impl)
    u_half = row_map(suites.get("ungrouped_half_moving"), impl)
    u_params = row_map(suites.get("ungrouped_params"), impl)
    r15_rest = row_map(suites.get("r15_resting"), impl)
    r15_half = row_map(suites.get("r15_half_moving"), impl)
    r15_params = row_map(suites.get("r15_params"), impl)

    if u_rest or r15_rest or u_params or r15_params:
        lines.append("")
        lines.append("---")
        lines.append("")
        lines.append("## 4. Workload Sensitivity: Motion Fraction & `RaycastParams` Filtering")
        lines.append("")

        if u_rest and u_half and r15_rest and r15_half and 400 in u_map and 375 in r15_map:
            lines.append("### A. Motion Fraction (`--moving 0.0` vs `0.5` vs `1.0`)")
            lines.append("")
            u_series = [
                float(u_rest.get(400, {}).get("updateFrameUs") or 0),
                float(u_half.get(400, {}).get("updateFrameUs") or 0),
                float(u_map[400].get("updateFrameUs") or 0),
            ]
            r_series = [
                float(r15_rest.get(375, {}).get("updateFrameUs") or 0),
                float(r15_half.get(375, {}).get("updateFrameUs") or 0),
                float(r15_map[375].get("updateFrameUs") or 0),
            ]
            chart_top = nice_ceil(max(u_series + r_series), 50)
            lines.append("```mermaid")
            lines.append("xychart-beta")
            lines.append('    title "UpdateFrame vs Moving Share (400 Ungrouped vs 25x R15 = 375)"')
            lines.append('    x-axis ["0% Moving (Resting)", "50% Moving", "100% Moving"]')
            lines.append(f'    y-axis "UpdateFrame (microseconds)" 0 --> {chart_top}')
            lines.append(f"    line [{u_series[0]:.2f}, {u_series[1]:.2f}, {u_series[2]:.2f}]")
            lines.append(f"    line [{r_series[0]:.2f}, {r_series[1]:.2f}, {r_series[2]:.2f}]")
            lines.append("```")
            lines.append("")

            lines.append("| Workload | Hitboxes | `UpdateFrame` (µs) | vs 100% Moving | Ray hit (µs) | Ray miss (µs) | Shape hit (µs) | Shape miss (µs) |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")

            motion_rows = [
                ("Ungrouped — 0% Moving", 100, u_rest.get(100), u_map.get(100)),
                ("Ungrouped — 50% Moving", 100, u_half.get(100), u_map.get(100)),
                ("Ungrouped — 100% Moving", 100, u_map.get(100), None),
                ("Ungrouped — 0% Moving", 400, u_rest.get(400), u_map.get(400)),
                ("Ungrouped — 50% Moving", 400, u_half.get(400), u_map.get(400)),
                ("Ungrouped — 100% Moving", 400, u_map.get(400), None),
                ("R15 (`10×r15`) — 0% Moving", 150, r15_rest.get(150), r15_map.get(150)),
                ("R15 (`10×r15`) — 50% Moving", 150, r15_half.get(150), r15_map.get(150)),
                ("R15 (`10×r15`) — 100% Moving", 150, r15_map.get(150), None),
                ("R15 (`25×r15`) — 0% Moving", 375, r15_rest.get(375), r15_map.get(375)),
                ("R15 (`25×r15`) — 50% Moving", 375, r15_half.get(375), r15_map.get(375)),
                ("R15 (`25×r15`) — 100% Moving", 375, r15_map.get(375), None),
            ]
            for label, hb, row, base_row in motion_rows:
                if not row:
                    continue
                upd = row.get("updateFrameUs")
                vs_col = "*baseline*" if base_row is None else f"`{pct_delta(upd, base_row.get('updateFrameUs'))}`"
                lines.append(
                    f"| **{label}** | `{hb}` | `{fmt_us(upd)}` | {vs_col} | "
                    f"`{fmt_us(row.get('rayHitUs'))}` | `{fmt_us(row.get('rayMissUs'))}` | "
                    f"`{fmt_us(row.get('shapeHitUs'))}` | `{fmt_us(row.get('shapeMissUs'))}` |"
                )
            lines.append("")

        if u_params or r15_params:
            lines.append("### B. `RaycastParams` Filtering (`--params`: `ExcludeInstances` + `CollisionGroup`, 100% Moving)")
            lines.append("")
            lines.append("| Workload | Hitboxes | `UpdateFrame` (µs) | Ray hit (µs) | vs No Params | Ray miss (µs) | Shape hit (µs) | Shape miss (µs) |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")

            param_rows = [
                ("Ungrouped + `--params`", 100, u_params.get(100), u_map.get(100)),
                ("Ungrouped + `--params`", 400, u_params.get(400), u_map.get(400)),
                ("R15 (`10×r15`) + `--params`", 150, r15_params.get(150), r15_map.get(150)),
                ("R15 (`25×r15`) + `--params`", 375, r15_params.get(375), r15_map.get(375)),
            ]
            for label, hb, row, base_row in param_rows:
                if not row:
                    continue
                ray = row.get("rayHitUs")
                base_r = base_row.get("rayHitUs") if base_row else None
                if isinstance(ray, (int, float)) and isinstance(base_r, (int, float)):
                    diff_us = ray - base_r
                    vs_col = f"`{diff_us:+.2f} µs` (`{pct_delta(ray, base_r)}`)"
                else:
                    vs_col = "—"
                lines.append(
                    f"| **{label}** | `{hb}` | `{fmt_us(row.get('updateFrameUs'))}` | "
                    f"`{fmt_us(ray)}` | {vs_col} | `{fmt_us(row.get('rayMissUs'))}` | "
                    f"`{fmt_us(row.get('shapeHitUs'))}` | `{fmt_us(row.get('shapeMissUs'))}` |"
                )

    lines.append("")
    return "\n".join(lines)


def run_suite(
    name: str,
    out_dir: str,
    autobench_args: list[str],
    timeout: float,
    window_mode: str,
    save_in_results: bool,
) -> dict:
    out_json = os.path.join(out_dir, f"{name}.json")
    cmd = [
        sys.executable,
        AUTOBENCH,
        *autobench_args,
        "--timeout",
        str(timeout),
        "--window-mode",
        window_mode,
        "--output",
        out_json,
    ]
    if not save_in_results:
        cmd.append("--no-save")

    print(f"\n=== [{name}] {' '.join(autobench_args)} ===", flush=True)
    t0 = time.perf_counter()
    res = subprocess.run(cmd, cwd=ROOT, text=True)
    elapsed = time.perf_counter() - t0
    print(f"--- [{name}] finished in {elapsed:.1f}s (exit={res.returncode}) ---", flush=True)
    if res.returncode != 0:
        raise RuntimeError(f"suite {name!r} failed with exit code {res.returncode}")

    with open(out_json, encoding="utf-8") as handle:
        return json.load(handle)


def load_suites_from_dir(directory: str) -> dict[str, dict]:
    suites: dict[str, dict] = {}
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".json"):
            continue
        stem = os.path.splitext(entry)[0]
        with open(os.path.join(directory, entry), encoding="utf-8") as handle:
            suites[stem] = json.load(handle)
    required = ("ungrouped_sheets", "r6_sheets", "r15_sheets")
    missing = [k for k in required if k not in suites]
    if missing:
        raise RuntimeError(f"--from-dir {directory} is missing required suite JSON(s): {', '.join(missing)}")
    return suites


def main() -> int:
    parser = argparse.ArgumentParser(description="Runs Central's full benchmark suite and generates a Markdown report.")
    parser.add_argument("--impl", default="Current", help="implementation from bench/Implementations.luau (default: Current)")
    parser.add_argument("--repeats", default=2, type=int, help="Studio launches per suite, keeping min per cell (default: 2)")
    parser.add_argument("-j", "--jobs", default=1, type=int, help="parallel Studio processes per suite when repeats > 1 (default: 1)")
    parser.add_argument("--skip-sensitivity", action="store_true", help="skip the resting/half-moving/RaycastParams sensitivity suites")
    parser.add_argument("--no-differential", action="store_true", help="skip the differential/owned/group correctness gates on suite 1")
    parser.add_argument("--timeout", default=120, type=float, help="seconds to wait per Studio launch (default: 120)")
    parser.add_argument(
        "--window-mode",
        default="desktop",
        choices=["desktop", "cloak", "minimized", "visible"],
        help="how Studio windows are hidden (default: desktop)",
    )
    parser.add_argument("--show-studio", action="store_true", help="alias for --window-mode visible")
    parser.add_argument("--out", help="optional extra path to write the generated Markdown report to (e.g. BENCHMARKS.md)")
    parser.add_argument("--no-save", action="store_true", help="do not save individual suite JSONs into bench/results/")
    parser.add_argument("--from-dir", help="skip running Studio and render the report from an existing folder of suite JSONs")
    args = parser.parse_args()

    window_mode = "visible" if args.show_studio else args.window_mode
    repeats = str(max(1, args.repeats))
    jobs = str(max(1, args.jobs))
    impl = args.impl.strip()

    if args.from_dir:
        suites = load_suites_from_dir(args.from_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="central_report_") as tmp_dir:
            gate_flags = ["--no-differential"] if args.no_differential else []
            common = ["--impl", impl, "--repeats", repeats, "-j", jobs]

            suites = {}
            suites["ungrouped_sheets"] = run_suite(
                "ungrouped_sheets",
                tmp_dir,
                [*common, "--hitboxes", "0,1,10,100,400", "--sheets", *gate_flags, "--label", f"{impl} full sheet: ungrouped (100% moving)"],
                args.timeout,
                window_mode,
                save_in_results=not args.no_save,
            )
            suites["r6_sheets"] = run_suite(
                "r6_sheets",
                tmp_dir,
                [*common, "--rig", "r6", "--hitboxes", "6,30,60,150,360,400", "--sheets", "--no-differential", "--label", f"{impl} full sheet: R6 rigs (100% moving)"],
                args.timeout,
                window_mode,
                save_in_results=not args.no_save,
            )
            suites["r15_sheets"] = run_suite(
                "r15_sheets",
                tmp_dir,
                [*common, "--rig", "r15", "--hitboxes", "15,75,150,300,375,400", "--sheets", "--no-differential", "--label", f"{impl} full sheet: R15 rigs (100% moving)"],
                args.timeout,
                window_mode,
                save_in_results=not args.no_save,
            )

            if not args.skip_sensitivity:
                suites["ungrouped_resting"] = run_suite(
                    "ungrouped_resting",
                    tmp_dir,
                    [*common, "--hitboxes", "100,400", "--moving", "0.0", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )
                suites["ungrouped_half_moving"] = run_suite(
                    "ungrouped_half_moving",
                    tmp_dir,
                    [*common, "--hitboxes", "100,400", "--moving", "0.5", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )
                suites["ungrouped_params"] = run_suite(
                    "ungrouped_params",
                    tmp_dir,
                    [*common, "--hitboxes", "100,400", "--params", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )
                suites["r15_resting"] = run_suite(
                    "r15_resting",
                    tmp_dir,
                    [*common, "--rig", "r15", "--players", "10,25", "--moving", "0.0", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )
                suites["r15_half_moving"] = run_suite(
                    "r15_half_moving",
                    tmp_dir,
                    [*common, "--rig", "r15", "--players", "10,25", "--moving", "0.5", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )
                suites["r15_params"] = run_suite(
                    "r15_params",
                    tmp_dir,
                    [*common, "--rig", "r15", "--players", "10,25", "--params", "--no-differential"],
                    args.timeout,
                    window_mode,
                    save_in_results=False,
                )

    settings = read_central_settings()
    markdown = render_markdown(suites, settings, impl)

    meta = suites["ungrouped_sheets"].get("meta", {})
    branch = str(meta.get("branch", "unknown")).replace("/", "-")
    commit = meta.get("commit", "unknown")
    dirty_suffix = "_dirty" if meta.get("dirty") else ""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

    written_paths: list[str] = []
    if not args.no_save:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        archive_md = os.path.join(RESULTS_DIR, f"{stamp}_{branch}_{commit}_report{dirty_suffix}.md")
        latest_md = os.path.join(RESULTS_DIR, "LATEST_BENCHMARKS.md")
        for target in (archive_md, latest_md):
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(markdown)
            written_paths.append(target)

    if args.out:
        out_abs = os.path.abspath(args.out)
        out_parent = os.path.dirname(out_abs)
        if out_parent:
            os.makedirs(out_parent, exist_ok=True)
        with open(out_abs, "w", encoding="utf-8") as handle:
            handle.write(markdown)
        written_paths.append(out_abs)

    for p in written_paths:
        print(f"Generated Markdown report: {p}", flush=True)

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"generate_report: {exc}", file=sys.stderr)
        sys.exit(1)
