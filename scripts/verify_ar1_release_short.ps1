#requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$Apk,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [Parameter(Mandatory)][string]$Device,
    [Parameter(Mandatory, HelpMessage="Device staging script produced by prepare_ar1_release_stager.py")][string]$Stager,
    [Parameter(Mandatory)][string]$ModelManifest,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [Parameter(Mandatory)][string]$CapacityFixture,
    [string]$CpuFallbackModel,
    [string]$Aapt = 'aapt',
    [string]$Python = 'python',
    [switch]$PreflightOnly
)

function Assert-StagedModel($Lines, $Bundle, $Model, $Variant) {
    if ($Model.slots -ne 128 -or !$Model.bundle.Count -or !$Model.contexts.Count) {
        throw "Missing frozen 128-slot model $Variant"
    }
    $expected = $Model.bundle + $Model.contexts
    $marker = [Text.Encoding]::ASCII.GetBytes("$Variant-128`n")
    $expected['qwen3_ar1.txt'] = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($marker)).ToLowerInvariant()
    # Both staged 128-slot model sources use these same three tokenizer files.
    $expected['tokenizer/merges.txt'] = 'b8e04af9c950e393054010dcef499c3f005e803e9b2da1a09b96a26c33266eb1'
    $expected['tokenizer/tokenizer_config.json'] = '769752bbb765550a461b881cfb7e5c2604990ff580d93e479bab9040ac2d6a4e'
    $expected['tokenizer/vocab.json'] = 'ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910'
    $observed = [Collections.Generic.Dictionary[string,string]]::new([StringComparer]::Ordinal)
    foreach ($line in $Lines) {
        if ($line -cnotmatch ('^([a-f0-9]{64})  ' + [regex]::Escape("$Bundle/") + '(.+)$')) {
            throw "Invalid model $Variant inventory line"
        }
        $observed.Add($Matches[2], $Matches[1])
    }
    foreach ($entry in $expected.GetEnumerator()) {
        if ($observed[$entry.Key] -cne $entry.Value) { throw "Model $Variant differs at $($entry.Key)" }
    }
    if ($observed.Count -ne $expected.Count) { throw "Unexpected files in model $Variant" }
}

$ErrorActionPreference = 'Stop'
$pvDevice = @('-s',$Device)
$pvPackage = 'com.stt.mobile.ar1validation'
$pvApk = (Resolve-Path -LiteralPath $Apk).Path
$pvStager = (Resolve-Path -LiteralPath $Stager).Path
$pvModels = (Get-Content -LiteralPath $ModelManifest -Raw | ConvertFrom-Json -AsHashtable).models
$pvStamp = [guid]::NewGuid().ToString('N')
$pvOut = [IO.Path]::GetFullPath($OutputDirectory)
$pvRemote = "/data/local/tmp/pv-apk-boundary-$pvStamp"

$pvBadging = & $Aapt dump badging $pvApk
if ($LASTEXITCODE -or -not ($pvBadging -match "^package: name='com\.stt\.mobile\.ar1validation'")) { throw 'APK is not the isolated test package' }
$pvFrozenDigest = (Get-FileHash -LiteralPath $pvApk -Algorithm SHA256).Hash.ToLowerInvariant()
if ($pvFrozenDigest -ne $ExpectedSha256) { throw 'APK does not match the frozen signed Release' }
$pvCaseArgs = @('--switch-to', 'ar1-17', '--visible', '--cancel', '--wire-cancel', '--device', $Device,
                '--capacity-fixture', (Resolve-Path -LiteralPath $CapacityFixture).Path)
$pvCpuFiles = @('conv_frontend.onnx', 'encoder.int8.onnx', 'decoder.int8.onnx',
                'tokenizer/vocab.json', 'tokenizer/merges.txt', 'tokenizer/tokenizer_config.json')
