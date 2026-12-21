"""服务工厂：按配置装配各层依赖。"""

from __future__ import annotations

import re
from pathlib import Path

from ..infra.llm.orchestrator import LLMOrchestrator
from ..infra.llm.masker import Masker
from ..infra.llm.prompt_repo import PromptRepo
from ..infra.llm.provider.base import LLMProvider
from ..infra.llm.provider.credential import clean_credential
from ..infra.llm.provider.mock import MockProvider
from ..infra.llm.provider.openai_compatible import OpenAICompatibleProvider
from ..infra.secrets.store import SecretStore
from ..infra.settings import Settings
from .apply_usecase import ApplyUseCase
from .check_usecase import CheckUseCase, build_matcher, build_planner, build_rules

SECRET_KEY_NAME = "llm_api_key"


def secret_store(settings: Settings) -> SecretStore:
    return SecretStore(Path(settings.config_dir) / "secrets.bin")


def resolve_api_key(settings: Settings) -> str:
    """取 API Key 并清洗：去掉复制时带入的尾部换行，否则请求头非法。"""
    store = secret_store(settings)
    key = clean_credential(store.get(SECRET_KEY_NAME))
    if key:
        return key
    return clean_credential(settings.get("llm.api_key", "") or "")


def load_profiles(settings: Settings) -> list:
    from ..domain.profiles import Profile

    directory = Path(settings.config_dir) / "profiles"
    profiles = Profile.load_dir(directory)
    if not settings.get("check.use_profiles", True):
        return []
    return profiles


def detect_profile(
    excel_path: str | Path, profiles: list, c_path: str | Path | None = None
) -> object | None:
    """选择核对档案。

    优先按**板级配置文件**识别系列：同一份 HSI 表可能被多个系列共用
    （NTK / RTK / HIVIEW 的目标 Sheet 都叫 HSI），只有板级配置能区分它们。
    没有板级配置时，退回按表头关键字命中数 + Sheet 名匹配。
    """
    if not profiles:
        return None
    if c_path:
        series = detect_series(c_path)
        for candidate in SERIES_PROFILES.get(series, ()):
            for profile in profiles:
                if profile.id == candidate:
                    return profile
    try:
        from openpyxl import load_workbook

        from ..domain.normalize import clean_text, norm_key

        wb = load_workbook(Path(excel_path), read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
            texts: set[str] = set()
            for name in sheet_names:
                for row in wb[name].iter_rows(values_only=True):
                    for value in row:
                        if value is not None:
                            texts.add(norm_key(clean_text(value)))
        finally:
            wb.close()
    except Exception:  # noqa: BLE001
        return None

    scored: list[tuple[int, int, object]] = []
    for profile in profiles:
        # XML 档案只适用于 XML 板级配置，没有板级配置时不参与候选
        if profile.c_cfg("kind") == "hiview_xml":
            continue
        hits = sum(1 for k in profile.header_keywords if norm_key(k) in texts)
        sheet_ok = (
            1
            if (profile.excel_sheet and profile.excel_sheet.lower() in {s.lower() for s in sheet_names})
            else 0
        )
        scored.append((hits, sheet_ok, profile))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best_hits, best_sheet, best = scored[0]
    if best_hits == 0 and best_sheet == 0:
        return None
    return best


def build_provider(settings: Settings) -> LLMProvider:
    provider = (settings.get("llm.provider", "mock") or "mock").lower()
    if provider == "mock":
        return MockProvider()
    if provider in {"openai_compatible", "openai", "deepseek", "qwen", "custom"}:
        return OpenAICompatibleProvider(
            base_url=settings.get("llm.base_url", ""),
            api_key=resolve_api_key(settings),
            model=settings.get("llm.model", ""),
            timeout=float(settings.get("llm.timeout_seconds", 180)),
            max_retries=int(settings.get("llm.max_retries", 3)),
            use_structured_output=bool(settings.get("llm.use_structured_output", True)),
        )
    if provider == "anthropic":
        # 预留：切换为 AnthropicProvider（需额外依赖）
        return MockProvider()
    return MockProvider()


def build_orchestrator(settings: Settings) -> LLMOrchestrator:
    repo = PromptRepo(settings.config_dir)
    masker = Masker(enabled=bool(settings.get("privacy.mask_sensitive", True)))
    return LLMOrchestrator(
        provider=build_provider(settings),
        prompt_repo=repo,
        masker=masker,
        temperature=float(settings.get("llm.temperature", 0.0)),
        batch_size=int(settings.get("llm.max_batch_size", 20)),
        review_batch_size=int(settings.get("llm.review_batch_size", 3)),
        review_max_tokens=int(settings.get("llm.review_max_tokens", 8192)),
    )


# 系列 → 档案 id（保留旧档案名作为别名）
SERIES_PROFILES = {"ntk": ("ntk", "hsi"), "rtk": ("rtk",), "hiview": ("hiview",)}

# PINSHARE 区块特征：必须同时具备 `// Pinshare :` 注释与 `#define <宏> (<宏>_<功能>)`
# （只用后者会误判：NTK 的 BoardCfg.h 里有 `#define AUDIO_OUT (LINE_OUT)` 这类普通宏）
RE_PINSHAARE_MARK = re.compile(r"^\s*//\s*Pinshare\s*:", re.M)
RE_PINSHAARE_DEFINE = re.compile(
    r"^\s*#define\s+[A-Za-z_][A-Za-z0-9_]*\s+"
    r"\(\s*[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+\s*\)",
    re.M,
)

# HIVIEW 特征：<Chip ...> + <PinIndex Value="n"> 结构
RE_HIVIEW_XML = re.compile(r"<\s*PinIndex\b", re.I)


def profile_for_series(settings: Settings, series: str) -> object | None:
    """按项目系列取档案（ntk / rtk / hiview）。"""
    if not series or series == "auto":
        return None
    from ..domain.profiles import Profile

    profiles = {p.id: p for p in load_profiles(settings)}
    for candidate in SERIES_PROFILES.get(series, (series,)):
        if candidate in profiles:
            return profiles[candidate]
    return None


def detect_series(c_path: str | Path) -> str:
    """按板级配置文件的特征判断项目系列。

    - 含 ``PORT_<X>_DEFAULT_*`` 端口位表 → NTK
    - 含 PINSHARE 引脚复用区块 → RTK
    - 含 ``<PinIndex ...>`` 的 XML → HIVIEW

    RTK 的判定不依赖 ``_PIN_`` 前缀：Realtek 两种命名都有
    ``// Pinshare :`` 注释，且都有 ``#define <宏> (<宏>_<功能>)`` 形式。
    """
    path = Path(c_path)
    if path.suffix.lower() == ".xml":
        return "hiview"
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:400000]
    except Exception:  # noqa: BLE001
        return "ntk"
    if RE_PINSHAARE_MARK.search(head) and RE_PINSHAARE_DEFINE.search(head):
        return "rtk"
    if re.search(r"#define\s+PORT_[A-Z]_DEFAULT_", head):
        return "ntk"
    return "ntk"


