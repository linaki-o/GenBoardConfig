"""HiView New 系列：两个 .c 文件（ScalerTool 导出 vs 板级配置）归一化对比。

方案 A：
- 忽略文件头部注释（@file / @version / @date 等）、块/行注释与纯空白差异。
- 优先按结构化条目对齐比较：
  1. ``PinshareArray``：``{0xADDR, low, high, 0xVAL}``（附带行尾注释中的寄存器名作为可读标识）
  2. ``GpioConfig``：``{index, direction, default_level}``
  3. 其余有效代码行：按规范化空白后的内容逐行对齐比较
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import (
    CheckStatus,
    ConfigEntry,
    EntryKind,
    Evidence,
    GPIORequirement,
    MatchResult,
    Source,
)

# 匹配 PinshareArray 条目：{0x110b8818, 20, 21, 0x1},//reg_mi2c_scl_func_sel
_RE_PINSHARE_ROW = re.compile(
    r"\{\s*(0x[0-9a-fA-F]+|\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(0x[0-9a-fA-F]+|\d+)\s*\}\s*,?\s*(?://\s*(.*))?$"
)
# 匹配 GpioConfig 条目：{1,0,2},
_RE_GPIO_ROW = re.compile(
    r"\{\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\}\s*,?\s*(?://\s*(.*))?$"
)
_RE_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_RE_ARRAY_START = re.compile(r"\b(PinshareArray|GpioConfig)\b")
_RE_SPACE = re.compile(r"\s+")


@dataclass
class HiviewNewItem:
    """从 .c 文件提取的一条可比对项。"""

    section: str  # pinshare | gpio | code
    key: str
    label: str
    value: str
    line: int
    raw: str


@dataclass
class HiviewNewParseResult:
    path: str
    file_hash: str
    items: list[HiviewNewItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _strip_comments_keep_lines(text: str) -> list[str]:
    """去掉 /* ... */ 块注释，同时保留原始行号映射。"""

    def _repl(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    return _RE_BLOCK_COMMENT.sub(_repl, text).splitlines()


def _normalize_code_line(line: str) -> str:
    """去掉 // 行尾注释并折叠空白，仅用于 code 段对比。"""
    code = line.split("//", 1)[0].strip()
    return _RE_SPACE.sub(" ", code)


def _normalize_hex_or_int(token: str) -> str:
    t = token.strip()
    if t.lower().startswith("0x"):
        return f"0x{int(t, 16):x}"
    return str(int(t, 10))


def parse_hiview_new_c(path: str | Path) -> HiviewNewParseResult:
    """解析 HiView New 风格的 .c 文件为结构化比对项列表。"""
    p = Path(path)
    raw_bytes = p.read_bytes()
    file_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = _strip_comments_keep_lines(text)

    items: list[HiviewNewItem] = []
    current_section: str | None = None
    in_brace = False
    code_index = 0

    for lineno, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue

        # 检测进入 PinshareArray / GpioConfig 数组
        m_arr = _RE_ARRAY_START.search(stripped)
        if m_arr and current_section is None and "=" in stripped:
            name = m_arr.group(1)
            current_section = "pinshare" if name == "PinshareArray" else "gpio"
            in_brace = "{" in stripped
            continue

        if current_section is not None:
            if not in_brace:
                if "{" in stripped:
                    in_brace = True
                continue
            if stripped.startswith("};"):
                current_section = None
                in_brace = False
                continue
            if stripped.startswith("//"):
                continue

            if current_section == "pinshare":
                m_ps = _RE_PINSHARE_ROW.match(stripped)
                if m_ps:
                    addr = _normalize_hex_or_int(m_ps.group(1))
                    lo = str(int(m_ps.group(2)))
                    hi = str(int(m_ps.group(3)))
                    val = _normalize_hex_or_int(m_ps.group(4))
                    reg_name = (m_ps.group(5) or "").strip()
                    key = f"PinshareArray:{addr}[{lo}:{hi}]"
                    label = reg_name or f"{addr}[{lo}:{hi}]"
                    items.append(
                        HiviewNewItem(
                            section="pinshare",
                            key=key,
                            label=label,
                            value=val,
                            line=lineno,
                            raw=stripped,
                        )
                    )
                    continue
            elif current_section == "gpio":
                m_gp = _RE_GPIO_ROW.match(stripped)
                if m_gp:
                    idx = str(int(m_gp.group(1)))
                    direction = str(int(m_gp.group(2)))
                    level = str(int(m_gp.group(3)))
                    note = (m_gp.group(4) or "").strip()
                    key = f"GpioConfig:{idx}"
                    label = note or f"GPIO#{idx}"
                    items.append(
                        HiviewNewItem(
                            section="gpio",
                            key=key,
                            label=label,
                            value=f"dir={direction}, level={level}",
                            line=lineno,
                            raw=stripped,
                        )
                    )
                    continue

        norm = _normalize_code_line(raw_line)
        if not norm:
            continue
        code_index += 1
        items.append(
            HiviewNewItem(
                section="code",
                key=f"code:{code_index}",
                label=f"第 {lineno} 行",
                value=norm,
                line=lineno,
                raw=norm,
            )
        )

    return HiviewNewParseResult(path=str(p), file_hash=file_hash, items=items)


