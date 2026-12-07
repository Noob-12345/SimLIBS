$ErrorActionPreference = 'Stop'

# 编译 SimLIBS 位移平台 x86 桥接进程（.NET Framework 4.x，纯标准库，无 NuGet）
$root = Split-Path -Parent $PSScriptRoot        # Vue/
$srcDir = $PSScriptRoot                          # Vue/stage-bridge-9030/
$outDir = Join-Path $root 'backend\stage_bridge'
$out = Join-Path $outDir 'SimLIBS.StageBridge9030.exe'

$csc = 'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { throw "csc.exe not found: $csc" }

New-Item -ItemType Directory -Force -Path $outDir | Out-Null

& $csc /nologo /platform:x86 /target:exe /optimize+ /out:"$out" (Join-Path $srcDir 'Native9030.cs') (Join-Path $srcDir 'TurntableController.cs') (Join-Path $srcDir 'Program.cs')
if ($LASTEXITCODE -ne 0) { throw "csc failed with exit code $LASTEXITCODE" }

# PE 架构校验：PE Machine 必须为 0x014C（x86 32-bit）
$bytes = [IO.File]::ReadAllBytes($out)
if ($bytes.Length -lt 0x40) { throw 'PE file too short' }
$peOffset = [BitConverter]::ToInt32($bytes, 0x3C)
if ($peOffset -le 0 -or $peOffset + 6 -gt $bytes.Length) { throw 'invalid PE header offset' }
$machine = [BitConverter]::ToUInt16($bytes, $peOffset + 4)
if ($machine -ne 0x014C) { throw "PE Machine is 0x$($machine.ToString('X4')), expected x86 (0x014C)" }

Write-Output "BUILD OK: $out"
Write-Output "PE Machine = 0x$($machine.ToString('X4')) (x86 32-bit)"
Write-Output ("Size: " + (Get-Item $out).Length)