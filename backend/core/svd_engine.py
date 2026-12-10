#!/usr/bin/env python3
"""
SVD Guard engine
================
Turns a CMSIS-SVD file into ground truth for embedded firmware:

  1. PARSE      - peripherals, registers (exact offsets), fields, alternates,
                  derived peripherals, dim arrays, clusters, interrupts.
  2. GENERATE   - a deterministic C header (svd_device.h) whose struct layouts
                  are proven against the SVD with _Static_assert. The LLM never
                  has to invent a register layout again.
  3. VERIFY     - checks firmware C code (AI-written OR hand-written):
                    * hallucinated peripherals / registers / fields / IRQs
                    * hand-written structs whose offsets disagree with the SVD
                    * wrong or invalid base addresses, raw "magic" addresses
                    * writes to read-only registers
                    * bit numbers that hit undefined/reserved bits
                    * peripheral used without its RCC clock enabled (or before)
                    * USART/SPI/I2C used with no GPIO pin setup
                    * hard-coded baud divisors
                    * real compiler check (gcc, if installed)

Usage as a library:
    guard = SVDGuard("svd_data/STM32H523.svd")
    ctx   = guard.context_for("Initialize USART2 at 115200")   # give to the LLM
    rep   = guard.verify(code)                                 # rep.ok / rep.feedback()
    hdr   = guard.final_header(code)                           # ship with the code

Usage as a CLI:
    python svd_engine.py STM32H523.svd firmware.c [--header svd_device.h]
"""
from __future__ import annotations

import copy
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _num(s, default=None):
    if s is None:
        return default
    s = s.strip()
    if not s:
        return default
    try:
        if s.startswith("#"):
            return int(s[1:], 2)
        return int(s, 0)
    except ValueError:
        try:
            return int(s, 10)
        except ValueError:
            return default


def _txt(el, tag, default=None):
    c = el.find(tag)
    if c is None or c.text is None:
        return default
    return c.text.strip()


_ACC = {"read-only": "ro", "write-only": "wo", "read-write": "rw",
        "writeOnce": "wo", "read-writeOnce": "rw"}


def _acc(s):
    return _ACC.get(s) if s else None


def _ident(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", s)
    return "_" + s if s and s[0].isdigit() else s


def _dim_names(el):
    dim = _num(_txt(el, "dim"))
    if dim is None:
        return [(None, 0)]
    inc = _num(_txt(el, "dimIncrement"), 0)
    idx = _txt(el, "dimIndex")
    names = None
    if idx:
        if "," in idx:
            names = [x.strip() for x in idx.split(",")]
        else:
            m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", idx)
            if m:
                names = [str(i) for i in range(int(m[1]), int(m[2]) + 1)]
            else:
                m = re.fullmatch(r"\s*([A-Z])\s*-\s*([A-Z])\s*", idx)
                if m:
                    names = [chr(c) for c in range(ord(m[1]), ord(m[2]) + 1)]
    if not names or len(names) != dim:
        names = [str(i) for i in range(dim)]
    return [(names[i], i * inc) for i in range(dim)]


def _sub(name: str, idx) -> str:
    if idx is None:
        return name
    return name.replace("[%s]", idx).replace("%s", idx)


# --------------------------------------------------------------------------
# data model
# --------------------------------------------------------------------------


@dataclass
class Field:
    name: str
    lsb: int
    width: int
    access: str = ""


@dataclass
class Register:
    name: str
    offset: int
    size: int
    access: str
    fields: List[Field] = field(default_factory=list)
    alternate_of: Optional[str] = None


@dataclass
class Peripheral:
    name: str
    base: int
    regs: List[Register]
    template: str
    interrupts: Dict[str, int]
    derived_from: Optional[str] = None


@dataclass
class Issue:
    severity: str          # "error" | "warning" | "info"
    code: str
    msg: str
    line: Optional[int] = None

    def __str__(self):
        where = f"line {self.line}: " if self.line else ""
        return f"[{self.code}] {where}{self.msg}"


@dataclass
class Report:
    issues: List[Issue] = field(default_factory=list)

    def add(self, sev, code, msg, line=None):
        self.issues.append(Issue(sev, code, msg, line))

    @property
    def errors(self):
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self):
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def info(self):
        return [i for i in self.issues if i.severity == "info"]

    @property
    def ok(self):
        return not self.errors

    def feedback(self) -> List[str]:
        """Error strings ready to feed back to the LLM for an auto-fix retry."""
        return [str(i) for i in self.errors]


# --------------------------------------------------------------------------
# C-source helpers
# --------------------------------------------------------------------------

_COMMENT_RE = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", re.S)


def _strip(code: str) -> str:
    """Blank out comments and string literals but keep every newline."""
    return _COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), code)


_ACCESS_RE = re.compile(r"(?<![\w.>])([A-Za-z_]\w*)\s*->\s*([A-Za-z_]\w*)")
_CAPS_RE = re.compile(r"[A-Z][A-Z0-9_]*")
_WRITE_RE = re.compile(
    r"\s*(?:\|=|&=|\^=|<<=|>>=|\+=|-=|(?<![=!<>|&^+\-*/%])=(?!=))")
_SHIFT_RE = re.compile(r"<<\s*(\d+)")
_MACRO_USE_RE = re.compile(r"\b[A-Za-z_]\w*_(?:Pos|Msk)\b")
_IRQ_USE_RE = re.compile(r"\b([A-Za-z_]\w*)_IRQn\b")
_HEXLIT_RE = re.compile(r"\b0[xX][0-9A-Fa-f]{6,8}[uUlL]*\b")

# ARM core peripherals come from CMSIS core headers, not from the device SVD.
_CORE = {"NVIC", "SysTick", "SCB", "DWT", "ITM", "CoreDebug", "MPU", "TPI", "FPU", "SCnSCB"}

_COMM_RE = re.compile(r"^(LP)?U(S)?ART|^SPI|^I2C|^I3C|^FDCAN|^CAN")

