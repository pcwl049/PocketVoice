#requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$Apk,
    [Parameter(Mandatory)][string]$ExpectedSha256,
    [Parameter(Mandatory)][string]$Device,
    [Parameter(Mandatory)][string]$Stager,
    [Parameter(Mandatory)][string]$ModelManifest,
    [Parameter(Mandatory)][string]$CapacityFixture,
    [Parameter(Mandatory)][string]$Packet,
    [Parameter(Mandatory)][string]$FixtureReceipt,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$Aapt = 'aapt',
    [string]$Python = 'python',
    [switch]$PreflightOnly,
    [switch]$UseDefaultPolling,
    [int]$CpuHz,
    [string]$CpuFallbackModel
)

$ErrorActionPreference = 'Stop'
$shortPath = Join-Path $OutputDirectory 'short'
$soakPath = Join-Path $OutputDirectory 'soak'
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Choose a fresh acceptance output directory' }
$short = @{
    Apk = $Apk
    ExpectedSha256 = $ExpectedSha256
    Device = $Device
    Stager = $Stager
    ModelManifest = $ModelManifest
    CapacityFixture = $CapacityFixture
    OutputDirectory = $shortPath
    Aapt = $Aapt
    Python = $Python
}
$soak = Join-Path $PSScriptRoot 'verify_ar1_release_soak.py'
$fixtures = @('--packet', $Packet, '--fixture-receipt', $FixtureReceipt, '--stager', $Stager)
& $Python -B -X utf8 $soak @fixtures --fixture-preflight
if ($LASTEXITCODE) { throw 'Paired soak fixture preflight failed' }
$shortScript = Join-Path $PSScriptRoot 'verify_ar1_release_short.ps1'
if ($CpuFallbackModel) {
    $cpuPath = Join-Path $OutputDirectory 'cpu-fallback'
    $cpu = $short.Clone()
    $cpu.OutputDirectory = $cpuPath
    $cpu.CpuFallbackModel = $CpuFallbackModel
    & $shortScript @cpu -PreflightOnly
}
if ($PreflightOnly) {
    & $shortScript @short -PreflightOnly
    return
}

& $shortScript @short
$pollingArgs = @()
if ($UseDefaultPolling) { $pollingArgs += '--use-default-polling' }
& $Python -B -X utf8 -u $soak @fixtures @pollingArgs --apk $Apk --short-receipt $shortPath --device $Device --output $soakPath
if ($LASTEXITCODE) { throw 'APK foreground soak failed' }
$reportArgs = @($soakPath, $shortPath, '--require-current-evidence')
if ($PSBoundParameters.ContainsKey('CpuHz')) { $reportArgs += @('--cpu-hz', $CpuHz) }
if ($CpuFallbackModel) {
    & $shortScript @cpu
    $reportArgs += @('--cpu-receipt', $cpuPath)
}
& $Python -B -X utf8 (Join-Path $PSScriptRoot 'report_ar1_release_soak.py') @reportArgs |
    Tee-Object -FilePath (Join-Path $OutputDirectory 'report.json')
if ($LASTEXITCODE) { throw 'Could not verify the completed acceptance receipt' }
