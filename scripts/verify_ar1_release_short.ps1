#requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$Apk,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [Parameter(Mandatory)][string]$Device,
    [Parameter(Mandatory)][string]$Stager,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$Aapt = 'aapt',
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$pvDevice = @('-s',$Device)
$pvPackage = 'com.stt.mobile.ar1validation'
$pvApk = (Resolve-Path -LiteralPath $Apk).Path
$pvStager = (Resolve-Path -LiteralPath $Stager).Path
$pvStamp = [guid]::NewGuid().ToString('N')
$pvOut = [IO.Path]::GetFullPath($OutputDirectory)
$pvRemote = "/data/local/tmp/pv-apk-boundary-$pvStamp"

$pvBadging = & $Aapt dump badging $pvApk
if ($LASTEXITCODE -or -not ($pvBadging -match "^package: name='com\.stt\.mobile\.ar1validation'")) { throw 'APK is not the isolated test package' }
$pvFrozenDigest = (Get-FileHash -LiteralPath $pvApk -Algorithm SHA256).Hash.ToLowerInvariant()
if ($pvFrozenDigest -ne $ExpectedSha256) { throw 'APK does not match the frozen signed Release' }
$pvId = & adb @pvDevice shell 'getprop ro.product.device; getprop ro.soc.model'
if ($LASTEXITCODE -or ($pvId -join ' ') -ne 'onyx SM8735') { throw 'Unexpected test device' }
$pvExisting = & adb @pvDevice shell "pm list packages $pvPackage"
if ($LASTEXITCODE -or $pvExisting -contains "package:$pvPackage") { throw 'Cannot verify that the isolated package is unused' }
$pvListeners = & adb @pvDevice shell "su -c 'ss -ltn'"
if ($LASTEXITCODE -or -not $pvListeners -or $pvListeners -match ':27000(?:\s|$)') { throw 'Cannot verify that the test port is free' }
$pvKeyguard = (& adb @pvDevice shell "dumpsys window policy | grep 'showing='") -join "`n"
if (($pvKeyguard -notmatch 'showing=false') -or ($pvKeyguard -match 'showing=true')) { throw 'Device is locked' }
if (Test-Path -LiteralPath $pvOut) { throw 'Choose a fresh short-test receipt directory' }
New-Item -ItemType Directory -Path $pvOut | Out-Null
$pvAnchor = (& adb @pvDevice shell "date '+%m-%d %H:%M:%S'").Trim() + '.000'
$pvInstalled = $false
$pvStaged = $false
try {
    & adb @pvDevice shell "mkdir '$pvRemote'"
    if ($LASTEXITCODE) { throw 'Failed to create staging directory' }
    $pvStaged = $true
    & adb @pvDevice push $pvStager "$pvRemote/stage.sh"
    if ($LASTEXITCODE) { throw 'Failed to copy bundle stager' }
    & adb @pvDevice install -g $pvApk
    if ($LASTEXITCODE) { throw 'Failed to install test APK' }
    $pvInstalled = $true
    $pvDigest = $pvFrozenDigest
    $pvDevicePackage = (& adb @pvDevice shell "pm path $pvPackage" | Select-Object -First 1)
    if ($LASTEXITCODE -or $pvDevicePackage -notmatch '^package:(/data/app/.+/base.apk)$') { throw 'Could not identify installed APK' }
    $pvInstalledPath = $Matches[1]
    $pvDeviceDigest = (& adb @pvDevice shell "su -c 'sha256sum $pvInstalledPath'") -split '\s+' | Select-Object -First 1
    if ($LASTEXITCODE -or $pvDigest -ne $pvDeviceDigest) { throw 'Installed APK fingerprint mismatch' }
    [ordered]@{ host_apk = $pvApk; device_apk = $pvInstalledPath; sha256 = $pvDigest; device = $pvDevice[1] } |
        ConvertTo-Json | Set-Content -LiteralPath "$pvOut/artifact.json" -Encoding utf8
    Write-Output "$pvOut"
    & adb @pvDevice shell "pm grant $pvPackage android.permission.POST_NOTIFICATIONS"
    foreach ($pvVariant in '06','17') {
        & adb @pvDevice shell "su -c 'sh $pvRemote/stage.sh $pvVariant && touch /data/user/0/$pvPackage/files/ar1-$pvVariant/ar1-trace.txt && restorecon /data/user/0/$pvPackage/files/ar1-$pvVariant/ar1-trace.txt'"
        if ($LASTEXITCODE) { throw "Staging failed for $pvVariant" }
    }
    $pvKeyguard = (& adb @pvDevice shell "dumpsys window policy | grep 'showing='") -join [Environment]::NewLine
    if ($pvKeyguard -notmatch 'showing=false' -or $pvKeyguard -match 'showing=true') { throw 'Phone locked during staging' }
    & adb @pvDevice shell "am start -W -n $pvPackage/com.stt.mobile.MainActivity --ez keepScreenOnForValidation true"
    if ($LASTEXITCODE) { throw 'Failed to launch the isolated Activity' }
    for ($pvTry=0; $pvTry -lt 12; $pvTry++) {
        $pvHold = (& adb @pvDevice shell 'dumpsys window | grep mHoldScreenWindow') -join [Environment]::NewLine
        if ($pvHold -match [regex]::Escape($pvPackage)) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($pvHold -notmatch [regex]::Escape($pvPackage)) { throw 'Validation Activity is not holding the screen' }
    $pvCaseArgs = @('--run', '--switch-to', 'ar1-17', '--visible', '--cancel')
    $pvCaseArgs += @('--wire-cancel', '--device', $Device)
    & $Python -X utf8 -u (Join-Path $PSScriptRoot 'verify_ar1_release_short.py') @pvCaseArgs |
        Tee-Object "$pvOut/receipts.json"
    if ($LASTEXITCODE) { throw 'One or more APK lifecycle checks failed' }
} finally {
    $pvUninstallFailed = $false
    if ($pvInstalled) {
        $pvProc = (& adb @pvDevice shell "pidof $pvPackage") -join ''
        if ($pvProc -match '^\d+$') {
            & adb @pvDevice shell "logcat -d -T '$pvAnchor' --pid=$pvProc" |
                Set-Content "$pvOut/app.log" -Encoding utf8
        }
        & adb @pvDevice shell "am force-stop $pvPackage"
        & adb @pvDevice uninstall $pvPackage
        $pvUninstallFailed = $LASTEXITCODE -ne 0
    }
    if ($pvStaged) {
        & adb @pvDevice shell "rm -f '$pvRemote/stage.sh' && rmdir '$pvRemote'"
        if ($LASTEXITCODE) { throw 'Test staging cleanup failed' }
    }
    if ($pvUninstallFailed) { throw 'Test APK uninstall failed' }
}
