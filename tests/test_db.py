import unittest
import os
import sqlite3
import tempfile
from unittest.mock import patch

import db_logic

class TestAttendanceDatabase(unittest.TestCase):
    def setUp(self):
        # Create a temporary database file for isolated testing
        self.test_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self.test_dir.name, "test_attendance.db")
        self.db_patcher = patch("db_logic.DB_PATH", self.test_db_path)
        self.db_patcher.start()
        db_logic.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.test_dir.cleanup()

    def test_database_initialization(self):
        """Test that schema initialization creates required tables."""
        conn = db_logic.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cur.fetchall()]
        conn.close()

        for expected_table in ["students", "classes", "attendance", "settings"]:
            self.assertIn(expected_table, tables, f"Table '{expected_table}' was not created.")

    def test_student_enrollment_and_retrieval(self):
        """Test enrolling a student and verifying record persistence."""
        student_id = db_logic.add_student(
            grno=1001,
            rollno=1,
            name="John Doe",
            std=10,
            section="A",
            gender="Male",
            phoneno="9876543210",
            class_id=None
        )
        self.assertIsNotNone(student_id)

        student = db_logic.get_student_by_id(student_id)
        self.assertIsNotNone(student)
        # Verify student details (name is at index 3 in student tuple)
        self.assertEqual(student[3], "John Doe")
        self.assertEqual(student[1], 1001)

    def test_mark_attendance_and_duplicate_prevention(self):
        """Test marking attendance and verifying duplicate check."""
        student_id = db_logic.add_student(
            grno=1002,
            rollno=2,
            name="Jane Smith",
            std=10,
            section="A",
            gender="Female",
            phoneno="9876543211",
            class_id=None
        )
        today = "2026-11-06"
        time_now = "09:00:00"

        # Initially no attendance
        self.assertFalse(db_logic.check_attendance_exists(student_id, today))

        # Mark attendance
        db_logic.mark_attendance(student_id, today, time_now, status="P")

        # Duplicate check should now return True
        self.assertTrue(db_logic.check_attendance_exists(student_id, today))

if __name__ == "__main__":
    unittest.main()
