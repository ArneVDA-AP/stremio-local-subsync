# Stops SubSync and removes its Startup shortcut. Remove the addon itself in Stremio, under Addons.
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'SubSync.lnk'
if (Test-Path $link) { Remove-Item $link }
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*subsync.server*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host 'SubSync is stopped and will not start again.'
