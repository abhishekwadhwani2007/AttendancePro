"""AI face pipeline, anti-spoofing liveness, campus verification, TTS worker, and CameraSession."""

import csv
import datetime
import hashlib
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image
import pyttsx3

import db_logic

# ── Paths & Logging ───────────────────────────────────────────────────────────

BASE_DIR = db_logic.BASE_DIR
BUNDLE_DIR = db_logic.BUNDLE_DIR
DATA_DIR = db_logic.DATA_DIR

CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
DATASET_DIR = os.path.join(DATA_DIR, "face_dataset")
LOGS_DIR = os.path.join(DATA_DIR, "logs")
os.makedirs(DATASET_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)


def _find_models_dir() -> str:
    bundled = os.path.join(BUNDLE_DIR, "models")
    if os.path.isdir(bundled):
        return bundled
    local = os.path.join(DATA_DIR, "models")
    os.makedirs(local, exist_ok=True)
    return local


MODELS_DIR = _find_models_dir()

logger = logging.getLogger("attendancepro")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _handler = RotatingFileHandler(
        os.path.join(LOGS_DIR, "attendancepro.log"),
        maxBytes=1_048_576,
        backupCount=3,
        encoding="utf-8",
    )
    _handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(_handler)


# ── Local Machine Config ──────────────────────────────────────────────────────

def load_config() -> dict:
    default = {
        "dataset_dir": DATASET_DIR,
        "camera_index": 0,
        "recognition_threshold": 0.45,
        "samples_per_student": 8,
        "verification_dwell_sec": 1.5,
        "camera_idle_timeout_sec": 120,
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    default.update(loaded)
        except Exception as ex:
            logger.warning("Failed to load config.json: %s", ex)
    return default


def save_config(config: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=4)


def get_camera_index() -> int:
    return int(load_config().get("camera_index", 0))


def face_data_filename(identifier) -> str:
    if isinstance(identifier, int) or str(identifier).isdigit():
        return f"student_{int(identifier)}"
    safe_name = re.sub(r"[^A-Za-z0-9_. -]+", "_", str(identifier).strip()).strip("._ ")
    return safe_name or "student"


def delete_face_data(student_id: int | str) -> None:
    for ext in (".jpg", ".png", ".npy"):
        path = os.path.join(DATASET_DIR, f"{face_data_filename(student_id)}{ext}")
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    if isinstance(student_id, int) or str(student_id).isdigit():
        db_logic.delete_face_embedding(int(student_id))


# ── Queue-Backed Text-to-Speech Worker ────────────────────────────────────────

_PREFERRED_VOICE_KEYWORD = "zira"
_TTS_RATE = 145
_TTS_VOLUME = 0.92
_tts_queue: queue.Queue[str | None] = queue.Queue()
_tts_lock = threading.Lock()
_tts_worker_started = False
_last_spoken: dict[str, float] = {}
tts_enabled = True


def _tts_worker() -> None:
    engine = None
    try:
        engine = pyttsx3.init()
        voices = engine.getProperty("voices") or []
        chosen = next(
            (v for v in voices if _PREFERRED_VOICE_KEYWORD in v.name.lower()),
            voices[0] if voices else None,
        )
        if chosen:
            engine.setProperty("voice", chosen.id)
        engine.setProperty("rate", _TTS_RATE)
        engine.setProperty("volume", _TTS_VOLUME)
    except Exception as ex:
        logger.info("TTS disabled (init failed): %s", ex)
        engine = None

    while True:
        text = _tts_queue.get()
        if text is None:
            break
        if engine is not None:
            try:
                engine.say(str(text))
                engine.runAndWait()
            except Exception as ex:
                logger.warning("TTS playback error: %s", ex)
        _tts_queue.task_done()

    if engine is not None:
        try:
            engine.stop()
        except Exception:
            pass


def _ensure_tts_worker() -> None:
    global _tts_worker_started
    with _tts_lock:
        if not _tts_worker_started:
            t = threading.Thread(target=_tts_worker, daemon=True, name="TTSWorker")
            t.start()
            _tts_worker_started = True


def speak_async(text: str, cooldown_sec: float = 2.5) -> None:
    if not text:
        return
    now = time.monotonic()
    with _tts_lock:
        last = _last_spoken.get(text, 0.0)
        if now - last < cooldown_sec:
            return
        _last_spoken[text] = now
    _ensure_tts_worker()
    if _tts_queue.qsize() < 5:
        _tts_queue.put(str(text))


def speak(text: str) -> None:
    speak_async(text, cooldown_sec=0.0)


def shutdown_tts() -> None:
    with _tts_lock:
        if _tts_worker_started:
            _tts_queue.put(None)


# ── Pure-ONNX Face Recognition & Liveness Engine ──────────────────────────────

EXPECTED_MODEL_SHA256 = {
    "det_500m.onnx": "5e4447f50245bbd7966bd6c0fa52938c61474a04ec7def48753668a9d8b4ea3a",
    "w600k_mbf.onnx": "9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f",
    "2d106det.onnx": "f001b856447c413801ef5c42091ed0cd516fcd21f2d6b79635b1e733a7109dbf",
    "minifasnet_v2.onnx": "d7b3cd9ba8a7ceb13baa8c4720902e27ca3112eff52f926c08804af6b6eecc7b",
}

# Standard InsightFace 5-point reference coordinates on 112x112 canvas.
ARCFACE_DST = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

# 6-point eye contours for Eye Aspect Ratio (EAR) in InsightFace 106-pt schema.
LEFT_EYE_IDX = [35, 41, 42, 39, 37, 36]
RIGHT_EYE_IDX = [89, 95, 96, 93, 91, 90]


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_models_ready(models_dir: str = MODELS_DIR) -> tuple[bool, list[str]]:
    missing_or_corrupt: list[str] = []
    for name, expected_hash in EXPECTED_MODEL_SHA256.items():
        path = os.path.join(models_dir, name)
        if not os.path.isfile(path):
            missing_or_corrupt.append(f"{name} (missing)")
            continue
        if expected_hash and _sha256_file(path) != expected_hash:
            missing_or_corrupt.append(f"{name} (checksum mismatch)")
    return len(missing_or_corrupt) == 0, missing_or_corrupt


def _nms_boxes(dets: np.ndarray, iou_thresh: float = 0.4) -> list[int]:
    x1, y1, x2, y2, scores = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = (x2 - x1 + 1.0) * (y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1.0)
        h = np.maximum(0.0, yy2 - yy1 + 1.0)
        inter = w * h
        ovr = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        inds = np.where(ovr <= iou_thresh)[0]
        order = order[inds + 1]
    return keep


def compute_ear(eye_pts: np.ndarray) -> float:
    """Compute Eye Aspect Ratio from 6 ordered contour points [outer, top1, top2, inner, bot2, bot1]."""
    p1, p2, p3, p4, p5, p6 = eye_pts
    v1 = float(np.linalg.norm(p2 - p6))
    v2 = float(np.linalg.norm(p3 - p5))
    horiz = float(np.linalg.norm(p1 - p4))
    if horiz <= 1e-6:
        return 0.0
    return (v1 + v2) / (2.0 * horiz)


def align_face(frame_bgr: np.ndarray, kps: np.ndarray, image_size: int = 112) -> np.ndarray:
    """Affine-align a face using 5 landmarks to ArcFace 112x112 coordinates."""
    src = np.asarray(kps, dtype=np.float32).reshape(5, 2)
    dst = ARCFACE_DST * (image_size / 112.0)
    M, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.LMEDS)
    if M is None:
        return cv2.resize(frame_bgr, (image_size, image_size))
    return cv2.warpAffine(frame_bgr, M, (image_size, image_size), borderValue=0)


