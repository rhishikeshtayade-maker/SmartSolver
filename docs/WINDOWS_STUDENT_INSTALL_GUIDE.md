# CCBP SmartSolver — Windows Student Installation Guide

This guide explains how students install and launch the **CCBP SmartSolver Student Production Build** (`SmartSolver-Student.zip`) on Windows 10 / Windows 11.

> **Security Architecture:** The distributed student package runs in **fail-closed `student_prod` mode** (`src/smartsolver/student_build.json`). It contains **no** admin backend code, **no** database files, **no** JWT secrets, and **no** developer API keys. All MCQ and Coding automation stays blocked until your account is active and authorized by the production HTTPS backend.

---

## 1. Prerequisites

1. **Windows 10 or Windows 11 (64-bit)**
2. **Python 3.13 (64-bit)** installed from [python.org](https://www.python.org/downloads/windows/)
   - Check **"Add python.exe to PATH"** during installation.
3. **Google Chrome** installed on your PC.
4. Your **Gemini API Key** (each student uses their own Gemini key, stored locally on their own machine).
5. Your **NxtWave Student ID** (e.g. `N26MH01A033`) and **₹100/month UPI Transaction Reference** after making payment to the owner.

---

## 2. Extract & Install Dependencies

1. Extract `SmartSolver-Student.zip` into a dedicated folder, for example:
   `C:\Users\<YourName>\SmartSolver-Student\`
2. Open **PowerShell** inside that extracted folder and run:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-student.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

> Wait for Playwright Chromium installation to complete without errors before launching.

---

## 3. Launch SmartSolver

Double-click:

- **`Launch SmartSolver Student.bat`**

The launcher automatically:
- Resolves its own extracted folder (`%~dp0`) cleanly from any path.
- Sets `SMARTSOLVER_BUILD_MODE=student_prod` (mandatory backend enforcement).
- Launches `python -m smartsolver.student_app` inside an isolated per-installation configuration directory (`%LOCALAPPDATA%\NxtWave_Solver_Data\installations\inst_<hash>\user_config.json`) protected by an OS single-instance lock (`SingleInstanceLock`).

> **Single-Instance & Multi-Folder Rule:** Do not launch the same extracted folder twice simultaneously—the second window will exit with a clear single-instance warning. SmartSolver locks each installation via an OS file lock plus verified process identity (`pid`, executable path, process name, and Windows creation timestamp), so stale locks left after a crash or Windows PID reuse by unrelated processes (like `svchost.exe`) recover automatically without needing to kill any system process. If you need two completely separate local configs on one Windows PC, extract into a second folder or pass `--config-file <path>`, and sign in with separate accounts (Chromium profiles always stay isolated per student under `profiles\<student_key>\chrome_profile`).

> **QA Safe Verification Mode (`--dry-run`):** When running test or diagnostic portal verification checks, launch with `--dry-run`. SmartSolver displays the **`DRY RUN — DIAGNOSTIC MODE`** banner and diagnostic log indicator while preserving your existing Auto Submit and manual Confirm & Submit behavior unchanged.

---

## 4. First-Time Registration, Manual ₹100 UPI Activation & Sign In

1. Open the **Configuration** tab inside SmartSolver.
2. Confirm **Backend HTTPS URL**:
   - If your package was built with `--backend-url`, this field is prefilled with `https://control.yourdomain.com`.
   - Otherwise, enter the exact `https://` backend URL provided by your administrator (plain `http://` URLs are rejected in production student builds).
3. Enter your **Account Details**:
   - **Full Name** (for new registration)
   - **Email**
   - **Password**
   - **NxtWave Student ID** (bound 1:1 to your account)
   - **₹100 UPI TXN Ref** (your manual ₹100/month UPI transaction reference ID)
4. Click **Register (₹100/mo UPI)**.
   - Your account enters **`pending_payment`** status until the Super Admin verifies your UPI transaction and approves your subscription for 30 days.
5. Once approved, click **Sign In**:
   - Your installation generates a **random Windows DPAPI-protected device identity** (`.device_identity.json`) anchored to your extracted folder (`Single Registered Device` enforcement).
   - Do **not** copy config or `.device_identity.json` files from another folder or another PC—SmartSolver fails closed if an identity file is copied, corrupted, or deleted.
   - If you move to a new PC or reinstall into a different folder later, ask the Super Admin to release your previous device binding before signing in on the new installation.
6. In the **Gemini AI Configuration** card on the **Configuration** tab, paste and save your own **Gemini API Key**.

---

## 5. Renewing or Requesting a NxtWave Student ID Change

- **Monthly Renewal (₹100/month):** Pay ₹100 via UPI, paste the new UPI reference into **₹100 UPI TXN Ref**, and click **Submit ₹100 UPI**. Access resumes as soon as the Super Admin approves it.
- **NxtWave Student ID Change:** Enter the updated NxtWave Student ID and click the Student ID Change request button in **Configuration**. It remains pending until manually approved by the Super Admin.

---

## 6. Fail-Closed Troubleshooting

| Symptom / Status Message | Cause | Resolution |
| :--- | :--- | :--- |
| `Mandatory Backend Required (Fail-Closed)` | Missing or non-HTTPS backend URL | Enter the valid `https://...` backend URL provided by your admin. |
| `Backend unreachable` / network error | Internet offline or control server down | Verify internet access and HTTPS URL; student builds cannot bypass backend verification. |
| `pending_payment` | Manual ₹100 UPI payment not yet approved | Wait for Super Admin verification of your UPI transaction reference. |
| `suspended` or `revoked` or `expired` | Admin suspended/revoked access or 30-day cycle ended | Submit a fresh ₹100 UPI renewal or contact the administrator. |
| `Device mismatch` | Signing in from a different PC or copied installation folder | Ask the Super Admin to click **Release Device** for your account. |
| `Another CCBP SmartSolver instance is already running` | Two windows launched from the same installation/config | Close the active window or wait a moment if recovering from an unexpected crash. |
| `DPAPI device identity ... (fail-closed)` | Missing, corrupted, or copied `.device_identity.json` | Restore the original installation folder or ask the Super Admin to **Release Device** before signing in cleanly. |
| `NxtWave ID mismatch` | Signing in with a different NxtWave ID than your bound account | Use your registered NxtWave ID or request an Admin-approved ID change. |
