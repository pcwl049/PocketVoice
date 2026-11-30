param(
    [Parameter(Mandatory)] [string]$Output,
    [string]$NdkRoot = $env:ANDROID_NDK_ROOT,
    [string]$QairtRoot = $env:QAIRT_SDK_ROOT
)

$ErrorActionPreference = 'Stop'
if (!$NdkRoot -or !$QairtRoot) {
    throw 'Set ANDROID_NDK_ROOT and QAIRT_SDK_ROOT or pass both SDK locations.'
}

$compiler = Join-Path $NdkRoot 'toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe'
$include = Join-Path $QairtRoot 'include/QNN'
if (!(Test-Path -LiteralPath $compiler -PathType Leaf) -or
    !(Test-Path -LiteralPath (Join-Path $include 'QnnInterface.h') -PathType Leaf)) {
    throw 'The Android NDK compiler or QAIRT headers could not be found.'
}

New-Item -ItemType Directory -Force -Path $Output | Out-Null
$flags = @('--target=aarch64-linux-android28','-std=c++20','-O3','-ffp-contract=off',
           "-I$include","-I$include/HTP",'-static-libstdc++','-ldl')
foreach ($model in @('06','17')) {
    & $compiler @flags (Join-Path $PSScriptRoot "candidate$model.cc") -o (Join-Path $Output "qwen3-ar1-$model")
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}

& $compiler @flags '-DPV_KV_CAPACITY=256' (Join-Path $PSScriptRoot 'candidate17.cc') -o (Join-Path $Output 'qwen3-ar1-17-256')
exit $LASTEXITCODE
