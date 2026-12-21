"""ESWIN PINFUNC 解析：每个引脚一个 ``PIN_CFG_<n>`` 区块。

区块结构::

    //TRST_N      [STB_GPIO_004]
    #ifndef PIN_CFG_76
      #define PIN_CFG_76  E_PIN_CFG_76_TRST_N
    #endif
    typedef enum {
      E_PIN_CFG_76_GPO_NC = GPIO_NC,
      E_PIN_CFG_76_GPO_OD = GPIO_OD,
      E_PIN_CFG_76_GPO_PP = GPIO_PP,
      E_PIN_CFG_76_GPI = GPIO_I,
      E_PIN_CFG_76_TRST_N = GPIO_F1,
    }E_PIN_CFG_76;

注释行给出原理图网络名（核对时用于在 HSI 表中定位该引脚）与 GPIO 名；
支持 ``PWR_CTRL0 -> VDDQ_EN [GPIO_027]`` 这类箭头/斜杠别名备注，
以及 ``I2S_OUT_WS, using HPOUTL [GPIO_019]`` 这类逗号说明；说明文字不并入定位名。
``#define`` 右值是当前生效的枚举成员；枚举列出该引脚可选功能及其 GPIO 记号
（``GPIO_I`` / ``GPIO_OD`` / ``GPIO_PP`` / ``GPIO_NC`` / ``GPIO_F1``…）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ...domain.models import ConfigEntry, EntryKind
from .parser import CParseResult, file_hash

RE_PIN_COMMENT = re.compile(
    r"^\s*//\s*([A-Za-z0-9_.\-]+(?:\s*(?:->|→|/)\s*[A-Za-z0-9_.\-]+)*)"
    r"(?:\s*,[^\[\]]*)?\s*\[\s*([^\]\s][^\]]*?)\s*\]"
)
RE_PIN_DEFINE = re.compile(r"^\s*#\s*define\s+(PIN_CFG_(\d+))\s+(.+?)\s*$")
RE_ENUM_MEMBER = re.compile(
    r"^\s*(E_PIN_CFG_(\d+)_([A-Za-z0-9_]+))\s*=\s*([^,]+?)\s*,?\s*$"
)
RE_TRAILING_COMMENT = re.compile(r"//.*$")
RE_BLOCK_COMMENT_START = re.compile(r"^\s*/\*")
RE_BLOCK_COMMENT_END = re.compile(r"\*/\s*$")


def _strip_comment(text: str) -> str:
    return RE_TRAILING_COMMENT.sub("", text or "").strip()


def _unwrap(expr: str) -> str:
    """剥掉整体包裹的最外层括号：``(A | B)`` → ``A | B``。"""
    text = (expr or "").strip()
    if not (text.startswith("(") and text.endswith(")")):
        return text
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i < len(text) - 1:
                return text
    return text[1:-1].strip()


def _split_symbols(expr: str) -> list[str]:
    return [part.strip() for part in _unwrap(_strip_comment(expr)).split("|") if part.strip()]


@dataclass
class PinFuncBlock:
    """一个引脚功能区块。"""

    net_name: str = ""          # 注释里的原理图网络名，如 TRST_N
    gpio_name: str = ""         # 注释方括号里的 GPIO 名，如 STB_GPIO_004
    macro: str = ""             # PIN_CFG_76
    pin_no: str = ""            # 76
    comment_line: int = 0
    define_line: int = 0
    active_raw: str = ""        # #define 右值原文（去注释）
    define_text: str = ""
    note: str = ""              # 区块上方紧邻的 /* ... */ 说明注释
    members: dict[str, str] = field(default_factory=dict)   # 枚举成员全名 → 取值表达式
    member_order: list[str] = field(default_factory=list)   # 成员后缀（保持声明顺序）

    def resolve(self) -> list[str]:
        """把 ``#define`` 右值解析成 GPIO 记号列表。

        ``E_PIN_CFG_183_GPO_PP | POUT_HIGH`` → ``["GPIO_PP", "POUT_HIGH"]``；
        成员在枚举里查不到时按原样保留，便于暴露写法异常。
        """
        tokens: list[str] = []
        for symbol in _split_symbols(self.active_raw):
            value = self.members.get(symbol, symbol)
            for token in _split_symbols(value):
                if token not in tokens:
                    tokens.append(token)
        return tokens

    def suffixes(self) -> list[str]:
        prefix = f"E_PIN_CFG_{self.pin_no}_" if self.pin_no else ""
        out = []
        for name in self.member_order:
            out.append(name[len(prefix):] if prefix and name.startswith(prefix) else name)
        return out


class EswinPinfuncParser:
    """把 ESWIN 的 PINFUNC 头文件解析成引脚功能区块。"""

    def parse(self, path: str | Path) -> CParseResult:
        path = Path(path)
        raw = path.read_bytes()
        encoding = "utf-8"
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                text = raw.decode(enc)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        else:  # pragma: no cover
            text = raw.decode("latin-1", errors="replace")
        result = self.parse_text(text, encoding=encoding)
        for entry in result.entries:
            entry.file = str(path)
        return result

    def parse_text(self, text: str, encoding: str = "utf-8", newline: str = "") -> CParseResult:
        blocks = self.parse_blocks(text)
        newline = newline or ("\r\n" if "\r\n" in text else "\n")
        warnings: list[str] = []
        if not blocks:
            warnings.append("未解析到任何 PIN_CFG 引脚区块")
        else:
            without_define = [b.macro or b.net_name for b in blocks if not b.active_raw]
            if without_define:
                warnings.append(
                    f"识别到 {len(blocks)} 个引脚区块，其中 {len(without_define)} 个"
                    f"未能从 #define 解析出生效配置：{'、'.join(without_define[:10])}"
                )
        return CParseResult(
            entries=self.to_entries(blocks),
            text=text,
            encoding=encoding,
            newline=newline,
            lines=text.replace("\r\n", "\n").split("\n"),
            file_hash=file_hash(text),
            warnings=warnings,
        )

    def parse_blocks(self, text: str) -> list[PinFuncBlock]:
        lines = text.replace("\r\n", "\n").split("\n")
        blocks: list[PinFuncBlock] = []
        current: PinFuncBlock | None = None
        pending_notes: list[str] = []
        in_block_comment = False

        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if in_block_comment:
                body = re.sub(r"\*/\s*$", "", stripped).strip(" *")
                if body:
                    pending_notes.append(body)
                if RE_BLOCK_COMMENT_END.search(line):
                    in_block_comment = False
                continue
            if RE_BLOCK_COMMENT_START.match(line):
                body = re.sub(r"^\s*/\*", "", stripped)
                if RE_BLOCK_COMMENT_END.search(line):
                    body = re.sub(r"\*/\s*$", "", body).strip(" *")
                    if body:
                        pending_notes.append(body)
                else:
                    body = body.strip(" *")
                    if body:
                        pending_notes.append(body)
                    in_block_comment = True
                continue

            m = RE_PIN_COMMENT.match(line)
            if m:
                current = PinFuncBlock(
                    net_name=m.group(1).strip(),
                    gpio_name=m.group(2).strip(),
                    comment_line=line_no,
                    note=" ".join(pending_notes).strip(),
                )
                pending_notes = []
                blocks.append(current)
                continue
            if not stripped:
                pending_notes = []
                continue
            if current is None:
                pending_notes = []
                continue

            m = RE_PIN_DEFINE.match(line)
            if m:
                macro, pin_no, rhs = m.group(1), m.group(2), m.group(3)
                if current.pin_no and current.pin_no != pin_no:
                    # 同一注释下出现多个 PIN_CFG：各自成块，避免串号
                    current = PinFuncBlock(
                        net_name=current.net_name,
                        gpio_name=current.gpio_name,
                        comment_line=current.comment_line,
                    )
                    blocks.append(current)
                if not current.active_raw:
                    current.macro = macro
                    current.pin_no = pin_no
                    current.active_raw = _strip_comment(rhs)
                    current.define_line = line_no
                    current.define_text = line
                continue

            m = RE_ENUM_MEMBER.match(line)
            if m and current.pin_no and m.group(2) == current.pin_no:
                name, value = m.group(1), m.group(4)
                if name not in current.members:
                    current.member_order.append(name)
                current.members[name] = value.strip()

        return [b for b in blocks if b.net_name or b.macro]

    def to_entries(self, blocks: list[PinFuncBlock], file: str = "") -> list[ConfigEntry]:
        entries: list[ConfigEntry] = []
        for i, block in enumerate(blocks):
            tokens = block.resolve()
            entries.append(
                ConfigEntry(
                    id=f"E{i:04d}",
                    kind=EntryKind.ESWIN_BLOCK,
                    key=block.net_name or block.macro,
                    key_norm=_norm_key(block.net_name or block.macro),
                    value_raw=_unwrap(_strip_comment(block.active_raw)),
                    value_normalized="|".join(tokens),
                    value_kind="symbolic",
                    owner=block.macro,
                    file=file,
                    line=block.define_line or block.comment_line,
                    raw_text=block.define_text,
                    context=(
                        f"{block.macro} = {block.active_raw} → {'|'.join(tokens) or '(未解析)'}"
                        + (f" | 注释：{block.note}" if block.note else "")
                    ),
                    comment=block.note or block.net_name,
                    group=block.gpio_name,
                    role="pinfunc",
                    function=block.net_name,
                    members=block.suffixes(),
                )
            )
        return entries


def _norm_key(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", (text or "").upper()).strip("_")
