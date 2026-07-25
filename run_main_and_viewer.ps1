$dir = Split-Path -Parent $MyInvocation.MyCommand.Path

$args = @(
    "new-tab", "--title", "main.py", "-d", $dir, "powershell", "-NoExit", "-File", "$dir\run_main.ps1",
    ";",
    "new-tab", "--title", "viewer.py", "-d", $dir, "powershell", "-NoExit", "-File", "$dir\run_viewer.ps1"
)

Start-Process wt -ArgumentList $args