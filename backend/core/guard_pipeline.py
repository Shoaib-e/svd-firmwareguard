"""
guard_pipeline.py - the generate -> verify -> auto-fix loop around SVDGuard.

Drop-in replacement for the parse/verify part of PipelineOrchestrator.execute_pipeline().
It works with your existing LLMGenerator.generate_code(user_prompt, svd_context,
feedback_errors, previous_code).
"""
from typing import Any, Dict

from .svd_engine import SVDGuard   # if you keep both files in backend/core/


def run_guard_pipeline(svd_path: str, user_prompt: str, generator, max_retries: int = 3) -> Dict[str, Any]:
    guard = SVDGuard.load(svd_path)
    context = guard.context_for(user_prompt)      # ~2k tokens of exact hardware truth

    attempts, code, feedback, report = [], "", None, None
    for n in range(1, max_retries + 1):
        code = generator.generate_code(user_prompt, context, feedback, code)
        report = guard.verify(code)
        attempts.append({
            "attempt": n,
            "verified": report.ok,
            "generated_code": code,
            "errors": [str(i) for i in report.errors],
            "warnings": [str(i) for i in report.warnings if i.code != "MAGIC_BIT"],
            "decoded": [i.msg for i in report.info if i.code == "DECODED"],
        })
        if report.ok:
            break
        feedback = report.feedback()              # fed straight back to the LLM

    return {
        "device": guard.device,
        "peripheral_count": len(guard.peripherals),
        "passed": bool(report and report.ok),
        "code": code,
        "header": guard.final_header(code),       # ship svd_device.h with the code
        "attempts": attempts,
    }
