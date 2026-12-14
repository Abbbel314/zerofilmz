@echo off
REM 在电脑上跑这个文件管理器（外观和官方 template_app 一样）
REM 用法：双击直接跑；也可以把文件夹拖到本文件上，从那个目录开始
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM 让程序能找到便携播放器（mpv 放在 ../../tools/mpv）
if not defined ZEROFILMZ_TOOLS set "ZEROFILMZ_TOOLS=%~dp0..\..\tools"

REM ---------- 1. 找一个装了 pygame 的 Python ----------
REM 本机可能同时有多个 Python（系统装的、商店版、绿色版），
REM 双时 `python` 指向哪个不确定，所以要逐个试。
set "PY="
set "PYVER="
for %%C in ("py -3.14" "py -3.13" "py -3.12" "py -3.11" "py -3" "python" "python3") do (
    if not defined PY (
        %%~C -c "import pygame" >nul 2>&1
        if not errorlevel 1 (
            set "PY=%%~C"
            for /f "usebackq delims=" %%V in (`%%~C -c "import sys,pygame;print(sys.version.split()[0]+' / pygame '+pygame.version.ver)"`) do set "PYVER=%%V"
        )
    )
)

if defined PY goto :launch

REM ---------- 2. 没有就自动装 ----------
echo.
echo   [!] 没找到装了 pygame 的 Python，尝试自动安装...
echo.
set "BASE="
for %%C in ("py -3.14" "py -3" "python" "python3") do (
    if not defined BASE (
        %%~C -c "import sys" >nul 2>&1
        if not errorlevel 1 set "BASE=%%~C"
    )
)
if not defined BASE (
    echo   没找到 Python。请先安装：https://www.python.org/downloads/
    echo   安装时务必勾选 "Add python.exe to PATH"。
    echo.
    pause
    exit /b 1
)

echo   用 %BASE% 安装 pygame-ce（pygame 社区版，import 名同样是 pygame）...
%BASE% -m pip install --only-binary=:all: pygame-ce
if errorlevel 1 (
    echo.
    echo   自动安装失败。请手动执行：
    echo       %BASE% -m pip install pygame-ce
    echo.
    pause
    exit /b 1
)
set "PY=%BASE%"

:launch
echo   Python %PYVER%
echo   启动模拟器…（Ctrl+Q 退出）
echo.
%PY% sim.py %*
if errorlevel 1 (
    echo.
    echo   [!] 启动失败，退出码 %errorlevel%
    echo       常见原因：缺少 assets\fonts\Phosphor-Fill.ttf，或屏幕分辨率不足。
    echo.
    pause
)
