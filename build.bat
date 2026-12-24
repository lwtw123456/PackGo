@REM build.bat - 一键编译 PackGo（默认 x64，可选 Win32/ARM64）。
@REM 位数需与 .runtime 里的解释器一致；优先使用 PATH 中的 CMake，
@REM 找不到时改用 Visual Studio 自带的 CMake。

@echo off
setlocal

set ARCH=%~1
if "%ARCH%"=="" set ARCH=x64

set "CMAKE=cmake"
where cmake >nul 2>nul
if not errorlevel 1 goto :have_cmake

set "CMAKE="
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" goto :no_cmake

"%VSWHERE%" -latest -products * -property installationPath > "%TEMP%\packgo_vswhere.txt" 2>nul
set /p VSDIR=<"%TEMP%\packgo_vswhere.txt"
del "%TEMP%\packgo_vswhere.txt" >nul 2>nul
if not exist "%VSDIR%\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe" goto :no_cmake
set "CMAKE=%VSDIR%\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe"

:have_cmake
"%CMAKE%" --version >nul 2>nul
if errorlevel 1 goto :no_cmake

set BUILD_DIR=build\%ARCH%

echo [PackGo] cmake: "%CMAKE%"
echo [PackGo] configure: arch=%ARCH%  dir=%BUILD_DIR%
"%CMAKE%" -B "%BUILD_DIR%" -A %ARCH% .
if errorlevel 1 goto :error

echo [PackGo] build: Release
"%CMAKE%" --build "%BUILD_DIR%" --config Release
if errorlevel 1 goto :error

echo.
echo [OK] %BUILD_DIR%\bin\PackGo.exe       启动器（GUI 子系统）
echo [OK] %BUILD_DIR%\bin\packgo_pack.exe  打包 helper
exit /b 0

:no_cmake
echo [ERROR] 找不到 cmake：请安装 CMake 并加入 PATH，
echo         或安装 Visual Studio 的 "C++ CMake tools for Windows" 组件。
exit /b 1

:error
echo.
echo [FAILED] 构建失败，请检查上面的输出
exit /b 1
