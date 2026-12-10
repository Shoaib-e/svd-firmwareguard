# SVD FirmwareGuard

Generates and verifies embedded C firmware against a chip's official CMSIS-SVD register map.
The LLM receives an exact, compact hardware excerpt built from the SVD. Its output is then checked
against the same SVD (names, offsets, bit fields, clock enables, read-only writes) and errors are fed
back for automatic fixing. A second mode checks hand-written C code without using an LLM.

## Team

| Name | Roll number | Focus |
|---|---|---|
| Shoaib Raza | 25k-6063 | Python core, SVD parser, prompt grounding |
| Warisha Amir | 25k-6003 | Static analysis checks |
| Nimra Shaikh | 25k-6041 | FastAPI, DevOps, evaluation pipeline |

## How it works

1. The browser UI (`frontend/index.html`) sends a request to the FastAPI backend.
2. `backend/core/orchestrator.py` locates the chip's `.svd` file and runs the guard loop.
3. `backend/core/svd_engine.py` parses the SVD, builds a compact context and a generated header (`svd_device.h`), and verifies code.
4. `backend/core/llm_agent.py` calls the LLM (Gemini through LiteLLM, with model failover).
5. Errors from the verifier are sent back to the LLM until the code passes or the retry limit is reached.

## Requirements

- Python 3.10 or newer
- Git
- A free Gemini API key from Google AI Studio (only needed for the Generate mode)
- Optional: GCC, which enables a real compiler check of verified code

## Setup (Windows PowerShell)

```
git clone https://github.com/<shoaib_e>/svd-firmwareguard.git
cd svd-firmwareguard
python -m venv venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
venv\Scripts\activate
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` and set `GEMINI_API_KEY` (never commit this file).

## Run

```
python -m uvicorn backend.main:app --reload
```

Open http://127.0.0.1:8000. The "Check my code" mode works without an API key.

## API

| Method and path | Purpose |
|---|---|
| GET /api/mcus | Lists the SVD files in `svd_data/` |
| POST /api/generate | Generates firmware, verifies it and retries on errors |
| POST /api/verify | Verifies supplied C code against the SVD |

## Project layout

```
backend/        FastAPI app (main.py, models.py)
backend/core/   svd_engine.py, guard_pipeline.py, orchestrator.py, llm_agent.py
frontend/       index.html (single-page UI)
svd_data/       chip SVD files
benchmark/      prompts.json, run_benchmark.py, baseline code, results
```

## Benchmark

```
python benchmark/run_benchmark.py import --svd svd_data/STM32H523.svd --arm claude --dir benchmark/baseline_claude
python benchmark/run_benchmark.py run --svd svd_data/STM32H523.svd --reps 3 --model gemini/gemini-3.5-flash-lite
python benchmark/run_benchmark.py rescore --svd svd_data/STM32H523.svd
python benchmark/run_benchmark.py report
```

Results are stored in `benchmark/results.jsonl` and summarised in `benchmark/report.md`.

## Limitations

- Verification is structural. It does not prove that firmware works on real hardware.
- The SVD file itself can contain errors; the engine flags some, and repairs one case by inference.
- Checks use pattern matching and structural parsing, not a full C syntax tree.
- Tested on four STM32 SVD files; the benchmark covers one chip and one free model.

## Data and licences

The SVD files come from the chip vendor. Keep their licence headers and attribute the source.

## AI assistance

[State which AI tools you used, for what, and how you checked the results, as your instructor requires.]