def cosine_similarity_match(
    query_vec: np.ndarray,
    enrolled: list[dict],
    threshold: float = 0.45,
) -> tuple[dict | None, float]:
    """Match normalized 512-D embedding against enrolled gallery via vectorized dot product."""
    if not enrolled:
        return None, 0.0
    q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
    q_norm = float(np.linalg.norm(q))
    if q_norm <= 1e-8:
        return None, 0.0
    q = q / q_norm
    matrix = np.stack([item["embedding"] for item in enrolled], axis=0)
    sims = matrix @ q
    best_idx = int(np.argmax(sims))
    best_score = float(sims[best_idx])
    if best_score >= threshold:
        return enrolled[best_idx], best_score
    return None, best_score


class FaceEngine:
    """Singleton-style ONNX Runtime pipeline: SCRFD + ArcFace + MiniFASNet + 2d106det."""

    def __init__(self, models_dir: str = MODELS_DIR):
        self.models_dir = models_dir
        self._lock = threading.Lock()
        self._initialized = False
        self._center_cache: dict[tuple[int, int, int], np.ndarray] = {}
        self.det_session = None
        self.rec_session = None
        self.spoof_session = None
        self.lmk_session = None

    def ensure_loaded(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            ok, issues = verify_models_ready(self.models_dir)
            if not ok:
                raise FileNotFoundError(
                    "Required ONNX models are missing or failed SHA-256 verification: "
                    + ", ".join(issues)
                    + ". Run 'python scripts/download_models.py'."
                )
            opts = ort.SessionOptions()
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
            providers = ["CPUExecutionProvider"]

            self.det_session = ort.InferenceSession(
                os.path.join(self.models_dir, "det_500m.onnx"), sess_options=opts, providers=providers
            )
            self.rec_session = ort.InferenceSession(
                os.path.join(self.models_dir, "w600k_mbf.onnx"), sess_options=opts, providers=providers
            )
            self.spoof_session = ort.InferenceSession(
                os.path.join(self.models_dir, "minifasnet_v2.onnx"), sess_options=opts, providers=providers
            )
            self.lmk_session = ort.InferenceSession(
                os.path.join(self.models_dir, "2d106det.onnx"), sess_options=opts, providers=providers
            )
            self._initialized = True
            logger.info("FaceEngine ONNX models loaded successfully from %s", self.models_dir)

    def _anchor_centers(self, height: int, width: int, stride: int, num_anchors: int = 2) -> np.ndarray:
        key = (height, width, stride)
        if key not in self._center_cache:
            anchor_centers = np.stack(np.mgrid[:height, :width][::-1], axis=-1).astype(np.float32)
            anchor_centers = (anchor_centers * stride).reshape((-1, 2))
            if num_anchors > 1:
                anchor_centers = np.stack([anchor_centers] * num_anchors, axis=1).reshape((-1, 2))
            self._center_cache[key] = anchor_centers
        return self._center_cache[key]

    def detect_faces(
        self,
        frame_bgr: np.ndarray,
        input_size: tuple[int, int] = (640, 640),
        det_thresh: float = 0.50,
    ) -> list[dict]:
        """Detect faces + 5 keypoints via SCRFD (det_500m.onnx)."""
        self.ensure_loaded()
        in_w, in_h = input_size
        im_ratio = float(frame_bgr.shape[0]) / max(1, frame_bgr.shape[1])
        model_ratio = float(in_h) / float(in_w)
        if im_ratio > model_ratio:
            new_h = in_h
            new_w = max(1, int(new_h / im_ratio))
        else:
            new_w = in_w
            new_h = max(1, int(new_w * im_ratio))
        det_scale = float(new_h) / max(1, frame_bgr.shape[0])

        resized = cv2.resize(frame_bgr, (new_w, new_h))
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[:new_h, :new_w, :] = resized

        blob = cv2.dnn.blobFromImage(
            canvas, 1.0 / 128.0, (in_w, in_h), (127.5, 127.5, 127.5), swapRB=True
        )
        in_name = self.det_session.get_inputs()[0].name
        net_outs = self.det_session.run(None, {in_name: blob})

        strides = [8, 16, 32]
        fmc = 3
        scores_list, bboxes_list, kpss_list = [], [], []
        for idx, stride in enumerate(strides):
            scores = net_outs[idx]
            bbox_preds = net_outs[idx + fmc] * stride
            kps_preds = net_outs[idx + fmc * 2] * stride
            feat_h, feat_w = in_h // stride, in_w // stride
            centers = self._anchor_centers(feat_h, feat_w, stride, num_anchors=2)

            pos_inds = np.where(scores >= det_thresh)[0]
            if pos_inds.size == 0:
                continue

            x1 = centers[:, 0] - bbox_preds[:, 0]
            y1 = centers[:, 1] - bbox_preds[:, 1]
            x2 = centers[:, 0] + bbox_preds[:, 2]
            y2 = centers[:, 1] + bbox_preds[:, 3]
            boxes = np.stack([x1, y1, x2, y2], axis=-1)[pos_inds]

            kps = np.empty_like(kps_preds)
            for k in range(5):
                kps[:, 2 * k] = centers[:, 0] + kps_preds[:, 2 * k]
                kps[:, 2 * k + 1] = centers[:, 1] + kps_preds[:, 2 * k + 1]

            scores_list.append(scores[pos_inds])
            bboxes_list.append(boxes)
            kpss_list.append(kps[pos_inds].reshape(-1, 5, 2))

        if not scores_list:
            return []

        scores_all = np.vstack(scores_list).ravel()
        bboxes_all = np.vstack(bboxes_list) / det_scale
        kpss_all = np.vstack(kpss_list) / det_scale

        pre_det = np.hstack((bboxes_all, scores_all[:, None])).astype(np.float32)
        keep = _nms_boxes(pre_det, iou_thresh=0.40)

        h_img, w_img = frame_bgr.shape[:2]
        results = []
        for idx in keep:
            x1, y1, x2, y2, sc = pre_det[idx]
            raw_box = np.array([x1, y1, x2, y2], dtype=np.float32)
            box = np.array(
                [
                    max(0.0, x1),
                    max(0.0, y1),
                    min(float(w_img), x2),
                    min(float(h_img), y2),
                ],
                dtype=np.float32,
            )
            results.append({"bbox": box, "raw_bbox": raw_box, "score": float(sc), "kps": kpss_all[idx]})

        results.sort(
            key=lambda d: (d["bbox"][2] - d["bbox"][0]) * (d["bbox"][3] - d["bbox"][1]),
            reverse=True,
        )
        return results

    def extract_embedding(self, frame_bgr: np.ndarray, kps: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Align face and extract unit L2-normalized 512-D ArcFace embedding."""
        self.ensure_loaded()
        aligned = align_face(frame_bgr, kps, 112)
        blob = cv2.dnn.blobFromImage(
            aligned, 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True
        )
        in_name = self.rec_session.get_inputs()[0].name
        emb = self.rec_session.run(None, {in_name: blob})[0][0].astype(np.float32)
        norm = float(np.linalg.norm(emb))
        if norm > 0:
            emb = emb / norm
        return emb, aligned

    def check_passive_liveness(self, frame_bgr: np.ndarray, bbox: np.ndarray) -> float:
        """Run MiniFASNet-V2 (2.7x shifted crop, 80x80 BGR [0, 255]) -> P(live) at index 1."""
        self.ensure_loaded()
        src_h, src_w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = [float(v) for v in bbox]
        box_w = max(1.0, x2 - x1)
        box_h = max(1.0, y2 - y1)
        scale = min((src_h - 1) / box_h, min((src_w - 1) / box_w, 2.7))
        new_w = box_w * scale
        new_h = box_h * scale
        cx = x1 + box_w / 2.0
        cy = y1 + box_h / 2.0

        left = cx - new_w / 2.0
        top = cy - new_h / 2.0
        right = cx + new_w / 2.0
        bottom = cy + new_h / 2.0

        # Match upstream Silent-Face-Anti-Spoofing CropImage._get_new_box edge shifting
        if left < 0:
            right -= left
            left = 0.0
        if top < 0:
            bottom -= top
            top = 0.0
        if right > src_w - 1:
            left -= right - src_w + 1
            right = float(src_w - 1)
        if bottom > src_h - 1:
            top -= bottom - src_h + 1
            bottom = float(src_h - 1)

        left_i, top_i = max(0, int(left)), max(0, int(top))
        right_i, bottom_i = min(src_w - 1, int(right)), min(src_h - 1, int(bottom))
        crop = frame_bgr[top_i : bottom_i + 1, left_i : right_i + 1]
        if crop.size == 0:
            return 0.0
        resized = cv2.resize(crop, (80, 80)).astype(np.float32)  # raw [0, 255] BGR
        nchw = np.transpose(resized, (2, 0, 1))[None, ...]
        in_name = self.spoof_session.get_inputs()[0].name
        logits = self.spoof_session.run(None, {in_name: nchw})[0][0]
        exp_l = np.exp(logits - np.max(logits))
        probs = exp_l / np.sum(exp_l)
        return float(probs[1])  # Upstream class 1 = Live/Real face

    def extract_landmarks_106(self, frame_bgr: np.ndarray, bbox: np.ndarray) -> dict:
        """Run 2d106det.onnx and return landmarks, EAR, and head yaw symmetry ratio."""
        self.ensure_loaded()
        x1, y1, x2, y2 = [float(v) for v in bbox]
        w = max(1.0, x2 - x1)
        h = max(1.0, y2 - y1)
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        scale = 192.0 / (max(w, h) * 1.5)

        M = np.array(
            [
                [scale, 0.0, 96.0 - cx * scale],
                [0.0, scale, 96.0 - cy * scale],
            ],
            dtype=np.float32,
        )
        warped = cv2.warpAffine(frame_bgr, M, (192, 192), borderValue=0)
        blob = cv2.dnn.blobFromImage(warped, 1.0, (192, 192), (0.0, 0.0, 0.0), swapRB=True)
        in_name = self.lmk_session.get_inputs()[0].name
        pred = self.lmk_session.run(None, {in_name: blob})[0][0].reshape((-1, 2))
        pts_192 = (pred + 1.0) * 96.0
        inv_M = cv2.invertAffineTransform(M)
        ones = np.ones((pts_192.shape[0], 1), dtype=np.float32)
        pts_frame = (np.hstack([pts_192, ones]) @ inv_M.T).astype(np.float32)

        ear_left = compute_ear(pts_frame[LEFT_EYE_IDX])
        ear_right = compute_ear(pts_frame[RIGHT_EYE_IDX])
        ear = (ear_left + ear_right) / 2.0

        # Nose tip (idx 86) relative to outer eye corners (idx 35, 89) -> yaw proxy in [-1, 1]
        left_corner = pts_frame[35]
        right_corner = pts_frame[89]
        nose = pts_frame[86]
        d_left = float(np.linalg.norm(nose[:1] - left_corner[:1]))
        d_right = float(np.linalg.norm(right_corner[:1] - nose[:1]))
        denom = max(1e-5, d_left + d_right)
        yaw_ratio = (d_left - d_right) / denom

        return {"landmarks": pts_frame, "ear": float(ear), "yaw_ratio": float(yaw_ratio)}


_ENGINE = FaceEngine()


def get_face_engine() -> FaceEngine:
    return _ENGINE


def validate_face_quality(
    frame_bgr: np.ndarray,
    detection: dict,
    lmk_info: dict,
    mode: str = "enroll",
) -> tuple[bool, str]:
    """Reject clipped half-faces, tiny faces, extreme sideways poses, and severe blur."""
    h_img, w_img = frame_bgr.shape[:2]
    raw_box = detection.get("raw_bbox", detection["bbox"])
    rx1, ry1, rx2, ry2 = [float(v) for v in raw_box]
    margin_tol = -6.0
    if rx1 < margin_tol or ry1 < margin_tol or rx2 > (w_img - margin_tol) or ry2 > (h_img - margin_tol):
        return False, "Show full face inside the frame"

    kps = np.asarray(detection["kps"], dtype=np.float32).reshape(5, 2)
    kps_margin = 12.0
    if (
        np.any(kps[:, 0] < kps_margin)
        or np.any(kps[:, 0] > w_img - kps_margin)
        or np.any(kps[:, 1] < kps_margin)
        or np.any(kps[:, 1] > h_img - kps_margin)
    ):
        return False, "Center full face inside the frame"

    bx1, by1, bx2, by2 = [float(v) for v in detection["bbox"]]
    bw = bx2 - bx1
    bh = by2 - by1
    if bw < max(85.0, 0.13 * w_img) or bh < max(85.0, 0.15 * h_img):
        return False, "Move closer to the camera"

    yaw = abs(float(lmk_info.get("yaw_ratio", 0.0)))
    max_yaw = 0.42 if mode == "enroll" else 0.55
    if yaw > max_yaw:
        return False, "Look straight at the camera"

    if mode == "enroll":
        crop = frame_bgr[max(0, int(by1)) : min(h_img, int(by2)), max(0, int(bx1)) : min(w_img, int(bx2))]
        if crop.size == 0:
            return False, "Show full face inside the frame"
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        if sharpness < 25.0:
            return False, "Hold still — image is too blurry"

    return True, "OK"


# ── Campus Presence Verification (Terminal + Wi-Fi BSSID + Ethernet LAN) ──────

def get_terminal_id() -> str:
    """Return a stable, hashed machine identifier for this PC."""
    raw_id = ""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as k:
                val, _ = winreg.QueryValueEx(k, "MachineGuid")
                raw_id = str(val)
        except Exception:
            raw_id = ""
    if not raw_id:
        raw_id = f"{platform.node()}-{uuid.getnode()}"
    digest = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:12].upper()
    return f"TERM-{digest}"


def _run_silent(cmd: list[str], timeout: int = 4) -> str:
    kwargs = {"capture_output": True, "text": True, "timeout": timeout}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, **kwargs)
        return proc.stdout or ""
    except Exception:
        return ""


def _normalize_mac(mac: str) -> str:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", mac or "").lower()
    if len(cleaned) != 12:
        return ""
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def inspect_campus_network() -> dict:
    """Inspect active Wi-Fi BSSID/SSID and Ethernet/LAN IP + default gateway MAC."""
    info = {
        "connection_type": "offline",
        "ssid": "",
        "bssid": "",
        "local_ip": "",
        "gateway_ip": "",
        "gateway_mac": "",
    }

    if os.name == "nt":
        wlan_out = _run_silent(["netsh", "wlan", "show", "interfaces"])
        state_m = re.search(r"State\s*:\s*(.+)", wlan_out, re.IGNORECASE)
        if state_m and "connected" in state_m.group(1).lower() and "disconnected" not in state_m.group(1).lower():
            ssid_m = re.search(r"^\s*SSID\s*:\s*(.+)$", wlan_out, re.IGNORECASE | re.MULTILINE)
            bssid_m = re.search(r"^\s*(?:AP\s+)?BSSID\s*:\s*([0-9a-fA-F:\-]+)", wlan_out, re.IGNORECASE | re.MULTILINE)
            if ssid_m:
                info["ssid"] = ssid_m.group(1).strip()
            if bssid_m:
                info["bssid"] = _normalize_mac(bssid_m.group(1))
            info["connection_type"] = "wifi"

        # Default gateway & local interface IP via route print 0.0.0.0
        route_out = _run_silent(["route", "print", "0.0.0.0"])
        route_m = re.search(
            r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)",
            route_out,
        )
        if route_m:
            info["gateway_ip"] = route_m.group(1)
            info["local_ip"] = route_m.group(2)
            if info["connection_type"] == "offline":
                info["connection_type"] = "ethernet"

            arp_out = _run_silent(["arp", "-a", info["gateway_ip"]])
            mac_m = re.search(r"([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){4})", arp_out)
            if mac_m:
                info["gateway_mac"] = _normalize_mac(mac_m.group(1))

    if not info["local_ip"]:
        try:
            import socket
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            info["local_ip"] = s.getsockname()[0]
            s.close()
            if info["connection_type"] == "offline":
                info["connection_type"] = "lan"
        except Exception:
            pass

    return info


def _split_csv_list(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def verify_campus_status(db_module=db_logic, net_info: dict | None = None, terminal_id: str | None = None) -> dict:
    """Evaluate terminal authorization + Wi-Fi BSSID / Ethernet subnet / gateway MAC."""
    tid = terminal_id or get_terminal_id()
    net = net_info if net_info is not None else inspect_campus_network()
    settings = db_module.get_all_settings()

    term_row = db_module.get_terminal(tid)
    term_authorized = bool(term_row and term_row["is_authorized"])

    allowed_bssids = {_normalize_mac(b) for b in _split_csv_list(settings.get("campus_bssids", ""))} - {""}
    allowed_gw_macs = {_normalize_mac(m) for m in _split_csv_list(settings.get("campus_gateway_macs", ""))} - {""}
    allowed_subnets = _split_csv_list(settings.get("campus_subnets", ""))

    network_checks_configured = bool(allowed_bssids or allowed_gw_macs or allowed_subnets)
    network_verified = False
    match_reason = []

    if net.get("bssid") and net["bssid"] in allowed_bssids:
        network_verified = True
        match_reason.append(f"Wi-Fi BSSID ({net['bssid']})")
    if net.get("gateway_mac") and net["gateway_mac"] in allowed_gw_macs:
        network_verified = True
        match_reason.append(f"Gateway MAC ({net['gateway_mac']})")
    if net.get("local_ip") and allowed_subnets:
        try:
            ip_obj = ipaddress.ip_address(net["local_ip"])
            for cidr in allowed_subnets:
                try:
                    if ip_obj in ipaddress.ip_network(cidr, strict=False):
                        network_verified = True
                        match_reason.append(f"Subnet ({cidr})")
                        break
                except ValueError:
                    continue
        except ValueError:
            pass

    if not network_checks_configured:
        # Until Super Admin configures campus Wi-Fi/LAN rules, network check is unconfigured.
        network_verified = False

    enforcement = settings.get("campus_enforcement", "warn").lower()
    campus_verified = term_authorized and network_verified
    can_mark = campus_verified if enforcement == "strict" else True

    if campus_verified:
        reason = "On Campus: " + ", ".join(match_reason)
    elif not term_authorized and not network_verified:
        reason = "Unregistered terminal & campus network not matched"
    elif not term_authorized:
        reason = "Terminal not authorized by Principal"
    elif not network_checks_configured:
        reason = "Campus Wi-Fi BSSID / LAN subnet not configured yet"
    else:
        reason = "Off-campus network detected"

    return {
        "terminal_id": tid,
        "terminal_label": term_row["label"] if term_row else "Unregistered PC",
        "terminal_authorized": term_authorized,
        "network_verified": network_verified,
        "network_configured": network_checks_configured,
        "campus_verified": campus_verified,
        "enforcement": enforcement,
        "can_mark": can_mark,
        "reason": reason,
        **net,
    }


def current_network_subnet_cidr(local_ip: str) -> str:
    if not local_ip:
        return ""
    try:
        net = ipaddress.ip_network(f"{local_ip}/24", strict=False)
        return str(net)
    except ValueError:
        return ""


# ── Embedded Camera Session Controller (Tkinter-Friendly) ─────────────────────

def _draw_rounded_rect(img, pt1, pt2, color, thickness, r=12):
    x1, y1 = int(pt1[0]), int(pt1[1])
    x2, y2 = int(pt2[0]), int(pt2[1])
    r = max(2, min(r, abs(x2 - x1) // 4, abs(y2 - y1) // 4))
    cv2.line(img, (x1 + r, y1), (x2 - r, y1), color, thickness)
    cv2.line(img, (x1 + r, y2), (x2 - r, y2), color, thickness)
    cv2.line(img, (x1, y1 + r), (x1, y2 - r), color, thickness)
    cv2.line(img, (x2, y1 + r), (x2, y2 - r), color, thickness)
    cv2.ellipse(img, (x1 + r, y1 + r), (r, r), 180, 0, 90, color, thickness)
    cv2.ellipse(img, (x2 - r, y1 + r), (r, r), 270, 0, 90, color, thickness)
    cv2.ellipse(img, (x1 + r, y2 - r), (r, r), 90, 0, 90, color, thickness)
    cv2.ellipse(img, (x2 - r, y2 - r), (r, r), 0, 0, 90, color, thickness)


class CameraSession:
    """Background webcam + ONNX inference loop feeding RGB PIL frames to CustomTkinter."""

    def __init__(
        self,
        mode: str,
        db_module=db_logic,
        actor: dict | None = None,
        student_id: int | None = None,
        student_name: str = "",
        samples_target: int = 8,
        campus_status: dict | None = None,
        on_enroll_complete=None,
        on_attendance_marked=None,
    ):
        self.mode = mode  # "enroll" | "attendance"
        self.db = db_module
        self.actor = actor
        self.student_id = student_id
        self.student_name = student_name
        self.samples_target = max(3, int(samples_target))
        self.campus_status = campus_status or verify_campus_status(db_module)
        self.on_enroll_complete = on_enroll_complete
        self.on_attendance_marked = on_attendance_marked

        self._engine = get_face_engine()
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._infer_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._infer_thread: threading.Thread | None = None

        self._latest_image: Image.Image | None = None
        self._pending_frame: np.ndarray | None = None
        self._overlay: dict | None = None
        self._state: dict = {
            "running": False,
            "paused_idle": False,
            "error": None,
            "status_text": "Initializing camera...",
            "status_kind": "info",
            "frame_seq": 0,
            "matched_student": None,
            "match_score": 0.0,
            "liveness_score": 0.0,
            "liveness_ok": False,
            "blink_detected": False,
            "dwell_progress": 0.0,
            "samples_captured": 0,
            "samples_target": self.samples_target,
            "enroll_saved": False,
            "marked_today_list": [],
        }

        self._gallery: list[dict] = []
        self._marked_ids: set[int] = set()
        self._enroll_embeddings: list[np.ndarray] = []
        self._best_thumb: np.ndarray | None = None
        self._dwell_student_id: int | None = None
        self._dwell_start: float | None = None
        self._ear_low_frames = 0
        self._blink_seen_at: float = 0.0
        self._yaw_history: list[float] = []
        self._last_face_at: float = time.monotonic()
        self._last_enroll_sample_at: float = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._infer_event.clear()
        if self.mode == "attendance":
            self._gallery = self.db.load_all_face_embeddings(actor=self.actor)
            today = str(datetime.date.today())
            self._marked_ids = {
                item["student_id"]
                for item in self._gallery
                if self.db.check_attendance_exists(item["student_id"], today)
            }
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name=f"Camera-{self.mode}")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._infer_event.set()
        if self._infer_thread and self._infer_thread.is_alive():
            self._infer_thread.join(timeout=2.0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        with self._lock:
            self._state["running"] = False

    def resume_from_idle(self) -> None:
        with self._lock:
            self._state["paused_idle"] = False
            self._last_face_at = time.monotonic()
            self._state["status_text"] = "Camera resumed — scanning..."
            self._state["status_kind"] = "info"

    def get_latest(self) -> tuple[Image.Image | None, dict]:
        with self._lock:
            return self._latest_image, dict(self._state)

    def manual_mark_current(self) -> tuple[bool, str]:
        """Trigger manual Mark Present for the currently verified live matched student."""
        with self._lock:
            matched = self._state.get("matched_student")
            live_ok = bool(self._state.get("liveness_ok"))
            live_score = float(self._state.get("liveness_score", 0.0))
        if not matched:
            return False, "No recognized student in front of camera."
        if not live_ok:
            return False, "Liveness check not passed yet — please look naturally at the camera."
        return self._commit_attendance(matched, live_score, method="manual_verified")

    def _commit_attendance(self, matched: dict, liveness_score: float, method: str) -> tuple[bool, str]:
        sid = matched["student_id"]
        name = matched["name"]
        if not self.campus_status.get("can_mark", True):
            return False, f"Blocked: {self.campus_status.get('reason', 'Off campus')}"

        today = str(datetime.date.today())
        now_time = datetime.datetime.now().strftime("%H:%M:%S")
        inserted = self.db.mark_attendance(
            student_id=sid,
            date=today,
            time=now_time,
            status="P",
            marked_by_user_id=self.actor.get("id") if self.actor else None,
            terminal_id=self.campus_status.get("terminal_id"),
            campus_verified=bool(self.campus_status.get("campus_verified")),
            liveness_score=round(float(liveness_score), 3),
            verification_method=method,
            actor=self.actor,
        )
        if inserted:
            self._marked_ids.add(sid)
            speak_async(f"{name} Present")
            entry = {"student_id": sid, "name": name, "grno": matched["grno"], "time": now_time}
            with self._lock:
                self._state["marked_today_list"] = [entry] + self._state["marked_today_list"]
                self._state["status_text"] = f"Marked Present: {name}"
                self._state["status_kind"] = "success"
            if self.on_attendance_marked:
                try:
                    self.on_attendance_marked(entry)
                except Exception:
                    pass
            return True, f"Marked Present: {name}"
        self._marked_ids.add(sid)
        return False, f"{name} is already marked today."

    def _open_capture(self, cam_idx: int):
        if os.name == "nt":
            cap = cv2.VideoCapture(cam_idx, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(cam_idx)
        else:
            cap = cv2.VideoCapture(cam_idx)
        if cap and cap.isOpened():
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)
        return cap

    def _run_loop(self) -> None:
        cap = None
        try:
            self._engine.ensure_loaded()
            cam_idx = get_camera_index()
            cap = self._open_capture(cam_idx)
            if not cap or not cap.isOpened():
                with self._lock:
                    self._state["error"] = f"Cannot open webcam (index {cam_idx}). Check Settings or camera permissions."
                    self._state["status_text"] = "Camera unavailable"
                    self._state["status_kind"] = "error"
                return

            with self._lock:
                self._state["running"] = True
                self._state["status_text"] = (
                    f"Look at camera to capture ({self.student_name})"
                    if self.mode == "enroll"
                    else "Scanning for verified student..."
                )

            self._infer_thread = threading.Thread(
                target=self._inference_loop, daemon=True, name=f"Infer-{self.mode}"
            )
            self._infer_thread.start()

            while not self._stop_event.is_set():
                with self._lock:
                    is_paused = self._state["paused_idle"]
                if is_paused:
                    time.sleep(0.12)
                    continue

                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.02)
                    continue

                frame = cv2.flip(frame, 1)

                with self._infer_lock:
                    self._pending_frame = frame.copy()
                self._infer_event.set()

                with self._lock:
                    ov = dict(self._overlay) if self._overlay else None
                if ov and (time.monotonic() - ov.get("ts", 0.0)) <= 0.6:
                    x1, y1, x2, y2 = ov["coords"]
                    col = ov["color"]
                    _draw_rounded_rect(frame, (x1, y1), (x2, y2), col, 2)
                    cv2.putText(frame, ov["label"], (x1, max(24, y1 - 10)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.62, col, 2)

                self._publish_frame(frame)
                time.sleep(0.01)

        except Exception as ex:
            logger.exception("CameraSession error")
            with self._lock:
                self._state["error"] = str(ex)
                self._state["status_text"] = f"Error: {ex}"
                self._state["status_kind"] = "error"
        finally:
            self._stop_event.set()
            self._infer_event.set()
            if cap is not None:
                cap.release()
            with self._lock:
                self._state["running"] = False

    def _inference_loop(self) -> None:
        try:
            cfg = load_config()
            settings = self.db.get_all_settings()
            rec_thresh = float(settings.get("recognition_threshold", 0.45))
            live_thresh = float(settings.get("liveness_threshold", 0.65))
            liveness_mode = settings.get("liveness_mode", "standard").lower()
            dwell_target = max(0.3, float(settings.get("verification_dwell_sec", cfg.get("verification_dwell_sec", 1.5))))
            idle_timeout = max(0.0, float(settings.get("camera_idle_timeout_sec", cfg.get("camera_idle_timeout_sec", 120))))
            auto_mark = settings.get("auto_mark_enabled", "1") == "1"

            while not self._stop_event.is_set():
                if not self._infer_event.wait(timeout=0.25):
                    continue
                self._infer_event.clear()
                if self._stop_event.is_set():
                    break

                with self._lock:
                    if self._state["paused_idle"]:
                        continue

                with self._infer_lock:
                    frame = self._pending_frame
                    self._pending_frame = None
                if frame is None:
                    continue

                now = time.monotonic()
                detections = self._engine.detect_faces(frame, det_thresh=0.50)

                if not detections:
                    self._dwell_student_id = None
                    self._dwell_start = None
                    self._ear_low_frames = 0
                    with self._lock:
                        self._overlay = None
                        if idle_timeout > 0 and (now - self._last_face_at) >= idle_timeout:
                            self._state["paused_idle"] = True
                            self._state["matched_student"] = None
                            self._state["dwell_progress"] = 0.0
                            self._state["status_text"] = "Camera paused (idle — no face detected)"
                            self._state["status_kind"] = "warning"
                        else:
                            self._state["matched_student"] = None
                            self._state["dwell_progress"] = 0.0
                            self._state["liveness_ok"] = False
                            self._state["status_text"] = "Position face inside frame..."
                            self._state["status_kind"] = "info"
                    continue

                self._last_face_at = now
                primary = detections[0]
                bbox = primary["bbox"]
                kps = primary["kps"]

                live_score = self._engine.check_passive_liveness(frame, bbox)
                lmk_info = self._engine.extract_landmarks_106(frame, bbox)
                ear = lmk_info["ear"]
                yaw = lmk_info["yaw_ratio"]
                if ear < 0.21:
                    self._ear_low_frames += 1
                else:
                    if self._ear_low_frames >= 1:
                        self._blink_seen_at = now
                    self._ear_low_frames = 0
                self._yaw_history.append(yaw)
                if len(self._yaw_history) > 25:
                    self._yaw_history.pop(0)

                blink_recent = (now - self._blink_seen_at) <= 6.0
                micro_motion = (max(self._yaw_history) - min(self._yaw_history)) >= 0.035 if len(self._yaw_history) >= 5 else False

                if liveness_mode == "strict":
                    liveness_ok = live_score >= live_thresh and (blink_recent or micro_motion)
                else:
                    liveness_ok = live_score >= live_thresh and (
                        blink_recent or micro_motion or live_score >= min(0.92, live_thresh + 0.10)
                    )

                x1, y1, x2, y2 = [int(v) for v in bbox]
                quality_ok, quality_msg = validate_face_quality(frame, primary, lmk_info, mode=self.mode)

                if self.mode == "enroll":
                    if not quality_ok:
                        with self._lock:
                            self._overlay = {"coords": (x1, y1, x2, y2), "color": (0, 165, 255), "label": quality_msg, "ts": now}
                            self._state["liveness_score"] = live_score
                            self._state["liveness_ok"] = False
                            self._state["status_text"] = quality_msg
                            self._state["status_kind"] = "warning"
                    elif not liveness_ok:
                        with self._lock:
                            self._overlay = {"coords": (x1, y1, x2, y2), "color": (68, 68, 239), "label": f"Spoof / Hold Still ({live_score:.2f})", "ts": now}
                            self._state["liveness_score"] = live_score
                            self._state["liveness_ok"] = False
                            self._state["status_text"] = "Real live face required for enrollment"
                            self._state["status_kind"] = "error"
                    else:
                        if (now - self._last_enroll_sample_at) >= 0.22 and len(self._enroll_embeddings) < self.samples_target:
                            emb, aligned = self._engine.extract_embedding(frame, kps)
                            self._enroll_embeddings.append(emb)
                            self._last_enroll_sample_at = now
                            if self._best_thumb is None or len(self._enroll_embeddings) == self.samples_target // 2:
                                self._best_thumb = aligned.copy()
                        cnt = len(self._enroll_embeddings)
                        with self._lock:
                            self._overlay = {"coords": (x1, y1, x2, y2), "color": (16, 185, 129), "label": f"{self.student_name} ({cnt}/{self.samples_target})", "ts": now}
                            self._state["liveness_score"] = live_score
                            self._state["liveness_ok"] = True
                            self._state["samples_captured"] = cnt
                            self._state["status_text"] = f"Capturing clean samples ({cnt}/{self.samples_target})..."
                            self._state["status_kind"] = "info"

                        if cnt >= self.samples_target:
                            avg_emb = np.mean(np.stack(self._enroll_embeddings, axis=0), axis=0)
                            thumb_path = os.path.join(DATASET_DIR, f"{face_data_filename(self.student_id)}.jpg")
                            if self._best_thumb is not None:
                                cv2.imwrite(thumb_path, self._best_thumb)
                            self.db.save_face_embedding(
                                self.student_id,
                                avg_emb,
                                sample_count=cnt,
                                model_name="arcface_mbf",
                                photo_path=thumb_path,
                            )
                            speak_async("Face enrolled successfully", cooldown_sec=0.5)
                            with self._lock:
                                self._state["enroll_saved"] = True
                                self._state["status_text"] = "Face enrollment saved!"
                                self._state["status_kind"] = "success"
                            if self.on_enroll_complete:
                                try:
                                    self.on_enroll_complete(self.student_id)
                                except Exception:
                                    pass
                            self._stop_event.set()
                            break
                else:
                    dwell_pct = 0.0
                    if not quality_ok:
                        self._dwell_student_id = None
                        self._dwell_start = None
                        matched = None
                        score = 0.0
                        box_col = (0, 165, 255)
                        label = quality_msg
                        status_txt = quality_msg
                        status_kind = "warning"
                    else:
                        emb, _ = self._engine.extract_embedding(frame, kps)
                        matched, score = cosine_similarity_match(emb, self._gallery, threshold=rec_thresh)

                        if not liveness_ok:
                            self._dwell_student_id = None
                            self._dwell_start = None
                            box_col = (68, 68, 239)
                            label = f"SPOOF CHECK ({live_score:.2f})"
                            status_txt = "Anti-spoof alert: real live student required"
                            status_kind = "error"
                        elif not matched:
                            self._dwell_student_id = None
                            self._dwell_start = None
                            box_col = (0, 165, 255)
                            label = f"Unknown ({score:.2f})"
                            status_txt = "Face not recognized in enrolled roster"
                            status_kind = "warning"
                        else:
                            sid = matched["student_id"]
                            already = sid in self._marked_ids
                            if already:
                                self._dwell_student_id = sid
                                self._dwell_start = None
                                box_col = (16, 185, 129)
                                label = f"{matched['name']} [Marked]"
                                status_txt = f"{matched['name']} already marked today"
                                status_kind = "success"
                                dwell_pct = 1.0
                            else:
                                if self._dwell_student_id != sid:
                                    self._dwell_student_id = sid
                                    self._dwell_start = now
                                elapsed = now - (self._dwell_start or now)
                                dwell_pct = min(1.0, elapsed / dwell_target)
                                box_col = (246, 92, 139) if dwell_pct < 1.0 else (16, 185, 129)
                                label = f"{matched['name']} ({score:.2f}) {int(dwell_pct * 100)}%"
                                status_txt = f"Verifying {matched['name']} ({elapsed:.1f}s / {dwell_target:.1f}s)..."
                                status_kind = "info"

                                if auto_mark and dwell_pct >= 1.0:
                                    ok_mark, msg = self._commit_attendance(matched, live_score, method="auto_verified")
                                    status_txt = msg
                                    status_kind = "success" if ok_mark else "warning"

                    with self._lock:
                        self._overlay = {"coords": (x1, y1, x2, y2), "color": box_col, "label": label, "ts": now}
                        self._state["dwell_progress"] = dwell_pct
                        self._state["matched_student"] = matched
                        self._state["match_score"] = float(score)
                        self._state["liveness_score"] = float(live_score)
                        self._state["liveness_ok"] = bool(liveness_ok)
                        self._state["blink_detected"] = bool(blink_recent)
                        self._state["status_text"] = status_txt
                        self._state["status_kind"] = status_kind
        except Exception as ex:
            logger.exception("Inference thread error")
            with self._lock:
                self._state["error"] = str(ex)

    def _publish_frame(self, frame_bgr: np.ndarray) -> None:
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(rgb)
        with self._lock:
            self._latest_image = img
            self._state["frame_seq"] += 1


# ── Helpers & Safe Exports ────────────────────────────────────────────────────

def validate_phone_number(phone: str) -> str:
    phone = (phone or "").strip()
    if phone and not phone.startswith("+"):
        phone = "+91" + phone
    return phone


def calculate_attendance_percentage(student_id: int, db_module=db_logic, days: int = 30) -> float:
    summary = db_module.get_student_attendance_summary(student_id, days=days)
    return float(summary["percentage"])


def _sanitize_csv_cell(value) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def export_to_csv(data, headers, filename: str) -> bool:
    try:
        with open(filename, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([_sanitize_csv_cell(h) for h in headers])
            for row in data:
                writer.writerow([_sanitize_csv_cell(col) for col in row])
        return True
    except Exception as ex:
        logger.error("Export error: %s", ex)
        return False
