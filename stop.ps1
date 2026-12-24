# Stops the SubSync that was started from one folder, and nothing else.
param([string]$Folder = $PSScriptRoot)
$inside = $Folder.TrimEnd('\') + '\.venv\'
function Find-SubSync {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object {
        $_.CommandLine -like '*subsync.server*' -and "$($_.ExecutablePath)".StartsWith($inside, 'OrdinalIgnoreCase') }
}
# /T also stops the Python that it started
Find-SubSync | ForEach-Object { cmd /c "taskkill /PID $($_.ProcessId) /T /F >nul 2>&1" }
for ($i = 0; $i -lt 20 -and (Find-SubSync); $i++) { Start-Sleep -Milliseconds 250 }
if (Find-SubSync) { throw "SubSync in $Folder could not be stopped." }
