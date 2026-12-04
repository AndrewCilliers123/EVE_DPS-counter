@echo off
rem Starts EVE DPS with the Windows Python launcher (newest installed Python),
rem so a different python.exe on PATH (e.g. Inkscape's) can't be picked up by mistake.
cd /d "%~dp0"
start "" pyw -3 EVE_DPS.py
