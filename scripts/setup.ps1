$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$existing = Join-Path $root '.venv\Scripts\python.exe'
$pythonCheck = "import sys,platform;sys.exit(not (sys.version_info[:2]==(3,12) and platform.machine().lower() in ('amd64','x86_64') and sys.maxsize>2**32))"
$options = $args

if (Test-Path -LiteralPath $existing -PathType Leaf) {
    $python = $existing
} else {
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $python = $null
    if ($launcher) {
        try {
            $candidate = & $launcher.Source -3.12-64 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0) { $python = $candidate }
        } catch {
            # Some Windows PowerShell versions throw for a missing Python requested through py.
        }
    }
    if (-not $python) {
        $uv = (Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (-not $uv) {
            $bin = Join-Path $env:LOCALAPPDATA 'wow-audio-fishing\uv'
            $uv = Join-Path $bin 'uv.exe'
            if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
                $scratch = Join-Path ([IO.Path]::GetTempPath()) ("wow-fishing-uv-" + [guid]::NewGuid())
                New-Item -ItemType Directory -Path $scratch | Out-Null
                try {
                    $zip = Join-Path $scratch 'uv.zip'
                    Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' -OutFile $zip
                    Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $scratch 'release')
                    $binary = @(Get-ChildItem -LiteralPath (Join-Path $scratch 'release') -Recurse -Filter 'uv.exe' -File)
                    if ($binary.Count -ne 1) { throw 'Could not locate uv.exe in the official archive.' }
                    New-Item -ItemType Directory -Path $bin -Force | Out-Null
                    Copy-Item -LiteralPath $binary[0].FullName -Destination $uv
                } finally {
                    Remove-Item -LiteralPath $scratch -Recurse -Force
                }
            }
        }
        & $uv python install 'cpython-3.12-windows-x86_64-none'
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $python = & $uv python find --managed-python 'cpython-3.12-windows-x86_64-none'
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}

& $python -B -c $pythonCheck
if ($LASTEXITCODE -ne 0) { throw 'Need a working x64 Python 3.12. Existing .venv was left intact.' }
& $python -B (Join-Path $PSScriptRoot 'install.py') @options
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if (($env:Path -split ';') -notcontains $root) { $env:Path += ';' + $root }
