import os
from lxml import etree
from typing import Dict, Any, List

class SVDParser:
    """Encapsulates CMSIS-SVD XML parsing and hardware register lookup."""

    def __init__(self, svd_directory: str = "svd_data"):
        self.svd_directory = svd_directory
        self._cache: Dict[str, Dict[str, Any]] = {}

    def list_available_mcus(self) -> List[str]:
        """Dynamically scans the svd_data folder for .svd files."""
        if not os.path.exists(self.svd_directory):
            return []
        return sorted([
            f.replace(".svd", "") 
            for f in os.listdir(self.svd_directory) 
            if f.endswith(".svd")
        ])

    def parse_mcu(self, mcu_name: str) -> Dict[str, Any]:
        """Parses an SVD file into a clean dictionary of peripherals and registers."""
        if mcu_name in self._cache:
            return self._cache[mcu_name]

        file_path = os.path.join(self.svd_directory, f"{mcu_name}.svd")
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"SVD file for {mcu_name} not found at {file_path}")

        tree = etree.parse(file_path)
        root = tree.getroot()

        device_name = root.findtext("name", default=mcu_name).strip()
        peripherals_map: Dict[str, Any] = {}

        # First pass: parse all peripheral definitions
        raw_peripherals = {}
        for periph in root.findall(".//peripheral"):
            p_name = periph.findtext("name", "").strip()
            if p_name:
                raw_peripherals[p_name] = periph

        # Second pass: resolve <derivedFrom> inheritance and extract registers
        for p_name, periph_elem in raw_peripherals.items():
            base_addr = periph_elem.findtext("baseAddress", "0x0").strip()
            derived_from = periph_elem.get("derivedFrom")

            target_elem = raw_peripherals.get(derived_from, periph_elem) if derived_from else periph_elem
            registers = self._extract_registers(target_elem)

            peripherals_map[p_name] = {
                "base_address": base_addr,
                "registers": registers
            }

        parsed_data = {
            "device": device_name,
            "peripherals": peripherals_map
        }
        self._cache[mcu_name] = parsed_data
        return parsed_data

    def _extract_registers(self, periph_elem: etree._Element) -> Dict[str, Any]:
        """Helper method to extract registers and bit-fields for a peripheral."""
        registers = {}
        for reg in periph_elem.findall(".//register"):
            r_name = reg.findtext("name", "").strip()
            if not r_name:
                continue
            
            offset = reg.findtext("addressOffset", "0x0").strip()
            access = reg.findtext("access", "read-write").strip()
            
            fields = {}
            for field in reg.findall(".//field"):
                f_name = field.findtext("name", "").strip()
                bit_offset = field.findtext("bitOffset", "0").strip()
                bit_width = field.findtext("bitWidth", "1").strip()
                if f_name:
                    fields[f_name] = {
                        "bit_offset": int(bit_offset),
                        "bit_width": int(bit_width)
                    }

            registers[r_name] = {
                "offset": offset,
                "access": access,
                "fields": fields
            }
        return registers

    def get_relevant_context(self, mcu_name: str, user_prompt: str) -> str:
        """Filters SVD data based on keywords in the user prompt to prevent token overflow."""
        data = self.parse_mcu(mcu_name)
        prompt_upper = user_prompt.upper()
        
        matched_periphs = {}
        for p_name, p_data in data["peripherals"].items():
            # Always include RCC (Reset and Clock Control) for STM32 clock enabling
            if p_name.startswith("RCC") or p_name in prompt_upper or any(
                key in prompt_upper and p_name.startswith(key) 
                for key in ["GPIO", "USART", "UART", "TIM", "SPI", "I2C", "ADC", "DMA"]
            ):
                matched_periphs[p_name] = p_data

        # Fallback if no specific peripheral keyword was detected
        if not matched_periphs:
            matched_periphs = dict(list(data["peripherals"].items())[:6])

        context_lines = [f"TARGET MCU: {data['device']}"]
        for p_name, p_info in matched_periphs.items():
            reg_names = list(p_info["registers"].keys())
            context_lines.append(
                f"- Peripheral {p_name} (Base: {p_info['base_address']}): Valid Registers = {', '.join(reg_names)}"
            )
            # Include bit-field details for registers
            for r_name, r_info in list(p_info["registers"].items())[:12]:
                if r_info["fields"]:
                    f_str = ", ".join([f"{fn}[bit {fd['bit_offset']}]" for fn, fd in r_info["fields"].items()])
                    context_lines.append(f"    * {p_name}->{r_name} ({r_info['access']}): {f_str}")

        return "\n".join(context_lines)