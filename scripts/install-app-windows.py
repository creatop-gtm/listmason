"""Puts ListMason on the Desktop and in the Start menu of a Windows PC, for this copy of ListMason.

Usage: py -3.11 scripts/install-app-windows.py [TABLES_FOLDER]
The tables folder defaults to listmason-runs beside this repository, and is made if missing.
Run it again if this copy of ListMason or its tables folder moves.

The shortcut starts Python without a console window and runs `listmason app`, which keeps one
server running in the background and opens the browser on it.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# Windows itself says where the Desktop is, since OneDrive often moves it. The paths arrive as
# environment variables, so no name in them can be read as a command.
SAVE = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
if ($env:LM_TO) { $places = @($env:LM_TO) }
else { $places = @($shell.SpecialFolders.Item('Desktop'), $shell.SpecialFolders.Item('Programs')) }
foreach ($place in $places) {
  $path = Join-Path $place 'ListMason.lnk'
  $link = $shell.CreateShortcut($path)
  $link.TargetPath = $env:LM_PYTHON
  $link.Arguments = $env:LM_ARGUMENTS
  $link.WorkingDirectory = $env:LM_REPO
  $link.IconLocation = $env:LM_ICON
  $link.Description = 'Open ListMason'
  $link.Save()
  Write-Output "Made $path"
}
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Makes the ListMason shortcuts on Windows.")
    parser.add_argument("tables", nargs="?", default=REPO.parent / "listmason-runs", type=Path, help="the folder your tables live in")
    parser.add_argument("--to", type=Path, help="make one shortcut in this folder instead (for a test)")
    args = parser.parse_args()
    if os.name != "nt":
        print("This is for Windows. On a Mac, run scripts/install-app.sh.", file=sys.stderr)
        return 1
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        print(f"{python} is missing. Install Python 3.11 with: winget install Python.Python.3.11", file=sys.stderr)
        return 1
    args.tables.mkdir(parents=True, exist_ok=True)
    tables = args.tables.resolve()
    made = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", SAVE], capture_output=True, text=True,
        env={**os.environ, "LM_TO": str(args.to.resolve()) if args.to else "", "LM_PYTHON": str(python), "LM_REPO": str(REPO),
             "LM_ARGUMENTS": subprocess.list2cmdline(["-m", "listmason", "app", str(tables)]), "LM_ICON": str(REPO / "scripts" / "ListMason.ico")})
    if made.returncode:
        print(f"Windows did not make the shortcut: {made.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"{made.stdout.strip()}\n  code:   {REPO}\n  tables: {tables}\n  python: {python}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
