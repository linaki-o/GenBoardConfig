"""构建 Windows 可执行文件（PyInstaller）。

    python tools/build_exe.py             # onedir：dist/GenBoardConfig/，启动快
    python tools/build_exe.py --onefile   # 单文件：dist/GenBoardConfig.exe

产物结构（onedir）：

    dist/GenBoardConfig/
    ├── GenBoardConfig.exe        ← 主程序
    ├── config/                   ← 提示词 / 档案 / 设置（可改、可写）
    └── _internal/                ← Qt 与依赖库

注意：
- config/ 里的 settings.local.yaml 与 secrets.bin 含本机密钥，不会被复制到产物中；
  打包版首次运行请在「设置」页重新填写后端与密钥。
- config/ 需要可写（设置保存、密钥落盘），请把 exe 放在有写权限的目录。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "genboardconfig.spec"
DIST = ROOT / "dist"
BUILD = ROOT / "build"

# 复制到产物的配置文件（不含本机密钥与本机设置）
CONFIG_ITEMS = [
    "settings.yaml",
    "aliases.yaml",
    "column_mapping.yaml",
    "profiles",
    "prompts",
    "excel_templates",
]


def build(onefile: bool) -> Path:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]
    env = dict(os.environ)
    env["GBC_ONEFILE"] = "1" if onefile else "0"
    print("执行：", " ".join(cmd), f"(GBC_ONEFILE={env['GBC_ONEFILE']})")
    subprocess.run(cmd, check=True, cwd=ROOT, env=env)

    if onefile:
        target = DIST / "GenBoardConfig.exe"
        config_dir = DIST / "config"
    else:
        target = DIST / "GenBoardConfig" / "GenBoardConfig.exe"
        config_dir = DIST / "GenBoardConfig" / "config"
    copy_config(config_dir)
    return target


def copy_config(config_dir: Path) -> None:
    """把 config/ 复制到 exe 同级目录（提示词与档案留在外部，便于调整）。"""
    src = ROOT / "config"
    if config_dir.exists():
        shutil.rmtree(config_dir)
    config_dir.mkdir(parents=True)
    for item in CONFIG_ITEMS:
        s = src / item
        if not s.exists():
            continue
        if s.is_dir():
            shutil.copytree(s, config_dir / item)
        else:
            shutil.copy2(s, config_dir / item)
    print(f"已复制配置到 {config_dir}")


def selftest(exe: Path) -> int:
    """跑一次 exe 自检，确认产物能启动并读到配置。"""
    print("自检：", exe, "--selftest")
    proc = subprocess.run(
        [str(exe), "--selftest"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    print(proc.stdout.strip())
    if proc.returncode != 0:
        print(proc.stderr.strip())
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 GenBoardConfig 为 Windows exe")
    parser.add_argument("--onefile", action="store_true", help="打成单文件 exe")
    parser.add_argument("--skip-build", action="store_true", help="跳过构建，只做自检")
    parser.add_argument("--skip-selftest", action="store_true", help="不跑产物自检")
    args = parser.parse_args()

    if args.skip_build:
        exe = (
            DIST / "GenBoardConfig.exe"
            if args.onefile
            else DIST / "GenBoardConfig" / "GenBoardConfig.exe"
        )
    else:
        exe = build(args.onefile)

    print(f"\n产物：{exe}")
    if not args.skip_selftest:
        code = selftest(exe)
        if code != 0:
            print("自检失败")
            return code
    print("打包完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
