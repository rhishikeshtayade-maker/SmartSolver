# CCBP SmartSolver — Windows Student Installation Guide

## Prerequisites

- **Windows 10 / Windows 11 (64-bit)**
- **Python 3.12 or 3.13 (64-bit)** installed from [python.org/downloads/windows](https://www.python.org/downloads/windows/) with **"Add python.exe to PATH"** checked.
- Internet access during installation to download `PySide6`, `httpx`, and `Playwright` Chromium.

## Quick Setup

1. Extract `SmartSolver-OpenSource-Windows.zip` to a permanent folder (for example `C:\SmartSolver`).
2. Double-click **`Install SmartSolver.bat`**.
   - Creates an isolated `.venv` inside the extracted folder.
   - Installs runtime dependencies (`requirements.txt`).
   - Downloads Playwright Chromium if not already installed.
   - Creates the **`CCBP SmartSolver`** Desktop shortcut (OneDrive Desktop supported).
3. Launch SmartSolver using the **`CCBP SmartSolver`** Desktop shortcut or **`Launch SmartSolver.bat`**.

## First-Time Configuration Inside the App

1. Open **Settings**.
2. Enter your **Backend HTTPS URL** (for example `https://YOUR_PROJECT_REF.supabase.co` from your administrator or self-hosted deployment).
3. Sign in or register your Student Account.
4. Paste your **Gemini API Key** (`AIza...`). It is encrypted locally using Windows DPAPI before being saved to `user_config.json`.

## Shortcut Repair & Uninstall

- **Missing or broken Desktop shortcut?** Run **`Repair SmartSolver Desktop Shortcut.bat`**.
- **Remove Desktop shortcut only:** Run **`Remove SmartSolver Desktop Shortcut.bat`**.
- **Uninstall SmartSolver:** Run **`Uninstall SmartSolver.bat`** to remove the Desktop shortcut, `.venv`, and `%LOCALAPPDATA%\SmartSolver\logs`.

## Troubleshooting Logs & Browser Setup

- **Missing Playwright or Chromium error on Launch Browser:**
  Run **`Install SmartSolver.bat`** again, or inside the extracted folder run:
  ```powershell
  .\.venv\Scripts\python.exe -m playwright install chromium
  ```
  SmartSolver dynamically checks for Playwright Chromium, Google Chrome, or Microsoft Edge and uses an isolated application browser profile (`chrome_profile/`) so your personal Chrome profile is never modified.

- If the application fails to open or exits unexpectedly, inspect the rotating crash log at:

```text
%LOCALAPPDATA%\SmartSolver\logs\student-client.log
```