CORE_HELPERS = """\
/* ---- ARM Cortex-M core helpers (not part of the SVD) ---- */
#define __NVIC_PRIO_BITS {bits}
#if defined(__arm__)
#define __NOP()  __asm volatile("nop")
#define __DSB()  __asm volatile("dsb 0xF" ::: "memory")
#define __ISB()  __asm volatile("isb 0xF" ::: "memory")
#define __DMB()  __asm volatile("dmb 0xF" ::: "memory")
#define __WFI()  __asm volatile("wfi")
#define __WFE()  __asm volatile("wfe")
#define __enable_irq()  __asm volatile("cpsie i" ::: "memory")
#define __disable_irq() __asm volatile("cpsid i" ::: "memory")
#else
#define __NOP()  ((void)0)
#define __DSB()  ((void)0)
#define __ISB()  ((void)0)
#define __DMB()  ((void)0)
#define __WFI()  ((void)0)
#define __WFE()  ((void)0)
#define __enable_irq()  ((void)0)
#define __disable_irq() ((void)0)
#endif
static inline void NVIC_EnableIRQ(int32_t n)       {{ ((volatile uint32_t *)0xE000E100UL)[n >> 5] = 1UL << (n & 31); }}
static inline void NVIC_DisableIRQ(int32_t n)      {{ ((volatile uint32_t *)0xE000E180UL)[n >> 5] = 1UL << (n & 31); }}
static inline void NVIC_ClearPendingIRQ(int32_t n) {{ ((volatile uint32_t *)0xE000E280UL)[n >> 5] = 1UL << (n & 31); }}
static inline void NVIC_SetPriority(int32_t n, uint32_t p) {{ ((volatile uint8_t *)0xE000E400UL)[n] = (uint8_t)(p << (8 - __NVIC_PRIO_BITS)); }}
"""

_PRELUDE = """\
#include <stdint.h>
#define __NOP() ((void)0)
#define __DSB() ((void)0)
#define __ISB() ((void)0)
#define __DMB() ((void)0)
#define __WFI() ((void)0)
#define __WFE() ((void)0)
#define __enable_irq() ((void)0)
#define __disable_irq() ((void)0)
static inline void NVIC_EnableIRQ(int n){(void)n;}
static inline void NVIC_DisableIRQ(int n){(void)n;}
static inline void NVIC_SetPriority(int n, uint32_t p){(void)n;(void)p;}
"""

_SAFE_INCLUDES = {"stdint.h", "stddef.h", "stdbool.h", "string.h",
                  "stdio.h", "svd_device.h"}


def _statement(clean: str, pos: int) -> Tuple[int, int]:
    ends = [i for i in (clean.find(c, pos) for c in ";{}") if i != -1]
    end = min(ends) if ends else len(clean)
    start = max(clean.rfind(c, 0, pos) for c in ";{}") + 1
    return start, end


def _function_spans(clean: str) -> List[Tuple[int, int]]:
    spans, depth, start = [], 0, None
    for i, ch in enumerate(clean):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                spans.append((start, i))
                start = None
    return spans


_STRUCT_RE = re.compile(
    r"typedef\s+struct\s*\w*\s*\{(?P<body>[^{}]*)\}\s*(?P<name>\w+)\s*;")
_MEMBER_ONE = re.compile(
    r"(?:(?:__IO|__IM|__IOM|__I|__O|volatile|const)\s+)*"
    r"(uint(?:8|16|32)_t)\s+(\w+)\s*(?:\[\s*([^\]]+?)\s*\])?")
_TYPE_SIZE = {"uint8_t": 1, "uint16_t": 2, "uint32_t": 4}


def _parse_structs(clean: str, defines: Dict[str, int]) -> Dict[str, Dict[str, int]]:
    """typedef struct {...} Name;  ->  {Name: {member: byte offset}}"""
    out: Dict[str, Dict[str, int]] = {}
    for m in _STRUCT_RE.finditer(clean):
        members, ok = [], True
        for piece in m.group("body").split(";"):
            piece = piece.strip()
            if not piece:
                continue
            mm = _MEMBER_ONE.fullmatch(piece)
            if not mm:           # bitfields, unions, unknown types: do not guess
                ok = False
                break
            members.append(mm)
        if not members or not ok:
            continue
        off, offsets = 0, {}
        for mm in members:
            size = _TYPE_SIZE[mm.group(1)]
            count = 1
            if mm.group(3):
                a_ = mm.group(3).strip()
                count = _num(a_) if _num(a_) is not None else defines.get(a_)
                if count is None:
                    ok = False
                    break
            off = (off + size - 1) // size * size
            offsets[mm.group(2)] = off
            off += size * count
        if ok:
            out[m.group("name")] = offsets
    return out


# --------------------------------------------------------------------------
# the guard
# --------------------------------------------------------------------------

_CACHE: Dict[str, "SVDGuard"] = {}

RULES = """\
Device: {device}. The hardware definitions below were generated from the official
CMSIS-SVD file and are exact. They are saved as "svd_device.h".
RULES:
1. Begin with #include "svd_device.h". Use ONLY peripherals, registers, fields and
   IRQ names that exist in the SVD. Never invent a name.
2. Access registers as PERIPHERAL->REGISTER using the exact member names shown.
3. Use the <REGISTER>_<FIELD>_Pos / _Msk macros instead of magic bit numbers.
   Never hard-code addresses and never define your own register structs or *_BASE macros.
4. Enable the peripheral clock in RCC (field named <PERIPHERAL>EN) BEFORE touching it.
5. Configure the GPIO pins (MODER + alternate function register) for any peripheral
   that uses pins.
6. Derive baud divisors / prescalers from a named clock constant (e.g.
   #define USART_CLK_HZ ...) and state the assumed clock in a comment.
7. Implement EVERY step the task lists. Never skip a step or leave a TODO for it.
8. The header provides NVIC_EnableIRQ(IRQn), NVIC_DisableIRQ, NVIC_SetPriority(IRQn, prio),
   NVIC_ClearPendingIRQ, __NOP(), __DSB(), __ISB(), __WFI(), __enable_irq(), __disable_irq().
   Do not define NVIC structs or addresses yourself.
9. Keep comments short and professional. Never discuss these rules or the SVD in comments
   and never think aloud in comments.
10. The excerpt shows the most relevant registers. If you need another register of the same
    peripheral, use its exact SVD name.
11. Output ONLY C code.
"""


