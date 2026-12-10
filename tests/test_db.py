import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import db_logic


class TestAttendanceDatabase(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self.test_dir.name, "test_attendance.db")
        self.db_patcher = patch("db_logic.DB_PATH", self.test_db_path)
        self.db_patcher.start()
        db_logic.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.test_dir.cleanup()

    def test_database_initialization(self):
        """Schema initialization creates all v3.0 tables and default settings."""
        conn = db_logic.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cur.fetchall()}
        fk_state = cur.execute("PRAGMA foreign_keys").fetchone()[0]
        conn.close()

        for expected in (
            "students",
            "classes",
            "attendance",
            "settings",
            "users",
            "teacher_classes",
            "terminals",
            "face_embeddings",
            "audit_logs",
        ):
            self.assertIn(expected, tables)
        self.assertEqual(fk_state, 1)
        self.assertEqual(db_logic.get_setting("schema_version"), "3.0")

    def test_student_enrollment_and_retrieval(self):
        """Enrolling a student persists record and auto-provisions read-only login."""
        student_id, creds = db_logic.add_student_with_login(
            grno=1001,
            rollno=1,
            name="John Doe",
            std=10,
            section="A",
            gender="M",
            phoneno="9876543210",
            class_id=1,
        )
        self.assertIsNotNone(student_id)
        self.assertIsNotNone(creds)
        self.assertEqual(creds["username"], "1001")

        student = db_logic.get_student_by_id(student_id)
        self.assertEqual(student[3], "John Doe")
        self.assertEqual(student["grno"], 1001)

        session = db_logic.authenticate_user("1001", creds["temp_password"])
        self.assertIsNotNone(session)
        self.assertEqual(session["role"], "user")
        self.assertEqual(session["student_id"], student_id)
        self.assertTrue(session["must_change_password"])

    def test_mark_attendance_and_duplicate_prevention(self):
        """Marking attendance persists metadata and prevents same-day duplicates."""
        student_id = db_logic.add_student(
            grno=1002,
            rollno=2,
            name="Jane Smith",
            std=10,
            section="A",
            gender="F",
            phoneno="9876543211",
            class_id=1,
        )
        today = "2026-11-06"
        self.assertFalse(db_logic.check_attendance_exists(student_id, today))

        inserted1 = db_logic.mark_attendance(
            student_id,
            today,
            "09:00:00",
            status="P",
            terminal_id="TERM-01",
            campus_verified=True,
            liveness_score=0.92,
            verification_method="auto",
        )
        inserted2 = db_logic.mark_attendance(student_id, today, "09:05:00", status="P")
        self.assertTrue(inserted1)
        self.assertFalse(inserted2)
        self.assertTrue(db_logic.check_attendance_exists(student_id, today))

    def test_auth_and_rbac_scoping(self):
        """Super Admin, Teacher (class-scoped), and Student RBAC rules hold."""
        self.assertFalse(db_logic.has_super_admin())
        principal_id = db_logic.create_user("principal", "Secret#123", "super_admin", "Principal User")
        self.assertTrue(db_logic.has_super_admin())
        principal = db_logic.authenticate_user("principal", "Secret#123")
        self.assertEqual(principal["role"], "super_admin")

        cid_10a = db_logic.add_class("Class 10 - A", "Section A", actor=principal)
        cid_10b = db_logic.add_class("Class 10 - B", "Section B", actor=principal)

        teacher_id = db_logic.create_user(
            "teacher1",
            "Teach#123",
            "admin",
            "Teacher One",
            class_ids=[cid_10a],
            actor=principal,
        )
        teacher = db_logic.authenticate_user("teacher1", "Teach#123")
        self.assertEqual(teacher["assigned_class_ids"], [cid_10a])

        s_a, _ = db_logic.add_student_with_login(2001, 1, "Alice", 10, "A", "F", "111", cid_10a, actor=teacher)
        s_b, _ = db_logic.add_student_with_login(2002, 2, "Bob", 10, "B", "M", "222", cid_10b, actor=principal)

        teacher_students = db_logic.get_all_students(actor=teacher)
        self.assertEqual([r[0] for r in teacher_students], [s_a])

        with self.assertRaises(PermissionError):
            db_logic.add_student(2003, 3, "Eve", 10, "B", "F", "333", cid_10b, actor=teacher)
        with self.assertRaises(PermissionError):
            db_logic.mark_attendance(s_b, "2026-12-10", "09:00:00", actor=teacher)
        with self.assertRaises(ValueError):
            db_logic.set_user_active(principal_id, False, actor=principal)

        self.assertTrue(db_logic.change_password(teacher_id, "Teach#123", "NewTeach#99"))
        self.assertIsNone(db_logic.authenticate_user("teacher1", "Teach#123"))
        self.assertIsNotNone(db_logic.authenticate_user("teacher1", "NewTeach#99"))

    def test_v25_migration_and_deduplication(self):
        """Legacy v2.5 DB migrates safely, backs up .v25.bak, and deduplicates attendance."""
        legacy_db = os.path.join(self.test_dir.name, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.executescript(
            """
            CREATE TABLE classes (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, description TEXT, created_at TEXT);
            CREATE TABLE students (id INTEGER PRIMARY KEY AUTOINCREMENT, grno INTEGER UNIQUE, rollno INTEGER, name TEXT, std INTEGER, section TEXT, gender TEXT, phoneno TEXT, photo_path TEXT, class_id INTEGER, created_at TEXT);
            CREATE TABLE attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER, date TEXT, time TEXT, status TEXT);
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO classes (id, name, description, created_at) VALUES (5, 'Class 10 - A', 'Sec A', '2026-01-01');
            INSERT INTO students (id, grno, rollno, name, std, section, gender, phoneno, class_id, created_at)
                VALUES (1, 501, 1, 'Riya', 10, 'A', 'F', '999', 5, '2026-01-01');
            INSERT INTO attendance (student_id, date, time, status) VALUES (1, '2026-09-01', '09:00:00', 'P');
            INSERT INTO attendance (student_id, date, time, status) VALUES (1, '2026-09-01', '09:05:00', 'P');
            """
        )
        conn.commit()
        conn.close()

        with patch("db_logic.DB_PATH", legacy_db):
            db_logic.init_db()
            self.assertTrue(os.path.exists(f"{legacy_db}.v25.bak"))
            summary = db_logic.get_student_attendance_summary(1)
            self.assertEqual(summary["present_days"], 1)
            self.assertEqual(summary["percentage"], 100.0)

            res = db_logic.bulk_import_students(
                [
                    {"grno": "502", "rollno": "2", "name": "Aarav", "std": "10", "section": "A", "gender": "Male", "phoneno": "888"},
                    {"grno": "bad", "rollno": "3", "name": "Broken", "std": "10", "section": "A", "gender": "M", "phoneno": "777"},
                ]
            )
            self.assertEqual(res["imported"], 1)
            self.assertEqual(res["skipped"], 1)

    def test_face_embeddings_and_backup(self):
        """Face embeddings save normalized vectors by student_id and backup creates valid copy."""
        sid = db_logic.add_student(3001, 1, "Kiran", 10, "A", "M", "555", 1)
        vec = np.ones(512, dtype=np.float32) * 3.0
        db_logic.save_face_embedding(sid, vec, sample_count=8, photo_path="face_dataset/student_1.jpg")
        self.assertTrue(db_logic.has_face_embedding(sid))
        loaded = db_logic.load_all_face_embeddings()
        self.assertEqual(len(loaded), 1)
        self.assertAlmostEqual(float(np.linalg.norm(loaded[0]["embedding"])), 1.0, places=5)

        backup_path = os.path.join(self.test_dir.name, "backups", "snap.db")
        db_logic.backup_database(backup_path)
        self.assertTrue(os.path.exists(backup_path))
        bconn = sqlite3.connect(backup_path)
        cnt = bconn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        bconn.close()
        self.assertEqual(cnt, 1)


if __name__ == "__main__":
    unittest.main()
