<!-- run_id=fd2ebcc4 model_id=gemini-4-neon-xhigh trial_idx=2 retry_idx=0 session_id=13be4cad-59e6-4da3-8c70-4632f94e698d parsed_8gb=16 parsed_10gb=13 correct_8gb=True correct_10gb=True correct_both=True -->

## 1. Minimum Makespan (8 GB Limit)

Under the 8 GB memory limit, the minimum makespan (completion time of task F) is **16 s**.

## 2. Optimal Schedule and Peak Memory

**Task assignments (`[start, end)`, core):**
- **A:** `[0, 3)`, Core 1
- **B:** `[5, 9)`, Core 1
- **C:** `[5, 10)`, Core 2
- **D:** `[3, 5)`, Core 1
- **E:** `[9, 13)`, Core 1
- **F:** `[13, 16)`, Core 1

**Peak concurrent memory per active interval:**
- `[0, 3)`: A (4 GB)
- `[3, 5)`: D (6 GB)
- `[5, 9)`: B + C (8 GB)
- `[9, 10)`: C + E (7 GB)
- `[10, 13)`: E (4 GB)
- `[13, 16)`: F (5 GB)

## 3. Optimality Proof (8 GB Limit)

Consider S = {A, B, D, E, F}. No two tasks in S can run simultaneously in any valid schedule:
- Precedence chains A→D→E→F and B→E→F forbid overlap for every pair in S except (A, B) and (B, D).
- The 8 GB cap forbids both remaining pairs: mem(A)+mem(B) = 4+5 = 9 GB > 8 GB and mem(B)+mem(D) = 5+6 = 11 GB > 8 GB.

Therefore, all five tasks in S must occupy pairwise disjoint intervals within [0, M] for any makespan M, forcing M ≥ 3+4+2+4+3 = 16 s. Since Section 2 achieves 16 s validly, 16 s is optimal.

## 4. Minimum Makespan (10 GB Limit)

At 10 GB, the new minimum makespan is **13 s**.

**Schedule:** A `[0, 3)` Core 2; B `[0, 4)` Core 1; C `[3, 8)` Core 2; D `[4, 6)` Core 1; E `[6, 10)` Core 1; F `[10, 13)` Core 1.

**Justification:** Pairs (A, B) and (C, D) need 9 GB each and can now overlap, making this schedule valid (peak memory 9 GB on `[0, 3)` and `[4, 6)`, all prerequisites met). However, {B, D, E, F} remains pairwise mutually exclusive: B→E→F, D→E→F, and mem(B)+mem(D) = 5+6 = 11 GB > 10 GB, forcing M ≥ 4+2+4+3 = 13 s.
