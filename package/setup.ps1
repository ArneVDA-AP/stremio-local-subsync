# Installs or updates SubSync. It gets Python and the packages into this folder, then starts SubSync. Nothing outside this
# folder changes, except one shortcut in your Startup folder. When SubSync is already installed in another folder, that
# folder is updated and this one can be deleted. The parameters are for tests.
param([string]$Startup = [Environment]::GetFolderPath('Startup'), [int]$Port = 11490)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
if ($root -match '[\[\]]') { throw "Rename or move this folder: its path must not have [ or ] in it. $root" }
$link = Join-Path $Startup 'SubSync.lnk'
$old = if (Test-Path $link) { (New-Object -ComObject WScript.Shell).CreateShortcut($link).WorkingDirectory }
function Get-Version($folder) { [version][regex]::Match((Get-Content (Join-Path $folder 'pyproject.toml') -Raw), '(?m)^version = "(.+?)"').Groups[1].Value }
if ($old -and (Test-Path (Join-Path $old 'subsync\server.py'))) {
    $elsewhere = $old.TrimEnd('\') -ne $root.TrimEnd('\')
    if ($elsewhere -and (Test-Path (Join-Path $old '.git'))) {
        throw "SubSync runs from a source folder, $old. Update that one with git, or run its uninstall.ps1 first."
    }
    if ($elsewhere -and (Get-Version $old) -gt (Get-Version $root)) {
        throw "The installed SubSync in $old is newer ($(Get-Version $old)) than this one ($(Get-Version $root))."
    }
    & (Join-Path $root 'stop.ps1') -Folder $old  # the old version holds files and the port
    if ($elsewhere) {
        Write-Host "Update the SubSync in $old"
        foreach ($item in 'subsync', 'install.ps1', 'uninstall.ps1', 'stop.ps1', 'setup.ps1', 'setup.cmd', 'uninstall.cmd',
                 'pyproject.toml', 'uv.lock', 'README.md', 'LICENSE', 'START HERE.txt') { Copy-Item (Join-Path $root $item) $old -Recurse -Force }
        $root = $old
    }
}
$tools = Join-Path $root 'tools'
$uv = Join-Path $tools 'uv.exe'
$env:UV_CACHE_DIR = Join-Path $tools 'cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $tools 'python'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_LINK_MODE = 'copy'

if (-not (Test-Path $uv)) {
    Write-Host '1/3 Download uv (it installs Python packages)...'
    New-Item -ItemType Directory -Force $tools | Out-Null
    $zip = Join-Path $tools 'uv.zip'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' -OutFile $zip -UseBasicParsing
    Expand-Archive $zip $tools -Force
    Remove-Item $zip
}
Write-Host '2/3 Download Python and the packages. This can take a few minutes...'
Push-Location $root
try {
    # uv writes its progress to stderr, which Windows PowerShell would treat as an error
    $ErrorActionPreference = 'Continue'
    & $uv sync --frozen --no-dev --python 3.12
    if ($LASTEXITCODE -ne 0) { throw 'The download of the packages failed. Check the internet connection and start setup again.' }
    & (Join-Path $root '.venv\Scripts\python.exe') -m subsync.selfcheck
    if ($LASTEXITCODE -ne 0) { throw 'The check failed, see the line above.' }
} finally { Pop-Location; $ErrorActionPreference = 'Stop' }
if (Test-Path $env:UV_CACHE_DIR) { Remove-Item $env:UV_CACHE_DIR -Recurse -Force }
New-Item -ItemType Directory -Force (Join-Path $root 'my-subs') | Out-Null
Write-Host '3/3 Start SubSync...'
& (Join-Path $root 'install.ps1') -Startup $Startup -Port $Port
