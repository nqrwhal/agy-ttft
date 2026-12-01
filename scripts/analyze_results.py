#!/usr/bin/env python3
"""Analyze Antigravity Google Model Speed Benchmark JSONL results.

Consumes the shared ACP benchmark JSONL schema, computes per-(model_id, phase)
summary statistics (median, min, max, mean, variance flags, P2 accuracy, drift
check, and data-quality tallies), and outputs:
  - summary.json
  - summary.csv
  - report.md
  - charts/decode_tok_s.png
  - charts/ttft_comparison.png
  - charts/reasoning_scaling.png

Designed to run 100% sandboxed with zero network access using Python stdlib +
rsvg-convert (SVG -> high-DPI PNG), gracefully handling both partial pilot runs
and the full 20-model matrix.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RESULTS_DIR = REPO_ROOT / "results"

# Canonical ordering and display metadata for base Google models & orchestrators.
BASE_FAMILIES: List[Tuple[str, str, str, List[str]]] = [
    ("gemini-3.8-flash", "Gemini 3.8 Flash", "3.8 Flash", ["low", "medium", "high"]),
    ("gemini-4-argon", "Gemini 4 Argon", "4 Argon", ["low", "medium", "high"]),
    ("gemini-4-carbon", "Gemini 4 Carbon", "4 Carbon", ["low", "medium", "high"]),
    ("gemini-4-hydrogen", "Gemini 4 Hydrogen", "4 Hydrogen", ["low", "medium", "high", "xhigh"]),
    ("gemini-4-neon", "Gemini 4 Neon", "4 Neon", ["low", "medium", "high", "xhigh"]),
]

FAMILY_META: Dict[str, Tuple[int, str, str]] = {
    key: (idx, full_name, short_name)
    for idx, (key, full_name, short_name, _) in enumerate(BASE_FAMILIES)
}

ORCHESTRATOR_META: Dict[str, Tuple[int, str, str]] = {
    "gemini-pro-orchestrator": (0, "Orchestrator (Carbon)", "Orch (Carbon)"),
    "gemini-pro-orchestrator-argon": (1, "Orchestrator (Argon)", "Orch (Argon)"),
    "gemini-pro-orchestrator-neon": (2, "Orchestrator (Neon)", "Orch (Neon)"),
}

EFFORT_ORDER = ["low", "medium", "high", "xhigh"]
EFFORT_RANK = {e: i for i, e in enumerate(EFFORT_ORDER)}
EFFORT_LABELS = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "default": "Default",
    "orchestrator": "Orchestrator",
    "n/a": "—",
}

PHASE_ORDER = ["W0_cold", "W0_cached", "P1_decode", "P2_reasoning", "drift_end"]
PHASE_RANK = {p: i for i, p in enumerate(PHASE_ORDER)}

DECODE_VARIANCE_RATIO_THRESHOLD = 1.35
TTFT_VARIANCE_RATIO_THRESHOLD = 2.00

NUMERIC_METRICS = [
    "visible_decode_tok_s",
    "visible_decode_adj_tok_s",
    "visible_decode_end_tok_s",
    "e2e_visible_tok_s",
    "e2e_total_tok_s",
    "t_first_vis_s",
    "t_first_thought_summary_s",
    "t_last_thought_summary_s",
    "t_last_vis_s",
    "t_usage_update_s",
    "t_end_turn_s",
    "input_tokens",
    "cached_read_tokens",
    "cached_write_tokens",
    "output_tokens",
    "thought_tokens",
    "visible_tokens",
    "total_tokens",
    "cache_hit_ratio",
    "vis_chunk_count",
    "thought_chunk_count",
    "first_vis_chunk_chars",
    "total_vis_chars",
    "total_thought_summary_chars",
]

# Colorblind-friendly palette
EFFORT_COLORS = {
    "low": "#2563eb",          # Royal Blue
    "medium": "#0d9488",       # Teal
    "high": "#d97706",         # Warm Amber
    "xhigh": "#dc2626",        # Crimson
    "orchestrator": "#7c3aed", # Violet
    "default": "#7c3aed",
}

FAMILY_COLORS = {
    "gemini-3.8-flash": "#2563eb",
    "gemini-4-argon": "#0d9488",
    "gemini-4-carbon": "#7c3aed",
    "gemini-4-hydrogen": "#ea580c",
    "gemini-4-neon": "#dc2626",
}

FAMILY_MARKERS = {
    "gemini-3.8-flash": "circle",
    "gemini-4-argon": "square",
    "gemini-4-carbon": "diamond",
    "gemini-4-hydrogen": "triangle_up",
    "gemini-4-neon": "triangle_down",
}


# ---------------------------------------------------------------------------
# Helpers: parsing, classification, statistics, formatting
# ---------------------------------------------------------------------------

def to_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def to_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def classify_model(
    model_id: str, raw_family: Optional[str] = None, raw_effort: Optional[str] = None
) -> Dict[str, Any]:
    """Return canonical display/sorting metadata for a model_id."""
    mid = (model_id or "").strip()
    if mid in ORCHESTRATOR_META or "orchestrator" in mid.lower() or (raw_family or "").lower() == "orchestrator":
        idx, full_name, short_name = ORCHESTRATOR_META.get(mid, (99, mid, mid))
        return {
            "model_id": mid,
            "is_orchestrator": True,
            "family_key": "orchestrator",
            "family_label": full_name,
            "family_short": short_name,
            "effort_key": "orchestrator",
            "effort_label": "Default",
            "display_name": full_name,
            "short_display": short_name,
            "sort_key": (1, idx, 0, mid),
        }

    # Try matching known base families from model_id prefix
    matched_family = None
    inferred_effort = None
    for fam_key, _, _, _ in BASE_FAMILIES:
        prefix = fam_key + "-"
        if mid.startswith(prefix):
            matched_family = fam_key
            inferred_effort = mid[len(prefix):].lower()
            break

    fam_key = matched_family or (raw_family or mid).strip().lower()
    eff_key = (raw_effort or inferred_effort or "default").strip().lower()
    if eff_key in ("", "none", "null"):
        eff_key = inferred_effort or "default"

    if fam_key in FAMILY_META:
        fam_idx, fam_label, fam_short = FAMILY_META[fam_key]
    else:
        fam_idx, fam_label, fam_short = (50, fam_key, fam_key)

    eff_label = EFFORT_LABELS.get(eff_key, eff_key.capitalize())
    eff_rank = EFFORT_RANK.get(eff_key, 99)
    return {
        "model_id": mid,
        "is_orchestrator": False,
        "family_key": fam_key,
        "family_label": fam_label,
        "family_short": fam_short,
        "effort_key": eff_key,
        "effort_label": eff_label,
        "display_name": f"{fam_label} ({eff_label})",
        "short_display": f"{fam_short} ({eff_label})",
        "sort_key": (0, fam_idx, eff_rank, mid),
    }


def agg_stats(values: Sequence[Optional[float]]) -> Dict[str, Optional[float]]:
    clean = [v for v in values if v is not None]
    if not clean:
        return {"median": None, "min": None, "max": None, "mean": None, "n": 0}
    return {
        "median": float(statistics.median(clean)),
        "min": float(min(clean)),
        "max": float(max(clean)),
        "mean": float(statistics.mean(clean)),
        "n": len(clean),
    }


def fmt_num(val: Optional[float], decimals: int = 1, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:.{decimals}f}{suffix}"


def fmt_int(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{int(round(val)):,}"


def fmt_med_range(
    stat: Optional[Dict[str, Optional[float]]],
    decimals: int = 1,
    flag: bool = False,
) -> str:
    if not stat or stat.get("median") is None:
        return "—"
    med = stat["median"]
    mn = stat["min"]
    mx = stat["max"]
    n = stat.get("n", 0) or 0
    mark = " ⚠" if flag else ""
    if n >= 2 and mn is not None and mx is not None:
        return f"**{med:.{decimals}f}** ({mn:.{decimals}f}–{mx:.{decimals}f}){mark}"
    return f"**{med:.{decimals}f}**{mark}"


def parse_iso_utc(ts: Optional[str]) -> Optional[dt.datetime]:
    if not ts:
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Core Aggregation
# ---------------------------------------------------------------------------

def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSON on line {lineno} of {path}: {exc}") from exc
            if isinstance(obj, dict):
                records.append(obj)
    return records


def summarize_records(records: List[Dict[str, Any]], input_path: Path) -> Dict[str, Any]:
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    model_meta_map: Dict[str, Dict[str, Any]] = {}
    timestamps: List[dt.datetime] = []

    for rec in records:
        mid = str(rec.get("model_id") or "unknown")
        phase = str(rec.get("phase") or "unknown")
        grouped[(mid, phase)].append(rec)
        if mid not in model_meta_map:
            model_meta_map[mid] = classify_model(mid, rec.get("family"), rec.get("effort"))
        ts = parse_iso_utc(rec.get("timestamp_utc"))
        if ts is not None:
            timestamps.append(ts)

    groups_list: List[Dict[str, Any]] = []
    groups_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def group_sort_key(item: Tuple[str, str]) -> Tuple:
        mid, phase = item
        meta = model_meta_map[mid]
        return (meta["sort_key"], PHASE_RANK.get(phase, 99), phase)

    for mid, phase in sorted(grouped.keys(), key=group_sort_key):
        rows = grouped[(mid, phase)]
        meta = model_meta_map[mid]
        valid_rows = [r for r in rows if r.get("valid") is True]
        invalid_rows = [r for r in rows if r.get("valid") is not True]
        n_retries = sum(1 for r in rows if (to_int(r.get("retry_idx")) or 0) > 0)
        tool_calls_rejected = sum(
            1
            for r in rows
            if (to_int(r.get("tool_calls_attempted")) or 0) > 0
            or r.get("invalid_reason") == "tool_call_attempted"
        )
        invalid_reasons = dict(
            Counter(
                str(r.get("invalid_reason") or r.get("error") or "unknown")
                for r in invalid_rows
            )
        )

        metrics: Dict[str, Dict[str, Optional[float]]] = {}
        for field in NUMERIC_METRICS:
            vals = [to_float(r.get(field)) for r in valid_rows]
            metrics[field] = agg_stats(vals)

        # Derived per-trial ratios on valid rows
        thinking_shares: List[Optional[float]] = []
        itl_vis_ms_vals: List[Optional[float]] = []
        for r in valid_rows:
            out_tok = to_float(r.get("output_tokens"))
            th_tok = to_float(r.get("thought_tokens"))
            if out_tok is not None and out_tok > 0 and th_tok is not None:
                thinking_shares.append(th_tok / out_tok)
            dec = to_float(r.get("visible_decode_tok_s"))
            if dec is not None and dec > 0:
                itl_vis_ms_vals.append(1000.0 / dec)
        metrics["thinking_share"] = agg_stats(thinking_shares)
        metrics["itl_vis_ms"] = agg_stats(itl_vis_ms_vals)

        # Variance flags (per #7: >1.35 on visible_decode_tok_s or >2.0 on t_first_vis_s)
        dec_stat = metrics["visible_decode_tok_s"]
        ttft_stat = metrics["t_first_vis_s"]

        decode_ratio = None
        flag_decode = False
        if (dec_stat["n"] or 0) >= 2 and dec_stat["min"] and dec_stat["min"] > 0 and dec_stat["max"] is not None:
            decode_ratio = dec_stat["max"] / dec_stat["min"]
            flag_decode = decode_ratio > DECODE_VARIANCE_RATIO_THRESHOLD

        ttft_ratio = None
        flag_ttft = False
        if (ttft_stat["n"] or 0) >= 2 and ttft_stat["min"] and ttft_stat["min"] > 0 and ttft_stat["max"] is not None:
            ttft_ratio = ttft_stat["max"] / ttft_stat["min"]
            flag_ttft = ttft_ratio > TTFT_VARIANCE_RATIO_THRESHOLD

        variance_flag = "⚠" if (flag_decode or flag_ttft) else ""

        # P2_reasoning grading stats
        p2_stats = None
        if phase == "P2_reasoning":
            graded = [r for r in valid_rows if isinstance(r.get("p2_correct_both"), bool)]
            c8 = sum(1 for r in graded if r.get("p2_correct_8gb") is True)
            c10 = sum(1 for r in graded if r.get("p2_correct_10gb") is True)
            cb = sum(1 for r in graded if r.get("p2_correct_both") is True)
            n_g = len(graded)
            p2_stats = {
                "n_graded": n_g,
                "correct_8gb": c8,
                "correct_10gb": c10,
                "correct_both": cb,
                "accuracy_both_pct": (100.0 * cb / n_g) if n_g > 0 else None,
            }

        entry = {
            "model_id": mid,
            "display_name": meta["display_name"],
            "short_display": meta["short_display"],
            "family": meta["family_key"],
            "family_label": meta["family_label"],
            "family_short": meta["family_short"],
            "effort": meta["effort_key"],
            "effort_label": meta["effort_label"],
            "is_orchestrator": meta["is_orchestrator"],
            "phase": phase,
            "n_total": len(rows),
            "n_valid": len(valid_rows),
            "n_invalid": len(invalid_rows),
            "n_retries": n_retries,
            "tool_calls_rejected": tool_calls_rejected,
            "invalid_reasons": invalid_reasons,
            "decode_max_min_ratio": round(decode_ratio, 4) if decode_ratio is not None else None,
            "ttft_max_min_ratio": round(ttft_ratio, 4) if ttft_ratio is not None else None,
            "flag_decode_variance": flag_decode,
            "flag_ttft_variance": flag_ttft,
            "variance_flag": variance_flag,
            "metrics": metrics,
            "p2_grading": p2_stats,
        }
        groups_list.append(entry)
        groups_by_key[(mid, phase)] = entry

    # Drift check comparisons
    drift_checks: List[Dict[str, Any]] = []
    for (mid, phase), end_entry in groups_by_key.items():
        if phase != "drift_end":
            continue
        start_entry = groups_by_key.get((mid, "P1_decode"))
        comp: Dict[str, Any] = {
            "model_id": mid,
            "display_name": end_entry["display_name"],
            "start_n_valid": start_entry["n_valid"] if start_entry else 0,
            "end_n_valid": end_entry["n_valid"],
            "comparisons": {},
        }
        for metric_name in ("visible_decode_tok_s", "t_first_vis_s", "t_end_turn_s"):
            s_val = start_entry["metrics"][metric_name]["median"] if start_entry else None
            e_val = end_entry["metrics"][metric_name]["median"]
            pct = ((e_val - s_val) / s_val * 100.0) if (s_val and e_val is not None) else None
            comp["comparisons"][metric_name] = {
                "start_median": s_val,
                "end_median": e_val,
                "delta_pct": round(pct, 2) if pct is not None else None,
            }
        drift_checks.append(comp)

    # Time span
    time_span: Dict[str, Any] = {"start_utc": None, "end_utc": None, "elapsed_minutes": None}
    if timestamps:
        t0, t1 = min(timestamps), max(timestamps)
        time_span = {
            "start_utc": t0.isoformat().replace("+00:00", "Z"),
            "end_utc": t1.isoformat().replace("+00:00", "Z"),
            "elapsed_minutes": round((t1 - t0).total_seconds() / 60.0, 2),
        }

    # Phase quality breakdown
    phase_quality: List[Dict[str, Any]] = []
    by_phase: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_phase[str(r.get("phase") or "unknown")].append(r)
    for ph in sorted(by_phase.keys(), key=lambda p: (PHASE_RANK.get(p, 99), p)):
        prows = by_phase[ph]
        phase_quality.append(
            {
                "phase": ph,
                "n_total": len(prows),
                "n_valid": sum(1 for r in prows if r.get("valid") is True),
                "n_invalid": sum(1 for r in prows if r.get("valid") is not True),
                "n_retries": sum(1 for r in prows if (to_int(r.get("retry_idx")) or 0) > 0),
                "tool_calls_rejected": sum(
                    1
                    for r in prows
                    if (to_int(r.get("tool_calls_attempted")) or 0) > 0
                    or r.get("invalid_reason") == "tool_call_attempted"
                ),
            }
        )

    invalid_records_detail = [
        {
            "run_id": r.get("run_id"),
            "model_id": r.get("model_id"),
            "phase": r.get("phase"),
            "trial_idx": r.get("trial_idx"),
            "retry_idx": r.get("retry_idx"),
            "tool_calls_attempted": r.get("tool_calls_attempted"),
            "invalid_reason": r.get("invalid_reason"),
            "error": r.get("error"),
            "visible_tokens": r.get("visible_tokens"),
            "stop_reason": r.get("stop_reason"),
        }
        for r in records
        if r.get("valid") is not True
    ]

    ordered_models = sorted(model_meta_map.values(), key=lambda m: m["sort_key"])

    try:
        display_input_path = input_path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        display_input_path = input_path.name

    return {
        "schema_version": "1.0",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "input_path": display_input_path,
        "total_rows": len(records),
        "valid_rows": sum(1 for r in records if r.get("valid") is True),
        "invalid_rows": sum(1 for r in records if r.get("valid") is not True),
        "retried_rows": sum(1 for r in records if (to_int(r.get("retry_idx")) or 0) > 0),
        "tool_calls_rejected": sum(
            1
            for r in records
            if (to_int(r.get("tool_calls_attempted")) or 0) > 0
            or r.get("invalid_reason") == "tool_call_attempted"
        ),
        "time_span": time_span,
        "models_present": [m["model_id"] for m in ordered_models],
        "base_models_present": [m["model_id"] for m in ordered_models if not m["is_orchestrator"]],
        "orchestrators_present": [m["model_id"] for m in ordered_models if m["is_orchestrator"]],
        "phases_present": [pq["phase"] for pq in phase_quality],
        "phase_quality": phase_quality,
        "invalid_records": invalid_records_detail,
        "drift_checks": drift_checks,
        "groups": groups_list,
    }


# ---------------------------------------------------------------------------
# CSV Writer
# ---------------------------------------------------------------------------

CSV_METRICS = [
    "visible_decode_tok_s",
    "visible_decode_adj_tok_s",
    "visible_decode_end_tok_s",
    "e2e_visible_tok_s",
    "e2e_total_tok_s",
    "t_first_vis_s",
    "t_first_thought_summary_s",
    "t_end_turn_s",
    "input_tokens",
    "cached_read_tokens",
    "cache_hit_ratio",
    "output_tokens",
    "thought_tokens",
    "visible_tokens",
]


def write_summary_csv(summary: Dict[str, Any], csv_path: Path) -> None:
    fieldnames = [
        "model_id",
        "display_name",
        "family",
        "effort",
        "is_orchestrator",
        "phase",
        "n_total",
        "n_valid",
        "n_invalid",
        "n_retries",
        "tool_calls_rejected",
        "flag_decode_variance",
        "flag_ttft_variance",
        "variance_flag",
    ]
    for m in CSV_METRICS:
        for stat_k in ("median", "min", "max", "mean"):
            fieldnames.append(f"{m}_{stat_k}")
    fieldnames.extend(
        [
            "p2_n_graded",
            "p2_correct_8gb",
            "p2_correct_10gb",
            "p2_correct_both",
            "p2_accuracy_both_pct",
        ]
    )

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for g in summary["groups"]:
            row: Dict[str, Any] = {
                "model_id": g["model_id"],
                "display_name": g["display_name"],
                "family": g["family"],
                "effort": g["effort"],
                "is_orchestrator": g["is_orchestrator"],
                "phase": g["phase"],
                "n_total": g["n_total"],
                "n_valid": g["n_valid"],
                "n_invalid": g["n_invalid"],
                "n_retries": g["n_retries"],
                "tool_calls_rejected": g["tool_calls_rejected"],
                "flag_decode_variance": g["flag_decode_variance"],
                "flag_ttft_variance": g["flag_ttft_variance"],
                "variance_flag": g["variance_flag"],
            }
            for m in CSV_METRICS:
                st = g["metrics"].get(m, {})
                for stat_k in ("median", "min", "max", "mean"):
                    v = st.get(stat_k)
                    row[f"{m}_{stat_k}"] = f"{v:.4f}" if v is not None else ""
            p2 = g.get("p2_grading")
            if p2:
                row["p2_n_graded"] = p2["n_graded"]
                row["p2_correct_8gb"] = p2["correct_8gb"]
                row["p2_correct_10gb"] = p2["correct_10gb"]
                row["p2_correct_both"] = p2["correct_both"]
                row["p2_accuracy_both_pct"] = (
                    f"{p2['accuracy_both_pct']:.1f}"
                    if p2["accuracy_both_pct"] is not None
                    else ""
                )
            else:
                row["p2_n_graded"] = ""
                row["p2_correct_8gb"] = ""
                row["p2_correct_10gb"] = ""
                row["p2_correct_both"] = ""
                row["p2_accuracy_both_pct"] = ""
            writer.writerow(row)


# ---------------------------------------------------------------------------
# SVG -> PNG Publication Chart Engine (stdlib + rsvg-convert)
# ---------------------------------------------------------------------------

def esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def nice_ceil(max_val: float) -> Tuple[float, List[float]]:
    """Compute a clean upper y-bound and 4–6 evenly spaced rounded ticks."""
    if max_val <= 0:
        return 1.0, [0.0, 0.25, 0.5, 0.75, 1.0]
    raw_step = max_val / 5.0
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        step = 1.0 * mag
    elif norm <= 1.5:
        step = 1.5 * mag
    elif norm <= 2.0:
        step = 2.0 * mag
    elif norm <= 2.5:
        step = 2.5 * mag
    elif norm <= 5.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    top = math.ceil((max_val * 1.12) / step) * step
    ticks: List[float] = []
    cur = 0.0
    while cur <= top + step * 1e-6:
        ticks.append(round(cur, 6))
        cur += step
    return top, ticks


def fmt_tick(val: float, unit: str = "") -> str:
    if abs(val) >= 1000 and abs(val - round(val)) < 1e-6:
        s = f"{int(round(val)):,}"
    elif abs(val - round(val)) < 1e-6:
        s = f"{int(round(val))}"
    elif abs(val) < 10:
        s = f"{val:.1f}"
    else:
        s = f"{val:.0f}"
    return f"{s}{unit}"


def find_rsvg_convert() -> Optional[str]:
    found = shutil.which("rsvg-convert")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/rsvg-convert", "/usr/local/bin/rsvg-convert"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def render_svg_to_png(svg_content: str, out_png: Path, zoom: float = 2.0) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg = find_rsvg_convert()
    if not rsvg:
        raise RuntimeError(
            "rsvg-convert not found in PATH or /opt/homebrew/bin; cannot render SVG charts to PNG."
        )
    with tempfile.TemporaryDirectory() as tmpdir:
        svg_file = Path(tmpdir) / "chart.svg"
        svg_file.write_text(svg_content, encoding="utf-8")
        proc = subprocess.run(
            [rsvg, "--zoom", str(zoom), "-o", str(out_png), str(svg_file)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"rsvg-convert failed ({proc.returncode}): {proc.stderr}")


def svg_header(width: int, height: int) -> List[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        "<style>",
        "  text { font-family: 'Helvetica Neue', 'Arial', sans-serif; }",
        "  .title { font-size: 20px; font-weight: 700; fill: #0f172a; }",
        "  .subtitle { font-size: 12.5px; font-weight: 400; fill: #475569; }",
        "  .panel-title { font-size: 14px; font-weight: 700; fill: #0f172a; }",
        "  .axis-label { font-size: 12px; font-weight: 600; fill: #334155; }",
        "  .tick { font-size: 11px; fill: #475569; }",
        "  .cat-label { font-size: 12px; font-weight: 600; fill: #1e293b; }",
        "  .val-label { font-size: 10.5px; font-weight: 600; fill: #0f172a; }",
        "  .val-muted { font-size: 10px; font-weight: 500; fill: #475569; }",
        "  .legend { font-size: 11.5px; font-weight: 600; fill: #1e293b; }",
        "  .footer { font-size: 10.5px; fill: #64748b; }",
        "</style>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]


def draw_marker(cx: float, cy: float, kind: str, color: str, r: float = 5.0) -> str:
    stroke = "#ffffff"
    sw = "1.5"
    if kind == "circle":
        return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'
    if kind == "square":
        return (
            f'<rect x="{cx - r:.1f}" y="{cy - r:.1f}" width="{2 * r:.1f}" height="{2 * r:.1f}" '
            f'rx="1.2" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'
        )
    if kind == "diamond":
        rr = r * 1.25
        pts = f"{cx:.1f},{cy - rr:.1f} {cx + rr:.1f},{cy:.1f} {cx:.1f},{cy + rr:.1f} {cx - rr:.1f},{cy:.1f}"
        return f'<polygon points="{pts}" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'
    if kind == "triangle_up":
        rr = r * 1.25
        pts = f"{cx:.1f},{cy - rr:.1f} {cx + rr:.1f},{cy + rr * 0.85:.1f} {cx - rr:.1f},{cy + rr * 0.85:.1f}"
        return f'<polygon points="{pts}" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'
    if kind == "triangle_down":
        rr = r * 1.25
        pts = f"{cx:.1f},{cy + rr:.1f} {cx + rr:.1f},{cy - rr * 0.85:.1f} {cx - rr:.1f},{cy - rr * 0.85:.1f}"
        return f'<polygon points="{pts}" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{color}" stroke="{stroke}" stroke-width="{sw}"/>'


def empty_chart_svg(title: str, message: str, width: int = 920, height: int = 360) -> str:
    lines = svg_header(width, height)
    lines.append(f'<text x="40" y="48" class="title">{esc(title)}</text>')
    lines.append(
        f'<rect x="40" y="76" width="{width - 80}" height="{height - 116}" rx="8" '
        f'fill="#f8fafc" stroke="#cbd5e1" stroke-dasharray="6,4"/>'
    )
    lines.append(
        f'<text x="{width / 2:.1f}" y="{height / 2 + 16:.1f}" text-anchor="middle" '
        f'font-size="14" fill="#64748b">{esc(message)}</text>'
    )
    lines.append("</svg>")
    return "\n".join(lines)


def build_decode_chart(summary: Dict[str, Any], out_png: Path) -> None:
    """Chart 1: Grouped bar chart of median visible_decode_tok_s (P1_decode) with min-max whiskers."""
    by_key = {(g["model_id"], g["phase"]): g for g in summary["groups"]}

    # Build family groups that have valid P1_decode data
    groups: List[Tuple[str, bool, List[Tuple[str, Dict[str, Any]]]]] = []
    for fam_key, fam_label, fam_short, efforts in BASE_FAMILIES:
        bars: List[Tuple[str, Dict[str, Any]]] = []
        for eff in efforts:
            mid = f"{fam_key}-{eff}"
            entry = by_key.get((mid, "P1_decode"))
            if entry and entry["metrics"]["visible_decode_tok_s"]["median"] is not None:
                bars.append((eff, entry))
        if bars:
            groups.append((fam_short, False, bars))

    # Include any unknown non-orchestrator models if present
    seen_ids = {
        f"{fk}-{e}" for fk, _, _, effs in BASE_FAMILIES for e in effs
    } | set(ORCHESTRATOR_META.keys())
    extra_bars = [
        (g["effort"], g)
        for g in summary["groups"]
        if g["phase"] == "P1_decode"
        and not g["is_orchestrator"]
        and g["model_id"] not in seen_ids
        and g["metrics"]["visible_decode_tok_s"]["median"] is not None
    ]
    if extra_bars:
        groups.append(("Other", False, extra_bars))

    orch_bars: List[Tuple[str, Dict[str, Any]]] = []
    for mid in ORCHESTRATOR_META:
        entry = by_key.get((mid, "P1_decode"))
        if entry and entry["metrics"]["visible_decode_tok_s"]["median"] is not None:
            orch_bars.append(("orchestrator", entry))
    if orch_bars:
        groups.append(("Orchestrators", True, orch_bars))

    if not groups:
        render_svg_to_png(
            empty_chart_svg(
                "Sustained Visible Decode Speed (P1_decode)",
                "No valid P1_decode trials available in this dataset.",
            ),
            out_png,
        )
        return

    # Determine outlier-resistant Y-axis scale: keep all medians and normal whiskers
    # legible instead of letting a single buffered-burst max (e.g. 794 tok/s) crush all bars.
    max_median = 0.0
    efforts_present: List[str] = []
    for _, _, bars in groups:
        for eff, entry in bars:
            st = entry["metrics"]["visible_decode_tok_s"]
            max_median = max(max_median, st["median"] or 0.0)
            if eff not in efforts_present:
                efforts_present.append(eff)

    normal_max = max_median
    for _, _, bars in groups:
        for _, entry in bars:
            st = entry["metrics"]["visible_decode_tok_s"]
            mx = st["max"]
            if mx is not None and mx <= max_median * 1.45:
                normal_max = max(normal_max, mx)

    y_top, y_ticks = nice_ceil(max(max_median, normal_max))
    any_clipped = False

    # Dynamic geometry
    bar_w = 44 if len(groups) <= 3 else 38
    bar_gap = 9
    group_gap = 46
    margin_l = 80
    margin_r = 38
    margin_t = 112
    margin_b = 88

    group_widths = [len(bars) * bar_w + max(0, len(bars) - 1) * bar_gap for _, _, bars in groups]
    inner_w = sum(group_widths) + max(0, len(groups) - 1) * group_gap + 60
    plot_w = max(720, inner_w)
    width = margin_l + plot_w + margin_r
    plot_h = 370
    height = margin_t + plot_h + margin_b

    lines = svg_header(width, height)
    lines.append(
        '<text x="40" y="38" class="title">Sustained Visible Decode Speed by Model &amp; Reasoning Effort (P1_decode)</text>'
    )
    lines.append(
        '<text x="40" y="59" class="subtitle">'
        'Median visible_decode_tok_s (~1,100 visible tokens, 0 tool calls) with min–max whiskers across valid trials</text>'
    )

    # Legend in header band
    legend_order = [e for e in ["low", "medium", "high", "xhigh", "orchestrator"] if e in efforts_present]
    lx = 40.0
    ly = 84.0
    for eff in legend_order:
        col = EFFORT_COLORS.get(eff, "#64748b")
        lbl = "Orchestrator" if eff == "orchestrator" else f"{EFFORT_LABELS.get(eff, eff)} Effort"
        lines.append(f'<rect x="{lx:.1f}" y="{ly - 10:.1f}" width="13" height="13" rx="2.5" fill="{col}"/>')
        lines.append(f'<text x="{lx + 19:.1f}" y="{ly + 1:.1f}" class="legend">{esc(lbl)}</text>')
        lx += 26 + len(lbl) * 7.2

    # Whisker legend item on the right
    lines.append(f'<line x1="{lx + 10:.1f}" y1="{ly - 9:.1f}" x2="{lx + 10:.1f}" y2="{ly + 3:.1f}" stroke="#1e293b" stroke-width="1.8"/>')
    lines.append(f'<line x1="{lx + 6:.1f}" y1="{ly - 9:.1f}" x2="{lx + 14:.1f}" y2="{ly - 9:.1f}" stroke="#1e293b" stroke-width="1.8"/>')
    lines.append(f'<line x1="{lx + 6:.1f}" y1="{ly + 3:.1f}" x2="{lx + 14:.1f}" y2="{ly + 3:.1f}" stroke="#1e293b" stroke-width="1.8"/>')
    lines.append(f'<text x="{lx + 21:.1f}" y="{ly + 1:.1f}" class="val-muted">Min–Max range</text>')

    def y_pos(v: float) -> float:
        return margin_t + plot_h - (v / y_top) * plot_h

    # Plot frame & horizontal gridlines
    for t in y_ticks:
        yy = y_pos(t)
        stroke = "#cbd5e1" if t == 0 else "#e2e8f0"
        sw = "1.4" if t == 0 else "1.0"
        lines.append(
            f'<line x1="{margin_l}" y1="{yy:.1f}" x2="{margin_l + plot_w}" y2="{yy:.1f}" '
            f'stroke="{stroke}" stroke-width="{sw}"/>'
        )
        lines.append(
            f'<text x="{margin_l - 10}" y="{yy + 4:.1f}" text-anchor="end" class="tick">'
            f'{esc(fmt_tick(t))}</text>'
        )

    # Y-axis title
    lines.append(
        f'<text x="22" y="{margin_t + plot_h / 2:.1f}" text-anchor="middle" class="axis-label" '
        f'transform="rotate(-90 22 {margin_t + plot_h / 2:.1f})">Visible Decode Speed (tok/s)</text>'
    )

    # Center groups horizontally within plot_w
    total_content_w = sum(group_widths) + max(0, len(groups) - 1) * group_gap
    cursor_x = margin_l + (plot_w - total_content_w) / 2.0

    for g_idx, (g_label, is_orch, bars) in enumerate(groups):
        gw = group_widths[g_idx]
        if is_orch and g_idx > 0:
            div_x = cursor_x - group_gap / 2.0
            lines.append(
                f'<line x1="{div_x:.1f}" y1="{margin_t}" x2="{div_x:.1f}" y2="{margin_t + plot_h}" '
                f'stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="5,4"/>'
            )

        bx = cursor_x
        for eff, entry in bars:
            st = entry["metrics"]["visible_decode_tok_s"]
            med = st["median"] or 0.0
            mn = st["min"]
            mx = st["max"]
            n_val = st["n"] or 0
            col = EFFORT_COLORS.get(eff, "#64748b")
            top_y = y_pos(med)
            base_y = y_pos(0.0)
            bar_h = max(1.0, base_y - top_y)
            cx = bx + bar_w / 2.0

            lines.append(
                f'<rect x="{bx:.1f}" y="{top_y:.1f}" width="{bar_w}" height="{bar_h:.1f}" '
                f'rx="3" fill="{col}" fill-opacity="0.92"/>'
            )

            label_anchor_y = top_y
            is_clipped = False
            if n_val >= 2 and mn is not None and mx is not None and mx > mn:
                y_lo = y_pos(mn)
                if mx > y_top:
                    is_clipped = True
                    any_clipped = True
                    y_clip = margin_t + 10.0
                    # Lower stem (solid) from min to bar top, upper stem (dashed) to ceiling arrow
                    lines.append(
                        f'<line x1="{cx:.1f}" y1="{top_y:.1f}" x2="{cx:.1f}" y2="{y_lo:.1f}" '
                        f'stroke="#0f172a" stroke-width="1.8"/>'
                    )
                    lines.append(
                        f'<line x1="{cx - 5:.1f}" y1="{y_lo:.1f}" x2="{cx + 5:.1f}" y2="{y_lo:.1f}" '
                        f'stroke="#0f172a" stroke-width="1.8"/>'
                    )
                    lines.append(
                        f'<line x1="{cx:.1f}" y1="{y_clip + 4:.1f}" x2="{cx:.1f}" y2="{top_y - 20:.1f}" '
                        f'stroke="#64748b" stroke-width="1.5" stroke-dasharray="4,3"/>'
                    )
                    # Upward arrow tip at ceiling
                    lines.append(
                        f'<polygon points="{cx:.1f},{y_clip - 2:.1f} {cx - 4.5:.1f},{y_clip + 5.5:.1f} '
                        f'{cx + 4.5:.1f},{y_clip + 5.5:.1f}" fill="#475569"/>'
                    )
                    lines.append(
                        f'<text x="{cx:.1f}" y="{y_clip - 6:.1f}" text-anchor="middle" '
                        f'font-size="9.5" font-weight="700" fill="#475569">↑{mx:.0f}</text>'
                    )
                else:
                    y_hi = y_pos(mx)
                    lines.append(
                        f'<line x1="{cx:.1f}" y1="{y_hi:.1f}" x2="{cx:.1f}" y2="{y_lo:.1f}" '
                        f'stroke="#0f172a" stroke-width="1.8"/>'
                    )
                    lines.append(
                        f'<line x1="{cx - 5:.1f}" y1="{y_hi:.1f}" x2="{cx + 5:.1f}" y2="{y_hi:.1f}" '
                        f'stroke="#0f172a" stroke-width="1.8"/>'
                    )
                    lines.append(
                        f'<line x1="{cx - 5:.1f}" y1="{y_lo:.1f}" x2="{cx + 5:.1f}" y2="{y_lo:.1f}" '
                        f'stroke="#0f172a" stroke-width="1.8"/>'
                    )
                    label_anchor_y = min(top_y, y_hi)

            warn = " ⚠" if entry["flag_decode_variance"] else ""
            halo_attr = (
                ' paint-order="stroke" stroke="#ffffff" stroke-width="3.5" stroke-linejoin="round"'
                if is_clipped
                else ""
            )
            lines.append(
                f'<text x="{cx:.1f}" y="{label_anchor_y - 7:.1f}" text-anchor="middle" class="val-label"{halo_attr}>'
                f'{med:.1f}{warn}</text>'
            )

            # Sub-label under orchestrator bars so Carbon/Argon/Neon are distinguishable
            if is_orch:
                sub = entry["family_short"].replace("Orch (", "").replace(")", "")
                lines.append(
                    f'<text x="{cx:.1f}" y="{base_y + 15:.1f}" text-anchor="middle" class="tick">'
                    f'{esc(sub)}</text>'
                )

            bx += bar_w + bar_gap

        # Group label
        group_cx = cursor_x + gw / 2.0
        lbl_y = margin_t + plot_h + (36 if is_orch else 24)
        lines.append(
            f'<text x="{group_cx:.1f}" y="{lbl_y:.1f}" text-anchor="middle" class="cat-label">'
            f'{esc(g_label)}</text>'
        )
        cursor_x += gw + group_gap

    clip_note = (
        " Dashed ↑ whisker marks single-trial buffered-burst max above axis ceiling."
        if any_clipped
        else ""
    )
    lines.append(
        f'<text x="40" y="{height - 16}" class="footer">'
        f'Formula: visible_decode_tok_s = visible_tokens / (t_last_vis − t_first_vis), where visible_tokens = output_tokens − thought_tokens. '
        f'⚠ marks max/min &gt; 1.35.{clip_note}</text>'
    )
    lines.append("</svg>")
    render_svg_to_png("\n".join(lines), out_png)


def build_ttft_chart(summary: Dict[str, Any], out_png: Path) -> None:
    """Chart 2: 3-panel aligned horizontal TTFT comparison:
    Panel A: Base Prefill TTFT (W0_cold vs W0_cached, zoomed so cache deltas stay legible)
    Panel B: Sustained Decode Wait Time (P1_decode ttft_visible_s + 1st thought summary diamond)
    Panel C: Reasoning Task Wait Time (P2_reasoning ttft_visible_s + 1st thought summary diamond)
    """
    by_key = {(g["model_id"], g["phase"]): g for g in summary["groups"]}

    model_order: List[Tuple[str, Dict[str, Any]]] = []
    seen: set = set()
    for g in summary["groups"]:
        mid = g["model_id"]
        if mid in seen:
            continue
        if (
            g["phase"] in ("W0_cold", "W0_cached", "P1_decode", "P2_reasoning")
            and g["metrics"]["t_first_vis_s"]["median"] is not None
        ):
            seen.add(mid)
            model_order.append((mid, g))

    if not model_order:
        render_svg_to_png(
            empty_chart_svg(
                "Time to First Visible Token (TTFT) Comparison",
                "No valid TTFT measurements available in this dataset.",
            ),
            out_png,
        )
        return

    has_w0 = any(
        ((mid, "W0_cold") in by_key and by_key[(mid, "W0_cold")]["metrics"]["t_first_vis_s"]["median"] is not None)
        or ((mid, "W0_cached") in by_key and by_key[(mid, "W0_cached")]["metrics"]["t_first_vis_s"]["median"] is not None)
        for mid, _ in model_order
    )
    has_p1 = any(
        (mid, "P1_decode") in by_key
        and by_key[(mid, "P1_decode")]["metrics"]["t_first_vis_s"]["median"] is not None
        for mid, _ in model_order
    )
    has_p2 = any(
        (mid, "P2_reasoning") in by_key
        and by_key[(mid, "P2_reasoning")]["metrics"]["t_first_vis_s"]["median"] is not None
        for mid, _ in model_order
    )

    w0_max = 0.0
    p1_max = 0.0
    p2_max = 0.0
    for mid, _ in model_order:
        for ph in ("W0_cold", "W0_cached"):
            e = by_key.get((mid, ph))
            if e and e["metrics"]["t_first_vis_s"]["median"] is not None:
                w0_max = max(w0_max, e["metrics"]["t_first_vis_s"]["median"])
        e1 = by_key.get((mid, "P1_decode"))
        if e1 and e1["metrics"]["t_first_vis_s"]["median"] is not None:
            p1_max = max(p1_max, e1["metrics"]["t_first_vis_s"]["median"])
            ts1 = e1["metrics"]["t_first_thought_summary_s"]["median"]
            if ts1 is not None:
                p1_max = max(p1_max, ts1)
        e2 = by_key.get((mid, "P2_reasoning"))
        if e2 and e2["metrics"]["t_first_vis_s"]["median"] is not None:
            p2_max = max(p2_max, e2["metrics"]["t_first_vis_s"]["median"])
            ts2 = e2["metrics"]["t_first_thought_summary_s"]["median"]
            if ts2 is not None:
                p2_max = max(p2_max, ts2)

    # Build active panel specs: (key, title, x_label, width, top_val, ticks)
    active_panels: List[Tuple[str, str, str, float, float, List[float]]] = []
    p_letter = ["A", "B", "C"]
    if has_w0:
        w0_top, w0_ticks = nice_ceil(max(w0_max * 1.32, 0.5))
        active_panels.append(
            ("W0", "Base Prefill TTFT (W0 Cold vs Cached)", "Seconds (zoomed)", 370.0, w0_top, w0_ticks)
        )
    if has_p1:
        p1_top, p1_ticks = nice_ceil(max(p1_max * 1.15, 0.5))
        active_panels.append(
            ("P1", "Sustained Decode Wait (P1_decode)", "Seconds (prefill + thinking)", 315.0, p1_top, p1_ticks)
        )
    if has_p2:
        p2_top, p2_ticks = nice_ceil(max(p2_max * 1.15, 1.0))
        active_panels.append(
            ("P2", "Reasoning Task Wait (P2_reasoning)", "Seconds (prefill + thinking)", 315.0, p2_top, p2_ticks)
        )

    if len(active_panels) == 1:
        k, ttl, xl, _, top_v, tks = active_panels[0]
        active_panels[0] = (k, ttl, xl, 720.0, top_v, tks)
    elif len(active_panels) == 2:
        for i in range(2):
            k, ttl, xl, _, top_v, tks = active_panels[i]
            active_panels[i] = (k, ttl, xl, 430.0 if i == 0 else 400.0, top_v, tks)

    row_h = 40
    margin_l = 180
    margin_r = 56
    margin_t = 146
    margin_b = 76
    gap_panels = 64

    panel_x0s: List[float] = []
    cur_x = float(margin_l)
    for _, _, _, pw, _, _ in active_panels:
        panel_x0s.append(cur_x)
        cur_x += pw + gap_panels
    width = int(cur_x - gap_panels + margin_r)
    plot_h = max(84, len(model_order) * row_h)
    height = margin_t + plot_h + margin_b

    lines = svg_header(width, height)
    lines.append(
        '<text x="32" y="36" class="title">Time to First Visible Token (TTFT) Across Probes &amp; Prompts</text>'
    )
    lines.append(
        '<text x="32" y="57" class="subtitle">'
        'Median t_first_vis_s (~10.5k Antigravity input tokens). Separate panel scales keep ~2s prefill probes legible alongside multi-second reasoning traces.</text>'
    )

    # Legend row 1
    legend_items: List[Tuple[str, str]] = []
    if has_w0:
        legend_items.append(("W0_cold (Turn 1 cold)", "#64748b"))
        legend_items.append(("W0_cached (Turn 2 same-session)", "#10b981"))
    if has_p1:
        legend_items.append(("P1_decode (TTFT visible)", "#2563eb"))
    if has_p2:
        legend_items.append(("P2_reasoning (TTFT visible)", "#ea580c"))

    lx = 32.0
    ly = 82.0
    for lbl, col in legend_items:
        lines.append(f'<rect x="{lx:.1f}" y="{ly - 9:.1f}" width="12" height="12" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx + 17:.1f}" y="{ly + 1:.1f}" class="legend">{esc(lbl)}</text>')
        lx += 26 + len(lbl) * 6.5

    if has_p1 or has_p2:
        dx = 32.0
        dy = 104.0
        lines.append(draw_marker(dx + 6, dy - 3, "diamond", "#0f172a", r=4.2))
        lines.append(
            f'<text x="{dx + 17:.1f}" y="{dy + 1:.1f}" class="val-muted">'
            'Diamond marker = 1st thought summary chunk (upper bound on first raw thought token; ACP emits summarized thought paragraphs)</text>'
        )

    # Panel headers & gridlines
    panel_header_y = margin_t - 12
    for p_idx, (pk, ttl, xl, pw, top_v, tks) in enumerate(active_panels):
        x0 = panel_x0s[p_idx]
        lines.append(
            f'<text x="{x0:.1f}" y="{panel_header_y}" class="panel-title">{p_letter[p_idx]}. {esc(ttl)}</text>'
        )
        for t in tks:
            xx = x0 + (t / top_v) * pw
            sw = "1.3" if t == 0 else "1.0"
            col = "#cbd5e1" if t == 0 else "#e2e8f0"
            lines.append(
                f'<line x1="{xx:.1f}" y1="{margin_t}" x2="{xx:.1f}" y2="{margin_t + plot_h}" stroke="{col}" stroke-width="{sw}"/>'
            )
            lines.append(
                f'<text x="{xx:.1f}" y="{margin_t + plot_h + 18}" text-anchor="middle" class="tick">{esc(fmt_tick(t, "s"))}</text>'
            )
        lines.append(
            f'<text x="{x0 + pw / 2:.1f}" y="{margin_t + plot_h + 38}" text-anchor="middle" class="axis-label">{esc(xl)}</text>'
        )

    # Rows
    prev_orch = False
    for idx, (mid, meta_g) in enumerate(model_order):
        ry = margin_t + idx * row_h
        if idx % 2 == 1:
            for p_idx, (_, _, _, pw, _, _) in enumerate(active_panels):
                lines.append(
                    f'<rect x="{panel_x0s[p_idx]:.1f}" y="{ry}" width="{pw:.1f}" height="{row_h}" fill="#f8fafc"/>'
                )

        if meta_g["is_orchestrator"] and not prev_orch and idx > 0:
            lines.append(
                f'<line x1="24" y1="{ry}" x2="{width - margin_r}" y2="{ry}" '
                f'stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="5,4"/>'
            )
        prev_orch = meta_g["is_orchestrator"]

        lines.append(
            f'<text x="{margin_l - 12}" y="{ry + row_h / 2 + 4:.1f}" text-anchor="end" class="cat-label">'
            f'{esc(meta_g["short_display"])}</text>'
        )

        for p_idx, (pk, _, _, pw, top_v, _) in enumerate(active_panels):
            x0 = panel_x0s[p_idx]
            if pk == "W0":
                bar_h = 11.5
                for ph, col, by in [
                    ("W0_cold", "#64748b", ry + 6.5),
                    ("W0_cached", "#10b981", ry + 21.5),
                ]:
                    e = by_key.get((mid, ph))
                    if not e:
                        continue
                    v = e["metrics"]["t_first_vis_s"]["median"]
                    if v is None:
                        continue
                    bw = max(2.0, (v / top_v) * pw)
                    lines.append(
                        f'<rect x="{x0:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bar_h:.1f}" rx="2" fill="{col}" fill-opacity="0.92"/>'
                    )
                    extra = ""
                    chr_val = e["metrics"]["cache_hit_ratio"]["median"]
                    if chr_val is not None and chr_val > 0.01:
                        extra = f" ({chr_val * 100:.0f}% hit)"
                    lines.append(
                        f'<text x="{x0 + bw + 5:.1f}" y="{by + 9.5:.1f}" class="val-muted">{v:.2f}s{esc(extra)}</text>'
                    )
            else:
                ph = "P1_decode" if pk == "P1" else "P2_reasoning"
                col = "#2563eb" if pk == "P1" else "#ea580c"
                e = by_key.get((mid, ph))
                if e and e["metrics"]["t_first_vis_s"]["median"] is not None:
                    v = e["metrics"]["t_first_vis_s"]["median"]
                    bw = max(2.0, (v / top_v) * pw)
                    by = ry + 11.0
                    bh = 18.0
                    lines.append(
                        f'<rect x="{x0:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" fill="{col}" fill-opacity="0.88"/>'
                    )
                    ts_med = e["metrics"]["t_first_thought_summary_s"]["median"]
                    label_x = x0 + bw + 6.0
                    if ts_med is not None and ts_med >= 0:
                        dx = x0 + (ts_med / top_v) * pw
                        lines.append(draw_marker(dx, by + bh / 2.0, "diamond", "#0f172a", r=4.2))
                        label_x = max(label_x, dx + 9.0)
                    warn = " ⚠" if e["flag_ttft_variance"] else ""
                    lines.append(
                        f'<text x="{label_x:.1f}" y="{by + 12.5:.1f}" class="val-label">{v:.2f}s{warn}</text>'
                    )
                else:
                    lines.append(
                        f'<text x="{x0 + 8:.1f}" y="{ry + row_h / 2 + 4:.1f}" class="val-muted">—</text>'
                    )

    lines.append(
        f'<text x="32" y="{height - 14}" class="footer">'
        'Note: When thought_tokens == 0, t_first_vis_s equals pure prefill+queue TTFT. ⚠ marks max/min &gt; 2.0 on t_first_vis_s.</text>'
    )
    lines.append("</svg>")
    render_svg_to_png("\n".join(lines), out_png)


def place_labels_without_overlap(
    items: List[Tuple[float, str, str]], min_gap: float = 13.0, y_min: float = 0.0, y_max: float = 1000.0
) -> List[Tuple[float, str, str]]:
    """Adjust vertical label positions at the same X coordinate to avoid overlaps."""
    if not items:
        return []
    ordered = sorted(items, key=lambda x: x[0])
    ys = [max(y_min, min(y_max, it[0])) for it in ordered]
    # Forward pass push down
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap
    # Backward pass clamp within y_max
    if ys[-1] > y_max:
        shift = ys[-1] - y_max
        ys = [y - shift for y in ys]
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap
        if ys[0] < y_min:
            ys[0] = y_min
            for i in range(1, len(ys)):
                ys[i] = max(ys[i], ys[i - 1] + min_gap)
    return [(ys[i], ordered[i][1], ordered[i][2]) for i in range(len(ordered))]


def build_reasoning_scaling_chart(summary: Dict[str, Any], out_png: Path) -> None:
    """Chart 3: 3-panel Low->Medium->High->XHigh scaling chart (thought_tokens, ttft_visible_s, visible_decode_tok_s)."""
    by_key = {(g["model_id"], g["phase"]): g for g in summary["groups"]}

    # Prefer P2_reasoning; fallback to P1_decode if P2_reasoning is absent (e.g., Phase-A-only run)
    target_phase = "P2_reasoning"
    has_p2 = any(
        g["phase"] == "P2_reasoning" and not g["is_orchestrator"] and g["n_valid"] > 0
        for g in summary["groups"]
    )
    if not has_p2:
        target_phase = "P1_decode"

    # Collect series per base family
    family_series: List[Tuple[str, str, str, Dict[str, Dict[str, Any]]]] = []
    for fam_key, fam_label, fam_short, efforts in BASE_FAMILIES:
        pts: Dict[str, Dict[str, Any]] = {}
        for eff in efforts:
            entry = by_key.get((f"{fam_key}-{eff}", target_phase))
            if entry and entry["n_valid"] > 0:
                pts[eff] = entry
        if pts:
            family_series.append((fam_key, fam_label, fam_short, pts))

    if not family_series:
        render_svg_to_png(
            empty_chart_svg(
                "Reasoning-Effort Scaling (Low → XHigh)",
                "No valid base-model trials available to plot reasoning scaling.",
            ),
            out_png,
        )
        return

    panels = [
        ("thought_tokens", "A. Thinking Tokens", "Tokens", "int"),
        ("t_first_vis_s", "B. Time to First Visible Token", "Seconds", "sec"),
        ("visible_decode_tok_s", "C. Visible Decode Speed", "tok/s", "toks"),
    ]

    width = 1360
    height = 520
    margin_l = 88
    margin_r = 36
    margin_t = 124
    margin_b = 76
    panel_gap = 92
    panel_w = (width - margin_l - margin_r - 2 * panel_gap) / 3.0
    panel_h = height - margin_t - margin_b

    lines = svg_header(width, height)
    phase_note = (
        "P2_reasoning (DAG + memory scheduling task)"
        if target_phase == "P2_reasoning"
        else "P1_decode fallback (no P2_reasoning trials in dataset)"
    )
    lines.append(
        '<text x="36" y="38" class="title">Reasoning-Effort Scaling Across Google Model Families (Low → Medium → High → XHigh)</text>'
    )
    lines.append(
        f'<text x="36" y="59" class="subtitle">Median metrics on {esc(phase_note)} across valid trials per configuration</text>'
    )

    # Top legend (all present families)
    lx = 36.0
    ly = 86.0
    for fam_key, fam_label, fam_short, _ in family_series:
        col = FAMILY_COLORS.get(fam_key, "#334155")
        mk = FAMILY_MARKERS.get(fam_key, "circle")
        lines.append(f'<line x1="{lx:.1f}" y1="{ly - 3:.1f}" x2="{lx + 22:.1f}" y2="{ly - 3:.1f}" stroke="{col}" stroke-width="2.6"/>')
        lines.append(draw_marker(lx + 11.0, ly - 3.0, mk, col, r=4.6))
        lines.append(f'<text x="{lx + 29:.1f}" y="{ly + 1:.1f}" class="legend">{esc(fam_label)}</text>')
        lx += 48 + len(fam_label) * 7.0

    for p_idx, (metric_key, p_title, y_unit, fmt_kind) in enumerate(panels):
        px0 = margin_l + p_idx * (panel_w + panel_gap)
        py0 = margin_t

        # Panel title
        lines.append(f'<text x="{px0:.1f}" y="{py0 - 12:.1f}" class="panel-title">{esc(p_title)}</text>')

        # Gather all values for this panel
        vals: List[float] = []
        for _, _, _, pts in family_series:
            for entry in pts.values():
                v = entry["metrics"][metric_key]["median"]
                if v is not None:
                    vals.append(v)

        y_top, y_ticks = nice_ceil(max(vals) if vals else 1.0)

        def x_of(eff: str) -> float:
            idx = EFFORT_RANK[eff]
            pad_l = 26.0
            pad_r = 52.0
            return px0 + pad_l + (idx / 3.0) * (panel_w - pad_l - pad_r)

        def y_of(v: float) -> float:
            return py0 + panel_h - (v / y_top) * panel_h

        # Panel background card
        lines.append(
            f'<rect x="{px0:.1f}" y="{py0:.1f}" width="{panel_w:.1f}" height="{panel_h:.1f}" '
            f'fill="#fafbfc" stroke="#e2e8f0" stroke-width="1"/>'
        )

        # Horizontal gridlines & y ticks
        for t in y_ticks:
            yy = y_of(t)
            stroke = "#cbd5e1" if t == 0 else "#e2e8f0"
            lines.append(
                f'<line x1="{px0:.1f}" y1="{yy:.1f}" x2="{px0 + panel_w:.1f}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="1"/>'
            )
            lines.append(
                f'<text x="{px0 - 8:.1f}" y="{yy + 4:.1f}" text-anchor="end" class="tick">{esc(fmt_tick(t))}</text>'
            )

        # Vertical effort guides & x ticks
        for eff in EFFORT_ORDER:
            xx = x_of(eff)
            lines.append(
                f'<line x1="{xx:.1f}" y1="{py0:.1f}" x2="{xx:.1f}" y2="{py0 + panel_h:.1f}" '
                f'stroke="#eef2f6" stroke-width="1" stroke-dasharray="3,3"/>'
            )
            lines.append(
                f'<text x="{xx:.1f}" y="{py0 + panel_h + 20:.1f}" text-anchor="middle" class="cat-label">'
                f'{esc(EFFORT_LABELS[eff])}</text>'
            )

        # Y-axis unit label
        lines.append(
            f'<text x="{px0 - 64:.1f}" y="{py0 + panel_h / 2:.1f}" text-anchor="middle" class="axis-label" '
            f'transform="rotate(-90 {px0 - 64:.1f} {py0 + panel_h / 2:.1f})">{esc(y_unit)}</text>'
        )

        # Draw polylines first, then markers, collecting points per x-slot for clean non-overlapping labels
        # Each entry: (y_marker, txt, col, is_terminal)
        pts_by_eff: Dict[str, List[Tuple[float, str, str, bool]]] = defaultdict(list)

        for fam_key, _, fam_short, pts in family_series:
            col = FAMILY_COLORS.get(fam_key, "#334155")
            mk = FAMILY_MARKERS.get(fam_key, "circle")
            coords: List[Tuple[str, float, float, float]] = []
            for eff in EFFORT_ORDER:
                entry = pts.get(eff)
                if not entry:
                    continue
                v = entry["metrics"][metric_key]["median"]
                if v is None:
                    continue
                coords.append((eff, x_of(eff), y_of(v), v))

            if len(coords) >= 2:
                pts_str = " ".join(f"{x:.1f},{y:.1f}" for _, x, y, _ in coords)
                lines.append(
                    f'<polyline points="{pts_str}" fill="none" stroke="{col}" stroke-width="2.6" '
                    f'stroke-linecap="round" stroke-linejoin="round"/>'
                )

            for c_idx, (eff, x, y, v) in enumerate(coords):
                lines.append(draw_marker(x, y, mk, col, r=5.2))
                if fmt_kind == "int":
                    txt = f"{int(round(v)):,}"
                elif fmt_kind == "sec":
                    txt = f"{v:.1f}s"
                else:
                    txt = f"{v:.0f}"
                is_terminal = (c_idx == len(coords) - 1)
                pts_by_eff[eff].append((y, txt, col, is_terminal))

        # Render crisp haloed value labels without marker/text collisions:
        # - Uncrowded columns (<=2 pts or all adjacent markers >=22px apart): label every point above marker.
        # - Crowded columns: label topmost above marker, bottommost below if clear, and terminal family
        #   endpoints cleanly to the right of their markers with collision avoidance.
        halo = 'paint-order="stroke" stroke="#ffffff" stroke-width="3.5" stroke-linejoin="round"'
        for eff, col_pts in pts_by_eff.items():
            xx = x_of(eff)
            # Sort top-to-bottom (smallest y = highest value first)
            ordered = sorted(col_pts, key=lambda p: p[0])
            min_marker_gap = min(
                (ordered[i + 1][0] - ordered[i][0] for i in range(len(ordered) - 1)),
                default=999.0,
            )

            if len(ordered) == 2 and min_marker_gap < 22.0:
                # Two closely spaced points (e.g. XHigh): place upper label above, lower label below marker
                y_hi, txt_hi, col_hi, _ = ordered[0]
                y_lo, txt_lo, col_lo, _ = ordered[1]
                lines.append(
                    f'<text x="{xx:.1f}" y="{max(py0 + 13.0, y_hi - 9.5):.1f}" text-anchor="middle" '
                    f'font-size="10" font-weight="700" fill="{col_hi}" {halo}>{esc(txt_hi)}</text>'
                )
                lines.append(
                    f'<text x="{xx:.1f}" y="{min(py0 + panel_h - 4.0, y_lo + 16.5):.1f}" text-anchor="middle" '
                    f'font-size="10" font-weight="700" fill="{col_lo}" {halo}>{esc(txt_lo)}</text>'
                )
            elif len(ordered) <= 2 or min_marker_gap >= 22.0:
                above_lbls = [(ym - 9.5, txt, col) for ym, txt, col, _ in ordered]
                adjusted = place_labels_without_overlap(
                    above_lbls, min_gap=14.0, y_min=py0 + 13.0, y_max=py0 + panel_h - 6.0
                )
                for ly_adj, txt, col in adjusted:
                    lines.append(
                        f'<text x="{xx:.1f}" y="{ly_adj:.1f}" text-anchor="middle" '
                        f'font-size="10" font-weight="700" fill="{col}" {halo}>{esc(txt)}</text>'
                    )
            else:
                # Topmost point labeled above
                top_y, top_txt, top_col, top_term = ordered[0]
                lines.append(
                    f'<text x="{xx:.1f}" y="{max(py0 + 13.0, top_y - 9.5):.1f}" text-anchor="middle" '
                    f'font-size="10" font-weight="700" fill="{top_col}" {halo}>{esc(top_txt)}</text>'
                )
                # Terminal endpoints (other than topmost already labeled) placed cleanly to the right
                right_lbls = [
                    (ym + 3.5, txt, col)
                    for ym, txt, col, is_term in ordered[1:]
                    if is_term
                ]
                if right_lbls:
                    adjusted_r = place_labels_without_overlap(
                        right_lbls, min_gap=13.5, y_min=py0 + 14.0, y_max=py0 + panel_h - 4.0
                    )
                    for ly_adj, txt, col in adjusted_r:
                        lines.append(
                            f'<text x="{xx + 9.0:.1f}" y="{ly_adj:.1f}" text-anchor="start" '
                            f'font-size="10" font-weight="700" fill="{col}" {halo}>{esc(txt)}</text>'
                        )
                else:
                    # Also label any interior point cleanly separated from both neighbors (>=24px above & below)
                    for idx_p in range(1, len(ordered)):
                        ym, txt, col, _ = ordered[idx_p]
                        gap_up = ym - ordered[idx_p - 1][0]
                        if gap_up >= 24.0:
                            lines.append(
                                f'<text x="{xx:.1f}" y="{ym - 9.5:.1f}" text-anchor="middle" '
                                f'font-size="10" font-weight="700" fill="{col}" {halo}>{esc(txt)}</text>'
                            )

    lines.append(
        f'<text x="36" y="{height - 16}" class="footer">'
        'Note: Gemini 3.8 Flash, 4 Argon, and 4 Carbon support Low/Medium/High; Gemini 4 Hydrogen and 4 Neon additionally support XHigh. '
        'No thinking tok/s is derived from thought summaries (see Methodology).</text>'
    )
    lines.append("</svg>")
    render_svg_to_png("\n".join(lines), out_png)


# ---------------------------------------------------------------------------
# Markdown Report Generator
# ---------------------------------------------------------------------------

def build_report_md(summary: Dict[str, Any]) -> str:
    by_key = {(g["model_id"], g["phase"]): g for g in summary["groups"]}
    base_ids = summary["base_models_present"]
    orch_ids = summary["orchestrators_present"]

    out: List[str] = []
    out.append("# Antigravity Google Models — Decode Speed & TTFT Benchmark Report\n")

    ts = summary["time_span"]
    span_str = (
        f"{ts['start_utc']} → {ts['end_utc']} ({ts['elapsed_minutes']:.1f} min)"
        if ts["start_utc"]
        else "N/A"
    )
    retry_lbl = "retry" if summary["retried_rows"] == 1 else "retries"
    tc_lbl = "tool-call rejection" if summary["tool_calls_rejected"] == 1 else "tool-call rejections"
    out.append(
        f"- **Generated (UTC)**: `{summary['generated_at_utc']}`\n"
        f"- **Benchmark Window**: {span_str}\n"
        f"- **Source Data**: `{summary['input_path']}`\n"
        f"- **Coverage**: {len(base_ids)} base Google configs"
        + (f" + {len(orch_ids)} orchestrators" if orch_ids else "")
        + f" | **{summary['valid_rows']}** valid trials / {summary['total_rows']} total "
        f"({summary['invalid_rows']} invalid, {summary['retried_rows']} {retry_lbl}, "
        f"{summary['tool_calls_rejected']} {tc_lbl})\n"
    )

    # -----------------------------------------------------------------------
    # 1. Executive Summary & Key Takeaways
    # -----------------------------------------------------------------------
    out.append("## 1. Executive Summary & Key Takeaways\n")

    p1_base = [
        by_key[(m, "P1_decode")]
        for m in base_ids
        if (m, "P1_decode") in by_key
        and by_key[(m, "P1_decode")]["metrics"]["visible_decode_tok_s"]["median"] is not None
    ]
    p2_base = [
        by_key[(m, "P2_reasoning")]
        for m in base_ids
        if (m, "P2_reasoning") in by_key and by_key[(m, "P2_reasoning")]["n_valid"] > 0
    ]

    if p1_base:
        by_dec = sorted(
            p1_base,
            key=lambda g: g["metrics"]["visible_decode_tok_s"]["median"],
            reverse=True,
        )
        top_dec = ", ".join(
            f"**{g['display_name']}** ({g['metrics']['visible_decode_tok_s']['median']:.1f} tok/s)"
            for g in by_dec[:3]
        )
        slow_dec = by_dec[-1]
        out.append(
            f"- **Fastest Sustained Decode (`P1_decode`)**: {top_dec}. "
            + (
                f"Slowest base config: **{slow_dec['display_name']}** ({slow_dec['metrics']['visible_decode_tok_s']['median']:.1f} tok/s)."
                if len(by_dec) > 1
                else ""
            )
        )

        p1_with_ttft = [
            g for g in p1_base if g["metrics"]["t_first_vis_s"]["median"] is not None
        ]
        if p1_with_ttft:
            by_ttft = sorted(
                p1_with_ttft, key=lambda g: g["metrics"]["t_first_vis_s"]["median"]
            )
            top_ttft = ", ".join(
                f"**{g['display_name']}** ({g['metrics']['t_first_vis_s']['median']:.2f}s)"
                for g in by_ttft[:3]
            )
            out.append(f"- **Lowest Visible TTFT (`P1_decode`)**: {top_ttft}.")

    # Cold vs cached probe takeaway
    cold_vals = []
    cached_vals = []
    hit_ratios = []
    for m in summary["models_present"]:
        ec = by_key.get((m, "W0_cold"))
        ew = by_key.get((m, "W0_cached"))
        if ec and ec["metrics"]["t_first_vis_s"]["median"] is not None:
            cold_vals.append(ec["metrics"]["t_first_vis_s"]["median"])
        if ew and ew["metrics"]["t_first_vis_s"]["median"] is not None:
            cached_vals.append(ew["metrics"]["t_first_vis_s"]["median"])
            chr_v = ew["metrics"]["cache_hit_ratio"]["median"]
            if chr_v is not None:
                hit_ratios.append(chr_v)
    if cold_vals and cached_vals:
        med_cold = statistics.median(cold_vals)
        med_cached = statistics.median(cached_vals)
        med_hit = statistics.median(hit_ratios) * 100.0 if hit_ratios else 0.0
        delta_pct = (med_cached - med_cold) / med_cold * 100.0 if med_cold > 0 else 0.0
        out.append(
            f"- **Cold vs. Cached Prompt Prefill (`W0_cold` → `W0_cached`, ~10.4k system tokens)**: "
            f"Median Turn-1 cold TTFT **{med_cold:.2f}s** → Turn-2 same-session TTFT **{med_cached:.2f}s** "
            f"({delta_pct:+.1f}%, median Turn-2 cache hit ratio **{med_hit:.1f}%**)."
        )

    # Reasoning-effort scaling takeaway
    if p2_base:
        fam_scaling_notes: List[str] = []
        for fam_key, _, fam_short, efforts in BASE_FAMILIES:
            present = [
                (eff, by_key[(f"{fam_key}-{eff}", "P2_reasoning")])
                for eff in efforts
                if (f"{fam_key}-{eff}", "P2_reasoning") in by_key
                and by_key[(f"{fam_key}-{eff}", "P2_reasoning")]["n_valid"] > 0
            ]
            if len(present) >= 2:
                e_lo, g_lo = present[0]
                e_hi, g_hi = present[-1]
                th_lo = g_lo["metrics"]["thought_tokens"]["median"]
                th_hi = g_hi["metrics"]["thought_tokens"]["median"]
                tt_lo = g_lo["metrics"]["t_first_vis_s"]["median"]
                tt_hi = g_hi["metrics"]["t_first_vis_s"]["median"]
                if th_lo is not None and th_hi is not None and tt_lo is not None and tt_hi is not None:
                    fam_scaling_notes.append(
                        f"**{fam_short}** ({EFFORT_LABELS[e_lo]}→{EFFORT_LABELS[e_hi]}: "
                        f"thought `{int(round(th_lo)):,}→{int(round(th_hi)):,}` tok, "
                        f"TTFT `{tt_lo:.1f}s→{tt_hi:.1f}s`)"
                    )
        if fam_scaling_notes:
            out.append("- **Reasoning-Effort Scaling (`P2_reasoning`)**: " + "; ".join(fam_scaling_notes) + ".")
        else:
            # Pilot / partial run with 1 effort per family
            p2_notes = []
            for g in p2_base:
                th = g["metrics"]["thought_tokens"]["median"]
                tt = g["metrics"]["t_first_vis_s"]["median"]
                dec = g["metrics"]["visible_decode_tok_s"]["median"]
                p2_notes.append(
                    f"**{g['display_name']}** (`{fmt_int(th)}` thought tok, TTFT `{fmt_num(tt, 2, 's')}`, decode `{fmt_num(dec, 1, ' tok/s')}`)"
                )
            out.append("- **Reasoning Probe (`P2_reasoning`)**: " + "; ".join(p2_notes) + ".")

        # Overall P2 accuracy summary
        graded_total = sum((g["p2_grading"]["n_graded"] for g in p2_base if g["p2_grading"]), 0)
        correct_total = sum((g["p2_grading"]["correct_both"] for g in p2_base if g["p2_grading"]), 0)
        if graded_total > 0:
            out.append(
                f"- **`P2_reasoning` Correctness (`8GB=16s, 10GB=13s`)**: "
                f"**{correct_total}/{graded_total}** ({100.0 * correct_total / graded_total:.1f}%) valid trials solved both constraints exactly."
            )

    if orch_ids:
        orch_p1 = [
            by_key[(m, "P1_decode")]
            for m in orch_ids
            if (m, "P1_decode") in by_key
            and by_key[(m, "P1_decode")]["metrics"]["visible_decode_tok_s"]["median"] is not None
        ]
        if orch_p1:
            orch_summary = ", ".join(
                f"**{g['display_name']}** ({g['metrics']['visible_decode_tok_s']['median']:.1f} tok/s, "
                f"TTFT {fmt_num(g['metrics']['t_first_vis_s']['median'], 2, 's')})"
                for g in orch_p1
            )
            out.append(f"- **Orchestrators (`P1_decode`)**: {orch_summary}.")

    out.append("")

    # -----------------------------------------------------------------------
    # 2. Charts
    # -----------------------------------------------------------------------
    out.append("## 2. Visual Comparisons\n")
    out.append("![Sustained Visible Decode Speed (P1_decode)](charts/decode_tok_s.png)\n")
    out.append("![TTFT Comparison Across Probes and Prompts](charts/ttft_comparison.png)\n")
    out.append("![Reasoning-Effort Scaling (Low to XHigh)](charts/reasoning_scaling.png)\n")

    # -----------------------------------------------------------------------
    # 3. Table 1 — Sustained Decode & TTFT (P1_decode, Base Models)
    # -----------------------------------------------------------------------
    out.append("## 3. Table 1 — Standardized Sustained Decode & TTFT (`P1_decode`, Base Google Models)\n")
    if p1_base or any((m, "W0_cold") in by_key for m in base_ids):
        out.append(
            "| Model | Effort | Vis Decode tok/s (min–max) | E2E Vis tok/s | E2E Total tok/s | "
            "TTFT Vis s (min–max) | 1st Thought Summ. s* | Thought / Vis Tok | Total Time s | "
            "W0 Cold / Cached s (Cache%) | N |"
        )
        out.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")
        for mid in base_ids:
            g = by_key.get((mid, "P1_decode"))
            wc = by_key.get((mid, "W0_cold"))
            ww = by_key.get((mid, "W0_cached"))
            if not (g or wc or ww):
                continue
            ref = g or wc or ww
            fam_lbl = ref["family_label"]
            eff_lbl = ref["effort_label"]
            if g and g["n_valid"] > 0:
                m = g["metrics"]
                dec_s = fmt_med_range(m["visible_decode_tok_s"], 1, g["flag_decode_variance"])
                e2e_v = fmt_num(m["e2e_visible_tok_s"]["median"], 1)
                e2e_t = fmt_num(m["e2e_total_tok_s"]["median"], 1)
                ttft_v = fmt_med_range(m["t_first_vis_s"], 2, g["flag_ttft_variance"])
                ttft_th = fmt_num(m["t_first_thought_summary_s"]["median"], 2)
                tok_pair = f"{fmt_int(m['thought_tokens']['median'])} / {fmt_int(m['visible_tokens']['median'])}"
                tot_t = fmt_num(m["t_end_turn_s"]["median"], 2)
                n_str = str(g["n_valid"])
            else:
                dec_s = e2e_v = e2e_t = ttft_v = ttft_th = tok_pair = tot_t = "—"
                n_str = "0"

            w0_c = fmt_num(wc["metrics"]["t_first_vis_s"]["median"], 2) if wc else "—"
            w0_w = fmt_num(ww["metrics"]["t_first_vis_s"]["median"], 2) if ww else "—"
            c_hit = (
                wc["metrics"]["cache_hit_ratio"]["median"]
                if wc and wc["metrics"]["cache_hit_ratio"]["median"] is not None
                else None
            )
            w_hit = (
                ww["metrics"]["cache_hit_ratio"]["median"]
                if ww and ww["metrics"]["cache_hit_ratio"]["median"] is not None
                else None
            )
            if c_hit is not None and c_hit > 0.01 and w_hit is not None:
                w0_hit = f"{c_hit * 100:.0f}%→{w_hit * 100:.0f}%"
            elif w_hit is not None:
                w0_hit = f"{w_hit * 100:.0f}%"
            else:
                w0_hit = "—"
            w0_cell = f"{w0_c} / {w0_w} ({w0_hit})"

            out.append(
                f"| {fam_lbl} | {eff_lbl} | {dec_s} | {e2e_v} | {e2e_t} | {ttft_v} | "
                f"{ttft_th} | {tok_pair} | {tot_t} | {w0_cell} | {n_str} |"
            )

        # Cross-check note on 1st-chunk-adjusted decode speed
        diffs = []
        for g in p1_base:
            d0 = g["metrics"]["visible_decode_tok_s"]["median"]
            d1 = g["metrics"]["visible_decode_adj_tok_s"]["median"]
            if d0 and d1:
                diffs.append(abs(d1 - d0) / d0 * 100.0)
        adj_note = (
            f" Max 1st-chunk adjustment delta (`visible_decode_adj_tok_s` vs `visible_decode_tok_s`): **{max(diffs):.2f}%**."
            if diffs
            else ""
        )
        out.append(
            f"\n> `*` `1st Thought Summ. s` (`t_first_thought_summary_s`) is strictly an **upper bound** on first raw thought token "
            f"(ACP streams summarized thought paragraphs; `—` indicates 0 thought summary chunks). "
            f"`⚠` flags `max/min > 1.35` on `visible_decode_tok_s` or `> 2.0` on `t_first_vis_s`.{adj_note}\n"
        )
    else:
        out.append("_No base-model `P1_decode` trials present in this dataset._\n")

    # -----------------------------------------------------------------------
    # 4. Table 2 — Reasoning-Effort Scaling (P2_reasoning, Base Models)
    # -----------------------------------------------------------------------
    out.append("## 4. Table 2 — Reasoning-Effort Scaling (`P2_reasoning`, Base Google Models)\n")
    if p2_base:
        out.append(
            "| Model | Effort | Thought Tok | Vis Tok | TTFT Vis s (min–max) | "
            "1st Thought Summ. s* | Vis Decode tok/s (min–max) | E2E Total tok/s | "
            "Total Time s | P2 Accuracy (8GB=16s, 10GB=13s) | N |"
        )
        out.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | :---: |")
        for mid in base_ids:
            g = by_key.get((mid, "P2_reasoning"))
            if not g or g["n_valid"] == 0:
                continue
            m = g["metrics"]
            th_s = fmt_int(m["thought_tokens"]["median"])
            vi_s = fmt_int(m["visible_tokens"]["median"])
            ttft_v = fmt_med_range(m["t_first_vis_s"], 2, g["flag_ttft_variance"])
            ttft_th = fmt_num(m["t_first_thought_summary_s"]["median"], 2)
            dec_s = fmt_med_range(m["visible_decode_tok_s"], 1, g["flag_decode_variance"])
            e2e_t = fmt_num(m["e2e_total_tok_s"]["median"], 1)
            tot_t = fmt_num(m["t_end_turn_s"]["median"], 2)
            p2g = g.get("p2_grading")
            if p2g and p2g["n_graded"] > 0:
                acc = (
                    f"{p2g['correct_both']}/{p2g['n_graded']} "
                    f"({p2g['accuracy_both_pct']:.0f}%; 8GB:{p2g['correct_8gb']}, 10GB:{p2g['correct_10gb']})"
                )
            else:
                acc = "—"
            out.append(
                f"| {g['family_label']} | {g['effort_label']} | {th_s} | {vi_s} | "
                f"{ttft_v} | {ttft_th} | {dec_s} | {e2e_t} | {tot_t} | {acc} | {g['n_valid']} |"
            )

        # Compact within-family scaling multiplier table if any family has >=2 efforts
        scaling_rows = []
        for fam_key, fam_label, _, efforts in BASE_FAMILIES:
            present = [
                (eff, by_key[(f"{fam_key}-{eff}", "P2_reasoning")])
                for eff in efforts
                if (f"{fam_key}-{eff}", "P2_reasoning") in by_key
                and by_key[(f"{fam_key}-{eff}", "P2_reasoning")]["n_valid"] > 0
            ]
            if len(present) < 2:
                continue
            e_lo, g_lo = present[0]
            e_hi, g_hi = present[-1]

            def ratio_str(metric_k: str) -> str:
                v0 = g_lo["metrics"][metric_k]["median"]
                v1 = g_hi["metrics"][metric_k]["median"]
                if v0 is None or v1 is None:
                    return "—"
                if v0 == 0:
                    return f"0 → {int(round(v1)):,}"
                return f"{v1 / v0:.2f}×"

            scaling_rows.append(
                f"| {fam_label} | {EFFORT_LABELS[e_lo]} → {EFFORT_LABELS[e_hi]} | "
                f"{ratio_str('thought_tokens')} | {ratio_str('t_first_vis_s')} | "
                f"{ratio_str('visible_decode_tok_s')} | {ratio_str('t_end_turn_s')} |"
            )
        if scaling_rows:
            out.append("\n### Within-Family Effort Scaling Multipliers (`P2_reasoning`, Highest vs. Lowest Tested Effort)\n")
            out.append("| Model Family | Span | Thought Tok | TTFT Vis | Vis Decode tok/s | Total Time |")
            out.append("| :--- | :--- | ---: | ---: | ---: | ---: |")
            out.extend(scaling_rows)
        out.append(
            "\n> Note: `—` in `Vis Decode tok/s` indicates all visible tokens were flushed in a single ACP chunk (`t_last_vis_s == t_first_vis_s`, so inter-chunk visible decode rate is undefined; see `E2E Total tok/s`).\n"
        )
    else:
        out.append("_No base-model `P2_reasoning` trials present in this dataset._\n")

    # -----------------------------------------------------------------------
    # 5. Table 3 — Orchestrators (P1_decode + W0)
    # -----------------------------------------------------------------------
    out.append("## 5. Table 3 — Orchestrators (`P1_decode` + `W0`)\n")
    if orch_ids:
        out.append(
            "| Orchestrator | Vis Decode tok/s (min–max) | E2E Vis tok/s | E2E Total tok/s | "
            "TTFT Vis s (min–max) | 1st Thought Summ. s* | Thought / Vis Tok | Total Time s | "
            "W0 Cold / Cached s (Cache%) | N |"
        )
        out.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")
        for mid in orch_ids:
            g = by_key.get((mid, "P1_decode"))
            wc = by_key.get((mid, "W0_cold"))
            ww = by_key.get((mid, "W0_cached"))
            ref = g or wc or ww
            if not ref:
                continue
            if g and g["n_valid"] > 0:
                m = g["metrics"]
                dec_s = fmt_med_range(m["visible_decode_tok_s"], 1, g["flag_decode_variance"])
                e2e_v = fmt_num(m["e2e_visible_tok_s"]["median"], 1)
                e2e_t = fmt_num(m["e2e_total_tok_s"]["median"], 1)
                ttft_v = fmt_med_range(m["t_first_vis_s"], 2, g["flag_ttft_variance"])
                ttft_th = fmt_num(m["t_first_thought_summary_s"]["median"], 2)
                tok_pair = f"{fmt_int(m['thought_tokens']['median'])} / {fmt_int(m['visible_tokens']['median'])}"
                tot_t = fmt_num(m["t_end_turn_s"]["median"], 2)
                n_str = str(g["n_valid"])
            else:
                dec_s = e2e_v = e2e_t = ttft_v = ttft_th = tok_pair = tot_t = "—"
                n_str = "0"
            w0_c = fmt_num(wc["metrics"]["t_first_vis_s"]["median"], 2) if wc else "—"
            w0_w = fmt_num(ww["metrics"]["t_first_vis_s"]["median"], 2) if ww else "—"
            c_hit = (
                wc["metrics"]["cache_hit_ratio"]["median"]
                if wc and wc["metrics"]["cache_hit_ratio"]["median"] is not None
                else None
            )
            w_hit = (
                ww["metrics"]["cache_hit_ratio"]["median"]
                if ww and ww["metrics"]["cache_hit_ratio"]["median"] is not None
                else None
            )
            if c_hit is not None and c_hit > 0.01 and w_hit is not None:
                w0_hit = f"{c_hit * 100:.0f}%→{w_hit * 100:.0f}%"
            elif w_hit is not None:
                w0_hit = f"{w_hit * 100:.0f}%"
            else:
                w0_hit = "—"
            out.append(
                f"| {ref['display_name']} | {dec_s} | {e2e_v} | {e2e_t} | {ttft_v} | "
                f"{ttft_th} | {tok_pair} | {tot_t} | {w0_c} / {w0_w} ({w0_hit}) | {n_str} |"
            )
        out.append("")
    else:
        out.append("_No orchestrator trials present in this dataset._\n")

    # -----------------------------------------------------------------------
    # 6. Data Quality, Retries & Tool-Call Rejections
    # -----------------------------------------------------------------------
    out.append("## 6. Data Quality, Retries & Tool-Call Rejections\n")
    out.append("| Phase | Total | Valid | Invalid | Retries | Tool-Call Rejections |")
    out.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
    for pq in summary["phase_quality"]:
        out.append(
            f"| `{pq['phase']}` | {pq['n_total']} | {pq['n_valid']} | "
            f"{pq['n_invalid']} | {pq['n_retries']} | {pq['tool_calls_rejected']} |"
        )
    out.append("")

    if summary["invalid_records"]:
        out.append("### Excluded Invalid Trials\n")
        out.append("| Run ID | Model | Phase | Trial / Retry | Tool Calls | Visible Tok | Reason / Error |")
        out.append("| :--- | :--- | :--- | :---: | ---: | ---: | :--- |")
        for inv in summary["invalid_records"]:
            reason = inv.get("invalid_reason") or inv.get("error") or "unknown"
            out.append(
                f"| `{inv.get('run_id')}` | `{inv.get('model_id')}` | `{inv.get('phase')}` | "
                f"{inv.get('trial_idx')}/{inv.get('retry_idx')} | {inv.get('tool_calls_attempted')} | "
                f"{inv.get('visible_tokens')} | `{reason}` |"
            )
        out.append("")
    else:
        out.append(
            f"> Clean sweep: **0 invalid trials** and **0 tool-call rejections** across all {summary['total_rows']} recorded trials.\n"
        )

    # -----------------------------------------------------------------------
    # 7. Drift Check (Start vs. End of Sweep)
    # -----------------------------------------------------------------------
    out.append("## 7. Drift Check (Start vs. End of Sweep)\n")
    if summary["drift_checks"]:
        out.append(
            "| Anchor Model | Metric | Start (`P1_decode`) Median | End (`drift_end`) Median | Delta (%) | Status |"
        )
        out.append("| :--- | :--- | ---: | ---: | ---: | :--- |")
        metric_labels = {
            "visible_decode_tok_s": ("Visible Decode (tok/s)", 1),
            "t_first_vis_s": ("TTFT Visible (s)", 2),
            "t_end_turn_s": ("Total Time (s)", 2),
        }
        for dc in summary["drift_checks"]:
            for mk, (mlbl, dec) in metric_labels.items():
                c = dc["comparisons"][mk]
                dp = c["delta_pct"]
                status = (
                    "Stationary (≤10%)"
                    if dp is not None and abs(dp) <= 10.0
                    else ("Moderate drift (10–20%)" if dp is not None and abs(dp) <= 20.0 else "Noticeable drift (>20%)")
                )
                dp_s = f"{dp:+.1f}%" if dp is not None else "—"
                out.append(
                    f"| {dc['display_name']} (n={dc['start_n_valid']}→{dc['end_n_valid']}) | "
                    f"{mlbl} | {fmt_num(c['start_median'], dec)} | {fmt_num(c['end_median'], dec)} | {dp_s} | {status} |"
                )
        out.append("")
    else:
        out.append("_No `drift_end` trials present in this dataset._\n")

    # -----------------------------------------------------------------------
    # 8. Methodology & Metric Definitions
    # -----------------------------------------------------------------------
    all_in_toks = [
        (g["metrics"]["input_tokens"]["median"] or 0.0)
        + (g["metrics"]["cached_read_tokens"]["median"] or 0.0)
        for g in summary["groups"]
        if g["phase"] in ("P1_decode", "W0_cold")
        and g["metrics"]["input_tokens"]["median"] is not None
    ]
    in_tok_note = (
        f"~{int(round(statistics.median(all_in_toks))):,} input tokens"
        if all_in_toks
        else "~10,500 input tokens"
    )
    out.append("## 8. Methodology & Metric Definitions\n")
    out.append(
        f"- **Harness & Isolation**: Single persistent `agy acp --stdio` process (JSON-RPC 2.0, unsmoothed backend chunks, `concurrency=1`, `1.5s` cooldown). "
        f"Every `P1_decode`, `P2_reasoning`, and `drift_end` trial executes in a fresh isolated `session/new` → `session/set_model` → `session/prompt` → `session/close` conversation with a unique `[Run-Nonce]` and explicit zero-tool guardrails (any `tool_call` or `session/request_permission` triggers immediate `session/cancel` and `valid=false`).\n"
        f"- **Input Context & Cache Behavior**: Antigravity attaches its standard agent system prompt + tool schema ({in_tok_note} per Turn-1 call). "
        f"Fresh sessions include per-conversation metadata so cross-session prompt caching is typically cold (`W0_cold`, `P1_decode`, `P2_reasoning`), reflecting real Turn-1 agent TTFT. "
        f"`W0_cached` executes Turn 2 inside the same `W0` session to measure warm/cached Turn-2 TTFT and `cache_hit_ratio = cached_read_tokens / (input_tokens + cached_read_tokens)`.\n"
        f"- **Exact Token Math**: ACP reports exact API counts where `input_tokens` is uncached prompt tokens, `output_tokens` **includes** `thought_tokens`, and `total_tokens = input_tokens + cached_read_tokens + output_tokens`. Thus **`visible_tokens = output_tokens - thought_tokens`**.\n"
        f"- **Headline Metric Formulas**:\n"
        f"  - **`visible_decode_tok_s`** (gold-standard sustained decode speed): `visible_tokens / (t_last_vis_s - t_first_vis_s)` — isolates visible generation throughput without thinking or post-stream teardown overhead. Also cross-checked against 1st-chunk-adjusted `visible_decode_adj_tok_s` and `visible_decode_end_tok_s` in `summary.csv`.\n"
        f"  - **`ttft_visible_s`** (`t_first_vis_s`): Time from `session/prompt` dispatch to first streamed visible answer chunk. Equals pure prefill + queue TTFT when `thought_tokens == 0`, and includes full thinking duration when `thought_tokens > 0`.\n"
        f"  - **`e2e_visible_tok_s`** = `visible_tokens / t_end_turn_s`; **`e2e_total_tok_s`** = `output_tokens / t_end_turn_s`.\n"
        f"- **Critical Thought-Summary Caveat**: ACP `agent_thought_chunk` events emit **summarized thought paragraphs**, NOT individual raw thinking tokens. Accordingly, `t_first_thought_summary_s` is reported strictly as an **upper bound** on first-thought TTFT, and `thinking_decode_tok_s` is intentionally **not** computed from summary-chunk timestamps (which would omit the initial batch of raw thoughts and artificially inflate thinking tok/s).\n"
        f"- **Aggregation & Variance Flags**: Headline tables report the **median** (with **min–max** range when `N ≥ 2`) across `valid == true` trials; **mean** is additionally written to `summary.json` and `summary.csv`. Cells are flagged `⚠` when `max/min > 1.35` on `visible_decode_tok_s` or `max/min > 2.0` on `t_first_vis_s`.\n"
    )

    return "\n".join(out)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze Antigravity Google model benchmark JSONL and generate tables + PNG charts."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_RESULTS_DIR / "raw_trials.jsonl",
        help="Path to input trials JSONL file.",
    )
    parser.add_argument(
        "--outdir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="Output directory for summary.json, summary.csv, report.md, and charts/*.png.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if not args.input.exists():
        print(f"ERROR: Input JSONL not found: {args.input}", file=sys.stderr)
        return 1

    records = load_jsonl(args.input)
    if not records:
        print(f"ERROR: Input JSONL is empty: {args.input}", file=sys.stderr)
        return 1

    args.outdir.mkdir(parents=True, exist_ok=True)
    charts_dir = args.outdir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    summary = summarize_records(records, args.input)

    summary_json_path = args.outdir / "summary.json"
    summary_csv_path = args.outdir / "summary.csv"
    report_md_path = args.outdir / "report.md"

    summary_json_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    write_summary_csv(summary, summary_csv_path)

    build_decode_chart(summary, charts_dir / "decode_tok_s.png")
    build_ttft_chart(summary, charts_dir / "ttft_comparison.png")
    build_reasoning_scaling_chart(summary, charts_dir / "reasoning_scaling.png")

    report_md = build_report_md(summary)
    report_md_path.write_text(report_md, encoding="utf-8")

    print(f"Analyzed {summary['total_rows']} rows ({summary['valid_rows']} valid, {summary['invalid_rows']} invalid).")
    print(f"Wrote: {summary_json_path}")
    print(f"Wrote: {summary_csv_path}")
    print(f"Wrote: {report_md_path}")
    print(f"Wrote: {charts_dir / 'decode_tok_s.png'}")
    print(f"Wrote: {charts_dir / 'ttft_comparison.png'}")
    print(f"Wrote: {charts_dir / 'reasoning_scaling.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
