# Prints the Windows media sessions (the ones in the volume-key media flyout)
# as one JSON line every 300 ms. Read-only; started by lyrics_hud.py.
# Cover art is sent once per song as a square PNG (base64) in the "art" field.
param([int]$ArtSize = 96)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Wait-Op($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $task.Wait() | Out-Null; $task.Result
}
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IInputStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$mgrType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
$propsType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]
$streamType = [Windows.Storage.Streams.IRandomAccessStreamWithContentType]
$asStream = [System.IO.WindowsRuntimeStreamExtensions].GetMethod('AsStreamForRead', [Type[]]@([Windows.Storage.Streams.IInputStream]))
$mgr = Wait-Op ($mgrType::RequestAsync()) $mgrType

function Read-Thumb($thumb) {
    # thumbnail stream -> raw image bytes
    $winStream = Wait-Op ($thumb.OpenReadAsync()) $streamType
    $raw = New-Object System.IO.MemoryStream
    $asStream.Invoke($null, @($winStream)).CopyTo($raw)
    , $raw.ToArray()
}

function Convert-Art([byte[]]$bytes) {
    # raw image bytes -> centre-cropped square PNG of $ArtSize px, base64
    $img = [System.Drawing.Image]::FromStream((New-Object System.IO.MemoryStream (, $bytes)))
    try {
        $side = [Math]::Min($img.Width, $img.Height)
        $src = New-Object System.Drawing.Rectangle ([int](($img.Width - $side) / 2)), ([int](($img.Height - $side) / 2)), $side, $side
        $bmp = New-Object System.Drawing.Bitmap $ArtSize, $ArtSize
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $g.DrawImage($img, (New-Object System.Drawing.Rectangle 0, 0, $ArtSize, $ArtSize), $src, [System.Drawing.GraphicsUnit]::Pixel)
        $g.Dispose()
        $out = New-Object System.IO.MemoryStream
        $bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
        [Convert]::ToBase64String($out.ToArray())
    } finally { $img.Dispose() }
}

# Windows often updates the title first and the cover a moment later, so a cover
# is (re)sent whenever the song OR the cover image itself changes, per app.
$md5 = [System.Security.Cryptography.MD5]::Create()
$lastThumb = @{}  # app id -> hash of the last cover bytes
$lastKey = @{}    # app id -> last "title`nartist"
while ($true) {
    $out = @()
    foreach ($s in $mgr.GetSessions()) {
        try {
            $mp = Wait-Op ($s.TryGetMediaPropertiesAsync()) $propsType
            $tl = $s.GetTimelineProperties()
            $pb = $s.GetPlaybackInfo()
            $item = [ordered]@{
                app     = $s.SourceAppUserModelId
                title   = $mp.Title
                artist  = $mp.Artist
                album   = $mp.AlbumTitle
                status  = [string]$pb.PlaybackStatus
                pos     = $tl.Position.TotalSeconds
                end     = $tl.EndTime.TotalSeconds
                updated = $tl.LastUpdatedTime.ToUnixTimeMilliseconds() / 1000.0
            }
            $app = [string]$s.SourceAppUserModelId
            $key = "$($mp.Title)`n$($mp.Artist)"
            $bytes = $null
            if ($mp.Thumbnail) { try { $bytes = Read-Thumb $mp.Thumbnail } catch { } }
            $hash = if ($bytes) { [BitConverter]::ToString($md5.ComputeHash($bytes)) } else { '' }
            if ($bytes -and ($hash -ne $lastThumb[$app] -or $key -ne $lastKey[$app])) {
                try { $item.art = Convert-Art $bytes; $item.artSize = $ArtSize } catch { }
            }
            $lastThumb[$app] = $hash
            $lastKey[$app] = $key
            $out += $item
        } catch { }
    }
    try {
        [Console]::Out.WriteLine((ConvertTo-Json -InputObject @($out) -Compress -Depth 3))
        [Console]::Out.Flush()
    } catch { exit }  # parent closed the pipe
    Start-Sleep -Milliseconds 300
}
