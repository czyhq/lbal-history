# 在桌面创建一个带图标的快捷方式
$ErrorActionPreference = "Stop"

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $dir "lbal_stats.py"
$ico = Join-Path $dir "app.ico"

$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) {
    Write-Host "没找到 pythonw.exe，请先安装 Python 3 并加入 PATH" -ForegroundColor Red
    Read-Host "按回车退出"
    exit 1
}

$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "幸运房东历史记录.lnk"

$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnkPath)
$s.TargetPath = $pyw
$s.Arguments = '"' + $script + '"'
$s.WorkingDirectory = $dir
if (Test-Path $ico) { $s.IconLocation = $ico + ",0" }
$s.Description = "幸运房东历史记录"
$s.Save()

Write-Host "已创建快捷方式：$lnkPath" -ForegroundColor Green
Write-Host "（如果图标还是白的，按 F5 刷新桌面，或运行 ie4uinit.exe -show）"
Read-Host "按回车退出"
