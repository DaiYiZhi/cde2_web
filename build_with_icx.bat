@echo off
REM ================================================================
REM DEPRECATED — use scripts\build_rebound_icx.ps1 instead.
REM This file is kept for reference only. The PowerShell replacement
REM auto-detects all toolchain paths and works on any machine.
REM ================================================================

REM Build REBOUND with Intel oneAPI icx (OpenMP enabled)
REM
REM Prerequisites:
REM   - Intel oneAPI DPC++/C++ Compiler 2026+ installed
REM   - Python 3.11+ with matching MSVC runtime
REM   - REBOUND source in rebound-main/
REM
REM Usage:
REM   build_with_icx.bat

setlocal EnableDelayedExpansion

set ICX_DIR=C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin
set PYTHON_INC=C:\ProgramData\anaconda3\include
set PYTHON_LIB=C:\ProgramData\anaconda3\libs
set VS_INC=D:\VisualStudio\VC\Tools\MSVC\14.50.35717\include
set WIN_SDK=C:\Program Files (x86)\Windows Kits\10\include\10.0.26100.0
set NETFX=C:\Program Files (x86)\Windows Kits\NETFXSDK\4.8\include\um

set SRC_DIR=%~dp0rebound-main\src
set BUILD_DIR=%~dp0temp\build\rebound-icx
set OUTPUT_DIR=%~dp0temp\build\rebound-icx\output
set ARTIFACT_DIR=%~dp0temp\native-link-artifacts\rebound
set REBOUND_DIR=%~dp0rebound-main

if not exist "%BUILD_DIR%" mkdir "%BUILD_DIR%"
if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"
if not exist "%ARTIFACT_DIR%" mkdir "%ARTIFACT_DIR%"

set SOURCES=^
%SRC_DIR%\rebound.c ^
%SRC_DIR%\integrator_ias15.c ^
%SRC_DIR%\integrator_whfast.c ^
%SRC_DIR%\integrator_whfast512.c ^
%SRC_DIR%\integrator_saba.c ^
%SRC_DIR%\integrator_mercurius.c ^
%SRC_DIR%\integrator_trace.c ^
%SRC_DIR%\integrator_eos.c ^
%SRC_DIR%\integrator_leapfrog.c ^
%SRC_DIR%\integrator_bs.c ^
%SRC_DIR%\integrator_janus.c ^
%SRC_DIR%\integrator_sei.c ^
%SRC_DIR%\integrator.c ^
%SRC_DIR%\gravity.c ^
%SRC_DIR%\server.c ^
%SRC_DIR%\frequency_analysis.c ^
%SRC_DIR%\boundary.c ^
%SRC_DIR%\display.c ^
%SRC_DIR%\collision.c ^
%SRC_DIR%\tools.c ^
%SRC_DIR%\fmemopen.c ^
%SRC_DIR%\rotations.c ^
%SRC_DIR%\derivatives.c ^
%SRC_DIR%\tree.c ^
%SRC_DIR%\particle.c ^
%SRC_DIR%\binarydiff.c ^
%SRC_DIR%\output.c ^
%SRC_DIR%\input.c ^
%SRC_DIR%\simulationarchive.c ^
%SRC_DIR%\transformations.c

echo ============================================================
echo   Building REBOUND with Intel icx (OpenMP enabled)
echo ============================================================
echo   Compiler:  %ICX_DIR%\icx.exe
echo   OpenMP:    -Qiopenmp (Intel OpenMP 4.5+)
echo   Sources:   %SRC_DIR%
echo   Output:    %OUTPUT_DIR%\librebound.cp313-win_amd64.pyd
echo ============================================================
echo.

"%ICX_DIR%\icx.exe" ^
    -c ^
    -O3 ^
    -std=c99 ^
    -Qiopenmp ^
    -DOPENMP ^
    -DLIBREBOUND ^
    -D_GNU_SOURCE ^
    -DSERVER ^
    -DGITHASH=icx_openmp_build ^
    -I"%SRC_DIR%" ^
    -I"%PYTHON_INC%" ^
    -I"%VS_INC%" ^
    -I"%VS_INC%\ATLMFC" ^
    -I"%WIN_SDK%\ucrt" ^
    -I"%WIN_SDK%\um" ^
    -I"%WIN_SDK%\shared" ^
    -I"%NETFX%" ^
    %SOURCES% ^
    -Fo"%BUILD_DIR%\\"

if errorlevel 1 (
    echo.
    echo [ERROR] Compilation failed!
    exit /b 1
)

echo.
echo [OK] Compilation succeeded. Linking...

set OBJ_FILES=
for %%f in ("%BUILD_DIR%\*.obj") do set OBJ_FILES=!OBJ_FILES! "%%f"

"%ICX_DIR%\icx.exe" ^
    /LD ^
    /Qiopenmp ^
    /Fe:"%OUTPUT_DIR%\librebound.cp313-win_amd64.pyd" ^
    %OBJ_FILES% ^
    /link ^
    /LIBPATH:"%PYTHON_LIB%" ^
    python313.lib

if errorlevel 1 (
    echo.
    echo [ERROR] Linking failed!
    exit /b 1
)

if exist "%OUTPUT_DIR%\librebound.cp313-win_amd64.lib" move /Y "%OUTPUT_DIR%\librebound.cp313-win_amd64.lib" "%ARTIFACT_DIR%\" >nul
if exist "%OUTPUT_DIR%\librebound.cp313-win_amd64.exp" move /Y "%OUTPUT_DIR%\librebound.cp313-win_amd64.exp" "%ARTIFACT_DIR%\" >nul

copy /Y "%OUTPUT_DIR%\librebound.cp313-win_amd64.pyd" "%REBOUND_DIR%\librebound.cp313-win_amd64.pyd" >nul

echo.
echo ============================================================
echo   [SUCCESS] Built librebound.pyd with Intel icx + OpenMP
echo   Output: %OUTPUT_DIR%\librebound.cp313-win_amd64.pyd
echo   Installed to: %REBOUND_DIR%\librebound.cp313-win_amd64.pyd
echo ============================================================

endlocal
