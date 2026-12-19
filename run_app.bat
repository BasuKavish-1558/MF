@echo off
cd /d "C:\Users\KIIT\OneDrive\Documents\MF_DAD"
call .venv\Scripts\activate.bat
start "" cmd /c "timeout /t 5 /nobreak >nul && start http://localhost:8501"
streamlit run app/Home.py