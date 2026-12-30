@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
echo.
echo   PORTABLE FORENSICS LAB     Beta 3
echo   Fictional records only
echo.
docker compose version >nul 2>&1
if errorlevel 1 (
  echo This launcher needs Docker Desktop with Linux containers and Docker Compose.
  echo See README.md for the Linux or WSL alternative.
  goto failed
)
docker info >nul 2>&1
if errorlevel 1 (
  echo Start Docker Desktop, wait for the engine and try again.
  goto failed
)
echo   1  This computer only
echo   2  This computer with mounted storage
echo   3  Shared HTTPS host with mounted storage
echo   Q  Quit
choice /c 123Q /n /m "Choose installation mode > "
if errorlevel 4 goto done
if errorlevel 3 (set "mode=shared") else if errorlevel 2 (set "mode=nas") else (set "mode=solo")
if not "%mode%"=="solo" if not exist ".env" (
  echo Follow the mounted storage instructions in README.md and save .env first.
  goto failed
)
echo.
echo   1  Install or start
echo   2  Change branding or features and restart
echo   3  Stop this beta
echo   4  Show the host status
echo   Q  Quit
choice /c 1234Q /n /m "Choose action > "
if errorlevel 5 goto done
if errorlevel 4 goto status
if errorlevel 3 goto stop
if errorlevel 2 goto edit
docker compose ps --status running --services %mode% | findstr /x /i "%mode%" >nul
if not errorlevel 1 goto status
docker compose build %mode% || goto failed
docker compose run --rm --no-deps %mode% setup || goto failed
goto start
:edit
docker compose stop %mode% || goto failed
docker compose run --rm --no-deps %mode% settings || goto failed
:start
docker compose up -d --no-build %mode% || goto failed
timeout /t 5 /nobreak >nul
:status
docker compose ps -a %mode% || goto failed
docker compose logs --tail 10 %mode%
echo Use the address printed by the running host above.
goto done
:stop
docker compose stop %mode% || goto failed
echo Beta stopped. Your data is preserved.
goto done
:failed
echo Action stopped. Preserve existing files and review the message above.
popd
pause
exit /b 1
:done
popd
pause
exit /b 0
