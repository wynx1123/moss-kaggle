@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not "%~2"=="" exit /b 1
set "KOMA_H3_LAUNCH="
set "KOMA_RP_LAUNCH=1"
set "KOMA_RP_RECEIPT=%~f1"
"%~dp0connect_amd_llm.cmd"
