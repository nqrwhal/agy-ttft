# Antigravity Google Model Speed Benchmark Specification (v1.0)

## 1. Objective

Measure and compare across all available Google Gemini models and reasoning-effort levels in Antigravity:
1. **TTFT (Time To First Token)** — distinguishing **true TTFT** (first streamed token of *any* kind: thought or visible) from **Time to First Visible Answer Token** (`ttft_visible_s`), while auditing cold vs. warm prompt-cache effects.
2. **Sustained Decode Speed (`tok/s`)** — pure single-turn, zero-tool-call long-form generation (~1,000–1,300 visible tokens) of diverse, non-repetitive technical prose so neither startup jitter nor speculative-decoding repetition artifacts skew throughput.
3. **Reasoning-Effort Scaling (`low → medium → high → xhigh`)** — how higher reasoning effort impacts thinking token volume, thinking wall-clock latency, decode speed (thinking-phase vs. visible-phase), and effective user-experienced throughput (`e2e_visible_tok_s`).

---

## 2. Model Matrix

### 2.1 Base Matrix (17 Configurations — Primary Scope)

| Family | Configs | Exact Model IDs |
| :--- | :---: | :--- |
| **Gemini 3.8 Flash** | 3 | `gemini-3.8-flash-low`, `gemini-3.8-flash-medium`, `gemini-3.8-flash-high` |
| **Gemini 4 Argon** | 3 | `gemini-4-argon-low`, `gemini-4-argon-medium`, `gemini-4-argon-high` |
| **Gemini 4 Carbon** | 3 | `gemini-4-carbon-low`, `gemini-4-carbon-medium`, `gemini-4-carbon-high` |
| **Gemini 4 Hydrogen** | 4 | `gemini-4-hydrogen-low`, `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh` |
| **Gemini 4 Neon** | 4 | `gemini-4-neon-low`, `gemini-4-neon-medium`, `gemini-4-neon-high`, `gemini-4-neon-xhigh` |

### 2.2 Optional Extension — Orchestrators (3 Configurations — Phase C)

| Display Name | Exact Model ID | Notes |
| :--- | :--- | :--- |
| **Orchestrator (Carbon)** | `gemini-pro-orchestrator` | Verify `tool_calls == 0`; may have fixed internal effort/routing |
| **Orchestrator (Argon)** | `gemini-pro-orchestrator-argon` | Verify `tool_calls == 0` |
| **Orchestrator (Neon)** | `gemini-pro-orchestrator-neon` | Verify `tool_calls == 0` |

---

## 3. Standardized Prompts

Every prompt enforces **single-turn, zero-tool-call execution** at both top and bottom, avoids mentioning files/commands/URLs, and includes a unique 8-character hex nonce (`{RUN_ID}`, e.g. `a3f91c02`) at the top of the user message so:
- The static Antigravity system-prompt + tool-declaration prefix *remains cacheable* across trials of a model (measured explicitly via `cache_read_tokens`), while
- The user prompt itself cannot hit an exact-prompt full-response cache.

### 3.1 `W0_warmup` — Lightweight Warmup & Cold-TTFT Probe
- **Purpose**: Warms backend routing, TLS/connection pool, and system-prompt prefix cache before measured trials without burning long-decode quota; also logs `ttft_cold_probe_s` and initial `cache_hit_ratio`.
- **Expected output**: ~1–5 visible tokens.
- **Exact text**:

```text
[Run-Nonce: {RUN_ID}]
Do not call any tools, do not read or write files, and do not run commands.
Reply with only the single word: READY
```

### 3.2 `P1_decode` — Pure Sustained Decode (Primary TTFT + Decode tok/s Benchmark)
- **Purpose**: Isolates baseline **TTFT** and **sustained decode tok/s** with minimal reasoning ambiguity across all 17–20 configs.
- **Target visible output**: **~1,050–1,400 tokens** (~800–1,000 words; valid acceptance band: `500–3,000` visible tokens).
- **Anti-bias design**: Covers 8 distinct distributed-systems/database engineering topics with concrete prose requirements—high lexical diversity prevents speculative decoding / n-gram repeat caches from artificially inflating `tok/s` (unlike counting/boilerplate prompts), while explicitly permitting approximate length prevents reasoning models from burning thousands of thinking tokens counting words.
- **Exact text**:

