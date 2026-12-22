"""HiView ScalerTool 外部工具联动（Windows UIAutomation via 常驻 PowerShell Worker）。

设计目标：
- 零新增 Python 第三方依赖，使用系统 PowerShell 加载 UIAutomationClient。
- **P1 常驻 Worker**：``_UiaWorker`` 复用同一个隐藏的 PowerShell 进程（stdin/stdout
  JSON 行协议），只做一次 DPI Awareness 设置与 ``Add-Type`` 编译，将单次定位从
  1.5–4s 降至 ~100ms 且彻底避免闪烁黑框。
- **P0 精确选择器 + 多窗口搜索**：
  - 按 PID 枚举所有顶层窗口（含独立弹出的 Visual Debugging / HSI 窗口），优先搜索
    匹配 ``prefer_window_pattern`` 的窗口；
  - 支持 ``control_types``（如 ``Button`` / ``MenuItem``）与 ``exact_names``（精确名优先），
    并过滤 ``IsOffscreen == true`` 控件，避免误中 ``Load HDF`` / ``Save HDF`` / ``Not connect.``；
  - 对 DPI-unaware WinForms 无句柄 MSAA 子项（``hwnd == 0``）按 ``monDpi / winDpi``
    自动还原为真实物理像素。
"""

from __future__ import annotations

import atexit
import json
import subprocess
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DEFAULT_SCALER_TOOL_PATH = r"D:\lk__tool\HiView ScalerTool_Release\HiView ScalerTool.exe"


@dataclass
class AutomationResult:
    ok: bool
    message: str = ""
    detail: str = ""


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

def normalize_win_path(path: str | Path) -> str:
    """规范化路径分隔符，在 Windows 下统一转换为反斜杠 ``\\``。"""
    text = str(path or "").strip()
    if not text:
        return ""
    return os.path.normpath(text)


def validate_scaler_tool_path(path: str | Path) -> tuple[bool, str]:
    """校验 HiView ScalerTool.exe 路径是否有效。"""
    text = normalize_win_path(path)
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


def _win32_hidden_popen_kwargs() -> dict:
    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "startupinfo": startupinfo,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }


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
            **_win32_hidden_popen_kwargs(),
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


_WORKER_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$dpiAware = $false
try {
    Add-Type -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr h);
[DllImport("user32.dll")] public static extern IntPtr MonitorFromWindow(IntPtr h, uint flags);
[DllImport("shcore.dll")] public static extern int GetDpiForMonitor(IntPtr hmon, int dpiType, out uint dpiX, out uint dpiY);
'@ -Name 'DpiHelper' -Namespace 'GenBoard' -ErrorAction SilentlyContinue | Out-Null
    if ([GenBoard.DpiHelper]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
        $dpiAware = $true
    } elseif ([GenBoard.DpiHelper]::SetProcessDPIAware()) {
        $dpiAware = $true
    }
} catch {
    $dpiAware = $false
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$walker = [System.Windows.Automation.TreeWalker]::RawViewWalker

function Get-DpiScaleForWindow([int64]$hwnd) {
    $winDpi = 96.0
    $monDpi = 96.0
    try {
        $wh = [IntPtr]$hwnd
        $wd = [GenBoard.DpiHelper]::GetDpiForWindow($wh)
        if ($wd -gt 0) { $winDpi = [double]$wd }
        $hmon = [GenBoard.DpiHelper]::MonitorFromWindow($wh, 2)
        [uint32]$mdx = 0; [uint32]$mdy = 0
        if ([GenBoard.DpiHelper]::GetDpiForMonitor($hmon, 0, [ref]$mdx, [ref]$mdy) -eq 0 -and $mdx -gt 0) {
            $monDpi = [double]$mdx
        }
    } catch {}
    if ($winDpi -gt 0) { return ($monDpi / $winDpi) }
    return 1.0
}

function Normalize-ElementRect($el, $r, [double]$dpiScale) {
    $elHwnd = [int64]$el.Current.NativeWindowHandle
    if ($elHwnd -eq 0 -and [Math]::Abs($dpiScale - 1.0) -gt 0.01) {
        $parent = $walker.GetParent($el)
        while ($null -ne $parent) {
            $pr = $parent.Current.BoundingRectangle
            if (-not $pr.IsEmpty -and $pr.Width -gt 0 -and $pr.Height -gt 0) {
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
                if (-not $insideRaw -and $insideScaled) {
                    return @{ x = $scX; y = $scY; width = $scW; height = $scH }
                }
                if ($insideRaw -and $insideScaled) {
                    $rawRatioX = if ($pr.Width -gt 0) { ($r.X - $pr.X) / $pr.Width } else { 0 }
                    $scRatioX = if ($pr.Width -gt 0) { ($scX - $pr.X) / $pr.Width } else { 0 }
                    if ($rawRatioX -lt -0.05 -and $scRatioX -ge -0.02) {
                        return @{ x = $scX; y = $scY; width = $scW; height = $scH }
                    }
                }
                break
            }
            $parent = $walker.GetParent($parent)
        }
    }
    return @{ x = $r.X; y = $r.Y; width = $r.Width; height = $r.Height }
}

function Get-ScalerWindows([int]$pidHint, [string]$preferPattern) {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $condWin = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Window
    )
    $allWins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $condWin)
    $byPid = @()
    $byName = @()
    foreach ($w in $allWins) {
        if ($w.Current.IsOffscreen) { continue }
        $wp = [int]$w.Current.ProcessId
        $wn = [string]$w.Current.Name
        if ($pidHint -gt 0 -and $wp -eq $pidHint) {
            $byPid += $w
        } elseif ($wn -match 'HiView|ScalerTool|Visual\s*Debug|\bHSI\b') {
            $byName += $w
        }
    }
    $candidates = if ($byPid.Count -gt 0) { $byPid } else { $byName }
    if ($preferPattern -and $candidates.Count -gt 1) {
        $pref = @()
        $rest = @()
        foreach ($w in $candidates) {
            if ([string]$w.Current.Name -match $preferPattern) {
                $pref += $w
            } else {
                $rest += $w
            }
        }
        return @($pref + $rest)
    }
    return @($candidates)
}

