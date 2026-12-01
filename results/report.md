# Antigravity Google Models — Decode Speed & TTFT Benchmark Report

- **Generated (UTC)**: `2026-12-01T01:23:17.673789Z`
- **Benchmark Window**: 2026-11-30T19:45:22.041000Z → 2026-11-30T21:20:50.019000Z (95.5 min)
- **Source Data**: `results/raw_trials.jsonl`
- **Coverage**: 17 base Google configs + 3 orchestrators | **134** valid trials / 134 total (0 invalid, 0 retries, 0 tool-call rejections)

## 1. Executive Summary & Key Takeaways

- **Fastest Sustained Decode (`P1_decode`)**: **Gemini 4 Hydrogen (XHigh)** (287.6 tok/s), **Gemini 4 Hydrogen (High)** (177.8 tok/s), **Gemini 4 Hydrogen (Low)** (162.1 tok/s). Slowest base config: **Gemini 4 Carbon (Medium)** (49.0 tok/s).
- **Lowest Visible TTFT (`P1_decode`)**: **Gemini 3.8 Flash (Low)** (1.80s), **Gemini 4 Hydrogen (Low)** (2.14s), **Gemini 4 Hydrogen (Medium)** (2.89s).
- **Cold vs. Cached Prompt Prefill (`W0_cold` → `W0_cached`, ~10.4k system tokens)**: Median Turn-1 cold TTFT **3.59s** → Turn-2 same-session TTFT **3.54s** (-1.6%, median Turn-2 cache hit ratio **79.3%**).
- **Reasoning-Effort Scaling (`P2_reasoning`)**: **3.8 Flash** (Low→High: thought `0→11,904` tok, TTFT `2.0s→84.1s`); **4 Argon** (Low→High: thought `0→7,574` tok, TTFT `4.9s→82.5s`); **4 Carbon** (Low→High: thought `0→34,683` tok, TTFT `4.1s→445.0s`); **4 Hydrogen** (Low→XHigh: thought `2,606→23,818` tok, TTFT `12.7s→98.7s`); **4 Neon** (Low→XHigh: thought `3,020→25,028` tok, TTFT `27.8s→198.4s`).
- **`P2_reasoning` Correctness (`8GB=16s, 10GB=13s`)**: **28/34** (82.4%) valid trials solved both constraints exactly.
- **Orchestrators (`P1_decode`)**: **Orchestrator (Carbon)** (58.1 tok/s, TTFT 43.84s), **Orchestrator (Argon)** (88.9 tok/s, TTFT 7.16s), **Orchestrator (Neon)** (166.1 tok/s, TTFT 49.77s).

## 2. Visual Comparisons

![Sustained Visible Decode Speed (P1_decode)](charts/decode_tok_s.png)

![TTFT Comparison Across Probes and Prompts](charts/ttft_comparison.png)

![Reasoning-Effort Scaling (Low to XHigh)](charts/reasoning_scaling.png)

## 3. Table 1 — Standardized Sustained Decode & TTFT (`P1_decode`, Base Google Models)

