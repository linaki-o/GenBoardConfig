"""exe 入口：等价于 ``python -m genboardconfig``。

另提供 ``--selftest``：离屏自检（加载配置、构造窗口），用于验证打包产物是否可用。

    GenBoardConfig.exe --selftest
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _selftest() -> int:
    """打包产物自检：配置可读、窗口可建、资源可加载。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from genboardconfig.infra.settings import load_settings
    from genboardconfig.ui.main_window import MainWindow
    from genboardconfig.ui.style import STYLE_FILE, apply_style
    from PySide6.QtWidgets import QApplication

    settings = load_settings()
    print(f"config dir : {settings.config_dir}")
    print(f"settings   : llm.provider={settings.get('llm.provider')}")
    print(f"prompts    : {[p.name for p in (settings.config_dir / 'prompts').glob('*.md')]}")
    print(f"profiles   : {[p.name for p in (settings.config_dir / 'profiles').glob('*.yaml')]}")
    print(f"stylesheet : {STYLE_FILE} exists={STYLE_FILE.exists()}")

    app = QApplication(sys.argv)
    apply_style(app)
    win = MainWindow()
    win.show()
    app.processEvents()
    print(f"window     : {win.width()}x{win.height()} tabs={win.tabs.count()}")
    print("SELFTEST OK")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    from genboardconfig.ui.main_window import main as gui_main

    return gui_main()


if __name__ == "__main__":
    sys.exit(main())