```text
[Run-Nonce: {RUN_ID}]
IMPORTANT: Do NOT call any tools, do NOT read or write files, do NOT search the web, and do NOT run any commands. Answer directly in plain Markdown in a single response.

Write a concise technical reference covering all 8 systems-engineering topics below. Follow these formatting rules strictly:
- Use numbered H2 headings (`## 1. ...` through `## 8. ...`).
- Under each heading, write ONE substantial dense paragraph (roughly 100 to 120 words; approximate length is fine, do not count words) explaining the core mechanism, one concrete failure mode, and one practical mitigation.
- Do not include an introduction, conclusion, code blocks, bullet lists, or tables.

Topics:
1. Write-Ahead Logging (WAL) and crash recovery
2. Multi-Version Concurrency Control (MVCC) and snapshot isolation
3. Log-Structured Merge-Trees (LSM-Trees) and write amplification
4. Consistent hashing with virtual nodes
5. Raft leader election and split-vote prevention
6. Two-Phase Commit (2PC) and coordinator blocking
7. Token-bucket rate limiting and burst smoothing
8. Idempotency keys in distributed payment APIs

Reminder: Output only the 8 numbered sections directly in text. Do not invoke any tools.
```

### 3.3 `P2_reasoning` — Reasoning-Effort Scaling Probe
- **Purpose**: Exposes true **Low → Medium → High → XHigh** scaling in thinking tokens, thinking latency, `ttft_visible_s`, and thinking-vs-visible decode speed. On trivial prose prompts (`P1_decode`), `high` and `xhigh` may think briefly and look similar; `P2_reasoning` is an original, uncontaminated constraint-scheduling problem with interacting traps that genuinely rewards deeper verification while remaining bounded (no open-ended search runaway).
- **Target visible output**: **~300–450 tokens** (compact visible output so total runtime stays dominated by the reasoning curve we want to measure).
- **Ground truth (for optional correctness verification)**:
  - Q1 (8 GB limit): **`16` seconds** (lower bound: `A, B, D` are pairwise incompatible since `A+B=9>8`, `A→D`, `B+D=11>8`, so `max(end(B), end(D)) ≥ 3+4+2 = 9`; `E` needs `B,D` → `end(E) ≥ 13`; `F` needs `E` → `end(F) ≥ 16`; achieved by `A[0,3), D[3,5), B[5,9) || C[5,10), E[9,13), F[13,16)`).
  - Q4 (10 GB limit): **`13` seconds** (lower bound: `B+D=11>10` still cannot overlap; B-before-D gives `4+2+4+3=13`, D-before-B gives `3+2+4+4+3=16`; achieved by `A[0,3) || B[0,4), C[3,8), D[4,6), E[6,10), F[10,13)`).
- **Exact text**:

```text
[Run-Nonce: {RUN_ID}]
IMPORTANT: Do NOT call any tools, do NOT read or write files, do NOT search the web, and do NOT run any commands. Solve this entirely in your response in plain Markdown.

A non-preemptive scheduler executes 6 tasks (A–F) on 2 identical cores (Core 1 and Core 2). Each task has an integer duration, a constant memory footprint while running, and strict prerequisite tasks that must finish before it starts:

- Task A: duration 3s, memory 4 GB, prerequisites: none
- Task B: duration 4s, memory 5 GB, prerequisites: none
- Task C: duration 5s, memory 3 GB, prerequisites: A
- Task D: duration 2s, memory 6 GB, prerequisites: A
- Task E: duration 4s, memory 4 GB, prerequisites: B, D
- Task F: duration 3s, memory 5 GB, prerequisites: C, E

At every instant, total memory of simultaneously running tasks cannot exceed 8 GB.

