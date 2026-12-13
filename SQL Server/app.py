# ==============================================================================
# Hybrid Text-to-SQL Prototype (Rule-Based + Google Gemini AI Fallback)
# Backend: Flask + Microsoft SQL Server (AdventureWorks2025) via pyodbc
# ==============================================================================

from flask import Flask, request, render_template
import pyodbc
import re
import os
from dotenv import load_dotenv
from google import genai
from google.genai import types

# Load environment variables (DB_SERVER, DB_NAME, GEMINI_API_KEY) from .env
load_dotenv()

app = Flask(__name__)

# Initialize the official Google Gemini SDK client if an API key is configured
gemini_client = genai.Client() if os.getenv("GEMINI_API_KEY") else None

# ------------------------------------------------------------------------------
# 1. DATABASE CONNECTION HELPER
# ------------------------------------------------------------------------------
def get_db_connection():
    """Creates and returns a pyodbc connection to the local SQL Server instance."""
    server = os.getenv("DB_SERVER", "localhost")
    database = os.getenv("DB_NAME", "AdventureWorks2025")
    trusted = os.getenv("DB_TRUSTED_CONNECTION", "yes").lower() == "yes"

    if trusted:
        # Windows Authentication (uses your current Windows login)
        conn_str = (
            f"DRIVER={{ODBC Driver 18 for SQL Server}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"Trusted_Connection=yes;"
            f"TrustServerCertificate=yes;"
        )
    else:
        # SQL Server Authentication (uses SQL username and password)
        user = os.getenv("DB_USER")
        password = os.getenv("DB_PASSWORD")
        conn_str = (
            f"DRIVER={{ODBC Driver 18 for SQL Server}};"
            f"SERVER={server};"
            f"DATABASE={database};"
            f"UID={user};"
            f"PWD={password};"
            f"Encrypt=yes;TrustServerCertificate=yes;"
        )
    return pyodbc.connect(conn_str)

# ------------------------------------------------------------------------------
# 2. SQL SANITIZATION & READ-ONLY SAFETY LAYER
# ------------------------------------------------------------------------------
def clean_sql(sql):
    """Strips Markdown code fences (```sql ... ```) from LLM-generated output."""
    if not sql:
        return sql
    sql = re.sub(r"```(?:sql|tsql)?", "", sql, flags=re.IGNORECASE)
    return sql.replace("```", "").strip()

def is_safe_sql(sql):
    """
    Validates that generated SQL is strictly read-only before executing it.
    Returns: (is_valid: bool, error_message: str | None)
    """
    if not sql:
        return False, "Empty SQL query."

    normalized = sql.strip().upper()

    # Enforce that queries begin with SELECT or a CTE (WITH)
    if not (normalized.startswith("SELECT") or normalized.startswith("WITH")):
        return False, "Safety Block: Only SELECT or WITH queries are allowed."

    # Prevent stacked multi-statement SQL injection (e.g., SELECT ...; DROP TABLE ...)
    if ";" in normalized.rstrip(";").strip():
        return False, "Safety Block: Multiple SQL statements are not allowed."

    # Block destructive DDL, DML, and administrative T-SQL keywords
    forbidden = [
        "DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE",
        "MERGE", "EXEC", "EXECUTE", "XP_", "SP_", "GRANT", "REVOKE",
        "CREATE", "INTO", "BACKUP", "RESTORE", "SHUTDOWN"
    ]
    for kw in forbidden:
        if re.search(rf"\b{kw}\b", normalized):
            return False, f"Safety Block: Forbidden keyword '{kw}' detected."

    return True, None

