$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$TallyDir = Join-Path $Root "tally-agent"

Write-Host "==> Starting FinPilot AI in 100% Local Offline Testing Mode (SQLite + LocalDevAuth + MockTally)" -ForegroundColor Cyan

# Development-only environment overrides (takes precedence over .env without exposing or altering your .env file)
$env:ENVIRONMENT = "development"
$env:DATABASE_URL = "sqlite:///./finpilot_dev.db"
$env:LOCAL_DEV_AUTH = "true"
$env:SUPABASE_JWT_SECRET = "local-dev-only-jwt-secret-min-32-chars-ok"
$env:CORS_ORIGINS = '["http://localhost:3000","http://127.0.0.1:3000"]'
$env:STORAGE_BACKEND = "local"

Push-Location $BackendDir
try {
    Write-Host "==> Running Alembic migrations on local SQLite DB..."
    & .\.venv\Scripts\python.exe -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed" }
} finally {
    Pop-Location
}

Write-Host "==> Launching Mock Tally Server on http://127.0.0.1:9000 ..."
$mockTallyCmd = "cd '$TallyDir'; `$env:PYTHONPATH='src;tests'; & '..\backend\.venv\Scripts\python.exe' -c 'from mock_tally_server import MockTallyServer; import time; s=MockTallyServer(port=9000); s.__enter__(); print(\"MockTally ready on http://127.0.0.1:9000\"); time.sleep(86400)'"
$mockProc = Start-Process powershell -ArgumentList "-NoExit", "-Command", $mockTallyCmd -PassThru

Write-Host "==> Launching FinPilot Backend API on http://127.0.0.1:8000 ..."
$beCmd = "cd '$BackendDir'; `$env:ENVIRONMENT='development'; `$env:DATABASE_URL='sqlite:///./finpilot_dev.db'; `$env:LOCAL_DEV_AUTH='true'; `$env:SUPABASE_JWT_SECRET='local-dev-only-jwt-secret-min-32-chars-ok'; `$env:CORS_ORIGINS='[`"http://localhost:3000`",`"http://127.0.0.1:3000`"]'; `$env:STORAGE_BACKEND='local'; & .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
$beProc = Start-Process powershell -ArgumentList "-NoExit", "-Command", $beCmd -PassThru

Write-Host "==> Launching FinPilot Frontend on http://localhost:3000 ..."
$feCmd = "cd '$FrontendDir'; npm run dev"
$feProc = Start-Process powershell -ArgumentList "-NoExit", "-Command", $feCmd -PassThru

Write-Host "`nAll 3 local services started!" -ForegroundColor Green
Write-Host "  Frontend UI:      http://localhost:3000"
Write-Host "  Backend API Docs: http://127.0.0.1:8000/docs"
Write-Host "  Mock Tally XML:   http://127.0.0.1:9000"
Write-Host "`nClose the 3 opened PowerShell windows (or Stop-Process $($mockProc.Id), $($beProc.Id), $($feProc.Id)) when done."
