import re
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Tuple

class BaseVerifier(ABC):
    """Abstract base class enforcing a uniform interface for static code verifiers."""

    @abstractmethod
    def verify(self, code: str, svd_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validates C/C++ firmware code against SVD rules. Returns (is_valid, list_of_errors)."""
        pass


class RegisterSyntaxVerifier(BaseVerifier):
    """Checks that all Peripheral->Register dereferences exist in the target SVD map."""

    def verify(self, code: str, svd_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        errors: List[str] = []
        peripherals = svd_data.get("peripherals", {})

        # Matches C struct pointer register access patterns like: USART2->CR1 or GPIOA->MODER
        pattern = re.compile(r"\b([A-Z0-9_]+)\s*->\s*([A-Z0-9_]+)\b")
        matches = pattern.findall(code)

        if not matches:
            errors.append(
                "No bare-metal register accesses (e.g., PERIPH->REG) detected. "
                "Code must use CMSIS-SVD register structures rather than abstract HAL delays or empty stubs."
            )
            return False, errors

        for periph_name, reg_name in matches:
            if periph_name not in peripherals:
                errors.append(
                    f"Hallucinated Peripheral: '{periph_name}' does not exist in {svd_data.get('device')} SVD."
                )
                continue

            valid_registers = peripherals[periph_name]["registers"]
            if reg_name not in valid_registers:
                available = ", ".join(list(valid_registers.keys())[:10])
                errors.append(
                    f"Invalid Register: '{periph_name}->{reg_name}' does not exist. "
                    f"Valid registers for {periph_name} include: [{available}]."
                )

        return len(errors) == 0, errors


class AccessControlVerifier(BaseVerifier):
    """Checks that read-only SVD registers are not written to in the generated C code."""

    def verify(self, code: str, svd_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        errors: List[str] = []
        peripherals = svd_data.get("peripherals", {})

        # Matches write operations: PERIPH->REG = ... or PERIPH->REG |= ...
        write_pattern = re.compile(r"\b([A-Z0-9_]+)\s*->\s*([A-Z0-9_]+)\s*(?:\|=|&=|\^=|=)")
        writes = write_pattern.findall(code)

        for periph_name, reg_name in writes:
            if periph_name in peripherals and reg_name in peripherals[periph_name]["registers"]:
                access_mode = peripherals[periph_name]["registers"][reg_name]["access"]
                if access_mode == "read-only":
                    errors.append(
                        f"Illegal Write Violation: '{periph_name}->{reg_name}' is marked 'read-only' in the SVD."
                    )

        return len(errors) == 0, errors


class CompositeStaticVerifier:
    """Aggregates multiple BaseVerifier subclasses to run a full static audit."""

    def __init__(self):
        self.verifiers: List[BaseVerifier] = [
            RegisterSyntaxVerifier(),
            AccessControlVerifier()
        ]

    def run_all(self, code: str, svd_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        all_errors: List[str] = []
        for verifier in self.verifiers:
            is_valid, errs = verifier.verify(code, svd_data)
            if not is_valid:
                all_errors.extend(errs)
        return len(all_errors) == 0, all_errors