| Model | Effort | Vis Decode tok/s (min–max) | E2E Vis tok/s | E2E Total tok/s | TTFT Vis s (min–max) | 1st Thought Summ. s* | Thought / Vis Tok | Total Time s | W0 Cold / Cached s (Cache%) | N |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| Gemini 3.8 Flash | Low | **92.3** (89.5–95.4) | 81.9 | 81.9 | **1.80** (1.53–1.89) | — | 0 / 1,266 | 15.46 | 3.74 / 3.92 (79%) | 3 |
| Gemini 3.8 Flash | Medium | **96.8** (89.9–96.8) | 42.7 | 89.7 | **16.09** (6.83–19.82) ⚠ | 3.17 | 1,459 / 1,309 | 31.04 | 2.04 / 1.96 (79%) | 3 |
| Gemini 3.8 Flash | High | **101.8** (100.7–175.6) ⚠ | 35.3 | 99.6 | **24.14** (21.71–26.94) | 3.77 | 2,338 / 1,314 | 33.75 | 3.10 / 2.40 (79%) | 3 |
| Gemini 4 Argon | Low | **68.3** (52.3–89.0) ⚠ | 55.2 | 55.2 | **5.66** (4.61–5.92) | — | 0 / 1,703 | 30.85 | 3.58 / 5.07 (79%) | 3 |
| Gemini 4 Argon | Medium | **58.8** (53.8–64.3) | 50.9 | 50.9 | **5.19** (3.13–7.62) ⚠ | — | 0 / 1,385 | 31.18 | 7.52 / 5.66 (79%) | 3 |
| Gemini 4 Argon | High | **68.7** (64.3–70.6) | 24.5 | 55.1 | **35.18** (35.12–44.15) | 7.27 | 1,863 / 1,485 | 56.66 | 5.97 / 6.46 (79%) | 3 |
| Gemini 4 Carbon | Low | **49.9** (45.5–50.0) | 38.5 | 38.5 | **6.95** (5.54–7.39) | — | 0 / 1,311 | 33.37 | 6.44 / 3.90 (79%) | 3 |
| Gemini 4 Carbon | Medium | **49.0** (46.8–51.0) | 25.2 | 47.3 | **27.48** (5.61–30.29) ⚠ | 5.07 | 1,355 / 1,527 | 54.50 | 4.92 / 12.34 (79%) | 3 |
| Gemini 4 Carbon | High | **62.8** (53.5–71.8) | 13.5 | 53.8 | **76.14** (53.34–93.03) | 5.93 | 4,065 / 1,360 | 97.60 | 5.60 / 3.65 (79%) | 3 |
| Gemini 4 Hydrogen | Low | **162.1** (159.6–167.7) | 125.5 | 137.1 | **2.14** (2.00–2.36) | — | 126 / 1,401 | 11.32 | 1.32 / 1.62 (81%) | 3 |
| Gemini 4 Hydrogen | Medium | **157.8** (149.3–173.8) | 114.7 | 144.2 | **2.89** (2.48–12.35) ⚠ | 2.45 | 349 / 1,428 | 12.89 | 1.49 / 1.67 (80%) | 3 |
| Gemini 4 Hydrogen | High | **177.8** (143.6–305.5) ⚠ | 55.5 | 157.6 | **16.30** (12.75–22.90) | 2.21 | 2,191 / 1,461 | 27.08 | 1.54 / 1.42 (80%) | 3 |
| Gemini 4 Hydrogen | XHigh | **287.6** (171.6–306.6) ⚠ | 41.5 | 170.7 | **27.60** (15.05–30.95) ⚠ | 2.38 | 4,225 / 1,380 | 32.70 | 2.05 / 1.44 (80%) | 3 |
| Gemini 4 Neon | Low | **87.9** (84.6–89.7) | 72.4 | 80.9 | **3.51** (3.00–3.77) | 3.47 | 154 / 1,531 | 20.52 | 2.58 / 5.26 (79%) | 3 |
| Gemini 4 Neon | Medium | **111.4** (93.8–115.4) | 40.9 | 94.8 | **22.57** (19.96–23.85) | 3.50 | 1,821 / 1,427 | 38.03 | 3.64 / 3.21 (78%→79%) | 3 |
| Gemini 4 Neon | High | **101.2** (99.8–793.7) ⚠ | 39.1 | 90.2 | **23.80** (19.95–24.77) | 4.20 | 2,012 / 1,502 | 38.94 | 3.02 / 7.03 (79%) | 3 |
| Gemini 4 Neon | XHigh | **100.4** (93.5–118.3) | 34.3 | 92.7 | **29.73** (27.79–72.70) ⚠ | 3.30 | 2,652 / 1,530 | 46.27 | 2.86 / 3.17 (79%) | 3 |

> `*` `1st Thought Summ. s` (`t_first_thought_summary_s`) is strictly an **upper bound** on first raw thought token (ACP streams summarized thought paragraphs; `—` indicates 0 thought summary chunks). `⚠` flags `max/min > 1.35` on `visible_decode_tok_s` or `> 2.0` on `t_first_vis_s`. Max 1st-chunk adjustment delta (`visible_decode_adj_tok_s` vs `visible_decode_tok_s`): **1.55%**.

## 4. Table 2 — Reasoning-Effort Scaling (`P2_reasoning`, Base Google Models)

