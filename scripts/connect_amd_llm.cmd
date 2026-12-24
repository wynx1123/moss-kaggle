@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Resolve a dropped file before changing directories. Never parse its contents here.
set "NODE=%~f1"
set "PORT=8766"
set "MODE="
if "%KOMA_H3_LAUNCH%"=="1" (
    set "PORT=8767"
    set "MODE=--h3"
    set "NODE=%KOMA_H3_RECEIPT%"
)
set "RC=1"
set "OLD_CP="
for /f "tokens=2 delims=:" %%P in ('chcp') do set "OLD_CP=%%P"
chcp 65001 >nul
pushd "%~dp0.." || goto :failed_root
set "WORK=%CD%\output\amd-q35\private\studio"
if not defined MODE if "%KOMA_RP_LAUNCH%"=="1" (
    set "WORK=%CD%\output\amd-rp\private\studio"
    set "NODE=%KOMA_RP_RECEIPT%"
)
if not defined MODE if "%KOMA_RP_LAUNCH%"=="1" if not defined NODE set "NODE=%CD%\output\amd-rp\private\node.json"
if defined MODE set "WORK=%CD%\output\amd-h3\private\studio"
if defined MODE if not defined NODE set "NODE=%CD%\output\amd-h3\private\node.json"
if not defined NODE set "NODE=%CD%\output\amd-q35\private\node.json"
if not "%~2"=="" goto :usage
if not exist "%NODE%" goto :usage
if exist "%NODE%\*" goto :usage

set "PY_ARGS="
if defined MODE set "H3_VENV=output\amd-h3\private\venv"
if defined MODE set "PY=%H3_VENV%\Scripts\python.exe"
if defined MODE if exist "%PY%" goto :probe
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto :probe
set "PY=server-data\launcher-venv\Scripts\python.exe"
if exist "%PY%" goto :probe
for %%P in (python.exe) do set "PY=%%~$PATH:P"
if not defined PY goto :py_launcher
"%PY%" -I -X utf8 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if not errorlevel 1 goto :port_check

:py_launcher
for %%P in (py.exe) do set "PY=%%~$PATH:P"
if not defined PY goto :need_python
set "PY_ARGS=-3"

:probe
"%PY%" %PY_ARGS% -I -X utf8 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if errorlevel 1 goto :need_python
:port_check
rem Check by binding only. Never contact, open, or stop an unknown listener.
"%PY%" %PY_ARGS% -I -X utf8 -c "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1); s.bind(('127.0.0.1',%PORT%))" >nul 2>&1
if errorlevel 1 goto :busy
if not defined MODE goto :launch

rem Only H3 can install dependencies, after validating the path and port.
set "H3_CHECK=import httpx, uvicorn, fastapi, multipart, PIL, anyio, websockets, requests, imageio_ffmpeg; from pydantic import model_validator"
"%PY%" %PY_ARGS% -X utf8 -c "%H3_CHECK%" >nul 2>&1
if not errorlevel 1 goto :launch
if not exist "requirements.txt" goto :install_failed
echo 正在为 H3 工作台准备独立 Python 环境，首次安装可能需要几分钟。
if exist "%H3_VENV%\Scripts\python.exe" goto :install_h3
"%PY%" %PY_ARGS% -I -X utf8 -m venv "%H3_VENV%"
if errorlevel 1 goto :install_failed

:install_h3
set "PY=%H3_VENV%\Scripts\python.exe"
set "PY_ARGS="
"%PY%" -I -X utf8 -c "import pathlib, sys; sys.exit(sys.prefix == sys.base_prefix or pathlib.Path(sys.prefix) != pathlib.Path(sys.argv[1]).absolute())" "%H3_VENV%"
if errorlevel 1 goto :install_failed
set "PIP_CONFIG_FILE=nul"
"%PY%" -I -X utf8 -m pip --version >nul 2>&1
if errorlevel 1 "%PY%" -I -X utf8 -m ensurepip
if errorlevel 1 goto :install_failed
"%PY%" -I -X utf8 -m pip --isolated --require-virtualenv --disable-pip-version-check --no-input install -r requirements.txt
if errorlevel 1 goto :install_failed
"%PY%" -I -X utf8 -c "%H3_CHECK%" >nul 2>&1
if errorlevel 1 goto :install_failed

:launch
echo 正在验证 AMD 节点。工作台运行期间请保留此窗口。
"%PY%" %PY_ARGS% -X utf8 -u "scripts\connect_amd_llm.py" %MODE% --node-file "%NODE%" --work "%WORK%" --port %PORT%
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" goto :done
if defined MODE goto :pause
"%PY%" %PY_ARGS% -X utf8 -c "import httpx, uvicorn, fastapi, multipart, PIL" >nul 2>&1
if not errorlevel 1 goto :pause
echo 缺少 Python 依赖，请在项目根目录运行下列命令后重试。
echo "%PY%" %PY_ARGS% -m pip install -r requirements.txt
goto :pause

:install_failed
echo H3 独立环境安装失败，请检查 requirements.txt、网络和目录权限后重试。
goto :pause

:busy
echo 本机 127.0.0.1:%PORT% 已被占用或不可用，已跳过启动。
echo 如果 AMD 工作台已运行，请继续使用原窗口中的地址。
set "RC=2"
goto :pause

:usage
echo 请拖入单个私有 node.json 文件，或将其保存到下列位置后双击启动。
echo "%WORK%\..\node.json"
goto :pause

:need_python
echo 请安装 Python 3.10 或更高版本并确认可在命令行调用。
goto :pause

:failed_root
echo 无法打开项目目录。
pause
goto :exit

:pause
pause
:done
popd
:exit
if defined OLD_CP chcp %OLD_CP% >nul
exit /b %RC%