def build_check_usecase(
    settings: Settings, profile: object | None = None
) -> CheckUseCase:
    from ..infra.cconfig.parser import CConfigParser
    from ..infra.cconfig.hiview_xml import HiviewXmlParser
    from ..infra.cconfig.rtk_pinshare import RtkPinshareParser
    from ..infra.excel.reader import ExcelParser

    aliases = settings.aliases
    threshold = float(settings.get("check.confidence_threshold", 0.8))
    if profile is not None:
        override = settings.get(f"profiles.{profile.id}.row_filter")
        if override:
            profile.apply_override(override)
    kind = profile.c_cfg("kind") if profile is not None else None
    if kind == "pinshare":
        c_parser = RtkPinshareParser()
    elif kind == "hiview_xml":
        c_parser = HiviewXmlParser(profile)
    else:
        group_cfg = profile.c_cfg("group") if profile is not None else None
        table_cfg = profile.c_cfg("port_table") if profile is not None else None
        c_parser = CConfigParser(group_cfg=group_cfg, port_table_cfg=table_cfg)
    return CheckUseCase(
        excel_parser=ExcelParser(settings.column_mapping, profile=profile),
        c_parser=c_parser,
        matcher=build_matcher(aliases),
        rules=build_rules(aliases, threshold),
        planner=build_planner(),
        orchestrator=build_orchestrator(settings),
        profile=profile,
        settings=settings,
    )


def build_apply_usecase() -> ApplyUseCase:
    return ApplyUseCase()


def build_schema_resolver(
    settings: Settings,
    orchestrator: LLMOrchestrator | None = None,
):
    """构建四级 Excel Schema 解析器（模板目录位于 config/excel_templates/）。"""
    from ..infra.excel.schema_resolver import ExcelSchemaResolver
    from ..infra.excel.template_store import ExcelTemplateStore

    store = ExcelTemplateStore(Path(settings.config_dir) / "excel_templates")
    orch = orchestrator if orchestrator is not None else build_orchestrator(settings)
    return ExcelSchemaResolver(template_store=store, orchestrator=orch)
