"""Entry point for AttendancePro v3.0."""

import ctypes
import os
import traceback

import backend
import db_logic
import frontend


def _set_windows_app_id() -> None:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "abhishekwadhwani.attendancepro.3_0"
            )
        except Exception:
            pass


def main() -> None:
    _set_windows_app_id()
    try:
        db_logic.init_db()
        config = backend.load_config()
        app = frontend.AttendanceProApp(db_logic, backend, config)
        app.mainloop()
    except Exception:
        err = traceback.format_exc()
        backend.logger.critical("Fatal startup error:\n%s", err)
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("AttendancePro Startup Error", err)
            root.destroy()
        except Exception:
            print(err)
        raise


if __name__ == "__main__":
    main()
