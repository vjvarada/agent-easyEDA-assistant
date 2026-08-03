# Capture the EasyEDA Pro window (PrintWindow + PW_RENDERFULLCONTENT, works for
# background windows) and crop to a client-area rect given in physical pixels.
# Usage: capture-window.ps1 -Out out.png [-CropX n -CropY n -CropW n -CropH n] [-TitleMatch "JLCEDA Pro"]
param(
    [string]$Out = "",
    [int]$CropX = -1, [int]$CropY = -1, [int]$CropW = -1, [int]$CropH = -1,
    [string]$TitleMatch = "JLCEDA Pro",
    [switch]$RestoreOnly,
    [switch]$MinimizeAfter
)

Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32Cap {
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hwnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr hwnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hwnd, ref POINT point);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hwnd, int cmd);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
}
"@

[Win32Cap]::SetProcessDPIAware() | Out-Null

$proc = Get-Process | Where-Object { $_.MainWindowTitle -like "*$TitleMatch*" } | Select-Object -First 1
if (-not $proc) { Write-Error "No window matching '$TitleMatch'"; exit 1 }
$hwnd = $proc.MainWindowHandle

# A minimized window captures as a 200x40 iconic stub and its WebGL canvas
# never paints. -RestoreOnly restores it without activating (keeps the user's
# focus) so the caller can trigger a redraw before capturing.
if ($RestoreOnly) {
    $wasMinimized = [Win32Cap]::IsIconic($hwnd)
    if ($wasMinimized) {
        [Win32Cap]::ShowWindow($hwnd, 4) | Out-Null   # SW_SHOWNOACTIVATE
        Start-Sleep -Milliseconds 600
    }
    Write-Output "wasMinimized=$([int]$wasMinimized)"
    exit 0
}

if (-not $Out) { Write-Error "-Out is required for capture"; exit 1 }
if ([Win32Cap]::IsIconic($hwnd)) {
    [Win32Cap]::ShowWindow($hwnd, 4) | Out-Null
    Start-Sleep -Milliseconds 900
}

$winRect = New-Object Win32Cap+RECT
[Win32Cap]::GetWindowRect($hwnd, [ref]$winRect) | Out-Null
$width = $winRect.Right - $winRect.Left
$height = $winRect.Bottom - $winRect.Top
if ($width -le 0 -or $height -le 0) { Write-Error "Window has zero size (minimized?)"; exit 1 }

$bmp = New-Object System.Drawing.Bitmap($width, $height)
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $gfx.GetHdc()
# 2 = PW_RENDERFULLCONTENT (undocumented flag 0x2, captures DWM/GPU content)
$ok = [Win32Cap]::PrintWindow($hwnd, $hdc, 2)
$gfx.ReleaseHdc($hdc)
$gfx.Dispose()
if (-not $ok) { $bmp.Dispose(); Write-Error "PrintWindow failed"; exit 1 }

if ($CropW -gt 0 -and $CropH -gt 0) {
    # Crop rect is relative to the client area; find the client origin offset
    # inside the captured window bitmap.
    $clientOrigin = New-Object Win32Cap+POINT
    [Win32Cap]::ClientToScreen($hwnd, [ref]$clientOrigin) | Out-Null
    $offX = $clientOrigin.X - $winRect.Left + $CropX
    $offY = $clientOrigin.Y - $winRect.Top + $CropY
    $w = [Math]::Min($CropW, $bmp.Width - $offX)
    $h = [Math]::Min($CropH, $bmp.Height - $offY)
    if ($w -gt 0 -and $h -gt 0) {
        $rect = New-Object System.Drawing.Rectangle($offX, $offY, $w, $h)
        $cropped = $bmp.Clone($rect, $bmp.PixelFormat)
        $bmp.Dispose()
        $bmp = $cropped
    }
}

$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()

if ($MinimizeAfter) {
    [Win32Cap]::ShowWindow($hwnd, 7) | Out-Null   # SW_SHOWMINNOACTIVE
}
Write-Output "saved $Out"
