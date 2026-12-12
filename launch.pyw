"""Windows launcher for Shooter (used by the installed desktop / Start Menu shortcut).

Sets up the bundled Python runtime (DLL paths, Tcl/Tk), sends output to a log file
(pythonw has no console) and then starts the app.
"""
import os
import runpy
import sys

BASE = os.path.dirname(sys.executable)          # install folder (bundled Python lives here)
HERE = os.path.dirname(os.path.abspath(__file__))  # ...\app
LIB_BIN = os.path.join(BASE, "Library", "bin")

os.environ["PATH"] = os.pathsep.join([BASE, LIB_BIN, os.path.join(BASE, "Scripts"), os.environ.get("PATH", "")])
if hasattr(os, "add_dll_directory"):
    for d in (BASE, LIB_BIN):
        if os.path.isdir(d):
            os.add_dll_directory(d)
for var, sub in (("TCL_LIBRARY", "tcl8.6"), ("TK_LIBRARY", "tk8.6")):
    p = os.path.join(BASE, "Library", "lib", sub)
    if os.path.isdir(p):
        os.environ[var] = p
os.environ.setdefault("SSL_CERT_FILE", os.path.join(BASE, "Library", "ssl", "cacert.pem"))

log_dir = os.path.join(os.environ.get("LOCALAPPDATA", BASE), "Shooter")
os.makedirs(log_dir, exist_ok=True)
if sys.stdout is None or sys.stderr is None:
    _log = open(os.path.join(log_dir, "shooter.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

try:  # own taskbar entry + icon instead of the generic Python one
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HappyArora.Shooter")
except Exception:
    pass

sys.path.insert(0, HERE)
try:
    runpy.run_path(os.path.join(HERE, "shooter.py"), run_name="__main__")
except SystemExit:
    pass
except Exception:
    import traceback
    traceback.print_exc()
    # A fresh update that crashes on start is rolled back to the previous version automatically
    bak = os.path.join(HERE, "shooter.py.bak")
    if os.path.exists(bak) and not os.environ.get("SHOOTER_ROLLED_BACK"):
        import shutil
        import subprocess
        shutil.copy2(bak, os.path.join(HERE, "shooter.py"))
        os.remove(bak)
        os.environ["SHOOTER_ROLLED_BACK"] = "1"
        subprocess.Popen([sys.executable, os.path.abspath(__file__)], cwd=HERE)
        sys.exit(0)
    try:
        import tkinter as tk
        from tkinter import messagebox
        tk.Tk().withdraw()
        messagebox.showerror("Shooter", "Shooter could not start.\n\nDetails were saved to:\n"
                             + os.path.join(log_dir, "shooter.log"))
    except Exception:
        pass
