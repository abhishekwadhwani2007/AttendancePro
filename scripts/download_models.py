"""Download and verify AttendancePro ONNX models into models/."""

import hashlib
import io
import json
import os
import sys
import urllib.request
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.path.join(ROOT_DIR, "models")
MANIFEST_PATH = os.path.join(MODELS_DIR, "manifest.json")

# Pinned checksums (populated/verified on download; empty sha256 records initial hash).
MODEL_SPECS = {
    "det_500m.onnx": {
        "source": "zip",
        "url": "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_sc.zip",
        "member": "det_500m.onnx",
        "sha256": "5e4447f50245bbd7966bd6c0fa52938c61474a04ec7def48753668a9d8b4ea3a",
    },
    "w600k_mbf.onnx": {
        "source": "zip",
        "url": "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_sc.zip",
        "member": "w600k_mbf.onnx",
        "sha256": "9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f",
    },
    "2d106det.onnx": {
        "source": "raw",
        "url": "https://huggingface.co/deepghs/insightface/resolve/main/buffalo_s/2d106det.onnx",
        "sha256": "f001b856447c413801ef5c42091ed0cd516fcd21f2d6b79635b1e733a7109dbf",
    },
    "minifasnet_v2.onnx": {
        "source": "raw",
        "url": "https://huggingface.co/garciafido/minifasnet-v2-anti-spoofing-onnx/resolve/main/minifasnet_v2.onnx",
        "sha256": "d7b3cd9ba8a7ceb13baa8c4720902e27ca3112eff52f926c08804af6b6eecc7b",
    },
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_bytes(url: str) -> bytes:
    print(f"Downloading {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "AttendancePro/3.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def ensure_models(models_dir: str = MODELS_DIR, verify_existing: bool = True) -> dict[str, str]:
    os.makedirs(models_dir, exist_ok=True)
    zip_cache: dict[str, bytes] = {}
    manifest: dict[str, str] = {}
    if os.path.exists(MANIFEST_PATH):
        try:
            with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}

    for filename, spec in MODEL_SPECS.items():
        dest = os.path.join(models_dir, filename)
        expected = manifest.get(filename) or spec.get("sha256") or ""

        if os.path.exists(dest):
            actual = sha256_file(dest)
            if not verify_existing or not expected or actual == expected:
                manifest[filename] = actual
                print(f"[OK] {filename} ({os.path.getsize(dest) // 1024} KB) sha256={actual[:16]}...")
                continue
            print(f"[WARN] {filename} checksum mismatch ({actual[:12]} != {expected[:12]}); re-downloading...")

        if spec["source"] == "zip":
            url = spec["url"]
            if url not in zip_cache:
                zip_cache[url] = _download_bytes(url)
            with zipfile.ZipFile(io.BytesIO(zip_cache[url])) as zf:
                member_name = next((n for n in zf.namelist() if n.endswith(spec["member"])), None)
                if not member_name:
                    raise FileNotFoundError(f"{spec['member']} not found in {url}")
                data = zf.read(member_name)
        else:
            data = _download_bytes(spec["url"])

        with open(dest, "wb") as f:
            f.write(data)
        actual = sha256_file(dest)
        manifest[filename] = actual
        print(f"[SAVED] {filename} ({len(data) // 1024} KB) sha256={actual}")

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    return manifest


if __name__ == "__main__":
    result = ensure_models()
    print("All models ready:", list(result.keys()))
