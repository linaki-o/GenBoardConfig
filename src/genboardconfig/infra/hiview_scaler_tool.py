"""HiView ScalerTool 外部工具联动（Windows UIAutomation via PowerShell）。

设计目标：
- 零新增 Python 第三方依赖，直接调用系统 PowerShell 加载 UIAutomationClient。
- 所有自动化步骤返回 ``AutomationResult(ok, message)``；当控件名在不同版本间变化、
  未连接硬件导致 Connect 失败或非 Windows 环境下运行时，向导不会卡死，而是明确提示
  用户手动完成当前步骤并继续。
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SCALER_TOOL_PATH = r"D:\lk__tool\HiView ScalerTool_Release\HiView ScalerTool.exe"


@dataclass
class AutomationResult:
    ok: bool
    message: str = ""
    detail: str = ""


def validate_scaler_tool_path(path: str | Path) -> tuple[bool, str]:
    """校验 HiView ScalerTool.exe 路径是否有效。"""
    text = str(path or "").strip()
    if not text:
        return False, "请先填写 HiView ScalerTool.exe 路径。"
    p = Path(text)
    if not p.exists():
        return False, f"找不到文件：{p}"
    if not p.is_file():
        return False, f"路径不是可执行文件：{p}"
    return True, str(p)


def launch_scaler_tool(exe_path: str | Path) -> tuple[subprocess.Popen | None, str]:
    """启动 HiView ScalerTool.exe，返回 ``(proc, error)``。"""
    ok, msg = validate_scaler_tool_path(exe_path)
    if not ok:
        return None, msg
    p = Path(msg)
    try:
        proc = subprocess.Popen(
            [str(p)],
            cwd=str(p.parent),
            close_fds=True,
        )
        return proc, ""
    except OSError as exc:
        return None, f"启动 HiView ScalerTool 失败：{exc}"


def _run_uia_script(script: str, timeout: float = 20.0) -> AutomationResult:
    if sys.platform != "win32":
        return AutomationResult(
            ok=False,
            message="当前系统不是 Windows，无法自动操作 HiView ScalerTool，请手动完成本步骤。",
        )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return AutomationResult(ok=False, message="UI 自动化操作超时，请确认窗口已响应或手动完成本步骤。")
    except OSError as exc:
        return AutomationResult(ok=False, message=f"调用 PowerShell 失败：{exc}")

    stdout = (completed.stdout or "").strip()
    if stdout:
        last_line = stdout.splitlines()[-1].strip()
        try:
            data = json.loads(last_line)
            return AutomationResult(
                ok=bool(data.get("ok")),
                message=str(data.get("message") or ""),
                detail=str(data.get("detail") or ""),
            )
        except json.JSONDecodeError:
            pass
    err = (completed.stderr or stdout or "").strip()
    return AutomationResult(ok=False, message=err or f"UI 自动化执行失败（exit={completed.returncode}）")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _build_uia_preamble(pid: int | None, enable_dpi_aware: bool = False) -> str:
    pid_filter = (
        f"$targetPid = {int(pid)}"
        if pid is not None and pid > 0
        else "$targetPid = 0"
    )
    dpi_block = ""
    if enable_dpi_aware:
        # 必须在加载 UIAutomationClient 与访问 RootElement 之前设置 DPI Awareness，
        # 否则 Windows 在 125%/150%/200% 缩放下可能返回被虚拟化或混合缩放的坐标。
        dpi_block = r"""
$dpiAware = $false
try {
    Add-Type -MemberDefinition @'
[DllImport("user32.dll")]
public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
[DllImport("user32.dll")]
public static extern bool SetProcessDPIAware();
'@ -Name 'DpiHelper' -Namespace 'GenBoard' -ErrorAction SilentlyContinue | Out-Null
    if ([GenBoard.DpiHelper]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
        $dpiAware = $true
    } elseif ([GenBoard.DpiHelper]::SetProcessDPIAware()) {
        $dpiAware = $true
    }
} catch {
    $dpiAware = $false
}
"""
    return rf"""
