<!-- run_id=9be6b6dc model_id=gemini-4-carbon-medium trial_idx=2 retry_idx=0 session_id=0b23ec26-2cb4-406f-9d29-15d0327e9db3 parsed_8gb=16 parsed_10gb=13 correct_8gb=True correct_10gb=True correct_both=True -->

### 1. Minimum Makespan (8 GB Limit)
The minimum makespan (completion time of F) under the 8 GB memory limit is **16 seconds**.

### 2. Optimal Schedule and Concurrent Memory (8 GB Limit)
**Task Schedule:**
- **A:** `[0, 3)`, Core 1
- **B:** `[5, 9)`, Core 1
- **C:** `[5, 10)`, Core 2
- **D:** `[3, 5)`, Core 1
- **E:** `[9, 13)`, Core 1
- **F:** `[13, 16)`, Core 1

**Peak Concurrent Memory per Active Interval:**
- `[0, 3)` (A): **4 GB**
- `[3, 5)` (D): **6 GB**
- `[5, 9)` (B, C): **8 GB**
- `[9, 10)` (E, C): **7 GB**
- `[10, 13)` (E): **4 GB**
- `[13, 16)` (F): **5 GB**

### 3. Proof of Optimality (8 GB Limit)
Consider subset `S = {A, B, D, E, F}`. Every pair of tasks in `S` is mutually incompatible:
- **Memory limits:** Pair (A, B) requires `4+5=9 GB > 8 GB`, and (B, D) requires `5+6=11 GB > 8 GB`.
- **Precedence chains:** `A → D → E → F` forbids overlap among `{A, D, E, F}`, while `B → E → F` forbids overlap among `{B, E, F}`.

This covers all 10 pairs in `S`. Because tasks in `S` cannot overlap at any instant, their execution intervals must be pairwise disjoint, so F cannot finish before their total duration: `3+4+2+4+3 = 16s`.

### 4. Minimum Makespan Under 10 GB Limit
Increasing the memory limit to 10 GB lowers the minimum makespan to **13 seconds**.
- **One-line schedule:** Core 1: `A [0, 3), D [4, 6), E [6, 10), F [10, 13)`; Core 2: `B [0, 4), C [4, 9)` (peak concurrent memory: 9 GB).
- **Justification:** Non-preemptive tasks B and D still cannot overlap (`5+6=11 GB > 10 GB`). If B precedes D, D finishes at `≥ 4+2=6s`; if D precedes B, `A → D` forces B to finish at `≥ 3+2+4=9s`. Either way, `max(end(B), end(D)) ≥ 6s`, and chain `E → F` adds `4+3=7s` afterward, proving makespan `≥ 6+7=13s`.
