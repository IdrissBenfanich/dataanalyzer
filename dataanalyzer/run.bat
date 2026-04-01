@echo off
chcp 65001 >nul
title DataAnalyzer – LLaMA 3.3 70B

echo.
echo  ██████╗  █████╗ ████████╗ █████╗
echo  ██╔══██╗██╔══██╗╚══██╔══╝██╔══██╗
echo  ██║  ██║███████║   ██║   ███████║
echo  ██║  ██║██╔══██║   ██║   ██╔══██║
echo  ██████╔╝██║  ██║   ██║   ██║  ██║
echo  ╚═════╝ ╚═╝  ╚═╝   ╚═╝   ╚═╝  ╚═╝
echo  ANALYZER  ^|  LLaMA 3.3 70B via Groq
echo.

:: ── Clé API Groq (déjà dans config.py — ne pas modifier ici) ──────────────
:: La clé est gérée directement dans config.py
echo  [OK] Clé Groq    : config.py
echo  [OK] Modèle      : llama-3.3-70b-versatile
echo  [OK] Port        : 5000

echo.
echo ─────────────────────────────────────────────────────────────
echo   Ouverture : http://localhost:5000
echo   Appuyez sur CTRL+C pour arrêter
echo ─────────────────────────────────────────────────────────────
echo.

:: ── Vérification Python ──────────────────────────────────────────────────
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python n'est pas installe ou pas dans le PATH.
    echo Telechargez Python sur https://python.org
    pause
    exit /b 1
)

:: ── Installation des dépendances si nécessaire ───────────────────────────
if not exist ".deps_ok" (
    echo  Installation des dependances...
    pip install flask pandas numpy plotly openpyxl scikit-learn fpdf2 python-pptx -q
    echo. > .deps_ok
    echo  [OK] Dependances installees
    echo.
)

:: ── Lancement ────────────────────────────────────────────────────────────
start "" http://localhost:5000
python app.py

pause