$ErrorActionPreference = 'Stop'
{dpi_block}
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

function Emit-Result([bool]$ok, [string]$msg, [string]$detail = '') {{
    @{{ ok = $ok; message = $msg; detail = $detail }} | ConvertTo-Json -Compress
    exit 0
}}

function Get-ScalerWindow([int]$pidHint) {{
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $condWin = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Window
    )
    if ($pidHint -gt 0) {{
        $condPid = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty,
            $pidHint
        )
        $cond = New-Object System.Windows.Automation.AndCondition($condWin, $condPid)
        $win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
        if ($null -ne $win) {{ return $win }}
    }}
    $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $condWin)
    foreach ($w in $wins) {{
        $name = [string]$w.Current.Name
        if ($name -match 'HiView|ScalerTool') {{ return $w }}
    }}
    return $null
}}

function Find-ByNamePattern($scope, [string]$pattern) {{
    $all = $scope.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    foreach ($el in $all) {{
        $n = [string]$el.Current.Name
        if ($n -and $n -match $pattern) {{ return $el }}
    }}
    return $null
}}

function Try-Activate($el) {{
    if ($null -eq $el) {{ return $false }}
    $pat = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {{
        $pat.Invoke(); return $true
    }}
    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) {{
        $pat.Select(); return $true
    }}
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pat)) {{
        $pat.Expand(); return $true
    }}
    try {{ $el.SetFocus(); return $true }} catch {{ return $false }}
}}

{pid_filter}
$win = Get-ScalerWindow $targetPid
if ($null -eq $win) {{
    Emit-Result $false '未找到 HiView ScalerTool 主窗口，请确认应用已启动且未最小化。'
}}
"""


def auto_connect_and_open_hsi(pid: int | None = None, timeout: float = 25.0) -> AutomationResult:
    """尝试在 HiView ScalerTool 中自动执行：Connect → Tool → Visual Debugging → HSI。"""
    script = _build_uia_preamble(pid) + r"""
$log = @()

$btnConnect = Find-ByNamePattern $win '^(?i)connect$'
if ($null -eq $btnConnect) { $btnConnect = Find-ByNamePattern $win '(?i)\bconnect\b' }
if ($null -ne $btnConnect) {
    if (Try-Activate $btnConnect) {
        $log += '已点击 Connect'
        Start-Sleep -Milliseconds 900
    } else {
        Emit-Result $false '找到了 Connect 控件，但无法触发点击，请手动点击 Connect 后继续。' ($log -join '; ')
    }
} else {
    Emit-Result $false '未找到 Connect 按钮，请确认已选好 Chip Type 并手动点击 Connect。' ($log -join '; ')
}

$menuTool = Find-ByNamePattern $win '^(?i)tools?$'
if ($null -ne $menuTool) {
    if (Try-Activate $menuTool) {
        $log += '已打开 Tool 菜单'
        Start-Sleep -Milliseconds 450
    }
}

$vdItem = Find-ByNamePattern $win '(?i)visual\s*debug'
if ($null -eq $vdItem) {
    Emit-Result $false '已执行 Connect，但未自动定位到 Tool → Visual Debugging，请手动打开并切换到 HSI 页面。' ($log -join '; ')
}
if (Try-Activate $vdItem) {
    $log += '已打开 Visual Debugging'
    Start-Sleep -Milliseconds 1200
} else {
    Emit-Result $false '找到了 Visual Debugging 菜单项，但无法触发，请手动打开并切换到 HSI 页面。' ($log -join '; ')
}

