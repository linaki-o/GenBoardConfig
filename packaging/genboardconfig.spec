# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：Windows 桌面 exe（GenBoardConfig）。

用法（推荐用脚本，避免手拼参数）：

    python tools/build_exe.py             # onedir：dist/GenBoardConfig/，启动快
    python tools/build_exe.py --onefile   # 单文件：dist/GenBoardConfig.exe

config/ 目录不打包进 exe，而是由构建脚本复制到 exe 同级目录——
提示词与档案便于随时修改，且 settings.local.yaml / secrets.bin 需要可写。
"""

from pathlib import Path

import os

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent          # 仓库根（spec 位于 packaging/ 下）
SRC = ROOT / "src"
PKG = SRC / "genboardconfig"

# 资源：样式表随包走（配置目录在包外）
datas = [
    (str(PKG / "resources" / "style.qss"), "genboardconfig/resources"),
]

# 隐式导入：模块内是延迟 import（如 __main__ → ui.main_window）
hiddenimports = [
    *collect_submodules("genboardconfig"),
    "openpyxl",
    "yaml",
    "httpx",
    "cryptography",
]

# 未使用的 Qt 模块排除掉，体积能小一大截（PySide6 全量收集接近 1GB）
excludes = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtWebSockets",
    "tkinter",
    "unittest",
    "pytest",
    "IPython",
    "matplotlib",
    "numpy",
    "pandas",
    "PIL",
]

analysis = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "run_gui.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(analysis.pure)  # noqa: F821

ONEFILE = os.environ.get("GBC_ONEFILE", "") == "1"   # 由 tools/build_exe.py 传入

exe_kwargs = dict(
    name="GenBoardConfig",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if ONEFILE:
    # 单文件：依赖与资源全部塞进 exe
    exe = EXE(  # noqa: F821
        pyz,
        analysis.scripts,
        analysis.binaries,
        analysis.datas,
        [],
        **exe_kwargs,
    )
else:
    # 目录模式：启动快，便于替换文件
    exe = EXE(  # noqa: F821
        pyz,
        analysis.scripts,
        [],
        exclude_binaries=True,
        **exe_kwargs,
    )
    coll = COLLECT(  # noqa: F821
        exe,
        analysis.binaries,
        analysis.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="GenBoardConfig",
    )
