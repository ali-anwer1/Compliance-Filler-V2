# Setup

## 1. Install Python (Windows 11 / 10)

Install **Python 3.11 or newer** (tested with Python 3.14) from python.org or via:

```powershell
winget install Python.Python.3.14
```

Keep the default **tcl/tk and IDLE** component checked so the desktop window works.

---

## 2. Run the setup script

Open PowerShell in the project folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File tools\setup.ps1
```

This does four things in one go:

1. Creates `.venv` and installs the pinned packages from `requirements.txt`.
2. Links `src\` into `.venv`.
3. Builds `src\compliance_agent\gui\icon.ico`.
4. Places the **Compliance Agent v2** shortcut on your Desktop (works with standard and OneDrive-redirected Desktops, alongside v1 without overwriting it).

If you move this folder later, refresh the shortcut with:

```powershell
powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1
```

---

## 3. First start & data folder

Double-click **Compliance Agent v2** on your Desktop (or run `.\.venv\Scripts\pythonw.exe "Compliance Agent.pyw"`).

On first launch, pick where to store your data. The default `C:\Compliance Agent Data` is recommended because it sits directly on your local drive, outside OneDrive and other sync folders that can lock SQLite files.

The chosen path is saved per Windows user in `%APPDATA%\Compliance Agent\location.toml` and can be switched anytime via **Settings → Change data folder…**.

---

## 4. AI setup

- **Cloud (OpenAI — recommended):** Open **Settings → Set API key…** and paste your key. It is saved in **Windows Credential Manager**, never in repo files, settings files, or logs.
- **Local (Ollama — optional):** Install Ollama, pull a model (up to ~8B works comfortably on 16 GB RAM), and select it from the top-bar AI selector.

---

## 5. Importing v1 workbooks (optional)

If you already have Compliance Agent v1 category master or client `.xlsx` workbooks:

- Open the **Start** screen in the app and use **Import v1 master workbook…**, or
- Run from the command line:
  ```powershell
  .\.venv\Scripts\python.exe -m compliance_agent import-legacy "path\to\master.xlsx"
  ```

---

## 6. Backing up and restoring your database

- **Backup:** Open the data folder's `backups/` subfolder or run:
  ```powershell
  .\.venv\Scripts\python.exe -m compliance_agent backup
  ```
- **Restore:** Close any other Compliance Agent windows first, then either click **Settings → Restore backup…** or run:
  ```powershell
  .\.venv\Scripts\python.exe -m compliance_agent restore "C:\Compliance Agent Data\backups\compliance_....db"
  ```
  The tool verifies that the backup is a valid database not newer than the program, saves a safety backup of your current `compliance.db` first, clears old `-wal` / `-shm` files, and restores using SQLite's online backup API.