class SVDGuard:
    # ---------------------------------------------------------------- load
    @classmethod
    def load(cls, path: str) -> "SVDGuard":
        key = os.path.abspath(path)
        mtime = os.path.getmtime(key)
        hit = _CACHE.get(key)
        if hit is None or hit._mtime != mtime:
            hit = cls(path)
            _CACHE[key] = hit
        return hit

    def __init__(self, svd_path: str):
        self.path = svd_path
        self._mtime = os.path.getmtime(svd_path)
        root = ET.parse(svd_path).getroot()
        self.device = _txt(root, "name", os.path.basename(svd_path))
        self.nvic_bits = _num(root.findtext("cpu/nvicPrioBits"), 4) or 4
        dsize = _num(_txt(root, "size"), 32) or 32
        dacc = _acc(_txt(root, "access")) or "rw"

        raw: Dict[str, Peripheral] = {}
        self.svd_notes: List[str] = []
        self._suspect: Set[Tuple[str, str]] = set()
        pnode = root.find("peripherals")
        for p in (list(pnode) if pnode is not None else []):
            if p.tag != "peripheral":
                continue
            name = _txt(p, "name")
            if not name:
                continue
            size = _num(_txt(p, "size"), dsize) or dsize
            access = _acc(_txt(p, "access")) or dacc
            regs_el = p.find("registers")
            regs = self._walk(regs_el, 0, "", size, access) if regs_el is not None else []
            for prim, other, off in self._mark_alternates(regs):
                fix = self._repair_sequence(regs, prim, other)
                if fix:
                    self.svd_notes.append(f"{name}: " + fix)
                    continue
                self._suspect.add((name, _ident(other)))
                self._suspect.add((name, _ident(prim)))
                self.svd_notes.append(
                    f"{name}: {other} and {prim} both sit at +0x{off:X} but share no fields. "
                    f"Either a hardware union (for example host/device modes) or a mistake in the SVD.")
            irqs = {}
            for i in p.findall("interrupt"):
                n, v = _txt(i, "name"), _num(_txt(i, "value"))
                if n and v is not None:
                    irqs[n] = v
            raw[name] = Peripheral(name, _num(_txt(p, "baseAddress"), 0), regs,
                                   name, irqs, p.get("derivedFrom"))

        done: Set[str] = set()

        def resolve(n: str, seen=()):
            if n in done:
                return raw[n]
            p = raw[n]
            d = p.derived_from
            if d and d in raw and n not in seen and not p.regs:
                base = resolve(d, seen + (n,))
                p.regs = copy.deepcopy(base.regs)
                p.template = base.template
            done.add(n)
            return p

        for n in list(raw):
            resolve(n)
        self.peripherals: Dict[str, Peripheral] = raw

        # -------- indexes
        self.reg_maps: Dict[str, Dict[str, Register]] = {}
        self.alt_maps: Dict[str, Dict[str, Register]] = {}
        for n, p in raw.items():
            pm, am = {}, {}
            for r in p.regs:
                (am if r.alternate_of else pm)[_ident(r.name)] = r
            self.reg_maps[n], self.alt_maps[n] = pm, am
        self.short_maps: Dict[str, Dict[str, Register]] = {}
        _sfx = re.compile(r"_(Output|Input|ALTERNATE\d*|FIFO_ENABLED|FIFO_DISABLED)$", re.I)
        for n, p in raw.items():
            cand: Dict[str, Set[str]] = {}
            pm = self.reg_maps[n]
            for r in p.regs:
                ident = _ident(r.name)
                prim = _ident(r.alternate_of) if r.alternate_of else ident
                if prim not in pm:
                    continue
                base = ident.split("_", 1)[1] if "_" in ident else ident
                for al in {base, _sfx.sub("", base)}:
                    cand.setdefault(al, set()).add(prim)
            self.short_maps[n] = {al: pm[next(iter(ps))] for al, ps in cand.items() if len(ps) == 1}

        self.macro_index: Dict[str, Tuple[str, str, str]] = {}
        for t in {p.template for p in raw.values()}:
            for r in raw[t].regs:
                if r.alternate_of:
                    continue
                pref = self._macro_prefix(t, r.name)
                for f in r.fields:
                    b = _ident(f"{pref}_{f.name}")
                    self.macro_index[b + "_Pos"] = (t, r.name, f.name)
                    self.macro_index[b + "_Msk"] = (t, r.name, f.name)

        self.irqs: Dict[str, int] = {}
        for p in raw.values():
            self.irqs.update(p.interrupts)

        self.periph_alias: Dict[str, str] = {}
        for n in raw:
            if re.fullmatch(r"(ADC|DAC|SPI|I2C|I3C|USART|UART|LPUART|FDCAN|SDMMC|OCTOSPI|CAN)", n) \
                    and (n + "1") not in raw:
                self.periph_alias[n + "1"] = n

        self.rcc = raw.get("RCC") or next(
            (p for n, p in raw.items() if n.startswith("RCC") and not n.endswith("_S")), None)
        self.rcc_fields: Dict[str, Tuple[Register, Field]] = {}
        if self.rcc:
            for r in self.rcc.regs:
                if r.alternate_of:
                    continue
                for f in r.fields:
                    prev = self.rcc_fields.get(f.name)
                    if prev is None or ("LP" in prev[0].name and "LP" not in r.name):
                        self.rcc_fields[f.name] = (r, f)

        self._blocks = sorted(
            ((p.base, n, max(0x400, max((r.offset + r.size // 8 for r in p.regs), default=0)))
             for n, p in raw.items() if p.base), key=lambda x: x[0])

    def _array_alias(self, obj: str, reg: str, tail: str):
        sm = self.short_maps.get(obj, {})
        m = re.match(r"\s*\[\s*(\d+)\s*\]", tail)
        if not m:
            return None
        i = int(m.group(1))
        if reg == "AFR":
            return sm.get("AFRH" if i == 1 else "AFRL")
        return sm.get(f"{reg}{i + 1}") or sm.get(f"{reg}{i}")

    def _en_field(self, inst: str, suffix: str = "EN"):
        """RCC (register, field) that gates this instance, trying USART -> USART1EN style names."""
        base = inst.removesuffix("_S")
        for nm in (base, base + "1" if base in self.periph_alias.values() else None):
            if nm and (nm + suffix) in self.rcc_fields:
                return self.rcc_fields[nm + suffix]
        return None

    # ---------------------------------------------------------- SVD walking
    def _walk(self, node, off, prefix, size, access):
        out: List[Register] = []
        for ch in node:
            if ch.tag == "register":
                out += self._register(ch, off, prefix, size, access)
            elif ch.tag == "cluster":
                for idx, add in _dim_names(ch):
                    cname = _sub(_txt(ch, "name", ""), idx)
                    coff = off + _num(_txt(ch, "addressOffset"), 0) + add
                    csize = _num(_txt(ch, "size"), size) or size
                    cacc = _acc(_txt(ch, "access")) or access
                    out += self._walk(ch, coff, f"{prefix}{cname}_", csize, cacc)
        return out

    def _register(self, el, off, prefix, size, access):
        out = []
        for idx, add in _dim_names(el):
            name = _sub(_txt(el, "name", ""), idx)
            r = Register(
                name=prefix + name,
                offset=off + _num(_txt(el, "addressOffset"), 0) + add,
                size=_num(_txt(el, "size"), size) or size,
                access=_acc(_txt(el, "access")) or access,
                fields=self._fields(el),
            )
            alt = _txt(el, "alternateRegister")
            if alt:
                r.alternate_of = prefix + alt
            out.append(r)
        return out

    @staticmethod
    def _fields(reg_el):
        out = []
        for f in reg_el.findall("fields/field"):
            for idx, add in _dim_names(f):
                name = _sub(_txt(f, "name", ""), idx)
                lsb, width = _num(_txt(f, "bitOffset")), _num(_txt(f, "bitWidth"))
                if lsb is None:
                    lo, hi = _num(_txt(f, "lsb")), _num(_txt(f, "msb"))
                    if lo is not None and hi is not None:
                        lsb, width = lo, hi - lo + 1
                    else:
                        m = re.fullmatch(r"\[(\d+):(\d+)\]", _txt(f, "bitRange", "") or "")
                        if m:
                            lsb, width = int(m[2]), int(m[1]) - int(m[2]) + 1
                if lsb is None:
                    continue
                out.append(Field(name, lsb + add, width or 1, _acc(_txt(f, "access")) or ""))
        return out

    @staticmethod
    def _mark_alternates(regs: List[Register]):
        """Registers sharing one address are aliases, not separate registers.
        Returns (primary, other, offset) for overlaps that look like SVD mistakes
        (same address, no shared field names, no explicit alternateRegister tag)."""
        suspects = []
        by_off: Dict[int, List[Register]] = {}
        for r in regs:
            by_off.setdefault(r.offset, []).append(r)
        for group in by_off.values():
            if len(group) < 2:
                continue
            named = {r.alternate_of for r in group if r.alternate_of}
            primary = next((r for r in group if r.name in named), None) or next(
                (r for r in group if "ALTERNATE" not in r.name.upper()), group[0])
            for r in group:
                if r is not primary and r.size == primary.size:
                    explicit = bool(r.alternate_of)
                    r.alternate_of = r.alternate_of or primary.name
                    a, b = {f.name for f in primary.fields}, {f.name for f in r.fields}
                    if a and b and not (a & b):
                        suspects.append((primary.name, r.name, r.offset))
        return suspects

    @staticmethod
    def _repair_sequence(regs: List[Register], prim: str, other: str) -> Optional[str]:
        """If `other` is NAME<n> and NAME<k> siblings form a clean arithmetic progression,
        move `other` to its expected place. Returns a note, or None if not applicable."""
        m = re.fullmatch(r"(.*?)(\d+)", other)
        if not m:
            return None
        stem, num = m.group(1), int(m.group(2))
        sib = {}
        for r in regs:
            mm = re.fullmatch(re.escape(stem) + r"(\d+)", r.name)
            if mm and r.name != other:
                sib[int(mm.group(1))] = r.offset
        ks = sorted(sib)
        if len(ks) < 3:
            return None
        step = (sib[ks[1]] - sib[ks[0]]) // (ks[1] - ks[0])
        if step <= 0 or any(sib[k] != sib[ks[0]] + (k - ks[0]) * step for k in ks):
            return None
        want = sib[ks[0]] + (num - ks[0]) * step
        o = next(r for r in regs if r.name == other)
        if want == o.offset or any(r.offset == want for r in regs):
            return None
        old = o.offset
        o.offset, o.alternate_of = want, None
        return (f"{other} was listed at +0x{old:X} (the same address as {prim}) in the SVD. "
                f"Moved to +0x{want:X}, inferred from {stem}{ks[0]}..{stem}{ks[-1]} spaced by {step}. "
                f"Confirm in the reference manual.")

    @staticmethod
    def _macro_prefix(template: str, regname: str) -> str:
        tok = regname.split("_")[0]
        if "_" in regname and template.upper().startswith(tok.upper()):
            return regname
        return f"{template}_{regname}"

    # ------------------------------------------------------ header generation
    def build_header(self, selection: Dict[str, Optional[Set[str]]],
                     compact: bool = False) -> str:
        """selection: instance name -> set of register idents (None = all)."""
        t_regs: Dict[str, Optional[Set[str]]] = {}
        for inst, regs in selection.items():
            t = self.peripherals[inst].template
            if t not in t_regs:
                t_regs[t] = None if regs is None else set()
            if t_regs[t] is None:
                continue
            if regs is None:
                t_regs[t] = None
            else:
                t_regs[t] |= set(regs)

        L = [f"/* {self.device} register definitions, generated from the official CMSIS-SVD."
             f" {'(excerpt) ' if compact else ''}Do not edit. */"]
        if not compact:
            L += ["#ifndef SVD_DEVICE_H", "#define SVD_DEVICE_H", "",
                  "#include <stdint.h>", "#include <stddef.h>", "", CORE_HELPERS.format(bits=self.nvic_bits)]
        for t in sorted(t_regs):
            sel = t_regs[t]
            regs = sorted((r for r in self.peripherals[t].regs
                           if not r.alternate_of and (sel is None or _ident(r.name) in sel)),
                          key=lambda r: r.offset)
            if not regs:
                continue
            L.append(f"typedef struct {{  /* {t} */")
            cursor, pad, asserts = 0, 0, []
            for r in regs:
                if r.offset < cursor:
                    continue
                if r.offset > cursor:
                    L.append(f"    uint8_t RESERVED{pad}[0x{r.offset - cursor:X}];")
                    pad += 1
                ctype = {8: "uint8_t", 16: "uint16_t"}.get(r.size, "uint32_t")
                q = "volatile const" if r.access == "ro" else "volatile"
                L.append(f"    {q} {ctype} {_ident(r.name)};  /* +0x{r.offset:03X} {r.access} */")
                asserts.append(
                    f'_Static_assert(offsetof({t}_TypeDef, {_ident(r.name)}) == 0x{r.offset:X}, '
                    f'"{t}.{r.name} offset");')
                cursor = r.offset + r.size // 8
            L.append(f"}} {t}_TypeDef;")
            if not compact:
                L += asserts
            L.append("")
            for r in regs:
                pref = self._macro_prefix(t, r.name)
                if compact:
                    fl = " ".join(f.name + (f"[{f.lsb}]" if f.width == 1
                                            else f"[{f.lsb + f.width - 1}:{f.lsb}]")
                                  for f in r.fields)
                    L.append(f"/* {_ident(r.name)} fields: {fl} */")
                else:
                    for f in r.fields:
                        b = _ident(f"{pref}_{f.name}")
                        L.append(f"#define {b}_Pos ({f.lsb}U)")
                        L.append(f"#define {b}_Msk (0x{(1 << f.width) - 1:X}UL << {b}_Pos)")
            if compact:
                L.append("/* every field above has macros <REGISTER>_<FIELD>_Pos and _Msk */")
            L.append("")
        irq_lines = []
        for inst in selection:
            p = self.peripherals[inst]
            L.append(f"#define {inst}_BASE (0x{p.base:08X}UL)")
            L.append(f"#define {inst} (({p.template}_TypeDef *) {inst}_BASE)")
            if f"{inst}1" in self.periph_alias:
                L.append(f"#define {inst}1_BASE {inst}_BASE")
                L.append(f"#define {inst}1 {inst}")
            irq_lines += [f"#define {n}_IRQn ({v})" for n, v in p.interrupts.items()]
        L += sorted(set(irq_lines))
        if not compact:
            L += ["", "#endif /* SVD_DEVICE_H */"]
        return "\n".join(L) + "\n"

    # ---------------------------------------------------- context for the LLM
    def select_for_prompt(self, prompt: str) -> Dict[str, Optional[Set[str]]]:
        up = prompt.upper()
        found: List[str] = []
        names = [(n, n) for n in self.peripherals if not n.endswith("_S")] + \
                [(al, real) for al, real in self.periph_alias.items()]
        for label, n in names:
            if n not in found and re.search(rf"(?<![A-Z0-9_]){re.escape(label)}(?![A-Z0-9_])", up):
                found.append(n)
        for m in re.finditer(r"\bP([A-K])\d{1,2}\b", up):
            g = f"GPIO{m.group(1)}"
            if g in self.peripherals and g not in found:
                found.append(g)
        if any(_COMM_RE.match(n) for n in found) and not any(n.startswith("GPIO") for n in found):
            if "GPIOA" in self.peripherals:
                found.append("GPIOA")
        sel: Dict[str, Optional[Set[str]]] = {n: None for n in found}
        if found and self.rcc:
            rregs: Set[str] = set()
            for n in found:
                for suffix in ("EN", "RST", "SEL"):
                    hit = self._en_field(n, suffix)
                    if hit:
                        rregs.add(_ident(hit[0].name))
            if rregs:
                sel[self.rcc.name] = rregs
        return sel

    def peripheral_index(self) -> str:
        items = [f"{n}@0x{p.base:08X}" for n, p in self.peripherals.items()
                 if not n.endswith("_S")]
        return "Available peripherals: " + ", ".join(items) + "\n"

    def context_for(self, prompt: str) -> str:
        """Compact, token-cheap, exact hardware context for the LLM prompt."""
        head = RULES.format(device=self.device)
        sel = self.select_for_prompt(prompt)
        if not sel:
            return head + "\n" + self.peripheral_index()
        return head + "\n" + self.build_header(sel, compact=True)

    # ---------------------------------------------------- header for the code
    def final_header(self, code: str) -> str:
        """Complete svd_device.h covering everything the code actually uses."""
        clean = _strip(code)
        sel: Dict[str, Set[str]] = {}
        for m in _ACCESS_RE.finditer(clean):
            o, r = self.periph_alias.get(m.group(1), m.group(1)), m.group(2)
            if o in self.peripherals and (r in self.reg_maps[o] or r in self.short_maps[o]):
                r = r if r in self.reg_maps[o] else _ident(self.short_maps[o][r].name)
                sel.setdefault(o, set()).add(r)
        for m in _MACRO_USE_RE.finditer(clean):
            hit = self.macro_index.get(m.group(0))
            if not hit:
                continue
            t, reg, _ = hit
            inst = t if t in self.peripherals else None
            if inst:
                sel.setdefault(inst, set()).add(_ident(reg))
        for m in _IRQ_USE_RE.finditer(clean):
            for n, p in self.peripherals.items():
                if m.group(1) in p.interrupts:
                    sel.setdefault(n, set())
                    break
        return self.build_header({k: v for k, v in sel.items()})

    # --------------------------------------------------------------- verify
    def _locate(self, addr: int):
        best = None
        for base, n, ext in self._blocks:
            if base <= addr < base + ext and not n.endswith("_S"):
                best = (n, addr - base)
        return best or (None, None)

    @staticmethod
    def _suggest(name: str, pool, n=3):
        pool = list(pool)
        pri = [p for p in pool if p.endswith("_" + name) or name.endswith("_" + p)]
        rest = difflib.get_close_matches(name, pool, n, 0.5)
        out = []
        for x in pri + rest:
            if x not in out:
                out.append(x)
        return out[:n]

    def verify(self, code: str, compile_check: bool = True) -> Report:
        rep = Report()
        clean = _strip(code)

        def line(pos):
            return clean.count("\n", 0, pos) + 1

        local_defs = set(re.findall(r"#\s*define\s+(\w+)", clean))
        incs_ = set(re.findall(r'#\s*include\s*[<"]([^>"]+)[>"]', code))
        vendor = bool(incs_ - _SAFE_INCLUDES)
        name_errors = False

        # ---- 1. register accesses -----------------------------------------
        strict = bool(re.search(r'#\s*include\s*[<"]svd_device\.h[>"]', code))
        accesses = []  # (pos, end, obj, canonical regname, Register)
        seen: Set[Tuple[str, str]] = set()
        for m in _ACCESS_RE.finditer(clean):
            obj, reg = m.group(1), m.group(2)
            if not _CAPS_RE.fullmatch(obj) or obj in local_defs and obj not in self.peripherals:
                continue
            obj = self.periph_alias.get(obj, obj)
            if obj in _CORE:
                continue
            if obj not in self.peripherals:
                if (obj, "") not in seen:
                    seen.add((obj, ""))
                    s = self._suggest(obj, [n for n in self.peripherals if not n.endswith("_S")])
                    rep.add("error", "HALLUCINATED_PERIPHERAL",
                            f"'{obj}' does not exist in the {self.device} SVD."
                            + (f" Did you mean: {', '.join(s)}?" if s else ""), line(m.start()))
                    name_errors = True
                continue
            pm, am = self.reg_maps[obj], self.alt_maps[obj]
            if reg in pm:
                accesses.append((m.start(), m.end(), obj, reg, pm[reg]))
            elif not strict and self._array_alias(obj, reg, clean[m.end():m.end() + 8]) is not None:
                r_ = self._array_alias(obj, reg, clean[m.end():m.end() + 8])
                accesses.append((m.start(), m.end(), obj, _ident(r_.name), r_))
            elif not strict and reg in self.short_maps[obj]:
                r_ = self.short_maps[obj][reg]
                accesses.append((m.start(), m.end(), obj, _ident(r_.name), r_))
            elif reg in am:
                if (obj, reg) not in seen:
                    seen.add((obj, reg))
                    rep.add("error", "ALTERNATE_REGISTER",
                            f"{obj}->{reg} is not a separate register: it shares an address with "
                            f"{_ident(am[reg].alternate_of)}. Use {obj}->{_ident(am[reg].alternate_of)}.",
                            line(m.start()))
                    name_errors = True
            elif (obj, reg) not in seen:
                seen.add((obj, reg))
                s = self._suggest(reg, pm)
                rep.add("error", "UNKNOWN_REGISTER",
                        f"{obj} has no register '{reg}'."
                        + (f" Did you mean: {', '.join(s)}?" if s else ""), line(m.start()))
                name_errors = True

        for pos, end, obj, reg, r in accesses:
            tmpl = self.peripherals[obj].template
            if (tmpl, reg) in self._suspect or (obj, reg) in self._suspect:
                rep.add("warning", "SVD_SUSPECT",
                        f"{obj}->{reg}: the SVD puts this register at the same address as an unrelated "
                        f"one. That is either a hardware union or an SVD mistake; confirm the offset "
                        f"in the reference manual.", line(pos))

        # ---- 2. writes to read-only registers --------------------------------
        for pos, end, obj, reg, r in accesses:
            if r.access == "ro" and _WRITE_RE.match(clean, end):
                rep.add("error", "WRITE_TO_READ_ONLY",
                        f"{obj}->{reg} is read-only in the SVD but the code writes to it.", line(pos))

        # ---- 3. field macros and IRQ names -----------------------------------
        reported: Set[str] = set()
        for m in _MACRO_USE_RE.finditer(clean):
            nm = m.group(0)
            if nm in self.macro_index or nm in local_defs or nm in reported:
                continue
            reported.add(nm)
            first = nm.split("_")[0]
            pool = [k for k in self.macro_index if k.startswith(first)][:4000]
            s = self._suggest(nm, pool)
            if vendor and not strict:
                rep.add("warning", "UNVERIFIED_VENDOR_MACRO",
                        f"'{nm}' comes from a vendor header and is not in the SVD under that name "
                        f"(ST headers sometimes rename fields). Check it manually.", line(m.start()))
                continue
            rep.add("error", "HALLUCINATED_FIELD",
                    f"'{nm}' is not a field macro of this device."
                    + (f" Did you mean: {', '.join(s)}?" if s else ""), line(m.start()))
            name_errors = True
        for m in _IRQ_USE_RE.finditer(clean):
            nm = m.group(1)
            if nm in self.irqs or f"{nm}_IRQn" in local_defs or ("irq", nm) in seen:
                continue
            seen.add(("irq", nm))
            s = self._suggest(nm, self.irqs)
            rep.add("error", "HALLUCINATED_IRQ",
                    f"'{nm}_IRQn' is not an interrupt of {self.device}."
                    + (f" Did you mean: {', '.join(x + '_IRQn' for x in s)}?" if s else ""),
                    line(m.start()))
            name_errors = True

        # ---- 4. addresses and hand-written layouts ---------------------------
        defines: Dict[str, int] = {}
        for m in re.finditer(
                r"^[ \t]*#[ \t]*define[ \t]+(\w+)[ \t]+\(?[ \t]*(0[xX][0-9A-Fa-f]+|\d+)[uUlL]*[ \t]*\)?[ \t]*$",
                clean, re.M):
            v = _num(m.group(2))
            if v is not None:
                defines[m.group(1)] = v
        base_ok_lines: Set[int] = set()
        for nm, val in defines.items():
            if nm.endswith("_BASE") and self.periph_alias.get(nm[:-5], nm[:-5]) in self.peripherals:
                inst = self.periph_alias.get(nm[:-5], nm[:-5])
                p = self.peripherals[inst]
                pos = clean.find(nm)
                base_ok_lines.add(line(pos))
                if val != p.base:
                    rep.add("error", "BASE_MISMATCH",
                            f"{nm} is 0x{val:08X} but the SVD puts {inst} at 0x{p.base:08X}.", line(pos))

        structs = _parse_structs(clean, defines)
        done_members: Set[Tuple[str, str]] = set()
        for m in re.finditer(
                r"#\s*define\s+(\w+)\s+\(\(\s*(\w+)\s*\*\s*\)\s*(\w+|0[xX][0-9A-Fa-f]+)[uUlL]*\s*\)", clean):
            inst, tname, bexp = m.group(1), m.group(2), m.group(3)
            inst = self.periph_alias.get(inst, inst)
            if inst not in self.peripherals or tname not in structs:
                continue
            pm = self.reg_maps[inst]
            val = defines.get(bexp) if bexp in defines else _num(bexp)
            p = self.peripherals[inst]
            if val is not None and val != p.base and not bexp.endswith("_BASE"):
                rep.add("error", "BASE_MISMATCH",
                        f"{inst} is mapped at 0x{val:08X} but the SVD puts it at 0x{p.base:08X}.",
                        line(m.start()))
            sm = self.short_maps[inst]
            look = lambda k: pm.get(k) or sm.get(k)
            wrong = [(mem, off, look(mem)) for mem, off in structs[tname].items()
                     if look(mem) is not None and look(mem).offset != off]
            if wrong and (tname, inst) not in done_members:
                done_members.add((tname, inst))
                mem, off, r = wrong[0]
                msg = (f"struct {tname} does not match the SVD layout of {inst}. First divergence: "
                       f"'{mem}' is at +0x{off:X} but the SVD says +0x{r.offset:X}; "
                       f"{len(wrong)} register(s) are mis-placed. (Cause: packed structs without "
                       f"reserved gaps, or alias registers given their own slot.)")
                used_wrong = [(m_, o_, r_) for (m_, o_, r_) in wrong
                              if any(a[2] == inst and a[3] == m_ for a in accesses)][:6]
                if used_wrong:
                    msg += " Registers your code actually uses are affected: " + "; ".join(
                        f"{inst}->{m_} hits +0x{o_:X} instead of +0x{r_.offset:X}"
                        for m_, o_, r_ in used_wrong) + "."
                rep.add("error", "LAYOUT_MISMATCH", msg, line(m.start()))

        for m in re.finditer(
                r"#\s*define\s+(\w+)[^\n]*?\b(\w+?)_BASE\s*\+\s*(0[xX][0-9A-Fa-f]+|\d+)[uUlL]*", clean):
            mname, inst, off = m.group(1), m.group(2), _num(m.group(3))
            inst = self.periph_alias.get(inst, inst)
            if inst not in self.peripherals or off is None:
                continue
            hit = next((r for r in self.peripherals[inst].regs
                        if r.offset == off and not r.alternate_of), None)
            if hit is None:
                rep.add("error", "UNKNOWN_OFFSET",
                        f"{mname}: {inst} has no register at +0x{off:X} in the SVD.", line(m.start()))
                continue
            short = _ident(hit.name).split("_", 1)[-1].upper()
            if not mname.upper().endswith(short):
                rep.add("error", "NAME_OFFSET_MISMATCH",
                        f"{mname} points at {inst}+0x{off:X}, which the SVD calls {_ident(hit.name)}. "
                        f"The macro name and the offset disagree.", line(m.start()))
            else:
                rep.add("info", "DECODED", f"{mname} = {inst}+0x{off:X} = {_ident(hit.name)} (matches SVD)")

        for m in _HEXLIT_RE.finditer(clean):
            v = _num(re.sub(r"[uUlL]+$", "", m.group(0)))
            if v is None or not (0x40000000 <= v < 0x60000000):
                continue
            ln = line(m.start())
            text = code.splitlines()[ln - 1] if ln - 1 < len(code.splitlines()) else ""
            if "#include" in text or ln in base_ok_lines:
                continue
            inst, off = self._locate(v)
            if inst is None:
                rep.add("error", "INVALID_ADDRESS",
                        f"0x{v:08X} is not inside any {self.device} peripheral.", ln)
            else:
                reg = next((r for r in self.peripherals[inst].regs
                            if r.offset == off and not r.alternate_of), None)
                hint = f"{inst}->{_ident(reg.name)}" if reg else f"{inst} + 0x{off:X}"
                rep.add("warning", "MAGIC_ADDRESS",
                        f"raw address 0x{v:08X} = {hint}. Use the generated header instead.", ln)

        # ---- 5. bit numbers vs. real fields ----------------------------------
        by_stmt: Dict[int, list] = {}
        for acc in accesses:
            s_, e_ = _statement(clean, acc[0])
            by_stmt.setdefault(s_, []).append((acc, e_, bool(_WRITE_RE.match(clean, acc[1]))))
        decoded: Set[str] = set()
        src_lines = code.splitlines()
        exti_lines: Set[int] = set()
        for s_, items in by_stmt.items():
            writes = [it for it in items if it[2]]
            # a shift belongs to the register being written; in a pure read, to the first one
            targets = [(it[0], clean[it[0][0]:it[1]]) for it in writes] or \
                      [(items[0][0], clean[s_:items[0][1]])]
            for (pos, end, obj, reg, r), text in targets:
                shifts = [int(x) for x in _SHIFT_RE.findall(text)]
                if not shifts:
                    continue
                hit_names: Set[str] = set()
                for n in shifts:
                    hit = [f for f in r.fields if f.lsb <= n < f.lsb + f.width]
                    hit_names.update(f.name for f in hit)
                    if not hit:
                        near = sorted(r.fields, key=lambda f: abs(f.lsb - n))[:3]
                        rep.add("error", "UNDEFINED_BIT",
                                f"{obj}->{reg} bit {n} is reserved/undefined in the SVD. Nearest fields: "
                                + ", ".join(f"{f.name}[{f.lsb}]" for f in near) + ".", line(pos))
                    else:
                        decoded.add(f"{obj}->{reg} bit {n} = {hit[0].name}")
                rep.add("warning", "MAGIC_BIT",
                        f"{obj}->{reg} uses bare bit numbers; prefer the _Pos/_Msk field macros.", line(pos))
                # the comment near this line names a field, but the bits written belong to another one
                ln = line(pos)
                near = [src_lines[i] for i in range(max(0, ln - 3), min(ln, len(src_lines)))
                        if "//" in src_lines[i] or "/*" in src_lines[i] or src_lines[i].lstrip().startswith("*")]
                words = set(re.findall(r"[A-Za-z_]\w*", " ".join(l[l.find("/"):] if "/" in l else l for l in near)))
                named = words & {f.name for f in r.fields}
                if named and hit_names and not (named & hit_names):
                    rep.add("error", "COMMENT_BITS_MISMATCH",
                            f"The comment names {', '.join(sorted(named))} but the bits written to "
                            f"{obj}->{reg} are {', '.join(sorted(hit_names))}. Code and intent disagree.", ln)
            if any(o_ == "EXTI" and re.search(r"(RTSR|FTSR|IMR|EMR)1$", g_) for (_, _, o_, g_, _), _t in targets):
                txt = " ".join(t for _, t in targets)
                nums = [int(x) for x in _SHIFT_RE.findall(txt)] + \
                       [int(x) for x in re.findall(r"(?:FT|RT|IM|EM|FPIF|RPIF)(\d+)_(?:Pos|Msk)", txt)]
                if any(x < 16 for x in nums):
                    exti_lines.add(s_)
        if exti_lines and not any(a[2] == "EXTI" and "EXTICR" in a[3] for a in accesses):
            rep.add("error", "EXTI_PORT_MAP_MISSING",
                    "An EXTI line below 16 (a GPIO pin) is configured, but no EXTICRx register is written. "
                    "Without it the line stays routed to port A. Map the line to the intended port.")
        for d in sorted(decoded)[:15]:
            rep.add("info", "DECODED", d)

        # ---- 6. clock enable -------------------------------------------------
        if self.rcc:
            used: Dict[str, List[int]] = {}
            for pos, _, obj, _, _ in accesses:
                if obj != self.rcc.name and obj != "RCC":
                    used.setdefault(obj, []).append(pos)
            enables: Dict[str, List[int]] = {p: [] for p in used}
            for pos, end, obj, reg, _ in accesses:
                if obj not in ("RCC", self.rcc.name) or not _WRITE_RE.match(clean, end):
                    continue
                s, e = _statement(clean, pos)
                text = clean[s:e]
                for p in used:
                    hit = self._en_field(p)
                    if not hit or _ident(hit[0].name) != reg:
                        continue
                    fn, bit = hit[1].name, hit[1].lsb
                    if re.search(rf"(?<![A-Za-z0-9]){fn}(?![A-Za-z0-9])|<<\s*{bit}(?!\d)", text):
                        enables[p].append(pos)
            for p in used:   # ST HAL / LL helper calls also enable a clock
                names = {p, p + "1"} if (p + "1") in self.periph_alias else {p}
                pat = "|".join(re.escape(x) for x in names)
                for m_ in re.finditer(rf"__HAL_RCC_(?:{pat})_CLK_ENABLE|LL_\w+_EnableClock\s*\([^)]*\b(?:{pat})\b", clean):
                    enables[p].append(m_.start())
            spans = _function_spans(clean)
            for p, uses in used.items():
                hit = self._en_field(p)
                if not hit:
                    continue
                reg, fld = hit
                if not enables[p]:
                    rep.add("error", "CLOCK_NOT_ENABLED",
                            f"{p} is used but its clock is never enabled. Set RCC->{_ident(reg.name)} "
                            f"field {fld.name} (bit {fld.lsb}) first; a disabled peripheral ignores writes.",
                            line(min(uses)))
                    continue
                for a, b in spans:
                    u_in = [x for x in uses if a <= x <= b]
                    e_in = [x for x in enables[p] if a <= x <= b]
                    if u_in and e_in and min(e_in) > min(u_in):
                        rep.add("error", "CLOCK_AFTER_USE",
                                f"{p} is accessed before its clock is enabled ({fld.name}).",
                                line(min(u_in)))

            if any(_COMM_RE.match(p) for p in used) and not any(p.startswith("GPIO") for p in used):
                rep.add("warning", "NO_PIN_CONFIG",
                        "A communication peripheral is used but no GPIO pins are configured "
                        "(MODER + alternate function). Nothing will appear on the pins.")

        # ---- 7. hard-coded baud divisor -------------------------------------
        for pos, end, obj, reg, _ in accesses:
            if reg.upper().endswith("BRR") and re.match(r"\s*=\s*\(?\s*\d+[uUlL]*\s*\)?\s*;", clean[end:end + 40]):
                rep.add("warning", "HARDCODED_DIVISOR",
                        f"{obj}->{reg} is set to a literal. The SVD cannot know your clock: compute it "
                        f"from the kernel clock (BRR = f_clk / baud) and state that clock.", line(pos))

        # ---- 8. real compiler -----------------------------------------------
        if compile_check:
            if name_errors:
                rep.add("info", "COMPILE_SKIPPED", "compiler check runs once all names resolve.")
            else:
                rep.issues += self._compile(code)
        return rep

    def _compile(self, code: str) -> List[Issue]:
        gcc = shutil.which("gcc") or shutil.which("cc")
        if not gcc:
            return [Issue("info", "COMPILE_SKIPPED", "gcc not found; compiler check skipped.")]
        incs = set(re.findall(r'#\s*include\s*[<"]([^>"]+)[>"]', code))
        if incs - _SAFE_INCLUDES:
            return [Issue("info", "COMPILE_SKIPPED",
                          "code includes vendor headers (" + ", ".join(sorted(incs - _SAFE_INCLUDES))
                          + "); compiler check skipped.")]
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "svd_device.h"), "w") as f:
                f.write(self.final_header(code))
            with open(os.path.join(d, "prelude.h"), "w") as f:
                f.write(_PRELUDE)
            with open(os.path.join(d, "fw.c"), "w") as f:
                f.write(code)
            try:
                p = subprocess.run(
                    [gcc, "-fsyntax-only", "-std=gnu11", "-Wall", "-Werror=implicit-function-declaration",
                     *(["-include", "prelude.h"] if not re.search(r'#\s*include\s*[<"]svd_device\.h[>"]', code) else []),
                     "-I", d, "fw.c"],
                    cwd=d, capture_output=True, text=True, timeout=30)
            except Exception as e:  # pragma: no cover
                return [Issue("info", "COMPILE_SKIPPED", f"compiler check failed to run: {e}")]
        out = []
        for m in re.finditer(r"fw\.c:(\d+):\d+: error: (.*)", p.stderr):
            if len(out) < 5:
                out.append(Issue("error", "COMPILE", m.group(2).strip(), int(m.group(1))))
        if not out and p.returncode == 0:
            out.append(Issue("info", "COMPILE_OK", "compiles cleanly (syntax and types)."))
        return out


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _main(argv: List[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    guard = SVDGuard.load(argv[1])
    code = open(argv[2], encoding="utf-8").read()
    rep = guard.verify(code)
    icon = {"error": "X", "warning": "!", "info": "i"}
    print(f"SVD Guard | {guard.device} | {len(guard.peripherals)} peripherals")
    for i in rep.issues:
        print(f"  {icon[i.severity]} {i}")
    if "--header" in argv:
        out = argv[argv.index("--header") + 1]
        open(out, "w").write(guard.final_header(code))
        print(f"wrote {out}")
    print("RESULT:", "VERIFIED" if rep.ok else f"{len(rep.errors)} error(s)")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
