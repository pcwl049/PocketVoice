@echo off
rem Call after scripts\env.bat. Pinned SDKs/toolsets can override either variable.
if defined POCKETVOICE_CXX_STD goto :json
set "POCKETVOICE_CXX_STD=/std:c++23"
for /f "tokens=1,2 delims=." %%A in ("%MSVC_VER%") do (
  if "%%A"=="14" if %%B LSS 52 set "POCKETVOICE_CXX_STD=/std:c++23preview"
)
:json
if not defined NLOHMANN_JSON_INCLUDE_DIR if exist "%ROOT_DIR%\build\qnn-android\_deps\json-src\include\nlohmann\json.hpp" set "NLOHMANN_JSON_INCLUDE_DIR=%ROOT_DIR%\build\qnn-android\_deps\json-src\include"
if not defined NLOHMANN_JSON_INCLUDE_DIR set "NLOHMANN_JSON_INCLUDE_DIR=%ROOT_DIR%\third_party\sherpa-onnx-src\build-android-arm64-v8a\_deps\json-src\include"