def _to_requirement(req_id: str, item: HiviewNewItem) -> GPIORequirement:
    return GPIORequirement(
        id=req_id,
        sheet=item.section,
        row_no=item.line,
        pin_name_raw=item.label,
        pin_key=item.key,
        function_name=item.label,
        config_key=item.key,
        config_key_norm=item.key.lower(),
        expected_value=item.value,
        expected_normalized=item.value,
        net_name=item.label,
        raw={"section": item.section, "line": str(item.line), "raw": item.raw},
    )


def _to_entry(entry_id: str, item: HiviewNewItem, file_path: str) -> ConfigEntry:
    return ConfigEntry(
        id=entry_id,
        kind=EntryKind.ARRAY_ITEM if item.section in {"pinshare", "gpio"} else EntryKind.UNKNOWN,
        key=item.key,
        key_norm=item.key.lower(),
        value_raw=item.value,
        value_normalized=item.value,
        owner=item.section,
        file=file_path,
        line=item.line,
        raw_text=item.raw,
        comment=item.label,
    )


def compare_hiview_new_files(
    save_c_path: str | Path,
    board_c_path: str | Path,
) -> tuple[list[GPIORequirement], list[ConfigEntry], list[MatchResult], str, list[str]]:
    """对比 ScalerTool 导出的 ``save_c_path`` 与板级配置 ``board_c_path``。

    返回 ``(requirements, entries, results, board_file_hash, warnings)``。
    """
    saved = parse_hiview_new_c(save_c_path)
    board = parse_hiview_new_c(board_c_path)
    warnings: list[str] = [*saved.warnings, *board.warnings]

    requirements: list[GPIORequirement] = []
    entries: list[ConfigEntry] = []
    results: list[MatchResult] = []

    saved_struct = {it.key: it for it in saved.items if it.section != "code"}
    board_struct = {it.key: it for it in board.items if it.section != "code"}

    saved_order = [it.key for it in saved.items if it.section != "code"]
    board_only_keys = [
        it.key for it in board.items if it.section != "code" and it.key not in saved_struct
    ]

    entry_map: dict[str, ConfigEntry] = {}
    for idx, item in enumerate(board.items, start=1):
        entry_id = f"C{idx:04d}"
        entry = _to_entry(entry_id, item, board.path)
        entries.append(entry)
        if item.section != "code":
            entry_map[item.key] = entry

    seq = 0

    # 1. 结构化条目（PinshareArray + GpioConfig）：以 Save 文件为主序
    for key in saved_order:
        seq += 1
        req_id = f"R{seq:04d}"
        s_item = saved_struct[key]
        b_item = board_struct.get(key)
        requirements.append(_to_requirement(req_id, s_item))
        if b_item is None:
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MISSING,
                    confidence=1.0,
                    expected_value=s_item.value,
                    current_value="",
                    source=Source.DETERMINISTIC,
                    missing_source="code",
                    symbol=s_item.label,
                    notes=f"Save 文件包含 {s_item.key} ({s_item.raw})，但板级配置中缺失",
                )
            )
            continue

        entry = entry_map[key]
        if s_item.value == b_item.value:
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MATCH,
                    confidence=1.0,
                    matched_entry_ids=[entry.id],
                    expected_value=s_item.value,
                    current_value=b_item.value,
                    evidence=[Evidence(entry_id=entry.id, line=b_item.line, snippet=b_item.raw)],
                    source=Source.DETERMINISTIC,
                    symbol=s_item.label,
                )
            )
        else:
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MISMATCH,
                    confidence=1.0,
                    matched_entry_ids=[entry.id],
                    expected_value=s_item.value,
                    current_value=b_item.value,
                    evidence=[Evidence(entry_id=entry.id, line=b_item.line, snippet=b_item.raw)],
                    source=Source.DETERMINISTIC,
                    symbol=s_item.label,
                    notes=f"Save={s_item.value}（第 {s_item.line} 行），板级配置={b_item.value}（第 {b_item.line} 行）",
                )
            )

    # 2. 板级配置独有的结构化条目
    for key in board_only_keys:
        seq += 1
        req_id = f"R{seq:04d}"
        b_item = board_struct[key]
        entry = entry_map[key]
        requirements.append(
            GPIORequirement(
                id=req_id,
                sheet=b_item.section,
                row_no=b_item.line,
                pin_name_raw=b_item.label,
                pin_key=b_item.key,
                function_name=b_item.label,
                config_key=b_item.key,
                config_key_norm=b_item.key.lower(),
                expected_value="",
                expected_normalized="",
                net_name=b_item.label,
                raw={"section": b_item.section, "line": str(b_item.line), "raw": b_item.raw},
            )
        )
        results.append(
            MatchResult(
                requirement_id=req_id,
                status=CheckStatus.MISSING,
                confidence=1.0,
                matched_entry_ids=[entry.id],
                expected_value="",
                current_value=b_item.value,
                evidence=[Evidence(entry_id=entry.id, line=b_item.line, snippet=b_item.raw)],
                source=Source.DETERMINISTIC,
                missing_source="hsi",
                symbol=b_item.label,
                notes=f"板级配置独有条目 {b_item.key} ({b_item.raw})，Save 文件中不存在",
            )
        )

    # 3. 剩余有效代码行（已去注释和头部文档，归一化空白后比较）
    saved_code = [it for it in saved.items if it.section == "code"]
    board_code = [it for it in board.items if it.section == "code"]
    max_code = max(len(saved_code), len(board_code))
    code_diff_count = 0
    for i in range(max_code):
        s_it = saved_code[i] if i < len(saved_code) else None
        b_it = board_code[i] if i < len(board_code) else None
        if s_it is not None and b_it is not None and s_it.value == b_it.value:
            continue
        code_diff_count += 1
        seq += 1
        req_id = f"R{seq:04d}"
        if s_it is not None and b_it is not None:
            requirements.append(_to_requirement(req_id, s_it))
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MISMATCH,
                    confidence=1.0,
                    expected_value=s_it.value,
                    current_value=b_it.value,
                    source=Source.DETERMINISTIC,
                    symbol=f"代码行 {s_it.line}/{b_it.line}",
                    notes=f"Save 第 {s_it.line} 行与板级配置第 {b_it.line} 行有效代码不同",
                )
            )
        elif s_it is not None:
            requirements.append(_to_requirement(req_id, s_it))
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MISSING,
                    confidence=1.0,
                    expected_value=s_it.value,
                    current_value="",
                    source=Source.DETERMINISTIC,
                    missing_source="code",
                    symbol=f"代码行 {s_it.line}",
                    notes=f"Save 第 {s_it.line} 行在板级配置中缺失",
                )
            )
        else:
            assert b_it is not None
            requirements.append(
                GPIORequirement(
                    id=req_id,
                    sheet="code",
                    row_no=b_it.line,
                    pin_name_raw=b_it.label,
                    pin_key=b_it.key,
                    function_name=b_it.label,
                    config_key=b_it.key,
                    config_key_norm=b_it.key.lower(),
                    expected_value="",
                    expected_normalized="",
                    net_name=b_it.label,
                    raw={"section": "code", "line": str(b_it.line), "raw": b_it.raw},
                )
            )
            results.append(
                MatchResult(
                    requirement_id=req_id,
                    status=CheckStatus.MISSING,
                    confidence=1.0,
                    expected_value="",
                    current_value=b_it.value,
                    source=Source.DETERMINISTIC,
                    missing_source="hsi",
                    symbol=f"代码行 {b_it.line}",
                    notes=f"板级配置第 {b_it.line} 行在 Save 文件中不存在",
                )
            )

    if code_diff_count:
        warnings.append(f"除 PinshareArray/GpioConfig 外，另有 {code_diff_count} 处有效代码行差异（已忽略注释与头部版本/日期）。")

    return requirements, entries, results, board.file_hash, warnings
