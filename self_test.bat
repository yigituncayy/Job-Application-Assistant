@echo off
setlocal
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo ERROR: .venv\Scripts\python.exe bulunamadi.
  echo Once install_external.bat calistir.
  pause
  exit /b 1
)

echo [1/4] Easy Apply integrity...
"%PY%" verify_easy_core.py
if errorlevel 1 goto :fail

echo.
echo [2/4] Python compile...
"%PY%" -m compileall -q main.py gui.py easy_main.py external_main.py shortlist_main.py shortlist_auto_main.py external_manage.py app\question_form.py app\external
if errorlevel 1 goto :fail

echo.
echo [3/4] External unit/integration tests...
"%PY%" -m unittest -v tests.test_external_core tests.test_shortlist_aggregate tests.test_shortlist_mcp tests.test_salary_policy tests.test_v33_parallel_shortlist tests.test_v34_pipeline tests.test_shortlist_context_v35 tests.test_shortlist_search_scope_v36 tests.test_location_city_v37 tests.test_shortlist_autopilot_v38 tests.test_v39_resilience tests.test_external_field_hardening_v40 tests.test_shortlist_server_queue_v41 tests.test_v42_pipeline_recovery tests.test_v42_missing_form_answers tests.test_v43_success_accounts tests.test_v44_resilience
if errorlevel 1 goto :fail

echo.
echo [4/4] Node / npx check...
where node >nul 2>nul
if errorlevel 1 (
  echo WARNING: node bulunamadi. Easy Apply calisir; External Shortlist calismaz.
) else (
  node --version
)
where npx >nul 2>nul
if errorlevel 1 (
  echo WARNING: npx bulunamadi. Easy Apply calisir; External Shortlist calismaz.
) else (
  call npx --version
)

echo.
echo ========================================
echo SELF TEST OK
 echo Easy Apply core korunuyor.
echo External testler gecti.
echo ========================================
pause
exit /b 0

:fail
echo.
echo SELF TEST FAILED
pause
exit /b 1
