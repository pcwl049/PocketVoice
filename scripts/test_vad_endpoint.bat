@echo off
setlocal
call "%~dp0env.bat"
call "%~dp0..\src\pc\msvc_env.bat"
set "BUILD_DIR=%ROOT_DIR%\build\pc-tests\vad-endpoint"
if not "%~1"=="" set "BUILD_DIR=%~f1"
set "VAD_SOURCE=%ROOT_DIR%\src\pc\audio\vad.cpp"
if not "%~2"=="" set "VAD_SOURCE=%~f2"
if not defined SHERPA_INCLUDE set "SHERPA_INCLUDE=%ROOT_DIR%\third_party\sherpa-onnx-src"
if not exist "%SHERPA_INCLUDE%\sherpa-onnx\c-api\c-api.h" (
  echo Missing Sherpa-ONNX C API header; set SHERPA_INCLUDE to the checkout's root.
  exit /b 2
)
set "CL_PATH=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\bin\Hostx64\x64\cl.exe"
set "INCLUDE=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\include;%WIN_SDK%\Include\%WIN_SDK_VER%\ucrt;%WIN_SDK%\Include\%WIN_SDK_VER%\um;%WIN_SDK%\Include\%WIN_SDK_VER%\shared"
set "LIB=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\lib\x64;%WIN_SDK%\Lib\%WIN_SDK_VER%\ucrt\x64;%WIN_SDK%\Lib\%WIN_SDK_VER%\um\x64"
if not exist "%BUILD_DIR%" mkdir "%BUILD_DIR%"
pushd "%BUILD_DIR%" || exit /b 2
"%CL_PATH%" /nologo %POCKETVOICE_CXX_STD% /EHsc /W4 /utf-8 ^
  /I"%ROOT_DIR%\src\pc" /I"%ROOT_DIR%\src\pc\audio" /I"%SHERPA_INCLUDE%" ^
  "%ROOT_DIR%\tests\pc\vad_endpoint_test.cpp" "%VAD_SOURCE%" ^
  /Fevad_endpoint_test.exe
if errorlevel 1 (
  popd
  exit /b 2
)
vad_endpoint_test.exe
set "TEST_RESULT=%ERRORLEVEL%"
popd
exit /b %TEST_RESULT%
