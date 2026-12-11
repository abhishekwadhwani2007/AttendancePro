import csv
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import backend
import db_logic


class TestBackendAIAndCampus(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.test_db_path = os.path.join(self.test_dir.name, "test_backend.db")
        self.db_patcher = patch("db_logic.DB_PATH", self.test_db_path)
        self.db_patcher.start()
        db_logic.init_db()

    def tearDown(self):
        self.db_patcher.stop()
        self.test_dir.cleanup()

    def test_models_verified_and_onnx_sessions_load(self):
        ok, issues = backend.verify_models_ready()
        self.assertTrue(ok, f"Model verification issues: {issues}")

        engine = backend.get_face_engine()
        engine.ensure_loaded()
        blank = np.zeros((240, 320, 3), dtype=np.uint8)
        self.assertEqual(engine.detect_faces(blank), [])

        # Verify passive liveness + 106-pt landmark + ArcFace paths execute cleanly.
        bbox = np.array([60.0, 40.0, 220.0, 200.0], dtype=np.float32)
        kps = np.array([[100, 95], [170, 95], [135, 130], [110, 165], [160, 165]], dtype=np.float32)
        score = engine.check_passive_liveness(blank, bbox)
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 1.0)

        # Verify MiniFASNet uses raw [0..255] BGR and returns softmax index 1 (Real class).
        captured_tensor = {}

        class _MockInput:
            name = "input"

        class _MockSpoofSession:
            def get_inputs(self):
                return [_MockInput()]

            def run(self, _out, feed):
                captured_tensor["x"] = feed["input"]
                return [np.array([[0.0, 10.0, 0.0]], dtype=np.float32)]

        bright_frame = np.full((240, 320, 3), 200, dtype=np.uint8)
        orig_session = engine.spoof_session
        try:
            engine.spoof_session = _MockSpoofSession()
            live_p = engine.check_passive_liveness(bright_frame, bbox)
            self.assertGreater(float(captured_tensor["x"].max()), 100.0)
            self.assertGreater(live_p, 0.99)
        finally:
            engine.spoof_session = orig_session

        lmk = engine.extract_landmarks_106(blank, bbox)
        self.assertEqual(lmk["landmarks"].shape, (106, 2))
        emb, aligned = engine.extract_embedding(blank, kps)
        self.assertEqual(emb.shape, (512,))
        self.assertEqual(aligned.shape, (112, 112, 3))

    def test_cosine_similarity_and_ear(self):
        v1 = np.zeros(512, dtype=np.float32)
        v1[0] = 1.0
        v2 = np.zeros(512, dtype=np.float32)
        v2[1] = 1.0
        enrolled = [{"student_id": 7, "name": "Riya", "grno": 701, "embedding": v1}]

        match, sc = backend.cosine_similarity_match(v1, enrolled, threshold=0.45)
        self.assertIsNotNone(match)
        self.assertEqual(match["student_id"], 7)
        self.assertAlmostEqual(sc, 1.0, places=5)

        miss, sc_miss = backend.cosine_similarity_match(v2, enrolled, threshold=0.45)
        self.assertIsNone(miss)
        self.assertAlmostEqual(sc_miss, 0.0, places=5)

        open_eye = np.array([[0, 0], [3, 4], [7, 4], [10, 0], [7, -4], [3, -4]], dtype=np.float32)
        closed_eye = np.array([[0, 0], [3, 0.4], [7, 0.4], [10, 0], [7, -0.4], [3, -0.4]], dtype=np.float32)
        self.assertGreater(backend.compute_ear(open_eye), 0.35)
        self.assertLess(backend.compute_ear(closed_eye), 0.10)

    def test_campus_wifi_ethernet_and_strict_enforcement(self):
        principal_id = db_logic.create_user("admin1", "Pass#123", "super_admin", "Principal")
        principal = db_logic.authenticate_user("admin1", "Pass#123")
        tid = "TERM-TEST123456"

        # Unregistered terminal in strict mode blocks marking.
        db_logic.set_settings_bulk(
            {
                "campus_enforcement": "strict",
                "campus_bssids": "aa:bb:cc:dd:ee:ff",
                "campus_subnets": "10.20.0.0/16",
                "campus_gateway_macs": "11:22:33:44:55:66",
            },
            actor=principal,
        )
        net_wifi = {"connection_type": "wifi", "bssid": "aa:bb:cc:dd:ee:ff", "local_ip": "192.168.1.5", "gateway_mac": ""}
        res_unauth = backend.verify_campus_status(db_logic, net_info=net_wifi, terminal_id=tid)
        self.assertFalse(res_unauth["terminal_authorized"])
        self.assertTrue(res_unauth["network_verified"])
        self.assertFalse(res_unauth["can_mark"])

        # Register terminal -> Wi-Fi BSSID passes.
        db_logic.register_terminal(tid, "Lab 1", is_authorized=True, actor=principal)
        res_wifi = backend.verify_campus_status(db_logic, net_info=net_wifi, terminal_id=tid)
        self.assertTrue(res_wifi["campus_verified"])
        self.assertTrue(res_wifi["can_mark"])

        # Wired Ethernet subnet passes even with no Wi-Fi BSSID.
        net_eth = {"connection_type": "ethernet", "bssid": "", "local_ip": "10.20.4.55", "gateway_mac": "99:99:99:99:99:99"}
        res_eth = backend.verify_campus_status(db_logic, net_info=net_eth, terminal_id=tid)
        self.assertTrue(res_eth["campus_verified"])

        # Off-campus network blocked in strict mode, allowed with warning in warn mode.
        net_home = {"connection_type": "wifi", "bssid": "ff:ff:ff:00:00:01", "local_ip": "172.16.0.10", "gateway_mac": ""}
        res_home_strict = backend.verify_campus_status(db_logic, net_info=net_home, terminal_id=tid)
        self.assertFalse(res_home_strict["campus_verified"])
        self.assertFalse(res_home_strict["can_mark"])

        db_logic.set_setting("campus_enforcement", "warn", actor=principal)
        res_home_warn = backend.verify_campus_status(db_logic, net_info=net_home, terminal_id=tid)
        self.assertFalse(res_home_warn["campus_verified"])
        self.assertTrue(res_home_warn["can_mark"])

    def test_csv_export_sanitization_and_attendance_pct(self):
        out_csv = os.path.join(self.test_dir.name, "report.csv")
        ok = backend.export_to_csv([["=cmd|'/C calc'!A0", "1001", "P"]], ["Name", "GR", "Status"], out_csv)
        self.assertTrue(ok)
        with open(out_csv, "r", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[1][0], "'=cmd|'/C calc'!A0")

        sid = db_logic.add_student(9001, 1, "Maya", 10, "A", "F", "999", 1)
        db_logic.mark_attendance(sid, "2026-12-09", "09:00:00", "P")
        pct = backend.calculate_attendance_percentage(sid, db_logic, days=30)
        self.assertEqual(pct, 100.0)

    def test_validate_face_quality_guards_half_faces_and_blur(self):
        # Sharp textured 640x480 frame
        rng = np.random.default_rng(42)
        sharp = rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)
        good_det = {
            "bbox": np.array([200.0, 120.0, 380.0, 340.0], dtype=np.float32),
            "raw_bbox": np.array([200.0, 120.0, 380.0, 340.0], dtype=np.float32),
            "kps": np.array([[250, 190], [330, 190], [290, 235], [260, 285], [320, 285]], dtype=np.float32),
        }
        ok, msg = backend.validate_face_quality(sharp, good_det, {"yaw_ratio": 0.05}, mode="enroll")
        self.assertTrue(ok, msg)

        # Clipped half-face extending past left edge
        half_det = {
            "bbox": np.array([0.0, 120.0, 140.0, 340.0], dtype=np.float32),
            "raw_bbox": np.array([-45.0, 120.0, 140.0, 340.0], dtype=np.float32),
            "kps": np.array([[5, 190], [85, 190], [45, 235], [15, 285], [75, 285]], dtype=np.float32),
        }
        ok_half, _ = backend.validate_face_quality(sharp, half_det, {"yaw_ratio": 0.05}, mode="enroll")
        self.assertFalse(ok_half)
        ok_half_att, _ = backend.validate_face_quality(sharp, half_det, {"yaw_ratio": 0.05}, mode="attendance")
        self.assertFalse(ok_half_att)

        # Extreme sideways yaw
        ok_yaw, _ = backend.validate_face_quality(sharp, good_det, {"yaw_ratio": 0.68}, mode="enroll")
        self.assertFalse(ok_yaw)

        # Tiny distant face
        tiny_det = {
            "bbox": np.array([280.0, 200.0, 330.0, 260.0], dtype=np.float32),
            "raw_bbox": np.array([280.0, 200.0, 330.0, 260.0], dtype=np.float32),
            "kps": np.array([[295, 220], [315, 220], [305, 235], [297, 248], [313, 248]], dtype=np.float32),
        }
        ok_tiny, _ = backend.validate_face_quality(sharp, tiny_det, {"yaw_ratio": 0.0}, mode="attendance")
        self.assertFalse(ok_tiny)

        # Blurry flat frame rejected in enroll mode
        flat = np.full((480, 640, 3), 128, dtype=np.uint8)
        ok_blur, _ = backend.validate_face_quality(flat, good_det, {"yaw_ratio": 0.0}, mode="enroll")
        self.assertFalse(ok_blur)


if __name__ == "__main__":
    unittest.main()
