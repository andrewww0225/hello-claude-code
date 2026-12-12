# Readings for Japanese lyrics, from the analyzer built into Windows (no packages,
# nothing is sent over the network). Started once per Japanese song by lyrics_hud.py.
# stdin: UTF-8, one lyric line per line. stdout: one line per input line, made of
# words joined by U+001E, each word being "<text>U+001F<reading in hiragana>".
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding $false
$null = [Windows.Globalization.JapanesePhoneticAnalyzer, Windows.Globalization, ContentType = WindowsRuntime]
$in = New-Object System.IO.StreamReader ([Console]::OpenStandardInput()), $utf8
$out = New-Object System.IO.StreamWriter ([Console]::OpenStandardOutput()), $utf8
while ($null -ne ($line = $in.ReadLine())) {
    $words = @()
    try {
        foreach ($w in [Windows.Globalization.JapanesePhoneticAnalyzer]::GetWords($line)) {
            $words += $w.DisplayText + [char]0x1F + $w.YomiText
        }
    } catch { $words = @() }  # this line just gets no readings
    $out.WriteLine($words -join [string][char]0x1E)
}
$out.Flush()
