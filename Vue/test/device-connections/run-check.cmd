 @echo off
 rem Self-check for workbench device connection panels: build fixture, preview, headless Edge ?check=1.
 rem Test-only; output goes to Vue/test-dist/device-connections (gitignored).
 setlocal
 set ROOT=%~dp0..\..
cd /d "%ROOT%"
 call npx vite build --config test/device-connections/vite.config.mjs
 if errorlevel 1 exit /b 1
 start "" /b cmd /c "npx vite preview --port 8123 --host 127.0.0.1 --strictPort --outDir test-dist/device-connections"
 ping -n 6 127.0.0.1 > NUL
 where msedge > NUL 2>NUL && set EDGE=msedge || set "EDGE=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
 "%EDGE%" --headless=new --disable-gpu --no-sandbox --virtual-time-budget=25000 --dump-dom http://127.0.0.1:8123/test/device-connections/index.html?check=1 > test\conn-dom.html 2>&1
 findstr /C:"SELF-CHECK" test\conn-dom.html
 endlocal
