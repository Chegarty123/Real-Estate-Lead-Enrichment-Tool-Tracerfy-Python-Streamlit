# Lead Enrichment Tool — Quick Start

This tool takes your property address list and fills in owner names, phone numbers,
and a Do-Not-Call flag for you.

## One-time setup

1. **Install Python** (skip this if you already have it):
   Go to https://www.python.org/downloads/ and download/install the latest version.
   - **Windows:** during install, check the box that says **"Add Python to PATH"**.
   - **Mac:** just run the installer normally.

That's it for setup — everything else happens automatically.

## Every time you want to use it

- **Mac:** double-click **`run_mac.command`**.
  - If macOS says it can't verify the developer: right-click the file → **Open** →
    click **Open** again in the popup. You only need to do this the first time.
- **Windows:** double-click **`run_windows.bat`**.
  - If Windows shows a blue "Windows protected your PC" screen: click **More info** →
    **Run anyway**. You only need to do this the first time.

A black terminal window will open (that's normal — just leave it running) and your
browser will open the tool automatically. If it doesn't open by itself, go to
**http://localhost:8501** in your browser.

## Using it

1. Upload your CSV or Excel file with property addresses.
2. Confirm the Street/City/State/Zip columns look right (they're usually auto-filled in).
3. Check the cost estimate shown on screen.
4. Click **Run Enrichment** and wait for it to finish.
5. Click **Download full results CSV** to get your enriched list.

When you're done, just close the terminal window (or press Ctrl+C in it) to stop the tool.

## Questions?

Ask Colin — he built this for you and can help troubleshoot.