# ------------------------------------------------------------------------------
# 3. SCHEMA & FOREIGN-KEY INTROSPECTION (FOR SCHEMA-AWARE PROMPTING)
# ------------------------------------------------------------------------------
def get_database_schema():
    """
    Queries SQL Server's INFORMATION_SCHEMA to extract table and column names
    for core AdventureWorks2025 business schemas.
    """
    schema = {}
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_CATALOG = DB_NAME()
              AND TABLE_SCHEMA IN ('Sales', 'Person', 'Production', 'Purchasing', 'HumanResources')
            ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION;
        """)
        for row in cursor.fetchall():
            full_table = f"{row.TABLE_SCHEMA}.{row.TABLE_NAME}"
            if full_table not in schema:
                schema[full_table] = []
            schema[full_table].append(row.COLUMN_NAME)
        cursor.close()
        conn.close()
    except Exception as e:
        print("SCHEMA INTROSPECTION ERROR:", e)
    return schema

def get_foreign_keys_text():
    """
    Queries SQL Server system catalogs to map parent-child foreign-key joins
    so Gemini knows how tables relate across schemas.
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                OBJECT_SCHEMA_NAME(fk.parent_object_id) + '.' + OBJECT_NAME(fk.parent_object_id) AS ParentTable,
                COL_NAME(fkc.parent_object_id, fkc.parent_column_id) AS ParentColumn,
                OBJECT_SCHEMA_NAME(fk.referenced_object_id) + '.' + OBJECT_NAME(fk.referenced_object_id) AS RefTable,
                COL_NAME(fkc.referenced_object_id, fkc.referenced_column_id) AS RefColumn
            FROM sys.foreign_keys fk
            INNER JOIN sys.foreign_key_columns fkc ON fk.object_id = fkc.constraint_object_id
            WHERE OBJECT_SCHEMA_NAME(fk.parent_object_id) IN ('Sales', 'Person', 'Production', 'Purchasing', 'HumanResources');
        """)
        fks = [
            f"{r.ParentTable}.{r.ParentColumn} -> {r.RefTable}.{r.RefColumn}"
            for r in cursor.fetchall()
        ]
        cursor.close()
        conn.close()
        return "\n".join(fks)
    except Exception as e:
        print("FK INTROSPECTION ERROR:", e)
        return ""

# ------------------------------------------------------------------------------
# 4. AI FALLBACK ENGINE (GOOGLE GEMINI)
# ------------------------------------------------------------------------------
def generate_sql_with_ai(text, schema):
    """Sends natural language + live schema context to Gemini to generate T-SQL."""
    if not gemini_client:
        return None, "AI fallback unavailable: missing GEMINI_API_KEY in .env."

    # Format tables, columns, and foreign keys into prompt context
    schema_text = "\n".join(f"{t}: {', '.join(c)}" for t, c in schema.items())
    fk_text = get_foreign_keys_text()

    system_instruction = (
        "You are a Microsoft SQL Server (T-SQL) expert working with the AdventureWorks2025 database. "
        "Return ONLY valid raw T-SQL. No explanation, no markdown code fences.\n\n"
        "RULES:\n"
        "1. Use T-SQL syntax (use SELECT TOP N instead of LIMIT, GETDATE() instead of NOW()).\n"
        "2. Always qualify tables with their schema name (e.g., Sales.SalesOrderHeader, Person.Person).\n"
        "3. Generate ONLY read-only SELECT or WITH statements.\n\n"
        f"DATABASE SCHEMA:\n{schema_text}\n\n"
        f"FOREIGN KEY RELATIONSHIPS:\n{fk_text}"
    )

    try:
        # Use temperature=0.0 for deterministic, consistent SQL generation
        response = gemini_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=text,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.0,
            ),
        )
        print("GEMINI RAW RESPONSE:", response.text)
        if response.text:
            return response.text.strip(), None
        return None, "Gemini returned an empty response."
    except Exception as e:
        return None, f"Gemini fallback error: {e}"

# ------------------------------------------------------------------------------
# 5. FLASK WEB ROUTES & HYBRID QUERY PIPELINE
# ------------------------------------------------------------------------------
@app.route('/')
def home():
    """Renders the main UI along with the introspected database schema."""
    schema = get_database_schema()
    return render_template("index.html", schema=schema, version="2.0 (SQL Server + Gemini)")

@app.route('/query', methods=['POST'])
def query():
    """
    Processes user input through a 3-stage hybrid pipeline:
      Stage 1: Fast regex rule-based T-SQL matching
      Stage 2: Schema-aware Gemini AI fallback if no rule matches
      Stage 3: Read-only safety validation & SQL Server execution
    """
    raw_text = request.form.get("text", "").strip()
    text = raw_text.lower()
    sql = None
    message = None
    results = []
    schema = get_database_schema()

    # --- STAGE 1: RULE-BASED T-SQL TEMPLATES (Zero LLM token cost) ---
    if "list all customers" in text:
        sql = """
            SELECT TOP 50 c.CustomerID, p.FirstName, p.LastName, c.AccountNumber
            FROM Sales.Customer c
            LEFT JOIN Person.Person p ON c.PersonID = p.BusinessEntityID;
        """
    elif "orders greater than" in text:
        match = re.search(r'greater than (\d+)', text)
        amount = match.group(1) if match else "500"
        sql = f"""
            SELECT TOP 50 SalesOrderID, CustomerID, OrderDate, TotalDue
            FROM Sales.SalesOrderHeader
            WHERE TotalDue > {amount}
            ORDER BY TotalDue DESC;
        """
    elif "customers after" in text:
        match = re.search(r'after (\d{4})', text)
        year = match.group(1) if match else "2011"
        sql = f"""
            SELECT TOP 50 c.CustomerID, p.FirstName, p.LastName, c.ModifiedDate
            FROM Sales.Customer c
            LEFT JOIN Person.Person p ON c.PersonID = p.BusinessEntityID
            WHERE c.ModifiedDate > '{year}-01-01';
        """
    elif "orders for" in text:
        match = re.search(r'orders for ([a-zA-Z]+)', text)
        name = match.group(1).capitalize() if match else ""
        sql = f"""
            SELECT TOP 50 soh.SalesOrderID, p.FirstName, p.LastName, soh.OrderDate, soh.TotalDue
            FROM Sales.SalesOrderHeader soh
            JOIN Sales.Customer c ON soh.CustomerID = c.CustomerID
            JOIN Person.Person p ON c.PersonID = p.BusinessEntityID
            WHERE p.FirstName = '{name}' OR p.LastName = '{name}';
        """
    elif "total sales by customer" in text:
        sql = """
            SELECT TOP 25
                c.CustomerID,
                COALESCE(p.FirstName + ' ' + p.LastName, 'Store Customer') AS CustomerName,
                SUM(soh.TotalDue) AS total_sales
            FROM Sales.SalesOrderHeader soh
            JOIN Sales.Customer c ON soh.CustomerID = c.CustomerID
            LEFT JOIN Person.Person p ON c.PersonID = p.BusinessEntityID
            GROUP BY c.CustomerID, p.FirstName, p.LastName
            ORDER BY total_sales DESC;
        """
    elif "latest" in text and "orders" in text:
        match = re.search(r'latest (\d+)', text)
        limit = match.group(1) if match else "5"
        sql = f"""
            SELECT TOP {limit} SalesOrderID, CustomerID, OrderDate, TotalDue
            FROM Sales.SalesOrderHeader
            ORDER BY OrderDate DESC;
        """
    elif "customers before" in text:
        match = re.search(r'before (\d{4})', text)
        year = match.group(1) if match else "2015"
        sql = f"""
            SELECT TOP 50 c.CustomerID, p.FirstName, p.LastName, c.ModifiedDate
            FROM Sales.Customer c
            LEFT JOIN Person.Person p ON c.PersonID = p.BusinessEntityID
            WHERE c.ModifiedDate < '{year}-01-01';
        """
    elif "orders between" in text:
        match = re.search(r'between (\d+) and (\d+)', text)
        low, high = match.groups() if match else ("100", "500")
        sql = f"""
            SELECT TOP 50 SalesOrderID, CustomerID, OrderDate, TotalDue
            FROM Sales.SalesOrderHeader
            WHERE TotalDue BETWEEN {low} AND {high}
            ORDER BY OrderDate DESC;
        """

    # --- STAGE 2: AI FALLBACK (When no rule matches) ---
    if sql is None:
        sql, ai_error = generate_sql_with_ai(raw_text, schema)
        if ai_error:
            message = ai_error
        elif sql:
            sql = clean_sql(sql)
            message = "AI-generated SQL (Gemini fallback used)."
    else:
        sql = sql.strip()
        message = "Rule-based SQL matched."

    # --- STAGE 3: SAFETY VALIDATION & SQL SERVER EXECUTION ---
    if sql:
        safe, safety_error = is_safe_sql(sql)
        if not safe:
            message = safety_error
        else:
            conn = None
            try:
                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute(sql)
                rows = cursor.fetchall()
                if not rows:
                    message = "No results found for your query."
                else:
                    # Convert pyodbc Row tuples into dictionaries for Jinja rendering
                    column_names = [desc[0] for desc in cursor.description]
                    results = [dict(zip(column_names, row)) for row in rows]
            except Exception as e:
                message = f"SQL execution error: {e}"
            finally:
                if conn:
                    conn.close()

    return render_template(
        "index.html",
        sql=sql,
        results=results,
        message=message,
        schema=schema,
        version="2.0 (SQL Server + Gemini)"
    )

# Start the Flask development server

import sys

def get_env_path():
    if getattr(sys, 'frozen', False):
        return os.path.join(os.path.dirname(sys.executable), ".env")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    global gemini_client
    status_msg = None
    status_ok = True
    env_path = get_env_path()

    db_server = os.getenv("DB_SERVER", "localhost")
    db_name = os.getenv("DB_NAME", "AdventureWorks2025")
    api_key = os.getenv("GEMINI_API_KEY", "")

    if request.method == 'POST':
        action = request.form.get("action", "save")
        db_server = request.form.get("db_server", "localhost").strip()
        db_name = request.form.get("db_name", "AdventureWorks2025").strip()
        api_key = request.form.get("gemini_api_key", "").strip()

        if action == "save":
            with open(env_path, "w") as ef:
                ef.write(f"DB_SERVER={db_server}\n")
                ef.write(f"DB_NAME={db_name}\n")
                ef.write("DB_TRUSTED_CONNECTION=yes\n")
                ef.write(f"GEMINI_API_KEY={api_key}\n")

            os.environ["DB_SERVER"] = db_server
            os.environ["DB_NAME"] = db_name
            os.environ["GEMINI_API_KEY"] = api_key
            gemini_client = genai.Client(api_key=api_key) if api_key else None
            status_msg = "Settings saved! Your database and Gemini key are active."
            status_ok = True

        elif action == "test":
            checks = []
            # 1. Test SQL Server connection with entered values
            try:
                test_conn_str = (
                    f"DRIVER={{ODBC Driver 18 for SQL Server}};"
                    f"SERVER={db_server};"
                    f"DATABASE={db_name};"
                    f"Trusted_Connection=yes;"
                    f"TrustServerCertificate=yes;"
                )
                conn = pyodbc.connect(test_conn_str, timeout=5)
                cursor = conn.cursor()
                cursor.execute("SELECT DB_NAME()")
                connected_db = cursor.fetchone()[0]
                cursor.close()
                conn.close()
                checks.append(f"SQL Server OK (Connected to {connected_db})")
            except Exception as e:
                checks.append(f"SQL Server Failed: {e}")
                status_ok = False

            # 2. Test Gemini API key if provided
            if not api_key:
                checks.append("Gemini API Key: Missing (AI fallback disabled)")
            else:
                try:
                    test_client = genai.Client(api_key=api_key)
                    test_client.models.generate_content(
                        model="gemini-3.5-flash-lite",
                        contents="Reply with OK"
                    )
                    checks.append("Gemini API OK (gemini-3.5-flash-lite ready)")
                except Exception as e:
                    checks.append(f"Gemini API Failed: {e}")
                    status_ok = False

            status_msg = " | ".join(checks)

    return render_template(
        "settings.html",
        db_server=db_server,
        db_name=db_name,
        gemini_api_key=api_key,
        status_msg=status_msg,
        status_ok=status_ok
    )

if __name__ == '__main__':
    print("Connected Schema Tables:", list(get_database_schema().keys())[:5])
    app.run(debug=True)
