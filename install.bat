@echo off
echo Installing Python dependencies for CHM / HDX to PDF Converter...
echo.
pip install PyMuPDF beautifulsoup4
echo.
echo Done! You can now run:  python chm2pdf.py
echo Supports: .chm (Microsoft Compiled HTML Help) and .hdx (Oracle Help)
pause
