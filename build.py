"""Builds dist/PurgeOS.exe with PyInstaller (icon, version info and assets included).

Usage:   python build.py               single .exe (slower to start, one file to share)
         python build.py --onedir      folder build (starts faster)
         python build.py --admin       exe asks for Administrator on launch
         python build.py --with-fonts  bundle assets/fonts (ONLY if the font licence allows redistribution;
                                       the Talina DEMO font is personal-use only, so it is left out by default)
Needs:   pip install -r requirements-dev.txt
"""
import os, re, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))

# Always build from the project's virtual environment (the global Python may have a broken or second Qt).
VENV_PY = os.path.join(HERE, ".venv", "Scripts", "python.exe")
if os.path.isfile(VENV_PY) and os.path.normcase(sys.executable) != os.path.normcase(VENV_PY):
    print("Re-running with the project's virtual environment:", VENV_PY)
    sys.exit(subprocess.call([VENV_PY] + sys.argv))
try:
    import PySide6.QtCore  # noqa: F401
except Exception as ex:
    sys.exit(f"PySide6 does not import in this Python ({ex}).\nBuild from the project venv:  .\\.venv\\Scripts\\python build.py")
try:
    import PyInstaller, PIL  # noqa: F401
except ImportError:
    sys.exit("Missing build tools. Run:  .\\.venv\\Scripts\\python -m pip install pyinstaller pillow")
text = open(os.path.join(HERE, "main.py"), encoding="utf-8").read()
name, version = re.search(r'APP_NAME, APP_VERSION = "([^"]+)", "([^"]+)"', text).groups()
exe = name.replace(" ", "")
build = os.path.join(HERE, "build_tmp")
stage = os.path.join(build, "assets")
shutil.rmtree(build, ignore_errors=True)
os.makedirs(build)

with_fonts = "--with-fonts" in sys.argv
shutil.copytree(os.path.join(HERE, "assets"), stage, ignore=None if with_fonts else shutil.ignore_patterns("fonts"))
if with_fonts:
    print("WARNING: fonts are bundled. Make sure their licence allows distribution.")

from PIL import Image
ico = os.path.join(build, exe + ".ico")
Image.open(os.path.join(HERE, "assets", "scan_button.png")).convert("RGBA").save(
    ico, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])

nums = ", ".join((version.split(".") + ["0", "0", "0"])[:4])
version_file = os.path.join(build, "version.txt")
with open(version_file, "w", encoding="utf-8") as f:
    f.write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({nums}), prodvers=({nums}), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', '{name}'), StringStruct('FileVersion', '{version}'),
    StringStruct('InternalName', '{exe}'), StringStruct('OriginalFilename', '{exe}.exe'),
    StringStruct('ProductName', '{name}'), StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""")

cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", exe,
       "--icon", ico, "--version-file", version_file, "--add-data", f"{stage};assets",
       "--collect-data", "qtawesome", "--distpath", os.path.join(HERE, "dist"),
       "--workpath", os.path.join(build, "work"), "--specpath", build]
for m in ("PyQt5", "PyQt6", "PySide2"):
    cmd += ["--exclude-module", m]
cmd.append("--onedir" if "--onedir" in sys.argv else "--onefile")
if "--admin" in sys.argv:
    cmd.append("--uac-admin")
cmd.append(os.path.join(HERE, "main.py"))

print("Building", exe, version, "...")
subprocess.run(cmd, check=True, env=dict(os.environ, QT_API="pyside6"))
shutil.rmtree(build, ignore_errors=True)
print("Done ->", os.path.join(HERE, "dist"))