function Handle-Locate($req) {
    $pidHint = if ($req.pid) { [int]$req.pid } else { 0 }
    $pattern = [string]$req.pattern
    $unionAll = [bool]$req.union_all
    $preferWin = [string]$req.prefer_window_pattern
    $exactNames = @()
    if ($req.exact_names) {
        foreach ($en in $req.exact_names) { $exactNames += ([string]$en).Trim().ToLowerInvariant() }
    }
    $allowedTypes = @()
    if ($req.control_types) {
        foreach ($ct in $req.control_types) { $allowedTypes += ([string]$ct).Trim().ToLowerInvariant() }
    }

    $wins = Get-ScalerWindows $pidHint $preferWin
    if ($wins.Count -eq 0) {
        return @{ ok = $false; message = '未找到 HiView ScalerTool 窗口，请确认应用已启动且未最小化。' }
    }

    foreach ($w in $wins) {
        $wr = $w.Current.BoundingRectangle
        $whwnd = [int64]$w.Current.NativeWindowHandle
        $dpiScale = Get-DpiScaleForWindow $whwnd
        $all = $w.FindAll(
            [System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition
        )
        $exactHits = @()
        $regexHits = @()
        foreach ($el in $all) {
            try {
                if ($el.Current.IsOffscreen) { continue }
                $n = ([string]$el.Current.Name).Trim()
                if (-not $n) { continue }
                if ($allowedTypes.Count -gt 0) {
                    $ctName = ($el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', '').ToLowerInvariant()
                    if ($allowedTypes -notcontains $ctName) { continue }
                }
                $isExact = ($exactNames.Count -gt 0 -and ($exactNames -contains $n.ToLowerInvariant()))
                $isRegex = ($pattern -and ($n -match $pattern))
                if (-not $isExact -and -not $isRegex) { continue }
                $r = $el.Current.BoundingRectangle
                if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) { continue }
                $nr = Normalize-ElementRect $el $r $dpiScale
                $enabled = [bool]$el.Current.IsEnabled
                $hit = @{ nr = $nr; name = $n; enabled = $enabled }
                if ($isExact) {
                    $exactHits += $hit
                } else {
                    $regexHits += $hit
                }
            } catch {
                continue
            }
        }
        $hits = if ($exactHits.Count -gt 0) { $exactHits } else { $regexHits }
        if ($hits.Count -eq 0) { continue }

        if (-not $unionAll) {
            $chosen = $hits[0]
            foreach ($h in $hits) {
                if ($h.enabled) { $chosen = $h; break }
            }
            $nr = $chosen.nr
            $detail = (@{
                x = [int][Math]::Round($nr.x)
                y = [int][Math]::Round($nr.y)
                width = [int][Math]::Round($nr.width)
                height = [int][Math]::Round($nr.height)
                name = [string]$chosen.name
                dpi_aware = $dpiAware
                hwnd = $whwnd
                win_x = [int][Math]::Round($wr.X)
                win_y = [int][Math]::Round($wr.Y)
                win_width = [int][Math]::Round($wr.Width)
                win_height = [int][Math]::Round($wr.Height)
            } | ConvertTo-Json -Compress)
            return @{ ok = $true; message = 'OK'; detail = $detail }
        }

        $minX = [double]::PositiveInfinity
        $minY = [double]::PositiveInfinity
        $maxX = [double]::NegativeInfinity
        $maxY = [double]::NegativeInfinity
        $names = @()
        foreach ($h in $hits) {
            $nr = $h.nr
            if ($nr.x -lt $minX) { $minX = $nr.x }
            if ($nr.y -lt $minY) { $minY = $nr.y }
            if (($nr.x + $nr.width) -gt $maxX) { $maxX = $nr.x + $nr.width }
            if (($nr.y + $nr.height) -gt $maxY) { $maxY = $nr.y + $nr.height }
            if ($names.Count -lt 6 -and $names -notcontains $h.name) { $names += $h.name }
        }
        $detail = (@{
            x = [int][Math]::Round($minX)
            y = [int][Math]::Round($minY)
            width = [int][Math]::Round($maxX - $minX)
            height = [int][Math]::Round($maxY - $minY)
            name = ($names -join ' / ')
            dpi_aware = $dpiAware
            hwnd = $whwnd
            win_x = [int][Math]::Round($wr.X)
            win_y = [int][Math]::Round($wr.Y)
            win_width = [int][Math]::Round($wr.Width)
            win_height = [int][Math]::Round($wr.Height)
        } | ConvertTo-Json -Compress)
        return @{ ok = $true; message = 'OK'; detail = $detail }
    }
    return @{ ok = $false; message = "未找到匹配控件：$pattern" }
}

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    try {
        $req = $line | ConvertFrom-Json
        if ($req.op -eq 'ping') {
            @{ ok = $true; message = 'pong'; detail = '' } | ConvertTo-Json -Compress
        } elseif ($req.op -eq 'quit') {
            @{ ok = $true; message = 'bye'; detail = '' } | ConvertTo-Json -Compress
            break
        } elseif ($req.op -eq 'locate') {
            (Handle-Locate $req) | ConvertTo-Json -Compress
        } else {
            @{ ok = $false; message = "未知操作：$($req.op)"; detail = '' } | ConvertTo-Json -Compress
        }
    } catch {
        @{ ok = $false; message = [string]$_.Exception.Message; detail = '' } | ConvertTo-Json -Compress
    }
}
"""


class _UiaWorker:
    """常驻隐藏 PowerShell UIA Worker，避免重复冷启动与 Add-Type 编译开销。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _ensure_started(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WORKER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **_win32_hidden_popen_kwargs(),
        )
        return self._proc

    def request(self, payload: dict, timeout: float = 10.0) -> AutomationResult:
        if sys.platform != "win32":
            return AutomationResult(
                ok=False,
                message="当前系统不是 Windows，无法自动操作 HiView ScalerTool，请手动完成本步骤。",
            )
        with self._lock:
            for attempt in range(2):
                try:
                    proc = self._ensure_started()
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    proc.stdin.flush()

                    result_box: list[str] = []

                    def _reader() -> None:
                        try:
                            result_box.append(proc.stdout.readline())
                        except Exception:  # noqa: BLE001
                            result_box.append("")

                    t = threading.Thread(target=_reader, daemon=True)
                    t.start()
                    t.join(timeout=timeout)
                    if t.is_alive():
                        self._kill_locked()
                        return AutomationResult(
                            ok=False,
                            message="UI 自动化操作超时，请确认窗口已响应或手动完成本步骤。",
                        )
                    line = (result_box[0] if result_box else "").strip()
                    if not line:
                        self._kill_locked()
                        if attempt == 0:
                            continue
                        return AutomationResult(ok=False, message="UIA Worker 意外退出。")
                    data = json.loads(line)
                    return AutomationResult(
                        ok=bool(data.get("ok")),
                        message=str(data.get("message") or ""),
                        detail=str(data.get("detail") or ""),
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    self._kill_locked()
                    if attempt == 0:
                        continue
                    return AutomationResult(ok=False, message=f"UIA Worker 调用失败：{exc}")
            return AutomationResult(ok=False, message="UIA Worker 不可用。")

    def _kill_locked(self) -> None:
        if self._proc is None:
            return
        try:
            self._proc.terminate()
            self._proc.wait(timeout=1.5)
        except Exception:  # noqa: BLE001
            try:
                self._proc.kill()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._proc.stdin is not None:
                try:
                    self._proc.stdin.write('{"op":"quit"}\n')
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=1.5)
                except Exception:  # noqa: BLE001
                    pass
            self._kill_locked()


