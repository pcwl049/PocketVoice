@echo off
setlocal
call "%~dp0env.bat"
call "%~dp0..\src\pc\msvc_env.bat"
set "BUILD_DIR=%ROOT_DIR%\build\pc-tests\network-capacity"
set "CL_PATH=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\bin\Hostx64\x64\cl.exe"
set "INCLUDE=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\include;%WIN_SDK%\Include\%WIN_SDK_VER%\ucrt;%WIN_SDK%\Include\%WIN_SDK_VER%\um;%WIN_SDK%\Include\%WIN_SDK_VER%\shared"
set "LIB=%VS_DIR%\VC\Tools\MSVC\%MSVC_VER%\lib\x64;%WIN_SDK%\Lib\%WIN_SDK_VER%\ucrt\x64;%WIN_SDK%\Lib\%WIN_SDK_VER%\um\x64"
if not exist "%CL_PATH%" (
  echo MSVC compiler not found: "%CL_PATH%"
  exit /b 2
)
if not exist "%BUILD_DIR%" mkdir "%BUILD_DIR%" || exit /b 2
echo Test output: "%BUILD_DIR%"
pushd "%BUILD_DIR%" || exit /b 2
"%CL_PATH%" /nologo %POCKETVOICE_CXX_STD% /EHsc /W4 /utf-8 ^
  "%ROOT_DIR%\tests\pc\network_capacity_test.cpp" "%ROOT_DIR%\src\pc\network\client.cpp" ^
  "%ROOT_DIR%\src\pc\pc_logger.cpp" ws2_32.lib /Fenetwork_capacity_test.exe
if errorlevel 1 (
  popd
  exit /b 2
)
network_capacity_test.exe %*
set "TEST_RESULT=%ERRORLEVEL%"
popd
exit /b %TEST_RESULT%
