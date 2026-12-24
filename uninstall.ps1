# Stops SubSync and removes its Startup shortcut. Remove the addon itself in Stremio, under Addons.
param([string]$Startup = [Environment]::GetFolderPath('Startup'))  # another value is for tests
$ErrorActionPreference = 'Stop'
$link = Join-Path $Startup 'SubSync.lnk'
$folder = $PSScriptRoot
if (Test-Path $link) {
    $folder = (New-Object -ComObject WScript.Shell).CreateShortcut($link).WorkingDirectory
    Remove-Item $link
}
& (Join-Path $PSScriptRoot 'stop.ps1') -Folder $folder
Write-Host "SubSync is stopped and will not start again. You can delete the folder $folder"