_WORKER = _UiaWorker()
atexit.register(_WORKER.close)


def shutdown_uia_worker() -> None:
    """主动关闭常驻 PowerShell UIA Worker 进程。"""
    _WORKER.close()


def _build_uia_preamble(pid: int | None, enable_dpi_aware: bool = False) -> str:
    pid_filter = (
        f"$targetPid = {int(pid)}"
        if pid is not None and pid > 0
        else "$targetPid = 0"
    )
    dpi_block = ""
    if enable_dpi_aware:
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
        if ($el.Current.IsOffscreen) {{ continue }}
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
    target = normalize_win_path(save_path)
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


def locate_control_rect(
    name_pattern: str,
    pid: int | None = None,
    timeout: float = 10.0,
    union_all: bool = False,
    *,
    exact_names: Sequence[str] | None = None,
    control_types: Sequence[str] | None = None,
    prefer_window_pattern: str = "",
) -> tuple[ControlRect | None, str]:
    """通过常驻 UIA Worker 在 HiView ScalerTool 窗口（含弹窗）中定位目标控件矩形。"""
    payload = {
        "op": "locate",
        "pattern": name_pattern,
        "pid": int(pid) if pid else 0,
        "union_all": bool(union_all),
        "exact_names": list(exact_names) if exact_names else [],
        "control_types": list(control_types) if control_types else [],
        "prefer_window_pattern": str(prefer_window_pattern or ""),
    }
    res = _WORKER.request(payload, timeout=timeout)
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
