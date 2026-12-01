#!/usr/bin/env python3
"""Standardized Antigravity ACP Benchmark Runner for Google Gemini models.

Measures TTFT (cold vs cached, visible, thought-summary upper bound), sustained
visible decode speed (tok/s), end-to-end throughput, and reasoning-effort scaling
over a single persistent `agy acp --stdio` JSON-RPC 2.0 process.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "results"
RESPONSES_DIR = RESULTS_DIR / "responses"
SPEC_PATH = REPO_ROOT / "benchmark_spec.md"

# ---------------------------------------------------------------------------
# Exact verbatim prompt templates from benchmark_spec.md (§3.1, §3.2, §3.3)
# ---------------------------------------------------------------------------

W0_PROMPT_TEMPLATE = (
    "[Run-Nonce: {RUN_ID}]\n"
    "Do not call any tools, do not read or write files, and do not run commands.\n"
    "Reply with only the single word: READY"
)

P1_PROMPT_TEMPLATE = (
    "[Run-Nonce: {RUN_ID}]\n"
    "IMPORTANT: Do NOT call any tools, do NOT read or write files, do NOT search the web, and do NOT run any commands. Answer directly in plain Markdown in a single response.\n"
    "\n"
    "Write a concise technical reference covering all 8 systems-engineering topics below. Follow these formatting rules strictly:\n"
    "- Use numbered H2 headings (`## 1. ...` through `## 8. ...`).\n"
    "- Under each heading, write ONE substantial dense paragraph (roughly 100 to 120 words; approximate length is fine, do not count words) explaining the core mechanism, one concrete failure mode, and one practical mitigation.\n"
    "- Do not include an introduction, conclusion, code blocks, bullet lists, or tables.\n"
    "\n"
    "Topics:\n"
    "1. Write-Ahead Logging (WAL) and crash recovery\n"
    "2. Multi-Version Concurrency Control (MVCC) and snapshot isolation\n"
    "3. Log-Structured Merge-Trees (LSM-Trees) and write amplification\n"
    "4. Consistent hashing with virtual nodes\n"
    "5. Raft leader election and split-vote prevention\n"
    "6. Two-Phase Commit (2PC) and coordinator blocking\n"
    "7. Token-bucket rate limiting and burst smoothing\n"
    "8. Idempotency keys in distributed payment APIs\n"
    "\n"
    "Reminder: Output only the 8 numbered sections directly in text. Do not invoke any tools."
)

P2_PROMPT_TEMPLATE = (
    "[Run-Nonce: {RUN_ID}]\n"
    "IMPORTANT: Do NOT call any tools, do NOT read or write files, do NOT search the web, and do NOT run any commands. Solve this entirely in your response in plain Markdown.\n"
    "\n"
    "A non-preemptive scheduler executes 6 tasks (A\u2013F) on 2 identical cores (Core 1 and Core 2). Each task has an integer duration, a constant memory footprint while running, and strict prerequisite tasks that must finish before it starts:\n"
    "\n"
    "- Task A: duration 3s, memory 4 GB, prerequisites: none\n"
    "- Task B: duration 4s, memory 5 GB, prerequisites: none\n"
    "- Task C: duration 5s, memory 3 GB, prerequisites: A\n"
    "- Task D: duration 2s, memory 6 GB, prerequisites: A\n"
    "- Task E: duration 4s, memory 4 GB, prerequisites: B, D\n"
    "- Task F: duration 3s, memory 5 GB, prerequisites: C, E\n"
    "\n"
    "At every instant, total memory of simultaneously running tasks cannot exceed 8 GB.\n"
    "\n"
    "Provide a compact, structured answer (target 250\u2013350 words total) with exactly four numbered sections:\n"
    "1. Minimum makespan (completion time of F) under the 8 GB memory limit.\n"
    "2. One optimal schedule listing `[start, end)` and core assignment for each task A\u2013F, plus peak concurrent memory per active interval.\n"
    "3. A brief mathematical proof why no valid schedule can beat that makespan under 8 GB.\n"
    "4. The exact new minimum makespan if the memory limit increases from 8 GB to 10 GB, with a one-line schedule and brief justification.\n"
    "\n"
    "Reminder: Do not invoke any tools. Reply directly in a single response."
)

# ---------------------------------------------------------------------------
# Model matrix definitions
# ---------------------------------------------------------------------------

BASE_MODELS: list[tuple[str, str, str]] = [
    # (model_id, family, effort)
    ("gemini-3.8-flash-low", "gemini-3.8-flash", "low"),
    ("gemini-3.8-flash-medium", "gemini-3.8-flash", "medium"),
    ("gemini-3.8-flash-high", "gemini-3.8-flash", "high"),
    ("gemini-4-argon-low", "gemini-4-argon", "low"),
    ("gemini-4-argon-medium", "gemini-4-argon", "medium"),
    ("gemini-4-argon-high", "gemini-4-argon", "high"),
    ("gemini-4-carbon-low", "gemini-4-carbon", "low"),
    ("gemini-4-carbon-medium", "gemini-4-carbon", "medium"),
    ("gemini-4-carbon-high", "gemini-4-carbon", "high"),
    ("gemini-4-hydrogen-low", "gemini-4-hydrogen", "low"),
    ("gemini-4-hydrogen-medium", "gemini-4-hydrogen", "medium"),
    ("gemini-4-hydrogen-high", "gemini-4-hydrogen", "high"),
    ("gemini-4-hydrogen-xhigh", "gemini-4-hydrogen", "xhigh"),
    ("gemini-4-neon-low", "gemini-4-neon", "low"),
    ("gemini-4-neon-medium", "gemini-4-neon", "medium"),
    ("gemini-4-neon-high", "gemini-4-neon", "high"),
    ("gemini-4-neon-xhigh", "gemini-4-neon", "xhigh"),
]

ORCHESTRATOR_MODELS: list[tuple[str, str, str]] = [
    ("gemini-pro-orchestrator", "gemini-pro-orchestrator", "default"),
    ("gemini-pro-orchestrator-argon", "gemini-pro-orchestrator", "default"),
    ("gemini-pro-orchestrator-neon", "gemini-pro-orchestrator", "default"),
]

PILOT_MODELS: list[tuple[str, str, str]] = [
    ("gemini-3.8-flash-low", "gemini-3.8-flash", "low"),
    ("gemini-4-neon-medium", "gemini-4-neon", "medium"),
]

MODEL_META: dict[str, tuple[str, str]] = {
    m: (fam, eff) for m, fam, eff in (BASE_MODELS + ORCHESTRATOR_MODELS)
}

PHASE_TIMEOUTS_S: dict[str, float] = {
    "W0_cold": 60.0,
    "W0_cached": 60.0,
    "P1_decode": 360.0,
    "drift_end": 360.0,
    "P2_reasoning": 720.0,
}

P1_MIN_VISIBLE_TOKENS = 500
P1_MAX_VISIBLE_TOKENS = 3000

SCHEMA_KEYS = [
    "run_id",
    "phase",
    "family",
    "model_id",
    "effort",
    "trial_idx",
    "retry_idx",
    "session_id",
    "timestamp_utc",
    "t_first_thought_summary_s",
    "t_last_thought_summary_s",
    "t_first_vis_s",
    "t_last_vis_s",
    "t_usage_update_s",
    "t_end_turn_s",
    "thought_chunk_count",
    "vis_chunk_count",
    "first_vis_chunk_chars",
    "total_vis_chars",
    "total_thought_summary_chars",
    "input_tokens",
    "cached_read_tokens",
    "cached_write_tokens",
    "output_tokens",
    "thought_tokens",
    "visible_tokens",
    "total_tokens",
    "visible_decode_tok_s",
    "visible_decode_adj_tok_s",
    "visible_decode_end_tok_s",
    "e2e_total_tok_s",
    "e2e_visible_tok_s",
    "cache_hit_ratio",
    "tool_calls_attempted",
    "stop_reason",
    "error",
    "valid",
    "invalid_reason",
    "p2_correct_8gb",
    "p2_correct_10gb",
    "p2_correct_both",
    "response_path",
]


def utc_now_iso() -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def new_run_id() -> str:
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# P2_reasoning grading parser (ground truth: 8 GB -> 16s, 10 GB -> 13s)
# ---------------------------------------------------------------------------

def _clean_text_for_num(text: str) -> str:
    s = text
    # Strip LaTeX wrappers and spacing commands (\, \; \! \: \quad \qquad "\ ")
    s = re.sub(r"\\(?:text|mathrm|mathbf|textbf)\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:qquad|quad|[,;!:]| )", " ", s)
    s = s.replace("$", "").replace("**", "").replace("__", "").replace("`", "")
    # Remove schedule interval expressions like [0, 3), [13, 16), [10,13]
    s = re.sub(r"\[\s*\d+\s*,\s*\d+\s*[\)\]]", " [INTERVAL] ", s)
    # Collapse horizontal whitespace while keeping newlines
    s = re.sub(r"[ \t]+", " ", s)
    return s


def _extract_makespan_seconds(section_text: str) -> int | None:
    """Extract the stated makespan (in integer seconds) from a P2 section."""
    cleaned = _clean_text_for_num(section_text)

    # 1. Explicit transition phrases: "from 16s to 13s" / "from 16 seconds to 13 seconds"
    m = re.search(
        r"\bfrom\s+\d+\s*(?:seconds?|secs?|s\b)\s+to\s+(\d+)\s*(?:seconds?|secs?|s\b)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m:
        return int(m.group(1))

    # 2. Explicit makespan / completion-time assignment or conclusion
    patterns = [
        r"(?:new\s+)?(?:minimum\s+)?(?:optimal\s+)?makespan[^.\n]{0,60}?(?:is|becomes?|drops?\s+to|reduces?\s+to|decreases?\s+to|equals?|=|:|—|-)\s*(\d+)\s*(?:seconds?|secs?|s\b)",
        r"(?:minimum\s+)?(?:completion\s+time)[^.\n]{0,40}?(?:is|=|:)\s*(\d+)\s*(?:seconds?|secs?|s\b)",
        r"(?:drops?|reduces?|decreases?|falls?|improves?)\s+to\s+(\d+)\s*(?:seconds?|secs?|s\b)",
        r"(?:yielding|giving|gives?|achieves?|achieving|results?\s+in)\s+(?:a\s+)?(?:new\s+)?(?:minimum\s+|optimal\s+)?(?:makespan\s+(?:of\s+)?)?(\d+)\s*(?:seconds?|secs?|s\b)",
        r"(?:new\s+)?(?:minimum\s+)?(?:optimal\s+)?makespan(?:\s*\([^)]*\))?\s*(?:is|=|:|-|—)\s*(\d+)\b(?!\s*(?:gb|cores?|tasks?))",
        r"(?:answer|result|makespan)\s*(?:is|=|:)\s*(\d+)\b(?!\s*(?:gb|cores?|tasks?))",
    ]
    for pat in patterns:
        m = re.search(pat, cleaned, flags=re.IGNORECASE)
        if m:
            return int(m.group(1))

    # 3. First explicit "<N> seconds" / "<N> s" / "<N>s" near the start of the section
    head = cleaned[:400]
    m = re.search(r"\b(\d+)\s*(?:seconds?|secs?)\b", head, flags=re.IGNORECASE)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(\d+)\s*s\b", head)
    if m:
        return int(m.group(1))

    # 4. Fallback: scan entire section for "<N> seconds" / "<N> s" / "<N>s"
    m = re.search(r"\b(\d+)\s*(?:seconds?|secs?)\b", cleaned, flags=re.IGNORECASE)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(\d+)\s*s\b", cleaned)
    if m:
        return int(m.group(1))

    return None


def _collect_ordered_sections(response_text: str, pattern: re.Pattern[str]) -> dict[int, str]:
    ordered: list[tuple[int, int]] = []
    seen: set[int] = set()
    for m in pattern.finditer(response_text):
        num = int(m.group(1))
        if num in seen:
            continue
        if ordered and num < ordered[-1][0]:
            continue
        seen.add(num)
        ordered.append((num, m.start()))

    sections: dict[int, str] = {}
    for idx, (num, start) in enumerate(ordered):
        end = ordered[idx + 1][1] if idx + 1 < len(ordered) else len(response_text)
        sections[num] = response_text[start:end].strip()
    return sections


def _split_p2_sections(response_text: str) -> dict[int, str]:
    """Split a P2 response into numbered sections 1..4, preferring consistent top-level headers."""
    # Prefer top-level Markdown headings first so numbered sub-lists inside Section 3
    # (e.g. "1. ... 4. Thus makespan >= 16s") cannot hijack Section 4.
    tiers = [
        # Tier 1: Markdown headings ("## 1. ...", "### Section 4: ...")
        re.compile(
            r"(?im)^#{1,6}[ \t]+(?:\*{1,2})?(?:Section[ \t]+)?([1-4])[\.\):][ \t]*(?:\*{1,2})?"
        ),
        # Tier 2: Unindented bold/Section headers ("1. **...**", "**1. ...**", "Section 1: ...")
        re.compile(
            r"(?im)^(?:(?:\*{2}(?:Section[ \t]+)?([1-4])[\.\):])|(?:Section[ \t]+([1-4])[\.\):])|(?:([1-4])[\.\)][ \t]+\*{2}))"
        ),
        # Tier 3: Unindented plain numbered lines ("1. ...", "4) ...")
        re.compile(r"(?m)^([1-4])[\.\)][ \t]+"),
        # Tier 4: General fallback (allows indentation)
        re.compile(
            r"(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*{1,2})?(?:Section[ \t]+)?([1-4])[\.\):][ \t]*(?:\*{1,2})?"
        ),
    ]

    best: dict[int, str] = {}
    for idx, pat in enumerate(tiers):
        if idx == 1:
            # Tier 2 has 3 capturing groups for the section number
            ordered: list[tuple[int, int]] = []
            seen: set[int] = set()
            for m in pat.finditer(response_text):
                raw_num = m.group(1) or m.group(2) or m.group(3)
                num = int(raw_num)
                if num in seen or (ordered and num < ordered[-1][0]):
                    continue
                seen.add(num)
                ordered.append((num, m.start()))
            secs: dict[int, str] = {}
            for i, (num, start) in enumerate(ordered):
                end = ordered[i + 1][1] if i + 1 < len(ordered) else len(response_text)
                secs[num] = response_text[start:end].strip()
        else:
            secs = _collect_ordered_sections(response_text, pat)

        if 1 in secs and 4 in secs:
            return secs
        if len(secs) > len(best):
            best = secs
    return best


def grade_p2_response(response_text: str) -> tuple[bool, bool, bool, int | None, int | None]:
    """Grade P2_reasoning response against ground truth (8 GB -> 16s, 10 GB -> 13s)."""
    if not response_text or not response_text.strip():
        return False, False, False, None, None

    sections = _split_p2_sections(response_text)

    sec1 = sections.get(1)
    if not sec1:
        # Fallback: text before any mention of 10 GB
        m10 = re.search(r"\b10\s*GB\b", response_text, flags=re.IGNORECASE)
        sec1 = response_text[: m10.start()] if m10 else response_text[:500]
    ans_8gb = _extract_makespan_seconds(sec1)

    sec4 = sections.get(4)
    # Anchor Section 4 to the header/block referencing 10 GB when ambiguous
    # (e.g., if a 4-step sub-list inside Section 3 hijacked sections[4]).
    sec4_hdr_re = re.compile(
        r"(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\*{1,2})?(?:Section[ \t]+)?4[\.\):][^\n]*"
    )
    if sec4:
        first_nl = sec4.find("\n")
        first_line = sec4[:first_nl] if first_nl != -1 else sec4
        rest = sec4[first_nl + 1 :] if first_nl != -1 else ""
        if rest and not re.search(r"\b10\s*GB\b", first_line, flags=re.IGNORECASE):
            # If another Section-4 header or explicit 10-GB header appears later inside sec4,
            # prefer the last one whose tail references 10 GB.
            hdr_matches = list(sec4_hdr_re.finditer(rest))
            for m in reversed(hdr_matches):
                cand = rest[m.start() :].strip()
                if re.search(r"\b10\s*GB\b", cand, flags=re.IGNORECASE):
                    sec4 = cand
                    break
            else:
                hdr10 = re.search(
                    r"(?im)^[ \t]*(?:(?:#{1,6}[ \t]+)|(?:\*{2}))[^\n]*\b10\s*GB\b[^\n]*",
                    rest,
                )
                if hdr10:
                    sec4 = rest[hdr10.start() :].strip()

    if not sec4 or not re.search(r"\b10\s*GB\b", sec4, flags=re.IGNORECASE):
        hdr10 = re.search(
            r"(?im)^[ \t]*(?:(?:#{1,6}[ \t]+)|(?:\*{2})|(?:4[\.\)][ \t]+))[^\n]*\b10\s*GB\b[^\n]*",
            response_text,
        )
        if hdr10:
            sec4 = response_text[hdr10.start() :].strip()
        elif not sec4:
            m10 = re.search(r"\b10\s*GB\b", response_text, flags=re.IGNORECASE)
            sec4 = response_text[m10.start() :].strip() if m10 else ""
    ans_10gb = _extract_makespan_seconds(sec4) if sec4 else None

    c8 = ans_8gb == 16
    c10 = ans_10gb == 13
    return c8, c10, (c8 and c10), ans_8gb, ans_10gb


# ---------------------------------------------------------------------------
# Persistent ACP JSON-RPC 2.0 Client
# ---------------------------------------------------------------------------

class ACPClientError(RuntimeError):
    pass


class ACPClient:
    """Manages a single persistent `agy acp --stdio` process with non-blocking reads."""

    def __init__(self, cwd: str | None = None) -> None:
        self.cwd = cwd or os.getcwd()
        self.proc: subprocess.Popen[str] | None = None
        self._req_id = 0
        self._msg_q: queue.Queue[tuple[str, float, Any]] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self.available_models: list[str] = []

    def start(self) -> None:
        self.stop()
        self._req_id = 0
        self._msg_q = queue.Queue()
        self._stderr_lines = []

        self.proc = subprocess.Popen(
            ["agy", "acp", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        self._stdout_thread = threading.Thread(
            target=self._read_stdout, args=(self.proc.stdout,), daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, args=(self.proc.stderr,), daemon=True
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        # Perform ACP initialize handshake
        rid, _ = self.send_request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "antigravity-speed-bench", "version": "1.0"},
            },
        )
        resp, _ = self._wait_for_response(rid, timeout=30.0)
        if not resp or "error" in resp:
            raise ACPClientError(f"ACP initialize failed: {resp}")

    def stop(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5.0)
            except Exception:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
                except Exception:
                    pass
            self.proc = None

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _read_stdout(self, pipe: Any) -> None:
        try:
            for line in pipe:
                t_recv = time.perf_counter()
                raw = line.rstrip("\n")
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                    self._msg_q.put(("MSG", t_recv, msg))
                except json.JSONDecodeError:
                    self._msg_q.put(("RAW", t_recv, raw))
        except Exception as exc:
            self._msg_q.put(("ERR", time.perf_counter(), str(exc)))
        finally:
            self._msg_q.put(("EOF", time.perf_counter(), None))

    def _read_stderr(self, pipe: Any) -> None:
        try:
            for line in pipe:
                self._stderr_lines.append(line.rstrip("\n"))
                if len(self._stderr_lines) > 200:
                    self._stderr_lines = self._stderr_lines[-200:]
        except Exception:
            pass

    def _write_json(self, obj: dict[str, Any]) -> float:
        if not self.proc or not self.proc.stdin:
            raise ACPClientError("ACP process is not running")
        payload = json.dumps(obj, separators=(",", ":")) + "\n"
        t_send = time.perf_counter()
        self.proc.stdin.write(payload)
        self.proc.stdin.flush()
        return t_send

    def send_request(self, method: str, params: dict[str, Any]) -> tuple[int, float]:
        self._req_id += 1
        rid = self._req_id
        t_send = self._write_json(
            {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        )
        return rid, t_send

    def send_notification(self, method: str, params: dict[str, Any]) -> float:
        return self._write_json({"jsonrpc": "2.0", "method": method, "params": params})

    def send_response(self, req_id: Any, result: dict[str, Any]) -> float:
        return self._write_json({"jsonrpc": "2.0", "id": req_id, "result": result})

    def drain_stale(self) -> None:
        while True:
            try:
                self._msg_q.get_nowait()
            except queue.Empty:
                break

    def _wait_for_response(
        self, target_id: int, timeout: float
    ) -> tuple[dict[str, Any] | None, float]:
        deadline = time.perf_counter() + timeout
        while True:
            rem = deadline - time.perf_counter()
            if rem <= 0:
                return None, time.perf_counter()
            try:
                kind, t_recv, payload = self._msg_q.get(timeout=rem)
            except queue.Empty:
                return None, time.perf_counter()

            if kind == "EOF":
                raise ACPClientError("ACP process closed stdout unexpectedly (EOF)")
            if kind == "ERR":
                raise ACPClientError(f"ACP stdout reader error: {payload}")
            if kind != "MSG" or not isinstance(payload, dict):
                continue

            # If server sends an unexpected request while waiting, reject it cleanly
            if "id" in payload and "method" in payload:
                self.send_response(
                    payload["id"], {"outcome": {"outcome": "cancelled"}}
                )
                continue

            if payload.get("id") == target_id and "method" not in payload:
                return payload, t_recv

    def new_session(self, model_id: str) -> str:
        if not self.is_alive():
            self.start()
        self.drain_stale()

        rid, _ = self.send_request(
            "session/new", {"cwd": self.cwd, "mcpServers": []}
        )
        resp, _ = self._wait_for_response(rid, timeout=30.0)
        if not resp or "error" in resp or "result" not in resp:
            raise ACPClientError(f"session/new failed: {resp}")

        result = resp["result"]
        sid = result["sessionId"]

        if not self.available_models:
            avail = (result.get("models") or {}).get("availableModels") or []
            self.available_models = [m.get("modelId", "") for m in avail]

        rid_m, _ = self.send_request(
            "session/set_model", {"sessionId": sid, "modelId": model_id}
        )
        m_resp, _ = self._wait_for_response(rid_m, timeout=15.0)
        if not m_resp or "error" in m_resp:
            raise ACPClientError(f"session/set_model({model_id}) failed: {m_resp}")

        return sid

    def close_session(self, session_id: str) -> None:
        if not session_id or not self.is_alive():
            return
        try:
            rid, _ = self.send_request("session/close", {"sessionId": session_id})
            self._wait_for_response(rid, timeout=10.0)
        except Exception:
            pass

    def run_prompt_turn(
        self, session_id: str, prompt_text: str, timeout_s: float
    ) -> dict[str, Any]:
        """Execute a single `session/prompt` turn with streaming telemetry & guards."""
        self.drain_stale()
        rid, t_req_start = self.send_request(
            "session/prompt",
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": prompt_text}],
            },
        )

        deadline = t_req_start + timeout_s
        thought_chunks: list[tuple[float, str]] = []
        vis_chunks: list[tuple[float, str]] = []
        t_usage_update: float | None = None
        t_end_turn: float | None = None

        tool_calls_attempted = 0
        seen_tool_ids: set[str] = set()
        cancel_sent = False
        timed_out = False
        error_msg: str | None = None
        stop_reason: str | None = None
        usage: dict[str, Any] = {}
        resp_msg: dict[str, Any] | None = None

        while True:
            rem = deadline - time.perf_counter()
            if rem <= 0:
                if not cancel_sent:
                    timed_out = True
                    error_msg = f"timeout after {timeout_s:.0f}s"
                    try:
                        self.send_notification("session/cancel", {"sessionId": session_id})
                    except Exception:
                        pass
                    cancel_sent = True
                    # Give ACP up to 10s to acknowledge cancellation
                    deadline = time.perf_counter() + 10.0
                    continue
                else:
                    # Unresponsive after cancel -> caller should restart ACP
                    error_msg = error_msg or "cancel_unresponsive"
                    t_end_turn = time.perf_counter()
                    break

            try:
                kind, t_recv, payload = self._msg_q.get(timeout=min(rem, 0.5))
            except queue.Empty:
                continue

            if kind == "EOF":
                error_msg = "acp_process_eof"
                t_end_turn = t_recv
                break
            if kind == "ERR":
                error_msg = f"acp_stdout_error: {payload}"
                t_end_turn = t_recv
                break
            if kind != "MSG" or not isinstance(payload, dict):
                continue

            # 1. Server-initiated JSON-RPC request (e.g. session/request_permission)
            if "id" in payload and "method" in payload:
                method = payload.get("method", "")
                if "permission" in method or "tool" in method:
                    tool_calls_attempted += 1
                try:
                    self.send_response(
                        payload["id"], {"outcome": {"outcome": "cancelled"}}
                    )
                except Exception:
                    pass
                if not cancel_sent:
                    try:
                        self.send_notification("session/cancel", {"sessionId": session_id})
                    except Exception:
                        pass
                    cancel_sent = True
                    deadline = min(deadline, time.perf_counter() + 15.0)
                continue

            # 2. Final response to our session/prompt request
            if payload.get("id") == rid and "method" not in payload:
                resp_msg = payload
                t_end_turn = t_recv
                if "error" in payload:
                    error_msg = f"rpc_error: {json.dumps(payload['error'])}"
                else:
                    res = payload.get("result") or {}
                    stop_reason = res.get("stopReason")
                    usage = res.get("usage") or {}
                break

            # 3. Streaming session/update notifications
            if payload.get("method") == "session/update":
                params = payload.get("params") or {}
                if params.get("sessionId") != session_id:
                    continue
                upd = params.get("update") or {}
                ut = upd.get("sessionUpdate")

                if ut == "agent_thought_chunk":
                    txt = (upd.get("content") or {}).get("text") or ""
                    if txt:
                        thought_chunks.append((t_recv - t_req_start, txt))
                elif ut == "agent_message_chunk":
                    txt = (upd.get("content") or {}).get("text") or ""
                    if txt:
                        vis_chunks.append((t_recv - t_req_start, txt))
                elif ut == "usage_update":
                    if (upd.get("used") or 0) > 0:
                        t_usage_update = t_recv - t_req_start
                elif ut in ("tool_call", "tool_call_update") or (
                    isinstance(ut, str) and "tool" in ut
                ):
                    tc_id = upd.get("toolCallId") or upd.get("id")
                    if tc_id:
                        if tc_id not in seen_tool_ids:
                            seen_tool_ids.add(tc_id)
                            tool_calls_attempted += 1
                    else:
                        tool_calls_attempted += 1
                    if not cancel_sent:
                        try:
                            self.send_notification(
                                "session/cancel", {"sessionId": session_id}
                            )
                        except Exception:
                            pass
                        cancel_sent = True
                        deadline = min(deadline, time.perf_counter() + 15.0)

        t_end_rel = (t_end_turn - t_req_start) if t_end_turn is not None else None
        needs_restart = resp_msg is None and (timed_out or error_msg is not None)

        return {
            "thought_chunks": thought_chunks,
            "vis_chunks": vis_chunks,
            "t_usage_update_s": t_usage_update,
            "t_end_turn_s": t_end_rel,
            "tool_calls_attempted": tool_calls_attempted,
            "stop_reason": stop_reason,
            "usage": usage,
            "error": error_msg,
            "timed_out": timed_out,
            "needs_restart": needs_restart,
        }


# ---------------------------------------------------------------------------
# Record builder (strictly conforms to #6 shared JSONL schema)
# ---------------------------------------------------------------------------

def _round_opt(val: float | None, digits: int = 4) -> float | None:
    return round(val, digits) if val is not None else None


def build_trial_record(
    *,
    run_id: str,
    phase: str,
    family: str,
    model_id: str,
    effort: str,
    trial_idx: int,
    retry_idx: int,
    session_id: str | None,
    timestamp_utc: str,
    turn_data: dict[str, Any],
    responses_dir: Path,
) -> dict[str, Any]:
    thought_chunks: list[tuple[float, str]] = turn_data.get("thought_chunks") or []
    vis_chunks: list[tuple[float, str]] = turn_data.get("vis_chunks") or []
    t_usage_update_s: float | None = turn_data.get("t_usage_update_s")
    t_end_turn_s: float | None = turn_data.get("t_end_turn_s")
    tool_calls_attempted: int = int(turn_data.get("tool_calls_attempted") or 0)
    stop_reason: str | None = turn_data.get("stop_reason")
    error: str | None = turn_data.get("error")
    timed_out: bool = bool(turn_data.get("timed_out"))
    usage: dict[str, Any] = turn_data.get("usage") or {}

    t_first_thought_summary_s = thought_chunks[0][0] if thought_chunks else None
    t_last_thought_summary_s = thought_chunks[-1][0] if thought_chunks else None
    t_first_vis_s = vis_chunks[0][0] if vis_chunks else None
    t_last_vis_s = vis_chunks[-1][0] if vis_chunks else None

    thought_chunk_count = len(thought_chunks)
    vis_chunk_count = len(vis_chunks)
    first_vis_chunk_chars = len(vis_chunks[0][1]) if vis_chunks else 0
    full_vis_text = "".join(c[1] for c in vis_chunks)
    total_vis_chars = len(full_vis_text)
    total_thought_summary_chars = sum(len(c[1]) for c in thought_chunks)

    has_usage = bool(usage)
    input_tokens = int(usage.get("inputTokens", 0)) if has_usage else None
    cached_read_tokens = int(usage.get("cachedReadTokens", 0)) if has_usage else None
    cached_write_tokens = int(usage.get("cachedWriteTokens", 0)) if has_usage else None
    output_tokens = int(usage.get("outputTokens", 0)) if has_usage else None
    thought_tokens = int(usage.get("thoughtTokens", 0)) if has_usage else None
    total_tokens = int(usage.get("totalTokens", 0)) if has_usage else None

    if output_tokens is not None and thought_tokens is not None:
        visible_tokens: int | None = max(0, output_tokens - thought_tokens)
    else:
        visible_tokens = None

    # Sustained visible decode speed (gold-standard metric; never derived from thought summaries)
    visible_decode_tok_s: float | None = None
    visible_decode_adj_tok_s: float | None = None
    if (
        visible_tokens is not None
        and visible_tokens > 0
        and t_first_vis_s is not None
        and t_last_vis_s is not None
        and t_last_vis_s > t_first_vis_s
    ):
        dt_vis = t_last_vis_s - t_first_vis_s
        visible_decode_tok_s = visible_tokens / dt_vis
        if total_vis_chars > first_vis_chunk_chars and total_vis_chars > 0:
            post_first_tok = visible_tokens * (
                1.0 - (first_vis_chunk_chars / total_vis_chars)
            )
            visible_decode_adj_tok_s = post_first_tok / dt_vis

    visible_decode_end_tok_s: float | None = None
    if (
        visible_tokens is not None
        and visible_tokens > 0
        and t_first_vis_s is not None
        and t_end_turn_s is not None
        and t_end_turn_s > t_first_vis_s
    ):
        visible_decode_end_tok_s = visible_tokens / (t_end_turn_s - t_first_vis_s)

    e2e_total_tok_s: float | None = None
    if output_tokens is not None and t_end_turn_s is not None and t_end_turn_s > 0:
        e2e_total_tok_s = output_tokens / t_end_turn_s

    e2e_visible_tok_s: float | None = None
    if visible_tokens is not None and t_end_turn_s is not None and t_end_turn_s > 0:
        e2e_visible_tok_s = visible_tokens / t_end_turn_s

    # Cache hit ratio: handle both inclusive inputTokens (total == in + out)
    # and exclusive uncached inputTokens (total == in + cached_read + out).
    cache_hit_ratio: float | None = None
    if input_tokens is not None and cached_read_tokens is not None:
        if cached_read_tokens == 0:
            cache_hit_ratio = 0.0
        else:
            denom = input_tokens
            if (
                total_tokens is not None
                and output_tokens is not None
                and abs((input_tokens + cached_read_tokens + output_tokens) - total_tokens)
                < abs((input_tokens + output_tokens) - total_tokens)
            ):
                denom = input_tokens + cached_read_tokens
            elif cached_read_tokens > input_tokens:
                denom = input_tokens + cached_read_tokens
            cache_hit_ratio = (cached_read_tokens / denom) if denom > 0 else 0.0

    # Save P2_reasoning full response text and grade accuracy
    p2_correct_8gb: bool | None = None
    p2_correct_10gb: bool | None = None
    p2_correct_both: bool | None = None
    response_path_str: str | None = None

    if phase == "P2_reasoning":
        responses_dir.mkdir(parents=True, exist_ok=True)
        resp_file = responses_dir / f"{run_id}.md"
        c8, c10, cboth, parsed_8, parsed_10 = grade_p2_response(full_vis_text)
        p2_correct_8gb = c8
        p2_correct_10gb = c10
        p2_correct_both = cboth
        header = (
            f"<!-- run_id={run_id} model_id={model_id} trial_idx={trial_idx} retry_idx={retry_idx} "
            f"session_id={session_id} parsed_8gb={parsed_8} parsed_10gb={parsed_10} "
            f"correct_8gb={c8} correct_10gb={c10} correct_both={cboth} -->\n\n"
        )
        resp_file.write_text(header + full_vis_text + "\n", encoding="utf-8")
        try:
            response_path_str = resp_file.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            response_path_str = str(resp_file)

    # Validity evaluation
    valid = True
    invalid_reason: str | None = None
    if tool_calls_attempted > 0:
        valid = False
        invalid_reason = "tool_call_attempted"
    elif timed_out:
        valid = False
        invalid_reason = "timeout"
    elif error is not None:
        valid = False
        invalid_reason = "error"
    elif stop_reason != "end_turn":
        valid = False
        invalid_reason = f"stop_reason:{stop_reason}"
    elif (
        t_first_vis_s is None
        or t_end_turn_s is None
        or output_tokens is None
        or visible_tokens is None
        or visible_tokens <= 0
    ):
        valid = False
        invalid_reason = "missing_telemetry"
    elif phase in ("P1_decode", "drift_end"):
        if not (P1_MIN_VISIBLE_TOKENS <= visible_tokens <= P1_MAX_VISIBLE_TOKENS):
            valid = False
            invalid_reason = "length_out_of_band"
        elif t_last_vis_s is None or t_last_vis_s <= t_first_vis_s:
            valid = False
            invalid_reason = "missing_telemetry"

    rec: dict[str, Any] = {
        "run_id": run_id,
        "phase": phase,
        "family": family,
        "model_id": model_id,
        "effort": effort,
        "trial_idx": trial_idx,
        "retry_idx": retry_idx,
        "session_id": session_id,
        "timestamp_utc": timestamp_utc,
        "t_first_thought_summary_s": _round_opt(t_first_thought_summary_s, 4),
        "t_last_thought_summary_s": _round_opt(t_last_thought_summary_s, 4),
        "t_first_vis_s": _round_opt(t_first_vis_s, 4),
        "t_last_vis_s": _round_opt(t_last_vis_s, 4),
        "t_usage_update_s": _round_opt(t_usage_update_s, 4),
        "t_end_turn_s": _round_opt(t_end_turn_s, 4),
        "thought_chunk_count": thought_chunk_count,
        "vis_chunk_count": vis_chunk_count,
        "first_vis_chunk_chars": first_vis_chunk_chars,
        "total_vis_chars": total_vis_chars,
        "total_thought_summary_chars": total_thought_summary_chars,
        "input_tokens": input_tokens,
        "cached_read_tokens": cached_read_tokens,
        "cached_write_tokens": cached_write_tokens,
        "output_tokens": output_tokens,
        "thought_tokens": thought_tokens,
        "visible_tokens": visible_tokens,
        "total_tokens": total_tokens,
        "visible_decode_tok_s": _round_opt(visible_decode_tok_s, 2),
        "visible_decode_adj_tok_s": _round_opt(visible_decode_adj_tok_s, 2),
        "visible_decode_end_tok_s": _round_opt(visible_decode_end_tok_s, 2),
        "e2e_total_tok_s": _round_opt(e2e_total_tok_s, 2),
        "e2e_visible_tok_s": _round_opt(e2e_visible_tok_s, 2),
        "cache_hit_ratio": _round_opt(cache_hit_ratio, 4),
        "tool_calls_attempted": tool_calls_attempted,
        "stop_reason": stop_reason,
        "error": error,
        "valid": valid,
        "invalid_reason": invalid_reason,
        "p2_correct_8gb": p2_correct_8gb,
        "p2_correct_10gb": p2_correct_10gb,
        "p2_correct_both": p2_correct_both,
        "response_path": response_path_str,
    }
    assert list(rec.keys()) == SCHEMA_KEYS, "Record schema keys mismatch"
    return rec


# ---------------------------------------------------------------------------
# IO helpers: append-only JSONL, resume index, session ID logging & cleanup
# ---------------------------------------------------------------------------

def load_completed_valid(jsonl_path: Path) -> set[tuple[str, str, int]]:
    done: set[tuple[str, str, int]] = set()
    if not jsonl_path.exists():
        return done
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("valid") is True:
                done.add((obj["phase"], obj["model_id"], int(obj["trial_idx"])))
    return done


def append_record(jsonl_path: Path, rec: dict[str, Any]) -> None:
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def append_session_id(session_ids_path: Path, session_id: str) -> None:
    if not session_id:
        return
    session_ids_path.parent.mkdir(parents=True, exist_ok=True)
    with session_ids_path.open("a", encoding="utf-8") as f:
        f.write(session_id + "\n")
        f.flush()


def cleanup_sessions_from_file(session_ids_path: Path, batch_size: int = 40) -> int:
    if not session_ids_path.exists():
        print(f"No session ID file found at {session_ids_path}", file=sys.stderr)
        return 1
    seen: set[str] = set()
    ids: list[str] = []
    for line in session_ids_path.read_text(encoding="utf-8").splitlines():
        sid = line.strip()
        if sid and sid not in seen:
            seen.add(sid)
            ids.append(sid)
    if not ids:
        print("No session IDs to clean.")
        return 0
    print(f"Cleaning {len(ids)} saved ACP conversations from {session_ids_path} ...")
    rc_total = 0
    for i in range(0, len(ids), batch_size):
        batch = ids[i : i + batch_size]
        cmd = ["agy", "conversations", "clean", "--yes", *batch]
        res = subprocess.run(cmd, text=True, capture_output=True)
        if res.stdout:
            print(res.stdout.strip())
        if res.stderr:
            print(res.stderr.strip(), file=sys.stderr)
        if res.returncode != 0:
            rc_total = res.returncode
    return rc_total


# ---------------------------------------------------------------------------
# Trial orchestration
# ---------------------------------------------------------------------------

def prompt_for_phase(phase: str, run_id: str) -> str:
    if phase in ("W0_cold", "W0_cached"):
        return W0_PROMPT_TEMPLATE.format(RUN_ID=run_id)
    if phase in ("P1_decode", "drift_end"):
        return P1_PROMPT_TEMPLATE.format(RUN_ID=run_id)
    if phase == "P2_reasoning":
        return P2_PROMPT_TEMPLATE.format(RUN_ID=run_id)
    raise ValueError(f"Unknown phase: {phase}")


def log_summary_line(rec: dict[str, Any]) -> None:
    p2_tag = ""
    if rec["phase"] == "P2_reasoning":
        p2_tag = f" p2_ok={rec['p2_correct_both']}({rec['p2_correct_8gb']}/{rec['p2_correct_10gb']})"
    print(
        f"[{rec['phase']:12s}] {rec['model_id']:30s} t={rec['trial_idx']} r={rec['retry_idx']} "
        f"valid={str(rec['valid']):5s}({rec['invalid_reason'] or 'ok'}) "
        f"ttft_vis={rec['t_first_vis_s']}s end={rec['t_end_turn_s']}s "
        f"vis_tok={rec['visible_tokens']} th_tok={rec['thought_tokens']} "
        f"cache={rec['cached_read_tokens']}/{rec['input_tokens']}({rec['cache_hit_ratio']}) "
        f"dec={rec['visible_decode_tok_s']} tok/s{p2_tag}",
        flush=True,
    )


def execute_single_isolated_trial(
    client: ACPClient,
    *,
    phase: str,
    model_id: str,
    family: str,
    effort: str,
    trial_idx: int,
    jsonl_path: Path,
    session_ids_path: Path,
    responses_dir: Path,
    cooldown_s: float,
    max_retries: int = 1,
) -> dict[str, Any]:
    timeout_s = PHASE_TIMEOUTS_S[phase]
    last_rec: dict[str, Any] = {}

    for retry_idx in range(max_retries + 1):
        run_id = new_run_id()
        ts = utc_now_iso()
        sid: str | None = None
        try:
            sid = client.new_session(model_id)
            append_session_id(session_ids_path, sid)
            prompt_text = prompt_for_phase(phase, run_id)
            turn_data = client.run_prompt_turn(sid, prompt_text, timeout_s=timeout_s)
        except Exception as exc:
            turn_data = {
                "thought_chunks": [],
                "vis_chunks": [],
                "t_usage_update_s": None,
                "t_end_turn_s": None,
                "tool_calls_attempted": 0,
                "stop_reason": None,
                "usage": {},
                "error": f"client_exception: {exc}",
                "timed_out": False,
                "needs_restart": True,
            }
        finally:
            if sid is not None and not turn_data.get("needs_restart"):
                client.close_session(sid)

        if turn_data.get("needs_restart") or not client.is_alive():
            print(f"  -> Restarting ACP client after {turn_data.get('error')}", flush=True)
            client.start()

        rec = build_trial_record(
            run_id=run_id,
            phase=phase,
            family=family,
            model_id=model_id,
            effort=effort,
            trial_idx=trial_idx,
            retry_idx=retry_idx,
            session_id=sid,
            timestamp_utc=ts,
            turn_data=turn_data,
            responses_dir=responses_dir,
        )
        append_record(jsonl_path, rec)
        log_summary_line(rec)
        last_rec = rec

        if cooldown_s > 0:
            time.sleep(cooldown_s)

        if rec["valid"]:
            break
    return last_rec


def execute_w0_two_turn_probe(
    client: ACPClient,
    *,
    model_id: str,
    family: str,
    effort: str,
    completed: set[tuple[str, str, int]],
    jsonl_path: Path,
    session_ids_path: Path,
    responses_dir: Path,
    cooldown_s: float,
    max_retries: int = 1,
) -> None:
    need_cold = ("W0_cold", model_id, 1) not in completed
    need_cached = ("W0_cached", model_id, 1) not in completed
    if not need_cold and not need_cached:
        return

    for retry_idx in range(max_retries + 1):
        sid: str | None = None
        cold_valid = False
        cached_valid = False
        needs_restart = False
        try:
            sid = client.new_session(model_id)
            append_session_id(session_ids_path, sid)

            # Turn 1: W0_cold
            run_id_1 = new_run_id()
            ts_1 = utc_now_iso()
            turn1 = client.run_prompt_turn(
                sid, prompt_for_phase("W0_cold", run_id_1), timeout_s=PHASE_TIMEOUTS_S["W0_cold"]
            )
            needs_restart = bool(turn1.get("needs_restart"))
            rec1 = build_trial_record(
                run_id=run_id_1,
                phase="W0_cold",
                family=family,
                model_id=model_id,
                effort=effort,
                trial_idx=1,
                retry_idx=retry_idx,
                session_id=sid,
                timestamp_utc=ts_1,
                turn_data=turn1,
                responses_dir=responses_dir,
            )
            if need_cold:
                append_record(jsonl_path, rec1)
                log_summary_line(rec1)
            cold_valid = bool(rec1["valid"])

            if cooldown_s > 0:
                time.sleep(cooldown_s)

            # Turn 2: W0_cached (same session, fresh nonce)
            if cold_valid and not needs_restart and need_cached:
                run_id_2 = new_run_id()
                ts_2 = utc_now_iso()
                turn2 = client.run_prompt_turn(
                    sid,
                    prompt_for_phase("W0_cached", run_id_2),
                    timeout_s=PHASE_TIMEOUTS_S["W0_cached"],
                )
                needs_restart = bool(turn2.get("needs_restart"))
                rec2 = build_trial_record(
                    run_id=run_id_2,
                    phase="W0_cached",
                    family=family,
                    model_id=model_id,
                    effort=effort,
                    trial_idx=1,
                    retry_idx=retry_idx,
                    session_id=sid,
                    timestamp_utc=ts_2,
                    turn_data=turn2,
                    responses_dir=responses_dir,
                )
                append_record(jsonl_path, rec2)
                log_summary_line(rec2)
                cached_valid = bool(rec2["valid"])
                if cooldown_s > 0:
                    time.sleep(cooldown_s)
            elif not need_cached:
                cached_valid = True
        except Exception as exc:
            needs_restart = True
            err_turn = {
                "thought_chunks": [],
                "vis_chunks": [],
                "t_usage_update_s": None,
                "t_end_turn_s": None,
                "tool_calls_attempted": 0,
                "stop_reason": None,
                "usage": {},
                "error": f"client_exception: {exc}",
                "timed_out": False,
                "needs_restart": True,
            }
            if need_cold and not cold_valid:
                rec1 = build_trial_record(
                    run_id=new_run_id(),
                    phase="W0_cold",
                    family=family,
                    model_id=model_id,
                    effort=effort,
                    trial_idx=1,
                    retry_idx=retry_idx,
                    session_id=sid,
                    timestamp_utc=utc_now_iso(),
                    turn_data=err_turn,
                    responses_dir=responses_dir,
                )
                append_record(jsonl_path, rec1)
                log_summary_line(rec1)
            elif cold_valid and need_cached and not cached_valid:
                rec2 = build_trial_record(
                    run_id=new_run_id(),
                    phase="W0_cached",
                    family=family,
                    model_id=model_id,
                    effort=effort,
                    trial_idx=1,
                    retry_idx=retry_idx,
                    session_id=sid,
                    timestamp_utc=utc_now_iso(),
                    turn_data=err_turn,
                    responses_dir=responses_dir,
                )
                append_record(jsonl_path, rec2)
                log_summary_line(rec2)
            if cooldown_s > 0:
                time.sleep(cooldown_s)
        finally:
            if sid is not None and not needs_restart:
                client.close_session(sid)

        if needs_restart or not client.is_alive():
            print("  -> Restarting ACP client after W0 error", flush=True)
            client.start()

        if cold_valid:
            need_cold = False
        if cached_valid:
            need_cached = False
        if not need_cold and not need_cached:
            break


def verify_prompts_against_spec(spec_path: Path) -> None:
    """Self-check that embedded prompts match benchmark_spec.md byte-for-byte."""
    text = spec_path.read_text(encoding="utf-8")
    blocks = re.findall(r"```text\n(.*?)\n```", text, flags=re.DOTALL)
    if len(blocks) < 3:
        raise AssertionError(f"Expected >=3 ```text blocks in {spec_path}, found {len(blocks)}")
    assert blocks[0] == W0_PROMPT_TEMPLATE, "W0_PROMPT_TEMPLATE mismatch with benchmark_spec.md"
    assert blocks[1] == P1_PROMPT_TEMPLATE, "P1_PROMPT_TEMPLATE mismatch with benchmark_spec.md"
    assert blocks[2] == P2_PROMPT_TEMPLATE, "P2_PROMPT_TEMPLATE mismatch with benchmark_spec.md"
    print("Prompt fidelity check PASSED: W0, P1, P2 match benchmark_spec.md byte-for-byte.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run standardized Google Gemini tok/s & TTFT benchmarks via `agy acp --stdio`."
    )
    parser.add_argument(
        "--mode",
        choices=["pilot", "full"],
        default="pilot",
        help="pilot: 2 models x (W0 2-turn, 1xP1, 1xP2); full: 17 base + 3 orchestrators + drift_end",
    )
    parser.add_argument("--output", type=Path, default=None, help="Override JSONL output path")
    parser.add_argument("--session-ids", type=Path, default=None, help="Override session_ids.txt path")
    parser.add_argument("--responses-dir", type=Path, default=RESPONSES_DIR, help="Directory for P2 responses")
    parser.add_argument(
        "--cwd",
        type=str,
        default=None,
        help="Working directory passed to ACP session/new (default: repository root)",
    )
    parser.add_argument("--resume", action="store_true", help="Skip completed valid (phase, model_id, trial_idx)")
    parser.add_argument("--cooldown", type=float, default=1.5, help="Inter-trial cooldown seconds (default: 1.5)")
    parser.add_argument(
        "--models",
        type=str,
        default=None,
        help="Optional comma-separated model_id subset filter",
    )
    parser.add_argument(
        "--family",
        type=str,
        default=None,
        help="Optional comma-separated family filter (e.g. gemini-3.8-flash, gemini-4-argon, ..., gemini-pro-orchestrator, drift_end)",
    )
    parser.add_argument(
        "--phases",
        type=str,
        default=None,
        help="Optional comma-separated phase filter (W0, P1_decode, P2_reasoning, drift_end)",
    )
    parser.add_argument(
        "--cleanup-sessions",
        type=Path,
        default=None,
        help="Clean up saved conversations listed in the given session_ids file and exit",
    )
    parser.add_argument(
        "--verify-prompts",
        action="store_true",
        help="Verify verbatim prompts against benchmark_spec.md and exit",
    )
    args = parser.parse_args()

    if args.verify_prompts:
        verify_prompts_against_spec(SPEC_PATH)
        return 0

    if args.cleanup_sessions is not None:
        return cleanup_sessions_from_file(args.cleanup_sessions)

    if args.mode == "pilot":
        jsonl_path = args.output or (RESULTS_DIR / "pilot_trials.jsonl")
        session_ids_path = args.session_ids or (RESULTS_DIR / "pilot_session_ids.txt")
    else:
        jsonl_path = args.output or (RESULTS_DIR / "raw_trials.jsonl")
        session_ids_path = args.session_ids or (RESULTS_DIR / "session_ids.txt")

    responses_dir = args.responses_dir

    # Always verify prompt fidelity against benchmark_spec.md before starting
    if SPEC_PATH.exists():
        verify_prompts_against_spec(SPEC_PATH)

    if args.resume:
        completed = load_completed_valid(jsonl_path)
        print(f"Resume enabled: {len(completed)} completed valid trials found in {jsonl_path}", flush=True)
    else:
        completed = set()
        if jsonl_path.exists():
            jsonl_path.unlink()
        if session_ids_path.exists():
            session_ids_path.unlink()

    model_filter = set(m.strip() for m in args.models.split(",") if m.strip()) if args.models else None
    family_filter = set(f.strip() for f in args.family.split(",") if f.strip()) if args.family else None
    phase_filter = set(p.strip() for p in args.phases.split(",") if p.strip()) if args.phases else None

    def phase_enabled(p: str) -> bool:
        if not phase_filter:
            return True
        if p in ("W0_cold", "W0_cached") and "W0" in phase_filter:
            return True
        return p in phase_filter

    def model_enabled(model_id: str, family: str) -> bool:
        if model_filter and model_id not in model_filter:
            return False
        if family_filter and family not in family_filter:
            return False
        return True

    client = ACPClient(cwd=args.cwd or str(REPO_ROOT))
    t_suite_start = time.perf_counter()
    try:
        print(f"Starting persistent `agy acp --stdio` process (mode={args.mode}) ...", flush=True)
        client.start()
        print("ACP initialized. Beginning strictly sequential benchmark run.", flush=True)

        if args.mode == "pilot":
            models_to_run = [m for m in PILOT_MODELS if model_enabled(m[0], m[1])]
            for model_id, family, effort in models_to_run:
                if phase_enabled("W0_cold") or phase_enabled("W0_cached"):
                    execute_w0_two_turn_probe(
                        client,
                        model_id=model_id,
                        family=family,
                        effort=effort,
                        completed=completed,
                        jsonl_path=jsonl_path,
                        session_ids_path=session_ids_path,
                        responses_dir=responses_dir,
                        cooldown_s=args.cooldown,
                    )
                if phase_enabled("P1_decode") and ("P1_decode", model_id, 1) not in completed:
                    execute_single_isolated_trial(
                        client,
                        phase="P1_decode",
                        model_id=model_id,
                        family=family,
                        effort=effort,
                        trial_idx=1,
                        jsonl_path=jsonl_path,
                        session_ids_path=session_ids_path,
                        responses_dir=responses_dir,
                        cooldown_s=args.cooldown,
                    )
                if phase_enabled("P2_reasoning") and ("P2_reasoning", model_id, 1) not in completed:
                    execute_single_isolated_trial(
                        client,
                        phase="P2_reasoning",
                        model_id=model_id,
                        family=family,
                        effort=effort,
                        trial_idx=1,
                        jsonl_path=jsonl_path,
                        session_ids_path=session_ids_path,
                        responses_dir=responses_dir,
                        cooldown_s=args.cooldown,
                    )
        else:
            # Full sweep:
            # 1. All 17 base configs: W0 (2-turn), P1_decode x 3, P2_reasoning x 2
            base_to_run = [m for m in BASE_MODELS if model_enabled(m[0], m[1])]
            for model_id, family, effort in base_to_run:
                if phase_enabled("W0_cold") or phase_enabled("W0_cached"):
                    execute_w0_two_turn_probe(
                        client,
                        model_id=model_id,
                        family=family,
                        effort=effort,
                        completed=completed,
                        jsonl_path=jsonl_path,
                        session_ids_path=session_ids_path,
                        responses_dir=responses_dir,
                        cooldown_s=args.cooldown,
                    )
                if phase_enabled("P1_decode"):
                    for tidx in (1, 2, 3):
                        if ("P1_decode", model_id, tidx) not in completed:
                            execute_single_isolated_trial(
                                client,
                                phase="P1_decode",
                                model_id=model_id,
                                family=family,
                                effort=effort,
                                trial_idx=tidx,
                                jsonl_path=jsonl_path,
                                session_ids_path=session_ids_path,
                                responses_dir=responses_dir,
                                cooldown_s=args.cooldown,
                            )
                if phase_enabled("P2_reasoning"):
                    for tidx in (1, 2):
                        if ("P2_reasoning", model_id, tidx) not in completed:
                            execute_single_isolated_trial(
                                client,
                                phase="P2_reasoning",
                                model_id=model_id,
                                family=family,
                                effort=effort,
                                trial_idx=tidx,
                                jsonl_path=jsonl_path,
                                session_ids_path=session_ids_path,
                                responses_dir=responses_dir,
                                cooldown_s=args.cooldown,
                            )

            # 2. 3 Orchestrators: W0 (2-turn), P1_decode x 2
            orch_to_run = [m for m in ORCHESTRATOR_MODELS if model_enabled(m[0], m[1])]
            for model_id, family, effort in orch_to_run:
                if phase_enabled("W0_cold") or phase_enabled("W0_cached"):
                    execute_w0_two_turn_probe(
                        client,
                        model_id=model_id,
                        family=family,
                        effort=effort,
                        completed=completed,
                        jsonl_path=jsonl_path,
                        session_ids_path=session_ids_path,
                        responses_dir=responses_dir,
                        cooldown_s=args.cooldown,
                    )
                if phase_enabled("P1_decode"):
                    for tidx in (1, 2):
                        if ("P1_decode", model_id, tidx) not in completed:
                            execute_single_isolated_trial(
                                client,
                                phase="P1_decode",
                                model_id=model_id,
                                family=family,
                                effort=effort,
                                trial_idx=tidx,
                                jsonl_path=jsonl_path,
                                session_ids_path=session_ids_path,
                                responses_dir=responses_dir,
                                cooldown_s=args.cooldown,
                            )

            # 3. End drift check: gemini-3.8-flash-low x 3 P1_decode trials (phase="drift_end")
            run_drift = (
                phase_enabled("drift_end")
                and (not model_filter or "gemini-3.8-flash-low" in model_filter)
                and (not family_filter or "drift_end" in family_filter)
            )
            if run_drift:
                for tidx in (1, 2, 3):
                    if ("drift_end", "gemini-3.8-flash-low", tidx) not in completed:
                        execute_single_isolated_trial(
                            client,
                            phase="drift_end",
                            model_id="gemini-3.8-flash-low",
                            family="gemini-3.8-flash",
                            effort="low",
                            trial_idx=tidx,
                            jsonl_path=jsonl_path,
                            session_ids_path=session_ids_path,
                            responses_dir=responses_dir,
                            cooldown_s=args.cooldown,
                        )
    finally:
        client.stop()

    elapsed = time.perf_counter() - t_suite_start
    print(f"\nBenchmark ({args.mode}) finished in {elapsed:.1f}s. Output: {jsonl_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
