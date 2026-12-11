#Requires -Version 5.1
# Run after installing requirements.txt in .venv with a 64-bit Windows Python.
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$previousCache = $env:PYINSTALLER_CONFIG_DIR

Push-Location $PSScriptRoot
try {
    if (!(Test-Path -LiteralPath $python)) {
        throw 'Create .venv and install requirements.txt before building.'
    }
    $version = & $python -c "from port22.updates import VERSION; print(VERSION)"
    if ($LASTEXITCODE -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid release version.' }
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot 'build\cache'
    $nsis = '.tools\nsis-3.12\makensis.exe'
    if (!(Test-Path -LiteralPath $nsis)) {
        New-Item -ItemType Directory -Path .tools -Force | Out-Null
        $archive = '.tools\nsis-3.12.zip'
        if (!(Test-Path -LiteralPath $archive)) {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://distfiles.macports.org/nsis/nsis-3.12.zip' -OutFile $archive
        }
        if ((Get-FileHash -LiteralPath $archive).Hash -ne '56581F90DB321581C5381193D796FFFCF2D24B2F8FED2160A6C6A3BAA67F2C4F') {
            throw 'NSIS 3.12 archive failed integrity check.'
        }
        Expand-Archive -LiteralPath $archive -DestinationPath .tools -Force
    }

    & $python packaging\freeze.py $version
    if ($LASTEXITCODE) { throw 'Building the portable application failed.' }

    & $nsis /V2 "/DVERSION=$version" packaging\installer.nsi
    if ($LASTEXITCODE) { throw 'Building the installer failed.' }

    $prefix = "PORT22-$version-windows-x64"
    $hashes = foreach ($name in "$prefix-setup.exe", "$prefix-portable.zip") {
        $hash = Get-FileHash -LiteralPath "dist\$name" -Algorithm SHA256
        "$($hash.Hash.ToLowerInvariant())  $name"
    }
    Set-Content -LiteralPath 'dist\SHA256SUMS.txt' -Value $hashes -Encoding ASCII
    $hashes
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousCache
    Pop-Location
}