$hsiTab = Find-ByNamePattern $win '^(?i)hsi$'
if ($null -eq $hsiTab) { $hsiTab = Find-ByNamePattern $win '(?i)\bhsi\b' }
if ($null -eq $hsiTab) {
    $vdWin = Get-ScalerWindow $targetPid
    if ($null -ne $vdWin) { $hsiTab = Find-ByNamePattern $vdWin '(?i)\bhsi\b' }
}
if ($null -eq $hsiTab) {
    Emit-Result $false '已打开 Visual Debugging，但未自动定位到 HSI 页签，请手动切换到 HSI 页面。' ($log -join '; ')
}
if (Try-Activate $hsiTab) {
    $log += '已切换到 HSI 页面'
    Emit-Result $true ($log -join ' → ')
}
Emit-Result $false '找到了 HSI 页签，但无法自动切换，请手动点击 HSI。' ($log -join '; ')
"""
    return _run_uia_script(script, timeout=timeout)


def auto_click_hsi_save(
    save_path: str | Path,
    pid: int | None = None,
    timeout: float = 25.0,
) -> AutomationResult:
    """尝试在 HiView ScalerTool 的 HSI 页面点击 Save 并在保存对话框填入目标路径。"""
    target = str(Path(save_path))
    script = _build_uia_preamble(pid) + rf"""
$targetPath = {_ps_quote(target)}
$btnSave = Find-ByNamePattern $win '^(?i)save$'
if ($null -eq $btnSave) {{ $btnSave = Find-ByNamePattern $win '(?i)\bsave\b' }}
if ($null -eq $btnSave) {{
    Emit-Result $false '未找到 HSI 页面的 Save 按钮，请手动点击 Save 保存为 .c 文件。'
}}
if (-not (Try-Activate $btnSave)) {{
    Emit-Result $false '找到了 Save 按钮，但无法自动点击，请手动点击 Save。'
}}
Start-Sleep -Milliseconds 700

$dlg = Find-ByNamePattern $win '(?i)save|保存|另存为'
if ($null -ne $dlg) {{
    $edits = $dlg.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit
        ))
    )
    foreach ($ed in $edits) {{
        $vp = $null
        if ($ed.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {{
            try {{
                $vp.SetValue($targetPath)
                break
            }} catch {{}}
        }}
    }}
    $confirm = Find-ByNamePattern $dlg '^(?i)(save|保存|\&S)$'
    if ($null -ne $confirm -and (Try-Activate $confirm)) {{
        Emit-Result $true "已触发 Save 并尝试写入：$targetPath"
    }}
}}
Emit-Result $false '已点击 Save，但未能自动完成另存为对话框，请手动保存到目标路径后继续。' $targetPath
"""
    return _run_uia_script(script, timeout=timeout)


@dataclass
class ControlRect:
    """Windows UIAutomation 返回的屏幕坐标矩形。

    ``dpi_aware=True`` 表示坐标为真实物理像素（Per-Monitor DPI Aware）；
    为 ``False`` 时表示该控件坐标仍处于目标进程的 DPI 虚拟化空间（常见于
    DPI-unaware WinForms 的 ``MenuStrip`` / ``ToolStrip`` / ``StatusStrip`` 子项，
    其 ``hwnd == 0`` 且 ``BoundingRectangle`` 落在物理父容器之外）。
    """

    x: int
    y: int
    width: int
    height: int
    name: str = ""
    dpi_aware: bool = True
    hwnd: int = 0
    win_x: int | None = None
    win_y: int | None = None
    win_width: int | None = None
    win_height: int | None = None
def locate_control_rect(
    name_pattern: str,
    pid: int | None = None,
    timeout: float = 10.0,
    union_all: bool = False,
) -> tuple[ControlRect | None, str]:
    """在 HiView ScalerTool 窗口中查找匹配 ``name_pattern`` 的控件屏幕矩形。

    ``union_all=True`` 时会合并所有匹配控件的 ``BoundingRectangle``（适合高亮整排
    封装号标签，如 ``QFP128 / QFP88_2H / QFP88_1A1H / QFP68``）。
    返回 ``(rect, error)``；未找到或非 Windows 环境返回 ``(None, reason)``。
    """
    union_flag = "$true" if union_all else "$false"
    script = _build_uia_preamble(pid, enable_dpi_aware=True) + rf"""
Add-Type -MemberDefinition @'
[DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr h);
[DllImport("user32.dll")] public static extern IntPtr MonitorFromWindow(IntPtr h, uint flags);
[DllImport("shcore.dll")] public static extern int GetDpiForMonitor(IntPtr hmon, int dpiType, out uint dpiX, out uint dpiY);
'@ -Name 'DpiQuery' -Namespace 'GenBoard' -ErrorAction SilentlyContinue | Out-Null

