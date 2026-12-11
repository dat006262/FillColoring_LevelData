param(
    [ValidateSet('Auto', 'Browser', 'LastError', 'Window', 'Full', 'AllMonitors')]
    [string]$Mode = 'Auto',
    [string]$StudioServer = 'http://127.0.0.1:8765',
    [int]$TimeoutSeconds = 12,
    [string]$ProcessName = 'chrome',
    [string]$WindowTitle = '',
    [int]$MonitorIndex = 0,
    [int]$MaxDimension = 1920,
    [string]$OutputPath = '',
    [switch]$ListWindows
)

$ErrorActionPreference = 'Stop'

if (-not $OutputPath -and -not $ListWindows) {
    $ts = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $OutputPath = Join-Path $env:TEMP "screen_scan_$ts.png"
}
if ($OutputPath) {
    $outDir = Split-Path -Parent $OutputPath
    if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    }
}

function Save-BridgeScreenshot([string]$b64, [string]$destPath, [string]$captureType, [string]$pageUrl, [string]$title, [string]$errText = '') {
    $bytes = [System.Convert]::FromBase64String($b64)
    [System.IO.File]::WriteAllBytes($destPath, $bytes)
    $resolvedDir = (Resolve-Path -LiteralPath (Split-Path -Parent $destPath)).Path
    return [PSCustomObject]@{
        ok          = $true
        captureType = $captureType
        path        = Join-Path $resolvedDir (Split-Path -Leaf $destPath)
        bytes       = $bytes.Length
        pageUrl     = $pageUrl
        windowTitle = $title
        error       = $errText
        capturedAt  = (Get-Date -Format 'o')
    }
}

# 1. Chrome Extension Bridge Capture (works inside non-interactive agent shells and across Virtual Desktops)
if (-not $ListWindows -and $Mode -in @('Auto', 'Browser', 'LastError')) {
    try {
        if ($Mode -eq 'LastError') {
            $snap = Invoke-RestMethod -Uri "$StudioServer/api/browser/last-screenshot" -Method Get -TimeoutSec 5
            if ($snap -and $snap.screenshot) {
                (Save-BridgeScreenshot -b64 $snap.screenshot -destPath $OutputPath -captureType 'BrowserLastError' -pageUrl $snap.page_url -title $snap.title -errText $snap.error) | ConvertTo-Json -Compress
                exit 0
            }
        } else {
            $page = Invoke-WebRequest -Uri "$StudioServer/" -UseBasicParsing -TimeoutSec 5
            $m = [regex]::Match($page.Content, 'name="app-token" content="([^"]+)"')
            if ($m.Success) {
                $headers = @{ 'X-App-Token' = $m.Groups[1].Value }
                $body = (@{ timeout = $TimeoutSeconds } | ConvertTo-Json -Compress)
                try {
                    $snap = Invoke-RestMethod -Uri "$StudioServer/api/browser/capture" -Method Post -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec ($TimeoutSeconds + 5)
                    if ($snap -and $snap.screenshot) {
                        (Save-BridgeScreenshot -b64 $snap.screenshot -destPath $OutputPath -captureType 'BrowserLiveTab' -pageUrl $snap.page_url -title $snap.title) | ConvertTo-Json -Compress
                        exit 0
                    }
                } catch {
                    # Fallback to most recent error screenshot stored on server if live capture isn't supported/reloaded yet
                    $last = Invoke-RestMethod -Uri "$StudioServer/api/browser/last-screenshot" -Method Get -TimeoutSec 4 -ErrorAction SilentlyContinue
                    if ($last -and $last.screenshot) {
                        (Save-BridgeScreenshot -b64 $last.screenshot -destPath $OutputPath -captureType 'BrowserLastErrorFallback' -pageUrl $last.page_url -title $last.title -errText $last.error) | ConvertTo-Json -Compress
                        exit 0
                    }
                    if ($Mode -eq 'Browser') { throw }
                }
            }
        }
    } catch {
        if ($Mode -in @('Browser', 'LastError')) {
            throw "Không chụp được tab Chrome qua FillColoring Bridge: $($_.Exception.Message)"
        }
    }
}

# 2. Interactive Windows Desktop / Window Capture Fallback (DPI-aware Win32 PrintWindow + CopyFromScreen)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