$pvVariants = @('06', '17')
$pvMode = 'standard'
if ($CpuFallbackModel) {
    $CpuFallbackModel = (Resolve-Path -LiteralPath $CpuFallbackModel).Path
    $pvCpuReference = (Get-Content -LiteralPath (Join-Path $PSScriptRoot '../research/qwen3-ar1/cpu-fallback-reference.json') `
                                  -Raw | ConvertFrom-Json -AsHashtable).model_sha256
    foreach ($file in $pvCpuFiles) {
        $localFile = Join-Path $CpuFallbackModel $file
        if (!(Test-Path -LiteralPath $localFile -PathType Leaf) -or
            $pvCpuReference[$file] -cnotmatch '^[a-f0-9]{64}$') { throw "Missing CPU fallback asset or digest: $file" }
        if ((Get-FileHash -LiteralPath $localFile -Algorithm SHA256).Hash.ToLowerInvariant() -cne $pvCpuReference[$file]) {
            throw "Local CPU fallback asset differs from reference: $file"
        }
    }
    $pvCaseArgs = @('--switch-to', 'ar1-17', '--visible', '--cpu-fallback', '--device', $Device,
                    '--capacity-fixture', (Resolve-Path -LiteralPath $CapacityFixture).Path)
    $pvVariants = @('17')
    $pvMode = 'capacity-cpu-fallback'
}
$pvProbe = Join-Path $PSScriptRoot 'verify_ar1_release_short.py'
& $Python -X utf8 -u $pvProbe @pvCaseArgs | Out-Null
if ($LASTEXITCODE) { throw 'Short-test fixture preflight failed' }
if ($PreflightOnly) {
    Write-Output 'APK identity and short-test fixtures verified'
    return
}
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
$pvTestError = $null
$pvCleanupErrors = [System.Collections.Generic.List[string]]::new()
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
    [ordered]@{ host_apk = $pvApk; device_apk = $pvInstalledPath; sha256 = $pvDigest; device = $pvDevice[1]; mode = $pvMode; bundle_inventory_version = 1; short_receipt_version = 2 } |
        ConvertTo-Json | Set-Content -LiteralPath "$pvOut/artifact.json" -Encoding utf8
    Write-Output "$pvOut"
    & adb @pvDevice shell "pm grant $pvPackage android.permission.POST_NOTIFICATIONS"
    foreach ($pvVariant in $pvVariants) {
        $pvBundle = "/data/user/0/$pvPackage/files/ar1-$pvVariant"
        & adb @pvDevice shell "su -c 'sh $pvRemote/stage.sh $pvVariant'"
        if ($LASTEXITCODE) { throw "Staging failed for $pvVariant" }
        $pvInventory = & adb @pvDevice shell "su -c 'find $pvBundle -type f | sort | xargs sha256sum'"
        if ($LASTEXITCODE) { throw "Failed to fingerprint staged model $pvVariant" }
        $pvInventory | Set-Content -LiteralPath "$pvOut/bundle-$pvVariant-sha256.txt" -Encoding utf8
        Assert-StagedModel $pvInventory $pvBundle $pvModels[$pvVariant] $pvVariant
        & adb @pvDevice shell "su -c 'touch $pvBundle/ar1-trace.txt && restorecon $pvBundle/ar1-trace.txt'"
        if ($LASTEXITCODE) { throw "Trace setup failed for $pvVariant" }
    }
    if ($CpuFallbackModel) {
        $cpuStage = "$pvRemote/cpu"
        & adb @pvDevice shell "mkdir -p '$cpuStage/tokenizer'"
        if ($LASTEXITCODE) { throw 'Failed to create isolated CPU model staging directory' }
        foreach ($file in $pvCpuFiles) {
            & adb @pvDevice push (Join-Path $CpuFallbackModel $file) "$cpuStage/$file" | Out-Host
            if ($LASTEXITCODE) { throw "Failed to stage CPU fallback asset: $file" }
        }
        $app = "/data/user/0/$pvPackage"
        $cpu = "$app/files/qwen3-asr-0.6b"
        $move = 'test ! -e {0} && mv {1} {0} && chown -R $(stat -c %u:%g {2}) {0} && restorecon -RF {0}' -f $cpu, $cpuStage, $app
        & adb @pvDevice shell "su -c '$move'"
        if ($LASTEXITCODE) { throw 'Failed to install the CPU model in the isolated app' }
        $cpuInventory = & adb @pvDevice shell "su -c 'find $cpu -type f | sort | xargs sha256sum'"
        if ($LASTEXITCODE -or $cpuInventory.Count -ne $pvCpuFiles.Count) { throw 'Incomplete private CPU model inventory' }
        foreach ($file in $pvCpuFiles) {
            if ($cpuInventory -cnotcontains "$($pvCpuReference[$file])  $cpu/$file") {
                throw "Private CPU fallback asset differs from the reference: $file"
            }
        }
        $cpuInventory | Set-Content -LiteralPath "$pvOut/cpu-model-sha256.txt" -Encoding utf8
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
    & $Python -X utf8 -u $pvProbe --run @pvCaseArgs |
        Tee-Object "$pvOut/receipts.json"
    if ($LASTEXITCODE) { throw 'One or more APK lifecycle checks failed' }
} catch {
    $pvTestError = $_
} finally {
    if ($pvInstalled) {
        try {
            $pvProc = (& adb @pvDevice shell "pidof $pvPackage") -join ''
            if ($pvProc -match '^\d+$') {
                & adb @pvDevice shell "logcat -d -v threadtime -T '$pvAnchor' --pid=$pvProc" |
                    Set-Content -LiteralPath "$pvOut/app.log" -Encoding utf8
                if ($LASTEXITCODE) { throw 'Could not collect the isolated app log' }
            }
        } catch { $pvCleanupErrors.Add($_.Exception.Message) }
        try {
            & adb @pvDevice shell "am force-stop $pvPackage"
            if ($LASTEXITCODE) { throw 'Test APK force-stop failed' }
        } catch { $pvCleanupErrors.Add($_.Exception.Message) }
        try {
            & adb @pvDevice uninstall $pvPackage
            if ($LASTEXITCODE) { throw 'Test APK uninstall failed' }
        } catch { $pvCleanupErrors.Add($_.Exception.Message) }
    }
    if ($pvStaged) {
        if ($CpuFallbackModel) {
            $cpuStage = "$pvRemote/cpu"
            $cpuFiles = ($pvCpuFiles | ForEach-Object { "'$cpuStage/$_'" }) -join ' '
            try {
                & adb @pvDevice shell "if [ -d '$cpuStage' ]; then rm -f $cpuFiles && if [ -d '$cpuStage/tokenizer' ]; then rmdir '$cpuStage/tokenizer'; fi && rmdir '$cpuStage'; fi"
                if ($LASTEXITCODE) { throw 'CPU model staging cleanup failed' }
            } catch { $pvCleanupErrors.Add($_.Exception.Message) }
        }
        try {
            & adb @pvDevice shell "rm -f '$pvRemote/stage.sh' && rmdir '$pvRemote'"
            if ($LASTEXITCODE) { throw 'Test staging cleanup failed' }
        } catch { $pvCleanupErrors.Add($_.Exception.Message) }
    }
}
if ($pvTestError) {
    if ($pvCleanupErrors.Count) { Write-Warning ($pvCleanupErrors -join ', ') }
    throw $pvTestError
}
if ($pvCleanupErrors.Count) { throw ($pvCleanupErrors -join ', ') }
$remaining = & adb @pvDevice shell "pm list packages $pvPackage"
if ($LASTEXITCODE -or $remaining -contains "package:$pvPackage") {
    throw 'Cannot verify that the isolated APK was removed'
}
[ordered]@{ cleanup_completed = $true } |
    ConvertTo-Json | Set-Content -LiteralPath "$pvOut/cleanup.json" -Encoding utf8
