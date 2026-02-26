CHM to PDF Converter
====================

Converts any .chm (Microsoft Compiled HTML Help) file to a .pdf
with a proper clickable table of contents / bookmarks.


QUICK START
-----------
1.  Double-click  install.bat   (only needed once)
2.  Double-click  run.bat       (or: python chm2pdf.py)
3.  Select your .chm file and output path, then click Convert.


REQUIREMENTS
------------
Software already included with Windows:
  • Python 3.8+          (https://python.org)
  • Microsoft Edge       (pre-installed on Windows 10/11)
  • hh.exe               (at C:\Windows\hh.exe — built into Windows)

Python packages (installed via install.bat):
  • PyMuPDF              pip install PyMuPDF
  • beautifulsoup4       pip install beautifulsoup4

Optional (for higher-quality rendering):
  • wkhtmltopdf          https://wkhtmltopdf.org/downloads.html
    Place wkhtmltopdf.exe next to chm2pdf.py OR install it normally.
    When wkhtmltopdf is present it is preferred over Edge.


COMMAND-LINE USAGE
------------------
  python chm2pdf.py input.chm output.pdf

  This converts without opening any GUI window.


HOW IT WORKS
------------
1.  hh.exe  -decompile  extracts the CHM into a temp folder (HTML + images).
2.  The .hhc table-of-contents file is parsed to get chapter/page order.
3.  Each HTML page is rendered to a temporary PDF via Edge (or wkhtmltopdf).
4.  PyMuPDF merges all page PDFs into one file and inserts PDF bookmarks
    that match the original CHM table of contents.


TROUBLESHOOTING
---------------
"hh.exe not found"
  → hh.exe should be at C:\Windows\hh.exe on every Windows system.

"No HTML→PDF engine found"
  → Install wkhtmltopdf (https://wkhtmltopdf.org) OR verify Edge is installed.

"No pages were successfully converted"
  → Try switching the engine in the Options dropdown.
  → Make sure the .chm file is not DRM-protected or corrupted.

Garbled text / wrong encoding in the PDF
  → This is a font/encoding issue in the source CHM.
    The PDF will still be readable; fonts cannot be changed post-conversion.
