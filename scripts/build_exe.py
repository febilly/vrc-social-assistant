#!/usr/bin/env python3
"""Build a standalone Windows executable (.exe) using PyInstaller.

Outputs:
  dist/VRCSocialAssistant-v<version>-win64.exe
  dist/SHA256SUMS.txt
"""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from release_tools import parse_version, read_version  # noqa: E402

APP_EXE_BASE = "VRCSocialAssistant"
APP_PRODUCT_NAME = "VRC Social Assistant"


def _write_windows_version_file(version_str, out_path):
    major, minor, patch, _, _ = parse_version(version_str)
    file_ver = (major, minor, patch, 0)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={file_ver},
    prodvers={file_ver},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', 'VRC Social Assistant'),
            StringStruct('FileDescription', '{APP_PRODUCT_NAME}'),
            StringStruct('FileVersion', '{version_str}'),
            StringStruct('InternalName', '{APP_EXE_BASE}'),
            StringStruct('OriginalFilename', '{APP_EXE_BASE}.exe'),
            StringStruct('ProductName', '{APP_PRODUCT_NAME}'),
            StringStruct('ProductVersion', '{version_str}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(content)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_exe(root_dir=ROOT_DIR, clean=True):
    version_str = read_version(os.path.join(root_dir, "version.py"))
    build_dir = os.path.join(root_dir, "build")
    dist_dir = os.path.join(root_dir, "dist")
    os.makedirs(build_dir, exist_ok=True)
    os.makedirs(dist_dir, exist_ok=True)

    ver_file = os.path.join(build_dir, "version_info.txt")
    _write_windows_version_file(version_str, ver_file)

    data_sep = ";" if os.name == "nt" else ":"
    locales_src = os.path.join(root_dir, "locales")
    demo_assets_src = os.path.join(root_dir, "demo_assets")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--name", APP_EXE_BASE,
        "--specpath", build_dir,
        "--workpath", os.path.join(build_dir, "pyinstaller"),
        "--distpath", dist_dir,
        "--add-data", f"{locales_src}{data_sep}locales",
        "--hidden-import", "version",
        "--hidden-import", "update_checker",
        "--hidden-import", "steamvr_autolaunch",
        "--hidden-import", "usage_tracker",
        "--hidden-import", "presence_ui",
        "--hidden-import", "user_search_dialog",
        "--hidden-import", "demo",
        "--hidden-import", "PIL",
        "--hidden-import", "PIL.Image",
        "--hidden-import", "PIL.ImageTk",
        "--hidden-import", "PIL._tkinter_finder",
        "--hidden-import", "winsound",
        "--collect-submodules", "pythonosc",
        "--collect-submodules", "vrchat_oscquery",
        "--collect-data", "vrchat_oscquery",
        "--collect-submodules", "zeroconf",
    ]
    if os.path.isdir(demo_assets_src):
        cmd.extend(["--add-data", f"{demo_assets_src}{data_sep}demo_assets"])
    for mod in (
        "matplotlib", "numpy", "scipy", "pandas", "torch",
        "PySide6", "PyQt5", "PyQt6", "shiboken6", "pygame",
        "IPython", "jupyter", "notebook", "pytest",
    ):
        cmd.extend(["--exclude-module", mod])
    if clean:
        cmd.append("--clean")
    if os.name == "nt":
        cmd.extend(["--version-file", ver_file])
    cmd.append(os.path.join(root_dir, "main.py"))

    print("[build_exe] Running:", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=root_dir, check=True)

    ext = ".exe" if os.name == "nt" else ""
    raw_exe = os.path.join(dist_dir, f"{APP_EXE_BASE}{ext}")
    if not os.path.isfile(raw_exe):
        raise FileNotFoundError(f"Expected built executable not found: {raw_exe}")

    release_name = f"{APP_EXE_BASE}-v{version_str}-win64{ext}"
    release_exe = os.path.join(dist_dir, release_name)
    shutil.copy2(raw_exe, release_exe)

    digest = _sha256_file(release_exe)
    checksum_path = os.path.join(dist_dir, "SHA256SUMS.txt")
    with open(checksum_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{digest}  {release_name}\n")

    print(f"[build_exe] Built: {release_exe} ({os.path.getsize(release_exe):,} bytes)")
    print(f"[build_exe] SHA256: {digest}")
    return release_exe, checksum_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build Windows standalone .exe with PyInstaller.")
    parser.add_argument("--no-clean", action="store_true", help="Skip PyInstaller --clean flag.")
    args = parser.parse_args(argv)
    build_exe(clean=not args.no_clean)
    return 0


if __name__ == "__main__":
    sys.exit(main())
