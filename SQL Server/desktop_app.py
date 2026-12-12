import os
import sys
import threading
import webbrowser
from dotenv import load_dotenv

# 1. Determine base paths for PyInstaller (.exe) vs normal Python execution
if getattr(sys, 'frozen', False):
    # Path to temporary folder where PyInstaller unpacks templates
    bundle_dir = sys._MEIPASS
    # Path to the actual folder where the .exe sits (to load .env)
    exe_dir = os.path.dirname(sys.executable)
else:
    bundle_dir = os.path.dirname(os.path.abspath(__file__))
    exe_dir = bundle_dir

# Load .env from the same folder as the .exe
load_dotenv(os.path.join(exe_dir, ".env"))

# Import your existing Flask app and point its template folder to bundle_dir
from app import app
app.template_folder = os.path.join(bundle_dir, "templates")

def open_browser():
    """Opens the default web browser 1.5 seconds after the server starts."""
    webbrowser.open_new("http://127.0.0.1:5000")

if __name__ == "__main__":
    print("Starting Text-to-SQL Desktop App...")
    print("Opening browser at http://127.0.0.1:5000 ...")
    threading.Timer(1.5, open_browser).start()
    # Run without debug reloader (reloader causes duplicate processes inside an .exe)
    app.run(host="127.0.0.1", port=5000, debug=False)
