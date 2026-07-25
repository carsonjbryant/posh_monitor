$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
& "$dir\.venv\Scripts\python.exe" "$dir\viewer.py"