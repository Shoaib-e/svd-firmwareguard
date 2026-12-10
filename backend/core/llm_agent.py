import os
import re
import litellm
from litellm import completion
from dotenv import load_dotenv

load_dotenv()

# Free-tier Gemini models (Google AI Studio, no credit card), best quality first.
# Each model has its own free quota, so if one is rate-limited we fail over to the next.
DEFAULT_MODELS = [
    "gemini/gemini-3.8-flash",
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.1-flash-lite",
]

# Errors that mean "try the next model" instead of crashing.
FAILOVER_ERRORS = (
    litellm.RateLimitError,
    litellm.NotFoundError,
    litellm.ServiceUnavailableError,
    litellm.InternalServerError,
    litellm.APIConnectionError,
    litellm.Timeout,
)


def _build_model_chain(model_name: str = None) -> list:
    """LLM_MODEL in .env (comma-separated allowed) goes first, defaults are appended as fallbacks."""
    preferred = model_name or os.getenv("LLM_MODEL", "")
    chain = [m.strip() for m in preferred.split(",") if m.strip()]
    for m in DEFAULT_MODELS:
        if m not in chain:
            chain.append(m)
    return chain


class LLMGenerator:
    """Handles grounded prompt construction and LLM code generation."""

    def __init__(self, model_name: str = None):
        self.models = _build_model_chain(model_name)
        self.model = self.models[0]
        self.last_model_used = None

    def generate_code(self, user_prompt: str, svd_context: str, feedback_errors: list = None, previous_code: str = "") -> str:
        system_prompt = (
            "You are an expert bare-metal embedded firmware engineer. "
            "Write clean, production-grade C register-level firmware for the target device. "
            "The hardware context in the user message was generated from the official SVD and is exact: "
            "follow its RULES strictly and use only the names it provides. "
            "Output ONLY raw C code, no explanations."
        )

        user_message = f"### HARDWARE CONTEXT (exact, from the SVD):\n{svd_context}\n\n### TASK:\n{user_prompt}"

        if feedback_errors:
            error_list = "\n".join([f"- {err}" for err in feedback_errors])
            user_message += (
                f"\n\n### PREVIOUS CODE FAILED STATIC SVD VERIFICATION:\n```c\n{previous_code}\n```\n"
                f"### VERIFICATION ERRORS TO FIX:\n{error_list}\n"
                "Regenerate the complete C code fixing every error listed above."
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        print(f"[DEBUG] Prompt size: ~{len(system_prompt + user_message) // 4} tokens")

        failures = []
        for model in self.models:
            try:
                # Temperature is left at the provider default: Gemini 3.x models are
                # tuned for it, and lowering it can hurt output quality.
                response = completion(model=model, messages=messages, timeout=90)
                raw_output = (response.choices[0].message.content or "").strip()
                if not raw_output:
                    failures.append(f"{model}: empty response")
                    continue
                self.last_model_used = model
                print(f"[INFO] Generated with {model}")
                return self._strip_markdown_fences(raw_output)
            except FAILOVER_ERRORS as e:
                short = str(e).replace("\n", " ")[:200]
                print(f"[WARN] {model} failed ({type(e).__name__}); trying next model.")
                failures.append(f"{model}: {type(e).__name__} - {short}")

        raise RuntimeError("All models failed:\n" + "\n".join(failures))

    @staticmethod
    def _strip_markdown_fences(text: str) -> str:
        """Extracts pure C/C++ code from markdown code blocks if present."""
        match = re.search(r"```(?:c|cpp|C|C\+\+)?\n(.*?)```", text, re.DOTALL)
        if match:
            return match.group(1).strip()
        return text.strip()
