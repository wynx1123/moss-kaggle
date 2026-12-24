@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not "%~2"=="" exit /b 1
set "KOMA_H3_LAUNCH=1"
set "KOMA_H3_RECEIPT=%~f1"
"%~dp0connect_amd_llm.cmd"