$pattern = {_ps_quote(name_pattern)}
$unionAll = {union_flag}
$wr = $win.Current.BoundingRectangle
$hwnd = [int64]$win.Current.NativeWindowHandle
$walker = [System.Windows.Automation.TreeWalker]::RawViewWalker

# 目标窗口 DPI vs 所在显示器物理 DPI：用于修正 DPI-unaware WinForms 无句柄子项
# （MenuItem / ToolStripButton / StatusStrip 等）被 MSAA 桥接返回的虚拟化坐标。
$winDpi = 96.0
$monDpi = 96.0
try {{
    $wh = [IntPtr]$hwnd
    $wd = [GenBoard.DpiQuery]::GetDpiForWindow($wh)
    if ($wd -gt 0) {{ $winDpi = [double]$wd }}
    $hmon = [GenBoard.DpiQuery]::MonitorFromWindow($wh, 2)
    [uint32]$mdx = 0; [uint32]$mdy = 0
    if ([GenBoard.DpiQuery]::GetDpiForMonitor($hmon, 0, [ref]$mdx, [ref]$mdy) -eq 0 -and $mdx -gt 0) {{
        $monDpi = [double]$mdx
    }}
}} catch {{}}
$dpiScale = if ($winDpi -gt 0) {{ $monDpi / $winDpi }} else {{ 1.0 }}

function Normalize-ElementRect($el, $r) {{
    # 只在目标窗口 DPI 与显示器 DPI 不一致（例如 WinForms 96dpi 跑在 150%/200% 屏上）
    # 且该控件无独立 HWND（MSAA 窗口内子项）时检测是否需要 × dpiScale。
    $elHwnd = [int64]$el.Current.NativeWindowHandle
    if ($elHwnd -eq 0 -and [Math]::Abs($dpiScale - 1.0) -gt 0.01) {{
        $parent = $walker.GetParent($el)
        while ($null -ne $parent) {{
            $pr = $parent.Current.BoundingRectangle
            if (-not $pr.IsEmpty -and $pr.Width -gt 0 -and $pr.Height -gt 0) {{
                # 比较原矩形与 ×dpiScale 后矩形对物理父容器边界的包含关系
                $cx = $r.X + $r.Width * 0.5
                $cy = $r.Y + $r.Height * 0.5
                $insideRaw = ($cx -ge ($pr.X - 2) -and $cx -le ($pr.Right + 2) -and $cy -ge ($pr.Y - 2) -and $cy -le ($pr.Bottom + 2))
                $scX = $r.X * $dpiScale
                $scY = $r.Y * $dpiScale
                $scW = $r.Width * $dpiScale
                $scH = $r.Height * $dpiScale
                $scCx = $scX + $scW * 0.5
                $scCy = $scY + $scH * 0.5
                $insideScaled = ($scCx -ge ($pr.X - 2) -and $scCx -le ($pr.Right + 2) -and $scCy -ge ($pr.Y - 2) -and $scCy -le ($pr.Bottom + 2))
                if (-not $insideRaw -and $insideScaled) {{
                    return @{{ x = $scX; y = $scY; width = $scW; height = $scH; scaled = $true }}
                }}
                # 若原矩形明显超出或落在缩放前的位置且未超出，也以 parent 坐标为准
                if ($insideRaw -and $insideScaled) {{
                    # 判断哪一个离父容器左上角更合理：无句柄子项的 MSAA 坐标若原点明显偏小（如 674 vs 1005），优先 scaled
                    $rawRatioX = if ($pr.Width -gt 0) {{ ($r.X - $pr.X) / $pr.Width }} else {{ 0 }}
                    $scRatioX = if ($pr.Width -gt 0) {{ ($scX - $pr.X) / $pr.Width }} else {{ 0 }}
                    if ($rawRatioX -lt -0.05 -and $scRatioX -ge -0.02) {{
                        return @{{ x = $scX; y = $scY; width = $scW; height = $scH; scaled = $true }}
                    }}
                }}
                break
            }}
            $parent = $walker.GetParent($parent)
        }}
    }}
    return @{{ x = $r.X; y = $r.Y; width = $r.Width; height = $r.Height; scaled = $false }}
}}

