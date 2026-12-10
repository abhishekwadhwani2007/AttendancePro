"""Entry point for AttendancePro v3.0."""

import traceback

import backend
import db_logic
import frontend


def main() -> None:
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