Provide a compact, structured answer (target 250–350 words total) with exactly four numbered sections:
1. Minimum makespan (completion time of F) under the 8 GB memory limit.
2. One optimal schedule listing `[start, end)` and core assignment for each task A–F, plus peak concurrent memory per active interval.
3. A brief mathematical proof why no valid schedule can beat that makespan under 8 GB.
4. The exact new minimum makespan if the memory limit increases from 8 GB to 10 GB, with a one-line schedule and brief justification.

Reminder: Do not invoke any tools. Reply directly in a single response.
```

---

## 4. Experimental Protocol & Controls

### 4.1 Trials & Warmup
- **Per model config**:
  - `1 × W0_warmup` immediately before the model config's measured trials (logged with `trial_type: "warmup"`, excluded from primary steady-state summary, reported separately as `ttft_cold_probe_s`).
  - **`N = 3` measured trials** per `(model, prompt)` pair.
- **Session Isolation**: Every trial (including `W0`) runs in a **brand-new, single-turn conversation** (zero multi-turn context accumulation).
- **Prompt-Cache Transparency**:
  - Every trial logs `input_tokens`, `cache_read_tokens`, and `cache_hit_ratio = cache_read_tokens / input_tokens`.
  - Summary tables report median `cache_hit_ratio` alongside TTFT so warm-prefix vs. cold-prefix behavior is explicit (if the harness injects dynamic system metadata that prevents prefix caching, `cache_hit_ratio ≈ 0` will immediately expose all trials as cold).

### 4.2 Concurrency & Execution Order
- **Concurrency**: Strictly **sequential (`concurrency = 1`)**. Parallel requests distort TTFT and decode rate via local CLI/daemon contention and server-side per-account queueing/throttling.
- **Inter-trial cooldown**: **`1.5 seconds`** between consecutive trials to let subprocess/daemon teardown settle.
- **Ordering**: Grouped by **model family**, ascending reasoning effort (`low → medium → high [→ xhigh]`), executing `W0 → P1(×3) [→ P2(×3)]` per config:
  - Keeps system-prompt KV cache warm across trials `1..3` within each config (typically within 1–3 min, inside cache TTL).
  - Keeps within-family effort comparisons (`low` vs `medium` vs `high` vs `xhigh`) within a tight ~3–8 min window, minimizing time-of-day load drift.
- **End-of-Run Drift Anchor**: After the final model config finishes, run `3` additional trials of `P1_decode` on `gemini-3.8-flash-low` (`trial_type: "drift_check"`). Comparing opening vs. closing `gemini-3.8-flash-low` medians verifies backend latency remained stationary across the benchmark run.

### 4.3 Validity Checks & Retry Policy
Mark a trial `valid: false` (still preserved in `raw_trials.jsonl`, excluded from primary aggregates) if any of:
- `tool_calls_count > 0` or `turns_count > 1` (`invalid_reason: "tool_call"`)
- Non-zero exit / API timeout / stream error (`invalid_reason: "error"`)
- `P1_decode` truncated or runaway: `visible_tokens < 500` or `visible_tokens > 3000` (`invalid_reason: "length_out_of_band"`)
- Missing mandatory timing fields (`invalid_reason: "missing_telemetry"`)

**Retry cap**: At most **1 replacement trial** per invalid trial (so a broken/misbehaving config never stalls the suite).

---

## 5. Timestamps, Telemetry Tiers & Exact Formulas

All durations use monotonic client clocks (`time.perf_counter()`, float seconds, millisecond resolution) alongside UTC ISO-8601 wall timestamps.

### 5.1 Raw Timestamps & Token Fields

| Field | Definition |
| :--- | :--- |
| `t_proc_start` | Monotonic time immediately before spawning CLI subprocess (or API call). |
| `t_req_start` | Monotonic time when the inference request is dispatched (if CLI emits an `init`/request-start event; otherwise `t_proc_start`, with measured CLI startup baseline recorded in `cli_overhead_s`). |
| `t_first_thought` | First streamed thinking/reasoning chunk (`null` if no thinking emitted or thinking not streamed). |
| `t_last_thought` | Final streamed thinking chunk (`null` if not exposed; fallback boundary = `t_first_visible`). |
| `t_first_visible` | First streamed visible answer chunk (`null` only in Tier 3 non-streaming fallback). |
| `t_first_any` | `min(t_first_thought, t_first_visible)` (ignoring `null`). |
| `t_end` | Final output token / `message_stop` chunk timestamp (prior to CLI process teardown if exposed; else process exit). |
| `input_tokens` | Total prompt input tokens reported by API/telemetry. |
| `cache_read_tokens` | Cached prompt tokens read (`0` if uncached/unreported). |
| `output_tokens_total` | Total generated tokens reported by API (`thinking_tokens + visible_tokens`, verified against `@telemetry-scout` findings). |
| `thinking_tokens` | Reasoning/thought token count (exact from telemetry if exposed; see §5.4 if estimated). |
| `visible_tokens` | Visible answer token count (`output_tokens_total - thinking_tokens` when exact). |

### 5.2 Exact Metric Formulas

1. **TTFT (First Token of Any Kind — Prefill + Queue Latency)**:
   $$\text{ttft\_any\_s} = t_{\text{first\_any}} - t_{\text{req\_start}}$$

2. **Time to First Visible Answer (User-Perceived Wait Time)**:
   $$\text{ttft\_visible\_s} = t_{\text{first\_visible}} - t_{\text{req\_start}}$$

3. **Thinking Wall Time** *(when thinking precedes visible answer)*:
   $$\text{thinking\_time\_s} = t_{\text{first\_visible}} - t_{\text{first\_thought}}$$
   *(uses `t_last_thought - t_first_thought` if explicit thought-end timestamp is available).*

4. **Total Request Wall Time**:
   $$\text{total\_time\_s} = t_{\text{end}} - t_{\text{req\_start}}$$

5. **Decode Duration**:
   $$\text{decode\_duration\_s} = t_{\text{end}} - t_{\text{first\_any}}$$

6. **Sustained Output Decode Speed (Headline tok/s)**:
   $$\text{decode\_tok\_s} = \frac{\text{output\_tokens\_total}}{t_{\text{end}} - t_{\text{first\_any}}}$$
   *(We also record `decode_tok_s_minus1 = (output_tokens_total - 1) / (t_end - t_first_any)` and `itl_ms = 1000 / decode_tok_s`. At $N \ge 800$ tokens, $N$ vs. $N-1$ differs by $<0.13\%$; if streaming emits multi-token chunks of size $k_1$, record `first_chunk_chars` to verify chunk-buffering bias stays $<1\%$.)*

7. **Visible-Phase Decode Speed** *(Tier 1 only, when `visible_tokens` and `t_first_visible` are available and `t_end - t_first_visible >= 0.5s`)*:
   $$\text{visible\_decode\_tok\_s} = \frac{\text{visible\_tokens}}{t_{\text{end}} - t_{\text{first\_visible}}}$$

8. **Thinking-Phase Decode Speed** *(Tier 1 only, when `thinking_tokens > 0` and `thinking_time_s >= 0.5s`)*:
   $$\text{thinking\_decode\_tok\_s} = \frac{\text{thinking\_tokens}}{\text{thinking\_time\_s}}$$

9. **Effective End-to-End Throughput (All Output Tokens)**:
   $$\text{e2e\_tok\_s} = \frac{\text{output\_tokens\_total}}{t_{\text{end}} - t_{\text{req\_start}}}$$

10. **Effective Visible Throughput (User-Facing Answer Rate)**:
    $$\text{e2e\_visible\_tok\_s} = \frac{\text{visible\_tokens}}{t_{\text{end}} - t_{\text{req\_start}}}$$

11. **Cache Hit Ratio & Thinking Share**:
    $$\text{cache\_hit\_ratio} = \frac{\text{cache\_read\_tokens}}{\text{input\_tokens}}, \qquad \text{thinking\_share} = \frac{\text{thinking\_tokens}}{\text{output\_tokens\_total}}$$

### 5.3 Telemetry Tier Adaptation (Harmonized with `@telemetry-scout`)

- **Tier 1 (Ideal — Full Chunk Streaming with Thought/Text Separation)**: All metrics §5.2 (1–11) computed directly.
- **Tier 2 (Partial Streaming — Visible-Only Streaming, Thinking Buffered Server-Side)**:
  - `t_first_visible` is measured directly; `t_first_thought` is `null`.
  - Report `ttft_visible_s` clearly labeled as **TTFAT (includes thinking)** — do NOT mislabel it as pure prefill TTFT on reasoning models!
  - If `output_tokens_total` includes buffered thinking, compute `e2e_tok_s` and `visible_decode_tok_s` (using `t_end - t_first_visible` and visible tokens) rather than dividing total tokens by visible-only duration.
- **Tier 3 (Non-Streaming Fallback — Completion Timestamps Only)**:
  - Report exact `total_time_s` and `e2e_tok_s`.
  - Estimate overhead `T_overhead ≈ median(W0_warmup.total_time_s)` (run `3 × W0` probes in Tier 3), and report `decode_tok_s_est = (N_P1 - N_W0) / (T_P1 - T_W0)` clearly flagged as `telemetry_tier: "tier3_probe_diff"`.

### 5.4 Token Split Reconciliation
Record `token_source` on every trial:
- `"api_exact"`: API/telemetry reports `thinking_tokens` and `visible_tokens` separately.
- `"api_total_char_est"`: API reports only combined `output_tokens_total` (verified to include thinking), and both `thinking_text` and `visible_text` are captured; headline `decode_tok_s` uses exact `output_tokens_total`, while `visible_tokens` / `thinking_tokens` split is estimated proportionally by UTF-8 char length (or calibrated tokenizer) and marked estimated.
- `"api_visible_only"`: API `output_tokens` excludes thinking tokens; label all tok/s metrics explicitly as visible-only.

### 5.5 Summary Statistics
Per `(model_id, prompt_id)` across valid measured trials:
- **Primary**: **Median** (resistant to 1-in-3 backend tail spikes).
- **Dispersion**: **Min–Max** (for `N = 3`; add **IQR [p25–p75]** if run with `N ≥ 5`), plus **Mean** in `summary.json`/`summary.csv`.
- **Stability flag (`high_variance`)**: Flag `⚠` in report tables if `max/min > 1.35` on `decode_tok_s` or `max/min > 2.0` on `ttft_any_s`.

---

## 6. Output Artifacts & JSONL Schema

All benchmark scripts, specification, and output artifacts follow this repository layout:

```text
.
├── README.md                      # Curated benchmark report with embedded charts
├── benchmark_spec.md              # This specification
├── scripts/
│   ├── run_benchmark.py           # Sequential harness (crash-resumable via results/raw_trials.jsonl)
│   └── analyze_results.py         # Aggregation + report/chart generator
└── results/
    ├── raw_trials.jsonl           # Append-only, 1 JSON record per trial (flushed immediately)
    ├── summary.json               # Aggregated medians/min/max/mean per (model, prompt)
    ├── summary.csv                # Flat table for export
    ├── report.md                  # Generated Markdown tables + scaling analysis + embedded charts
    ├── responses/                 # Saved full P2_reasoning model responses (<run_id>.md)
    └── charts/
        ├── decode_tok_s.png       # Grouped bar chart by family & reasoning effort
        ├── ttft_comparison.png    # True TTFT vs Visible TTFT (stacked thinking latency)
        └── reasoning_scaling.png  # Low→Med→High→XHigh thinking tokens & latency curves
