# EVE DPS Counter

A Windows desktop tool (Python + tkinter) that reads EVE Online combat log files and shows live incoming/outgoing DPS, totals, graphs, battle history and an abyssal room tracker.

## Ownership
- This is Andrew's own version, branched off the original project by opteryx7. It is now developed independently.
- **Never send anything upstream**: no pull requests, issues or pushes to opteryx7's repository. The only remote is Andrew's own GitHub (`origin`).
- It may become a public repo later. Until then treat it as private.

## Files
- `EVE_DPS.py`: the main program (window, log reading, DPS maths, graphs, history, settings). It's one large file.
- `abyssal_tracker.py`: abyssal room tracker and saved run history.
- `EVE_DPS.spec`: PyInstaller recipe for packaging the program into `EVE_DPS.exe`.
- `EVE_DPS_icon.ico`: app icon.
- `.github/workflows/main.yml`: GitHub Actions job. **Every push to `main` automatically builds `EVE_DPS.exe` and publishes a GitHub Release.** Merging to main therefore means releasing.
- `build/`, `dist/`: PyInstaller output (generated files, not source).

## Running and testing
- Run from source: `py EVE_DPS.py` (needs `pip install pywin32`). The `.py` files *are* the program. There is nothing to unzip; edits take effect the next time it runs.
- Andrew tests with EVE Online open and live combat. After each change, give him a short checklist: what to do in game, and what he should see.
- Read-only by design: the tool only reads local combat logs and writes a small config file to the home directory. Keep it that way: no network calls.

## Building the .exe
- Only package when a version is finished and tested. Day-to-day work runs straight from the `.py` files.
- Locally: `pyinstaller EVE_DPS.spec` creates `dist/EVE_DPS.exe`. GitHub Actions also builds it on push to `main`.

## Conventions
- Follow the git SOP in the global CLAUDE.md (branch per change, test, then merge).
- Match the existing UI style (dark theme, compact layout) when adding panels.
- Supports EN/KO/JP/DE/RU/FR combat logs. Changes to log parsing must keep all languages working.
