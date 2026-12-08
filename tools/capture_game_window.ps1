param(
    [Parameter(Mandatory = $true)] [string] $OutputDirectory,
    [ValidateRange(1, 3600)] [int] $DurationSeconds = 60,
    [ValidateRange(0.2, 60)] [double] $IntervalSeconds = 1,
    [string] $ProcessName = 'bb-probe',
    [ValidateSet('primary', 'acer')] [string] $Display = 'primary',
    [ValidateRange(0, 300)] [int] $WaitForWindowSeconds = 0
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class GameWindowCapture {
    [StructLayout(LayoutKind.Sequential)] public struct Rect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct Point { public int X, Y; }
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hwnd, ref Point point);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll", SetLastError=true)] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);
}
'@

$matches = @([System.Windows.Forms.Screen]::AllScreens | Where-Object {
    if ($Display -eq 'primary') { $_.Primary }
    else { -not $_.Primary -and $_.Bounds.Width -eq 1366 -and $_.Bounds.Height -eq 768 }
})
if ($matches.Count -ne 1) {
    throw "Expected one $Display display; found $($matches.Count). No other display was captured."
}
$screen = $matches[0]
$bounds = $screen.Bounds
$gameProcess = $null
$gameWindow = [IntPtr]::Zero
$clientWidth = 0
$clientHeight = 0
$origin = New-Object GameWindowCapture+Point
$waitClock = [System.Diagnostics.Stopwatch]::StartNew()
do {
    $gameProcesses = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Where-Object {
        $_.MainWindowHandle -ne [IntPtr]::Zero -and [GameWindowCapture]::IsWindowVisible($_.MainWindowHandle)
    })
    if ($gameProcesses.Count -eq 1) {
        $candidate = $gameProcesses[0]
        $candidateWindow = $candidate.MainWindowHandle
        $client = New-Object GameWindowCapture+Rect
        $candidateOrigin = New-Object GameWindowCapture+Point
        if ([GameWindowCapture]::GetClientRect($candidateWindow, [ref]$client) -and
            [GameWindowCapture]::ClientToScreen($candidateWindow, [ref]$candidateOrigin)) {
            $candidateWidth = $client.Right - $client.Left
            $candidateHeight = $client.Bottom - $client.Top
            $insideDisplay = $candidateWidth -gt 0 -and $candidateHeight -gt 0 -and
                $candidateOrigin.X -ge $bounds.X -and $candidateOrigin.Y -ge $bounds.Y -and
                $candidateOrigin.X + $candidateWidth -le $bounds.Right -and
                $candidateOrigin.Y + $candidateHeight -le $bounds.Bottom
            if (-not $insideDisplay) { throw "The game client is not fully inside the $Display display. No screenshot was captured." }
            if (-not [GameWindowCapture]::IsIconic($candidateWindow)) {
                $gameProcess = $candidate
                $gameWindow = $candidateWindow
                $clientWidth = $candidateWidth
                $clientHeight = $candidateHeight
                $origin.X = $candidateOrigin.X
                $origin.Y = $candidateOrigin.Y
                break
            }
        }
    } elseif ($gameProcesses.Count -gt 1) {
        throw "Expected one visible $ProcessName game window; found $($gameProcesses.Count). No desktop screenshot was captured."
    }
    if ($waitClock.Elapsed.TotalSeconds -ge $WaitForWindowSeconds) {
        throw "No foreground game window appeared fully inside the $Display display within $WaitForWindowSeconds seconds. No desktop screenshot was captured."
    }
    Start-Sleep -Milliseconds 250
} while ($true)
$waitClock.Stop()
$out = [System.IO.Path]::GetFullPath($OutputDirectory)
[System.IO.Directory]::CreateDirectory($out) | Out-Null
$indexPath = Join-Path $out 'frames.csv'
$writer = [System.IO.StreamWriter]::new($indexPath, $false, [System.Text.Encoding]::UTF8)
$writer.WriteLine('sequence,elapsed_seconds,display,x,y,width,height,capture_method,file')
$clock = [System.Diagnostics.Stopwatch]::StartNew()
$nextCaptureSeconds = 0.0
$sequence = 0

try {
    while ($clock.Elapsed.TotalSeconds -le $DurationSeconds) {
        while (($remaining = $nextCaptureSeconds - $clock.Elapsed.TotalSeconds) -gt 0) {
            Start-Sleep -Milliseconds ([int][Math]::Ceiling([Math]::Min(250, $remaining * 1000)))
        }
        $gameProcesses = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Where-Object {
            $_.Id -eq $gameProcess.Id -and $_.MainWindowHandle -eq $gameWindow -and
            [GameWindowCapture]::IsWindowVisible($_.MainWindowHandle)
        })
        if ($gameProcesses.Count -ne 1 -or [GameWindowCapture]::IsIconic($gameWindow)) {
            throw 'The game window is hidden or minimized. Capture stopped without reading the desktop.'
        }
        $bitmap = [System.Drawing.Bitmap]::new($clientWidth, $clientHeight)
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $captureMethod = 'PrintWindow'
        try {
            $hdc = $graphics.GetHdc()
            try { $printed = [GameWindowCapture]::PrintWindow($gameWindow, $hdc, 3) }
            finally { $graphics.ReleaseHdc($hdc) }
            if (-not $printed) {
                if ([GameWindowCapture]::GetForegroundWindow() -ne $gameWindow) {
                    throw 'PrintWindow failed while the game was in the background. Capture stopped without reading the desktop.'
                }
                $graphics.CopyFromScreen($origin.X, $origin.Y, 0, 0, $bitmap.Size)
                $captureMethod = 'foreground-screen-fallback'
            }
            $name = 'frame_{0:D5}.png' -f $sequence
            $file = Join-Path $out $name
            $bitmap.Save($file, [System.Drawing.Imaging.ImageFormat]::Png)
            $row = [string]::Format([System.Globalization.CultureInfo]::InvariantCulture,
                '"{0}",{1:F3},"{2}",{3},{4},{5},{6},"{7}","{8}"', $sequence, $clock.Elapsed.TotalSeconds,
                $screen.DeviceName, $origin.X, $origin.Y, $clientWidth, $clientHeight, $captureMethod, $name)
            $writer.WriteLine($row)
            $writer.Flush()
            $sequence++
        }
        finally {
            $graphics.Dispose()
            $bitmap.Dispose()
        }
        $nextCaptureSeconds += $IntervalSeconds
    }
}
finally {
    $clock.Stop()
    $writer.Dispose()
}

Write-Output "Captured $sequence foreground $ProcessName client frames from $Display display to $out ($($clientWidth)x$($clientHeight) at $($origin.X),$($origin.Y))."