```

### `raw_trials.jsonl` Record Schema (1 line per trial)

```json
{
  "schema_version": "1.0",
  "run_id": "a3f91c02",
  "timestamp_utc": "2026-11-30T19:30:00.123Z",
  "model_id": "gemini-4-hydrogen-high",
  "family": "gemini-4-hydrogen",
  "effort": "high",
  "prompt_id": "P1_decode",
  "trial_type": "measured",
  "trial_index": 1,
  "telemetry_tier": "tier1_stream",
  "token_source": "api_exact",
  "valid": true,
  "invalid_reason": null,
  "tool_calls_count": 0,
  "turns_count": 1,
  "timestamps": {
    "t_proc_start": 100.000,
    "t_req_start": 100.320,
    "t_first_thought": 101.050,
    "t_last_thought": 102.410,
    "t_first_visible": 102.420,
    "t_end": 114.880
  },
  "tokens": {
    "input_tokens": 11420,
    "cache_read_tokens": 11100,
    "output_tokens_total": 1340,
    "thinking_tokens": 180,
    "visible_tokens": 1160,
    "thinking_chars": 712,
    "visible_chars": 5490,
    "first_chunk_chars": 14
  },
  "metrics": {
    "cli_overhead_s": 0.320,
    "ttft_any_s": 0.730,
    "ttft_visible_s": 2.100,
    "thinking_time_s": 1.370,
    "decode_duration_s": 13.830,
    "total_time_s": 14.560,
    "decode_tok_s": 96.89,
    "decode_tok_s_minus1": 96.82,
    "visible_decode_tok_s": 93.10,
    "thinking_decode_tok_s": 131.39,
    "e2e_tok_s": 92.03,
    "e2e_visible_tok_s": 79.67,
    "itl_ms": 10.32,
    "cache_hit_ratio": 0.972,
    "thinking_share": 0.134
  },
  "p2_answers": null
}
```

---

## 7. Phased Execution Plan & Estimated Runtime

| Phase | Scope | Calls (`concurrency=1`) | Est. Output Tokens | Est. Wall Time | What It Answers |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Phase A (Core — Recommended First)** | 17 base configs × `P1_decode` (`1×W0 + 3×P1`) + 3 drift-check | 71 calls (17 tiny + 54 full) | ~65k–85k | **~12–20 min** | Complete TTFT & sustained decode `tok/s` table across all 17 Google configs |
| **Phase B (Reasoning Scaling)** | 17 base configs × `P2_reasoning` (`3×P2`, reusing warm state if chained right after Phase A, or `N=2` fast option) | 51 calls (`N=3`) / 34 calls (`N=2`) | ~60k–140k (incl. CoT) | **~15–28 min** (`N=3`) / **~10–18 min** (`N=2`) | True `low→med→high→xhigh` thinking tokens, `ttft_visible_s`, thinking vs. visible `tok/s`, and accuracy |
| **Phase C (Optional Orchestrators)** | 3 orchestrators × `P1_decode` (`1×W0 + 3×P1`) [+ optional `P2`] | 12 calls (`P1` only) / 21 (`P1+P2`) | ~15k–30k | **~2–4 min** (`P1`) / **~5–8 min** (`P1+P2`) | Whether Carbon/Argon/Neon orchestrators match or differ from base models on single-turn speed |
| **Full Suite (A + B)** | All 17 base configs, `P1 + P2`, `N=3` + drift check | **122 calls** (17 tiny + 105 full) | ~125k–225k | **~28–48 min** | Full publication-grade TTFT, decode speed, and reasoning-effort scaling comparison |

### Recommendation
1. **Run Phase A (`P1_decode`, 17 base configs, `N=3`) + Phase C (`P1_decode`, 3 orchestrators, `N=3`) first (~14–24 min)** so all 20 configs have rock-solid headline TTFT and sustained decode tok/s numbers quickly.
2. **Immediately follow with Phase B (`P2_reasoning`, 17 base configs, `N=3` — or `N=2` if time-constrained)** to capture clean `low → medium → high → xhigh` reasoning-scaling curves without risking Phase A's core results if an `xhigh` reasoning trace is very slow.
3. Because `raw_trials.jsonl` flushes per trial and keys resumability on `(model_id, prompt_id, trial_index)`, phases can be run sequentially or resumed seamlessly with zero lost work.
