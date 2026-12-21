"""HIVIEW Pinshare XML 解析：把 XML 里的引脚配置拆成「引脚 × 属性」条目。

XML 结构::

    <Chip Name="HT6315A" PinType="881A1H">
      <PinIndex Value="1">
        <Function Value="1" Name="STBY_GPIO29" />
        <Pull Value="4" />
        <DriverCap Value="0" />
        <Direction Value="0" />
        <DefaultLevel Value="3" />
      </PinIndex>
    </Chip>

枚举值（<标签> Value="n"）的语义由档案的 ``c_config.xml_value_map`` 给出，
解析器只负责取原文与精确落点，语义映射留在配置里便于按项目调整。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from ...domain.models import ConfigEntry, EntryKind
from .parser import CParseResult, file_hash

# XML 标签 → 档案属性名
TAG_ATTRS: dict[str, str] = {
    "Pull": "pull",
    "DriverCap": "driver_cap",
    "Direction": "direction",
    "DefaultLevel": "default_level",
}

# Function 标签承载原理图功能名
FUNCTION_TAG = "Function"


class HiviewXmlParser:
    """把 HIVIEW Pinshare XML 解析成引脚复用条目。"""

    def __init__(self, profile: object | None = None):
        self.profile = profile
        self._xml_map: dict[str, dict[str, str]] = {}
        if profile is not None:
            raw = profile.c_cfg("xml_value_map") or {}
            self._xml_map = {
                str(k): {str(kk): str(vv) for kk, vv in (v or {}).items()}
                for k, v in raw.items()
            }

    # ------------------------------------------------------------------
    def parse(self, path: str | Path) -> CParseResult:
        path = Path(path)
        raw = path.read_bytes()
        text = ""
        encoding = "utf-8"
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                text = raw.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        else:  # pragma: no cover
            text = raw.decode("latin-1", errors="replace")
        result = self.parse_text(text)
        result.file = str(path)
        result.encoding = encoding
        return result

    def parse_text(self, text: str, encoding: str = "utf-8") -> CParseResult:
        lines = text.replace("\r\n", "\n").split("\n")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            return CParseResult(
                entries=[],
                text=text,
                encoding=encoding,
                newline="\r\n" if "\r\n" in text else "\n",
                lines=lines,
                file_hash=file_hash(text),
                warnings=[f"XML 解析失败：{exc}"],
            )

        chip_name = root.get("Name", "") or ""
        pin_type = root.get("PinType", "") or ""

        entries: list[ConfigEntry] = []
        seq = 0
        for pin_el in root.iter("PinIndex"):
            pin_index = (pin_el.get("Value") or "").strip()
            if not pin_index:
                continue
            start_line = self._find_pin_line(lines, pin_index)
            function_name = ""
            for child in pin_el:
                tag = child.tag
                enum_value = (child.get("Value") or "").strip()
                if tag == FUNCTION_TAG:
                    function_name = (child.get("Name") or "").strip()
                    value = function_name
                    attr = "function_name"
                else:
                    attr = TAG_ATTRS.get(tag)
                    if attr is None:
                        continue
                    value = self._map_value(attr, enum_value)
                line_no, value_col, value_len, snippet = self._locate_tag(
                    lines, start_line, tag, enum_value
                )
                seq += 1
                entries.append(
                    self._entry(
                        seq=seq,
                        pin_index=pin_index,
                        attr=attr,
                        tag=tag,
                        raw_value=value,
                        enum_value=enum_value,
                        function_name=function_name,
                        line_no=line_no,
                        value_col=value_col,
                        value_len=value_len,
                        snippet=snippet,
                        chip_name=chip_name,
                        pin_type=pin_type,
                    )
                )

        warnings: list[str] = []
        if not entries:
            warnings.append("未从 XML 中解析到任何引脚配置")
        return CParseResult(
            entries=entries,
            text=text,
            encoding=encoding,
            newline="\r\n" if "\r\n" in text else "\n",
            lines=lines,
            file_hash=file_hash(text),
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    def _map_value(self, attr: str, enum_value: str) -> str:
        """XML 枚举值 → 可读文本；未登记的枚举原样保留（便于排查）。"""
        table = self._xml_map.get(attr) or {}
        if enum_value in table:
            return table[enum_value]
        for key, value in table.items():
            if key.lower() == enum_value.lower():
                return value
        return enum_value

    @staticmethod
    def _find_pin_line(lines: list[str], pin_index: str) -> int:
        """定位 <PinIndex Value="N"> 所在行（1-based）。"""
        pattern = re.compile(rf'<PinIndex\s+Value\s*=\s*"{re.escape(pin_index)}"')
        for idx, line in enumerate(lines, start=1):
            if pattern.search(line):
                return idx
        return 0

    @staticmethod
    def _locate_tag(
        lines: list[str], start_line: int, tag: str, enum_value: str
    ) -> tuple[int, int, int, str]:
        """在 PinIndex 块内定位 <Tag Value="..."> 的行与值列偏移。

        返回 (行号, 值列偏移, 值长度, 该行原文)。
        """
        if not start_line:
            return 0, 0, 0, ""
        pattern = re.compile(rf"<{tag}\b[^>]*>")
        value_pattern = re.compile(r'Value\s*=\s*"([^"]*)"')
        idx = start_line - 1
        while idx < len(lines):
            line = lines[idx]
            if idx > start_line - 1 and "<PinIndex" in line:
                break
            if pattern.search(line):
                m = value_pattern.search(line)
                if m:
                    # 列偏移按 UTF-8 字节计（与文本补丁的落点口径一致）
                    offset = len(line[: m.start(1)].encode("utf-8"))
                    return idx + 1, offset, len(m.group(1).encode("utf-8")), line.strip()
            if "</PinIndex>" in line:
                break
            idx += 1
        return start_line, 0, 0, lines[start_line - 1].strip() if start_line else ""

    @staticmethod
    def _entry(
        *,
        seq: int,
        pin_index: str,
        attr: str,
        tag: str,
        raw_value: str,
        enum_value: str,
        function_name: str,
        line_no: int,
        value_col: int,
        value_len: int,
        snippet: str,
        chip_name: str,
        pin_type: str,
    ) -> ConfigEntry:
        """构造一条「引脚 × 属性」条目。"""
        owner = f"PinIndex[{pin_index}]"
        context = f"{owner} {tag}={enum_value}"
        if raw_value and raw_value != enum_value:
            context += f" → {raw_value}"
        if chip_name:
            context += f"（芯片 {chip_name}"
            if pin_type:
                context += f" / {pin_type}"
            context += "）"
        return ConfigEntry(
            id=f"H{seq:04d}",
            kind=EntryKind.HIVIEW_ATTR,
            key=f"{pin_index}#{attr}",
            key_norm=f"{pin_index}#{attr}",
            value_raw=raw_value,
            value_normalized=raw_value,
            value_kind="symbolic",
            owner=owner,
            line=line_no,
            col=0,
            value_col=value_col,
            value_len=value_len,
            raw_text=snippet,
            context=context,
            comment=owner,
            group=pin_index,
            role=attr,
            function=function_name,
        )