if (-not $unionAll) {{
    $el = Find-ByNamePattern $win $pattern
    if ($null -eq $el) {{
        Emit-Result $false "未找到匹配控件：$pattern"
    }}
    $r = $el.Current.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) {{
        Emit-Result $false "找到了控件，但坐标为空：$pattern"
    }}
    $nr = Normalize-ElementRect $el $r
    $detail = (@{{
        x = [int][Math]::Round($nr.x)
        y = [int][Math]::Round($nr.y)
        width = [int][Math]::Round($nr.width)
        height = [int][Math]::Round($nr.height)
        name = [string]$el.Current.Name
        dpi_aware = $dpiAware
        hwnd = $hwnd
        win_x = [int][Math]::Round($wr.X)
        win_y = [int][Math]::Round($wr.Y)
        win_width = [int][Math]::Round($wr.Width)
        win_height = [int][Math]::Round($wr.Height)
    }} | ConvertTo-Json -Compress)
    Emit-Result $true 'OK' $detail
}}

$all = $win.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition
)
$matched = @()
foreach ($el in $all) {{
    $n = [string]$el.Current.Name
    if (-not ($n -and $n -match $pattern)) {{ continue }}
    $r = $el.Current.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) {{ continue }}
    $nr = Normalize-ElementRect $el $r
    $matched += ,@($nr, $n)
}}
if ($matched.Count -eq 0) {{
    Emit-Result $false "未找到匹配控件：$pattern"
}}
$minX = [double]::PositiveInfinity
$minY = [double]::PositiveInfinity
$maxX = [double]::NegativeInfinity
$maxY = [double]::NegativeInfinity
$names = @()
foreach ($item in $matched) {{
    $nr = $item[0]
    if ($nr.x -lt $minX) {{ $minX = $nr.x }}
    if ($nr.y -lt $minY) {{ $minY = $nr.y }}
    if (($nr.x + $nr.width) -gt $maxX) {{ $maxX = $nr.x + $nr.width }}
    if (($nr.y + $nr.height) -gt $maxY) {{ $maxY = $nr.y + $nr.height }}
    if ($names.Count -lt 6 -and $names -notcontains $item[1]) {{ $names += $item[1] }}
}}
$detail = (@{{
    x = [int][Math]::Round($minX)
    y = [int][Math]::Round($minY)
    width = [int][Math]::Round($maxX - $minX)
    height = [int][Math]::Round($maxY - $minY)
    name = ($names -join ' / ')
    dpi_aware = $dpiAware
    hwnd = $hwnd
    win_x = [int][Math]::Round($wr.X)
    win_y = [int][Math]::Round($wr.Y)
    win_width = [int][Math]::Round($wr.Width)
    win_height = [int][Math]::Round($wr.Height)
}} | ConvertTo-Json -Compress)
Emit-Result $true 'OK' $detail
"""
    res = _run_uia_script(script, timeout=timeout)
    if not res.ok:
        return None, res.message
    try:
        data = json.loads(res.detail or "{}")
        rect = ControlRect(
            x=int(data["x"]),
            y=int(data["y"]),
            width=int(data["width"]),
            height=int(data["height"]),
            name=str(data.get("name") or ""),
            dpi_aware=bool(data.get("dpi_aware", True)),
            hwnd=int(data.get("hwnd") or 0),
            win_x=int(data["win_x"]) if data.get("win_x") is not None else None,
            win_y=int(data["win_y"]) if data.get("win_y") is not None else None,
            win_width=int(data["win_width"]) if data.get("win_width") is not None else None,
            win_height=int(data["win_height"]) if data.get("win_height") is not None else None,
        )
        return rect, ""
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        return None, f"解析控件坐标失败：{exc}"
