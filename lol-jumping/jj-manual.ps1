# 桌面捷徑用：手動同步一次並推上 GitHub，結果顯示在視窗裡，也寫進 jj.log
param([switch]$NoPause)
$log = Join-Path $PSScriptRoot 'jj.log'
$out = & (Join-Path $PSScriptRoot 'jj.ps1') -Push *>&1 | Out-String
$out.TrimEnd()
"$((Get-Date).ToString('yyyy-MM-dd HH:mm'))  手動執行 jj.ps1 -Push：`r`n$($out.TrimEnd())" | Out-File $log -Append -Encoding utf8
if (-not $NoPause) { ''; Read-Host '按 Enter 關閉' | Out-Null }
