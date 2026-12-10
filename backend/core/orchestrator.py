import os
import re
from typing import List

from .svd_engine import SVDGuard
from .guard_pipeline import run_guard_pipeline
from .llm_agent import LLMGenerator
from ..models import GenerateResponse, AttemptLog, VerifyResponse


class PipelineOrchestrator:
    """Grounded generation -> deterministic SVD verification -> auto-fix retries."""

    def __init__(self, svd_dir: str = "svd_data"):
        self.svd_dir = svd_dir
        self.generator = LLMGenerator()

    # ------------------------------------------------------------ SVD files
    def list_available_mcus(self) -> List[str]:
        if not os.path.isdir(self.svd_dir):
            return []
        return sorted(os.path.splitext(f)[0] for f in os.listdir(self.svd_dir)
                      if f.lower().endswith(".svd"))

    def _svd_path(self, mcu_name: str) -> str:
        name = (mcu_name or "").strip()
        if name.lower().endswith(".svd"):
            name = name[:-4]
        # Only ever return a path that came from the directory listing (no path traversal).
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", name) and os.path.isdir(self.svd_dir):
            for f in os.listdir(self.svd_dir):
                stem, ext = os.path.splitext(f)
                if ext.lower() == ".svd" and stem.lower() == name.lower():
                    return os.path.join(self.svd_dir, f)
        raise FileNotFoundError(f"No SVD file named '{mcu_name}' in '{self.svd_dir}/'.")

    # ----------------------------------------------------------- generation
    def execute_pipeline(self, mcu_name: str, user_prompt: str, max_retries: int = 3) -> GenerateResponse:
        result = run_guard_pipeline(self._svd_path(mcu_name), user_prompt, self.generator, max_retries)

        logs = [
            AttemptLog(
                attempt=a["attempt"],
                passed=a["verified"],
                errors=a["errors"],
                generated_code=a["generated_code"],
                warnings=a["warnings"],
                decoded=a["decoded"],
            )
            for a in result["attempts"]
        ]
        last = logs[-1]
        return GenerateResponse(
            mcu_name=mcu_name,
            success=result["passed"],
            final_code=result["code"],
            total_attempts=len(logs),
            logs=logs,
            extracted_peripherals_count=result["peripheral_count"],
            device=result["device"],
            header_code=result["header"],
            warnings=last.warnings,
            decoded=last.decoded,
        )

    # ------------------------------------------------- verify hand-written code
    def verify_code(self, mcu_name: str, code: str) -> VerifyResponse:
        guard = SVDGuard.load(self._svd_path(mcu_name))
        rep = guard.verify(code)
        return VerifyResponse(
            mcu_name=mcu_name,
            device=guard.device,
            passed=rep.ok,
            errors=[str(i) for i in rep.errors],
            warnings=[str(i) for i in rep.warnings],
            decoded=[i.msg for i in rep.info if i.code == "DECODED"],
            notes=[str(i) for i in rep.info if i.code != "DECODED"],
            header_code=guard.final_header(code),
        )
