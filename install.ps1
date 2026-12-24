# Starts SubSync now and at each sign-in. It adds one shortcut to your Startup folder and nothing else.
param([string]$Startup = [Environment]::GetFolderPath('Startup'), [int]$Port = 11490)  # other values are for tests
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $python)) { throw "Run 'uv sync' in $root first." }
$link = Join-Path $Startup 'SubSync.lnk'
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$shortcut.TargetPath = $python
$shortcut.Arguments = "-m subsync.server --port $Port"
$shortcut.WorkingDirectory = $root
$shortcut.Save()
Start-Process $link
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    try { $answer = Invoke-RestMethod "http://127.0.0.1:$Port/manifest.json" -TimeoutSec 2; Write-Host "SubSync $($answer.version) runs: http://127.0.0.1:$Port"; exit 0 } catch { }
}
throw "SubSync did not start. See $root\data\subsync.log"
