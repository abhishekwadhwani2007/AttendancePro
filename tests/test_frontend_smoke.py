import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import backend
import db_logic
import frontend


class TestFrontendSmoke(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self.test_dir.name, "test_ui.db")
        self.db_patcher = patch("db_logic.DB_PATH", self.test_db_path)
        self.db_patcher.start()
        db_logic.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.test_dir.cleanup()

    def test_first_run_setup_and_rbac_views_render(self):
        cfg = backend.load_config()
        app = frontend.AttendanceProApp(db_logic, backend, cfg)
        try:
            app.withdraw()
            app.update()
            # First run has no super_admin -> setup wizard rendered.
            self.assertFalse(db_logic.has_super_admin())
            self.assertIsNone(app.current_user)

            # Create Principal + Student + Teacher and verify each role view builds cleanly.
            db_logic.create_user("principal", "Secret#123", "super_admin", "Principal")
            principal = db_logic.authenticate_user("principal", "Secret#123")
            app._enter_session(principal)
            app.update()
            self.assertIn("Users", app.nav_btns)
            self.assertIn("Audit", app.nav_btns)
            self.assertIn("Settings", app.nav_btns)

            app.show_students()
            app.show_attendance()
            app.show_reports()
            app.show_classes()
            app.show_users()
            app.show_create_user()
            app.show_audit_logs()
            app.show_settings()
            app.show_change_password(forced=False)
            app.update()

            # Teacher view hides Users, Audit, Settings
            tid = db_logic.create_user("teacher", "Teach#123", "admin", "Teacher", class_ids=[1], actor=principal)
            app._enter_session(principal)
            app.show_assign_classes(tid, "Teacher")
            app.update()
            teacher = db_logic.authenticate_user("teacher", "Teach#123")
            app._enter_session(teacher)
            app.update()
            self.assertNotIn("Users", app.nav_btns)
            self.assertNotIn("Settings", app.nav_btns)

            # Student view renders read-only My Attendance portal + forced password change inline
            sid, creds = db_logic.add_student_with_login(4001, 1, "Dev", 10, "A", "M", "999", 1, actor=principal)
            student_sess = db_logic.authenticate_user(creds["username"], creds["temp_password"])
            app._enter_session(student_sess)
            app.update()
            self.assertEqual(list(app.nav_btns.keys()), ["MyAttendance"])
            app.show_student_portal()
            app.update()
        finally:
            try:
                app._stop_camera()
                app.destroy()
            except Exception:
                pass

    def test_clean_mainloop_shutdown_no_tcl_errors(self):
        script = f"""
import tempfile, os
from unittest.mock import patch
import db_logic, backend, frontend

with tempfile.TemporaryDirectory() as td:
    dbp = os.path.join(td, "exit_test.db")
    with patch("db_logic.DB_PATH", dbp):
        db_logic.init_db()
        db_logic.create_user("principal", "Secret#123", "super_admin", "Principal")
        sess = db_logic.authenticate_user("principal", "Secret#123")
        cfg = backend.load_config()
        app = frontend.AttendanceProApp(db_logic, backend, cfg)
        app.withdraw()
        app._enter_session(sess)
        app.show_attendance()
        app.show_dashboard()
        app.after(150, app._quit)
        app.mainloop()
"""
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("RuntimeError", proc.stderr)
        self.assertNotIn("Tcl_AsyncDelete", proc.stderr)


if __name__ == "__main__":
    unittest.main()
