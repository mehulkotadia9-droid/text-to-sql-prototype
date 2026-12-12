# Hybrid Text-to-SQL Engine (SQL Server + Google Gemini)

A schema-aware Flask application and standalone Windows desktop tool that translates plain-English questions into safe, read-only T-SQL queries for Microsoft SQL Server (`AdventureWorks2025`).

## Download Windows Desktop App (No Python Required)
1. Go to the [Releases Page](https://github.com) and download **`TextToSQL_Release.zip`**.
2. Extract the archive, rename `.env.example` to `.env`, and add your local SQL Server details and `GEMINI_API_KEY`.
3. Double-click **`TextToSQLApp.exe`** to start the server and open the UI at `http://127.0.0.1:5000`.

## Key Capabilities
- **Hybrid Routing:** Matches common patterns via regex rules at zero API cost and routes complex joins to **Google Gemini** (`gemini-3.5-flash-lite`).
- **Live Schema Introspection:** Reads `INFORMATION_SCHEMA` columns and foreign-key links from SQL Server at runtime.
- **Read-Only Guardrails:** Blocks stacked queries and write commands (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `EXEC`).

## Run From Source (Developer Setup)
1. Navigate to the SQL Server folder: `cd "SQL Server"`
2. Install packages: `python -m pip install flask pyodbc google-genai python-dotenv`
3. Create a `.env` file with `DB_SERVER`, `DB_NAME=AdventureWorks2025`, `DB_TRUSTED_CONNECTION=yes`, and `GEMINI_API_KEY`.
4. Launch the app: `python app.py`
