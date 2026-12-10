# SVD FirmwareGuard benchmark report

## 1. Headline numbers

| Arm | Runs | Success | 95% CI | First attempt | Errors/run | Warnings/run | Self-contained | LLM calls | Tokens | Sec/run | Tokens per success |
|---|---|---|---|---|---|---|---|---|---|---|---|
| claude | 17 | 17/17 (100%) | 82% to 100% | 100% | 0.00 | 0.12 | 0% | 0.0 | 0 | 0.0 | - |
| plain | 51 | 24/51 (47%) | 34% to 60% | 47% | 1.02 | 0.76 | 0% | 1.0 | 788 | 47.2 | 1675 |
| grounded | 51 | 47/51 (92%) | 81% to 97% | 92% | 0.31 | 0.00 | 100% | 1.0 | 4109 | 51.3 | 4459 |
| guard | 51 | 51/51 (100%) | 93% to 100% | 90% | 0.00 | 0.00 | 100% | 1.1 | 4474 | 50.7 | 4474 |

Which model produced the code (arms are only comparable if these match):

| Arm | Models |
|---|---|
| claude | hand-written: 17 |
| plain | gemini/gemini-3.5-flash-lite: 48, gemini/gemini-3.1-flash-lite: 2, gemini/gemini-3.8-flash: 1 |
| grounded | gemini/gemini-3.5-flash-lite: 50, gemini/gemini-3.8-flash: 1 |
| guard | gemini/gemini-3.5-flash-lite: 49, gemini/gemini-3.8-flash: 1, gemini/gemini-3.1-flash-lite: 1 |

## 2. Head-to-head (paired by prompt and repetition)

| A | B | Pairs | A only wins | B only wins | Both pass | Both fail | Change (B minus A) | p-value | Reading |
|---|---|---|---|---|---|---|---|---|---|
| claude | plain | 17 | 11 | 0 | 6 | 0 | -65 points | 0.001 | significant |
| claude | grounded | 17 | 1 | 0 | 16 | 0 | -6 points | 1.000 | too few differences to tell |
| claude | guard | 17 | 0 | 0 | 17 | 0 | +0 points | 1.000 | too few differences to tell |
| plain | grounded | 51 | 3 | 26 | 21 | 1 | +45 points | 0.000 | significant |
| plain | guard | 51 | 0 | 27 | 24 | 0 | +53 points | 0.000 | significant |
| grounded | guard | 51 | 0 | 4 | 47 | 0 | +8 points | 0.125 | too few differences to tell |

## 3. What goes wrong (error types per 100 runs)

| Error | claude | plain | grounded | guard |
|---|---|---|---|---|
| CLOCK_NOT_ENABLED | 0 | 45 | 0 | 0 |
| COMMENT_BITS_MISMATCH | 0 | 2 | 0 | 0 |
| EXTI_PORT_MAP_MISSING | 0 | 4 | 0 | 0 |
| HALLUCINATED_FIELD | 0 | 0 | 31 | 0 |
| HALLUCINATED_PERIPHERAL | 0 | 8 | 0 | 0 |
| UNKNOWN_REGISTER | 0 | 43 | 0 | 0 |

| Warning (not counted as failure) | claude | plain | grounded | guard |
|---|---|---|---|---|
| HARDCODED_DIVISOR | 0 | 4 | 0 | 0 |
| NO_PIN_CONFIG | 12 | 0 | 0 | 0 |
| UNVERIFIED_VENDOR_MACRO | 0 | 73 | 0 | 0 |

## 4. Success rate by task type

| Category | claude | plain | grounded | guard |
|---|---|---|---|---|
| analog | 100% (1) | 0% (3) | 100% (3) | 100% (3) |
| bus | 100% (2) | 50% (6) | 83% (6) | 100% (6) |
| gpio | 100% (3) | 89% (9) | 100% (9) | 100% (9) |
| irq | 100% (1) | 0% (3) | 100% (3) | 100% (3) |
| system | 100% (2) | 83% (6) | 50% (6) | 100% (6) |
| timer | 100% (3) | 0% (9) | 100% (9) | 100% (9) |
| uart | 100% (5) | 53% (15) | 100% (15) | 100% (15) |

## 5. How to read this honestly

- Success means: no verifier errors AND the code uses the requested peripheral. It does NOT prove the firmware works on real hardware (clock tree, pin choice, timing and silicon errata are outside the SVD).
- The verifier is also the oracle inside the `guard` loop, so use the First attempt column to judge the SVD context itself, and Success to judge the whole loop.
- Arms that include vendor headers (Self-contained below 100%) cannot be compiler-checked; their vendor-specific macros are only warned about.
- Free-tier LLM outputs vary run to run. Use at least 3 repetitions and trust the confidence intervals, not single numbers.
- Compare cost columns only between arms that call the LLM (plain, grounded, guard).
