# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = [
    ("models", "models"),
    ("Logo.ico", "."),
]
datas += collect_data_files("customtkinter")
binaries = collect_dynamic_libs("onnxruntime")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "PIL",
        "PIL._tkinter_finder",
        "customtkinter",
        "matplotlib",
        "matplotlib.backends.backend_tkagg",
        "scipy",
        "scipy.interpolate",
        "onnxruntime",
        "pyttsx3",
        "pyttsx3.drivers",
        "pyttsx3.drivers.sapi5",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tensorflow",
        "torch",
        "tensorboard",
        "keras",
        "mediapipe",
        "IPython",
        "zmq",
        "notebook",
        "nbformat",
        "nbconvert",
        "pytest",
        "unittest",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AttendancePro_v3.0",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=["Logo.ico"],
)