if (-not ('ScreenScannerWin32' -as [type])) {
    Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;

public static class ScreenScannerWin32 {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
}
"@
}

[void][ScreenScannerWin32]::SetProcessDPIAware()

$windows = New-Object System.Collections.Generic.List[object]
$cb = [ScreenScannerWin32+EnumWindowsProc]{
    param([IntPtr]$hWnd, [IntPtr]$lParam)
    if (-not [ScreenScannerWin32]::IsWindowVisible($hWnd)) { return $true }
    $len = [ScreenScannerWin32]::GetWindowTextLength($hWnd)
    if ($len -le 0) { return $true }
    $sb = New-Object System.Text.StringBuilder ($len + 1)
    [void][ScreenScannerWin32]::GetWindowText($hWnd, $sb, $sb.Capacity)
    $title = $sb.ToString().Trim()
    if (-not $title) { return $true }
    $rect = New-Object ScreenScannerWin32+RECT
    if (-not [ScreenScannerWin32]::GetWindowRect($hWnd, [ref]$rect)) { return $true }
    $w = $rect.Right - $rect.Left; $h = $rect.Bottom - $rect.Top
    if ($w -lt 120 -or $h -lt 80) { return $true }
    $pidOut = [uint32]0
    [void][ScreenScannerWin32]::GetWindowThreadProcessId($hWnd, [ref]$pidOut)
    $pName = ''
    try { $pName = (Get-Process -Id ([int]$pidOut) -ErrorAction Stop).ProcessName } catch {}
    $windows.Add([PSCustomObject]@{
        Handle = $hWnd.ToInt64(); ProcessId = [int]$pidOut; ProcessName = $pName;
        Title = $title; Minimized = [ScreenScannerWin32]::IsIconic($hWnd);
        Left = $rect.Left; Top = $rect.Top; Width = $w; Height = $h
    })
    return $true
}
[void][ScreenScannerWin32]::EnumWindows($cb, [IntPtr]::Zero)

if ($ListWindows) {
    $windows | ConvertTo-Json -Depth 4
    exit 0
}

if ($windows.Count -eq 0) {
    throw "Shell hiện tại chạy trong phiên không có GUI desktop trực tiếp và tiện ích Chrome chưa Reload lên bản 1.2.28 (screen-scan-v1). Hãy bấm Reload tiện ích FillColoring Browser Bridge một lần tại chrome://extensions để chụp trực tiếp mọi tab qua Chrome Bridge."
}

$target = $windows | Where-Object { -not $_.Minimized -and ($ProcessName -eq '' -or $_.ProcessName -match $ProcessName) -and ($WindowTitle -eq '' -or $_.Title -match $WindowTitle) } | Select-Object -First 1
if ($target -and $Mode -in @('Auto', 'Window')) {
    $bmp = New-Object System.Drawing.Bitmap($target.Width, $target.Height)
    try {
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $hdc = $g.GetHdc()
        try { [void][ScreenScannerWin32]::PrintWindow([IntPtr]::new($target.Handle), $hdc, 2) } finally { $g.ReleaseHdc($hdc) }
        $g.Dispose()
        $bmp.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally { $bmp.Dispose() }
    [PSCustomObject]@{ ok = $true; captureType = 'Win32PrintWindow'; path = $OutputPath; windowTitle = $target.Title; width = $target.Width; height = $target.Height } | ConvertTo-Json -Compress
    exit 0
}

$bounds = if ($Mode -eq 'AllMonitors') {
    $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
    New-Object System.Drawing.Rectangle($vs.Left, $vs.Top, $vs.Width, $vs.Height)
} else {
    $screens = [System.Windows.Forms.Screen]::AllScreens
    $idx = [Math]::Max(0, [Math]::Min($MonitorIndex, $screens.Length - 1))
    $screens[$idx].Bounds
}
$screenBmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
try {
    $g = [System.Drawing.Graphics]::FromImage($screenBmp)
    try { $g.CopyFromScreen($bounds.Left, $bounds.Top, 0, 0, $bounds.Size) } finally { $g.Dispose() }
    $screenBmp.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)
} finally { $screenBmp.Dispose() }
[PSCustomObject]@{ ok = $true; captureType = 'Win32Desktop'; path = $OutputPath; width = $bounds.Width; height = $bounds.Height } | ConvertTo-Json -Compress
