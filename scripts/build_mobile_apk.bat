@echo off
setlocal enabledelayedexpansion

set "USE_QNN=1"
if /I "%~1"=="--cpu" set "USE_QNN=0"

call "%~dp0env.bat"

if "%ROOT_DIR%"=="" (
    echo [ERROR] Project root was not detected.
    exit /b 1
)
if "%BUILD_TOOLS%"=="" (
    echo [ERROR] Android build-tools not found. Set ANDROID_HOME or ANDROID_SDK_ROOT.
    exit /b 1
)
if "%PLATFORM%"=="" (
    echo [ERROR] Android platform not found. Install an Android platform and set ANDROID_HOME or ANDROID_SDK_ROOT.
    exit /b 1
)
if "%NDK_PATH%"=="" (
    echo [ERROR] Android NDK not found. Set ANDROID_NDK_ROOT or place it under third_party\android-ndk-r27c.
    exit /b 1
)

set "MOBILE_PROJECT=%ROOT_DIR%\src\mobile"
set "APP_DIR=%MOBILE_PROJECT%\app"
set "OUTPUT_DIR=%ROOT_DIR%\build\mobile-apk"
set "FINAL_APK=%OUTPUT_DIR%\app-signed.apk"
set "JNI_DIR=%APP_DIR%\src\main\jniLibs\arm64-v8a"
set "GRADLE_TASK=:app:assembleDebug"
set "CMAKE_QNN_ARG=false"
set "SHERPA_LIB_DIR=%ROOT_DIR%\third_party\lib\android\arm64-v8a"

if "%USE_QNN%"=="1" (
    set "CMAKE_QNN_ARG=true"
    set "SHERPA_LIB_DIR=%ROOT_DIR%\third_party\lib\android\arm64-v8a-qnn"
    echo QNN build: ON
) else (
    echo QNN build: OFF
)

if not exist "%MOBILE_PROJECT%\gradlew.bat" (
    echo [ERROR] Gradle wrapper not found: %MOBILE_PROJECT%\gradlew.bat
    exit /b 1
)

echo.
echo === [1/3] Stage native runtime libraries ===
rmdir /s /q "%APP_DIR%\src\main\jniLibs" 2>nul
mkdir "%JNI_DIR%" 2>nul

if "%USE_QNN%"=="1" (
    if not exist "%SHERPA_LIB_DIR%\libQnnHtp.so" (
        echo [ERROR] QNN runtime library not found: %SHERPA_LIB_DIR%\libQnnHtp.so
        exit /b 1
    )
    copy /Y "%SHERPA_LIB_DIR%\libQnn*.so" "%JNI_DIR%\" >nul
    if errorlevel 1 exit /b 1

    set "SENSEVOICE_QNN_LIBMODEL=%ROOT_DIR%\build\qnn-model-lib-android\sensevoice-act16-fixed-prompt-expanded-preserve-layout-restrict\libs\arm64-v8a\libmodel.so"
    if not exist "%SENSEVOICE_QNN_LIBMODEL%" set "SENSEVOICE_QNN_LIBMODEL=%ROOT_DIR%\models\sensevoice\libmodel.so"
    if not "%STT_SENSEVOICE_QNN_LIBMODEL%"=="" set "SENSEVOICE_QNN_LIBMODEL=%STT_SENSEVOICE_QNN_LIBMODEL%"
    if exist "%SENSEVOICE_QNN_LIBMODEL%" (
        if /I "%STT_SKIP_QNN_LIBMODEL_REPAIR%"=="1" (
            copy /Y "%SENSEVOICE_QNN_LIBMODEL%" "%JNI_DIR%\libmodel.so" >nul
        ) else (
            set "FIXED_SENSEVOICE_QNN_LIBMODEL=%ROOT_DIR%\build\qnn-model-fixed\libmodel.so"
            node "%ROOT_DIR%\scripts\repair_qnn_libmodel_elf.js" "%SENSEVOICE_QNN_LIBMODEL%" "!FIXED_SENSEVOICE_QNN_LIBMODEL!"
            if errorlevel 1 exit /b 1
            copy /Y "!FIXED_SENSEVOICE_QNN_LIBMODEL!" "%JNI_DIR%\libmodel.so" >nul
        )
        if errorlevel 1 exit /b 1
    )
)

echo.
echo === [2/3] Build Kotlin/Compose APK ===
call "%MOBILE_PROJECT%\gradlew.bat" -p "%MOBILE_PROJECT%" %GRADLE_TASK% --no-daemon -PsttUseQnn=%CMAKE_QNN_ARG%
if errorlevel 1 goto :error

if not exist "%APP_DIR%\build\outputs\apk\debug\app-debug.apk" (
    echo [ERROR] Gradle did not produce app-debug.apk.
    goto :error
)

echo.
echo === [3/3] Copy signed debug APK ===
mkdir "%OUTPUT_DIR%" 2>nul
copy /Y "%APP_DIR%\build\outputs\apk\debug\app-debug.apk" "%FINAL_APK%" >nul
if errorlevel 1 goto :error

echo.
echo ========================================
echo  Build complete!
echo  Output: %FINAL_APK%
echo ========================================
goto :end

:error
echo [ERROR] Android Compose build failed.
exit /b 1

:end
endlocal
