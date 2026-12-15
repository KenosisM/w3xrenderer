$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Repo = Join-Path $Root 'MakeSKN'
$Bin = Join-Path $Root 'bin'

if (-not (Test-Path (Join-Path $Repo 'Program.cs'))) {
    Write-Host 'Cloning katzsmile/MakeSKN ...'
    # The machine-wide git proxy (127.0.0.1:1099) is dead on this box, and
    # schannel needs credentials in the sandbox. Use OpenSSL for this clone.
    git -c http.proxy= -c https.proxy= -c http.sslBackend=openssl clone `
        https://github.com/katzsmile/MakeSKN.git $Repo
    if ($LASTEXITCODE -ne 0) { throw 'git clone failed' }
}

New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { throw "csc.exe not found: $csc" }

$outFile = Join-Path $Bin 'MakeSKN.exe'
$srcFile = Join-Path $Repo 'Program.cs'
& $csc /nologo /target:exe "/out:$outFile" $srcFile
if ($LASTEXITCODE -ne 0) { throw 'compiling MakeSKN failed' }

Write-Host "MakeSKN.exe -> $(Join-Path $Bin 'MakeSKN.exe')"