| Model | Effort | Thought Tok | Vis Tok | TTFT Vis s (min–max) | 1st Thought Summ. s* | Vis Decode tok/s (min–max) | E2E Total tok/s | Total Time s | P2 Accuracy (8GB=16s, 10GB=13s) | N |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | :---: |
| Gemini 3.8 Flash | Low | 0 | 2,784 | **1.99** (1.89–2.09) | — | **134.4** (132.9–135.9) | 121.1 | 22.88 | 0/2 (0%; 8GB:0, 10GB:0) | 2 |
| Gemini 3.8 Flash | Medium | 6,750 | 886 | **51.59** (51.20–51.97) | 4.37 | **164.5** (142.7–186.3) | 133.2 | 57.36 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 3.8 Flash | High | 11,904 | 964 | **84.06** (75.26–92.87) | 4.12 | **173.3** (168.8–177.7) | 143.0 | 89.98 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Argon | Low | 0 | 1,496 | **4.85** (4.47–5.24) | — | **89.6** (76.7–102.5) | 68.0 | 22.18 | 0/2 (0%; 8GB:1, 10GB:0) | 2 |
| Gemini 4 Argon | Medium | 0 | 1,228 | **5.80** (4.81–6.80) | — | **100.7** (98.0–103.5) | 67.1 | 18.31 | 1/2 (50%; 8GB:2, 10GB:1) | 2 |
| Gemini 4 Argon | High | 7,574 | 945 | **82.49** (71.97–93.02) | 5.94 | **117.5** (108.6–126.5) | 93.7 | 91.08 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Carbon | Low | 0 | 934 | **4.07** (2.73–5.40) | — | **76.4** (68.4–84.4) | 57.2 | 16.89 | 1/2 (50%; 8GB:2, 10GB:1) | 2 |
| Gemini 4 Carbon | Medium | 14,828 | 735 | **169.45** (152.16–186.73) | 7.68 | **114.5** (112.1–116.9) | 88.4 | 176.44 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Carbon | High | 34,683 | 708 | **445.04** (414.08–476.01) | 6.14 | — | 79.9 | 445.66 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Hydrogen | Low | 2,606 | 714 | **12.72** (12.26–13.18) | 2.69 | **274.8** (258.9–290.7) | 212.1 | 15.67 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Hydrogen | Medium | 4,014 | 820 | **18.58** (17.59–19.57) | 2.86 | **237.4** (237.3–237.4) | 215.9 | 22.40 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Hydrogen | High | 9,324 | 762 | **39.95** (39.66–40.24) | 2.33 | **295.1** (290.0–300.2) | 234.6 | 42.99 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Hydrogen | XHigh | 23,818 | 692 | **98.74** (91.46–106.02) | 2.49 | **331.4** (331.2–331.6) | 241.8 | 101.60 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Neon | Low | 3,020 | 866 | **27.81** (25.70–29.91) | 4.28 | **128.8** (126.9–130.7) | 111.5 | 34.81 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Neon | Medium | 5,722 | 794 | **42.32** (38.22–46.43) | 3.92 | **165.1** (159.2–170.9) | 137.3 | 47.52 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Neon | High | 10,338 | 698 | **80.99** (79.52–82.47) | 5.08 | **157.6** (148.3–166.8) | 128.6 | 85.89 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |
| Gemini 4 Neon | XHigh | 25,028 | 675 | **198.40** (162.46–234.34) | 4.28 | **172.3** (168.3–176.4) | 127.8 | 203.03 | 2/2 (100%; 8GB:2, 10GB:2) | 2 |

### Within-Family Effort Scaling Multipliers (`P2_reasoning`, Highest vs. Lowest Tested Effort)

| Model Family | Span | Thought Tok | TTFT Vis | Vis Decode tok/s | Total Time |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Gemini 3.8 Flash | Low → High | 0 → 11,904 | 42.27× | 1.29× | 3.93× |
| Gemini 4 Argon | Low → High | 0 → 7,574 | 17.00× | 1.31× | 4.11× |
| Gemini 4 Carbon | Low → High | 0 → 34,683 | 109.45× | — | 26.38× |
| Gemini 4 Hydrogen | Low → XHigh | 9.14× | 7.76× | 1.21× | 6.48× |
| Gemini 4 Neon | Low → XHigh | 8.29× | 7.14× | 1.34× | 5.83× |

> Note: `—` in `Vis Decode tok/s` indicates all visible tokens were flushed in a single ACP chunk (`t_last_vis_s == t_first_vis_s`, so inter-chunk visible decode rate is undefined; see `E2E Total tok/s`).

## 5. Table 3 — Orchestrators (`P1_decode` + `W0`)

| Orchestrator | Vis Decode tok/s (min–max) | E2E Vis tok/s | E2E Total tok/s | TTFT Vis s (min–max) | 1st Thought Summ. s* | Thought / Vis Tok | Total Time s | W0 Cold / Cached s (Cache%) | N |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| Orchestrator (Carbon) | **58.1** (48.4–67.7) ⚠ | 21.4 | 55.9 | **43.84** (38.49–49.19) | 6.27 | 2,360 / 1,485 | 70.68 | 6.05 / 3.02 (36%→80%) | 2 |
| Orchestrator (Argon) | **88.9** (82.9–94.9) | 64.0 | 73.6 | **7.16** (6.31–8.01) | 6.68 | 247 / 1,675 | 26.35 | 8.14 / 5.44 (0%) | 2 |
| Orchestrator (Neon) | **166.1** (161.8–170.5) | 23.4 | 101.4 | **49.77** (49.34–50.20) | 6.27 | 4,546 / 1,370 | 58.37 | 3.61 / 3.43 (80%) | 2 |

## 6. Data Quality, Retries & Tool-Call Rejections

| Phase | Total | Valid | Invalid | Retries | Tool-Call Rejections |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `W0_cold` | 20 | 20 | 0 | 0 | 0 |
| `W0_cached` | 20 | 20 | 0 | 0 | 0 |
| `P1_decode` | 57 | 57 | 0 | 0 | 0 |
| `P2_reasoning` | 34 | 34 | 0 | 0 | 0 |
| `drift_end` | 3 | 3 | 0 | 0 | 0 |

> Clean sweep: **0 invalid trials** and **0 tool-call rejections** across all 134 recorded trials.

## 7. Drift Check (Start vs. End of Sweep)

| Anchor Model | Metric | Start (`P1_decode`) Median | End (`drift_end`) Median | Delta (%) | Status |
| :--- | :--- | ---: | ---: | ---: | :--- |
| Gemini 3.8 Flash (Low) (n=3→3) | Visible Decode (tok/s) | 92.3 | 96.0 | +4.1% | Stationary (≤10%) |
| Gemini 3.8 Flash (Low) (n=3→3) | TTFT Visible (s) | 1.80 | 2.27 | +26.3% | Noticeable drift (>20%) |
| Gemini 3.8 Flash (Low) (n=3→3) | Total Time (s) | 15.46 | 16.45 | +6.4% | Stationary (≤10%) |

## 8. Methodology & Metric Definitions

- **Harness & Isolation**: Single persistent `agy acp --stdio` process (JSON-RPC 2.0, unsmoothed backend chunks, `concurrency=1`, `1.5s` cooldown). Every `P1_decode`, `P2_reasoning`, and `drift_end` trial executes in a fresh isolated `session/new` → `session/set_model` → `session/prompt` → `session/close` conversation with a unique `[Run-Nonce]` and explicit zero-tool guardrails (any `tool_call` or `session/request_permission` triggers immediate `session/cancel` and `valid=false`).
- **Input Context & Cache Behavior**: Antigravity attaches its standard agent system prompt + tool schema (~10,603 input tokens per Turn-1 call). Fresh sessions include per-conversation metadata so cross-session prompt caching is typically cold (`W0_cold`, `P1_decode`, `P2_reasoning`), reflecting real Turn-1 agent TTFT. `W0_cached` executes Turn 2 inside the same `W0` session to measure warm/cached Turn-2 TTFT and `cache_hit_ratio = cached_read_tokens / (input_tokens + cached_read_tokens)`.
- **Exact Token Math**: ACP reports exact API counts where `input_tokens` is uncached prompt tokens, `output_tokens` **includes** `thought_tokens`, and `total_tokens = input_tokens + cached_read_tokens + output_tokens`. Thus **`visible_tokens = output_tokens - thought_tokens`**.
- **Headline Metric Formulas**:
  - **`visible_decode_tok_s`** (gold-standard sustained decode speed): `visible_tokens / (t_last_vis_s - t_first_vis_s)` — isolates visible generation throughput without thinking or post-stream teardown overhead. Also cross-checked against 1st-chunk-adjusted `visible_decode_adj_tok_s` and `visible_decode_end_tok_s` in `summary.csv`.
  - **`ttft_visible_s`** (`t_first_vis_s`): Time from `session/prompt` dispatch to first streamed visible answer chunk. Equals pure prefill + queue TTFT when `thought_tokens == 0`, and includes full thinking duration when `thought_tokens > 0`.
  - **`e2e_visible_tok_s`** = `visible_tokens / t_end_turn_s`; **`e2e_total_tok_s`** = `output_tokens / t_end_turn_s`.
- **Critical Thought-Summary Caveat**: ACP `agent_thought_chunk` events emit **summarized thought paragraphs**, NOT individual raw thinking tokens. Accordingly, `t_first_thought_summary_s` is reported strictly as an **upper bound** on first-thought TTFT, and `thinking_decode_tok_s` is intentionally **not** computed from summary-chunk timestamps (which would omit the initial batch of raw thoughts and artificially inflate thinking tok/s).
- **Aggregation & Variance Flags**: Headline tables report the **median** (with **min–max** range when `N ≥ 2`) across `valid == true` trials; **mean** is additionally written to `summary.json` and `summary.csv`. Cells are flagged `⚠` when `max/min > 1.35` on `visible_decode_tok_s` or `max/min > 2.0` on `t_first_vis_s`.
