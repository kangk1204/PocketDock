"""Build the offline installer payload from a source allowlist. The team snapshot is opt-in."""

import hashlib
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = runpy.run_path(str(ROOT / "runtime_paths.py"))
VERSION = RUNTIME["VERSION"]
OUTPUT = ROOT / "dist"
if "--team-library" in sys.argv:
    OUTPUT = OUTPUT / "team"
DIST = OUTPUT / f"PocketDock-v{VERSION}"
LICENSES = [
    "windows/Go-LICENSE.txt",
    "windows/uv-LICENSE.txt",
    "tools/Vina-LICENSE",
    "static/vendor/molstar-5.13.1/LICENSE",
    "static/vendor/3Dmol-LICENSE",
    "static/vendor/3Dmol-min.js.LICENSE.txt",
]


def notices(team=False):
    text = [
        "PocketDock Research Beta · Third-party notices",
        "Included: uv 0.13.14, Go runtime (self-extractor), Mol* 5.13.1 and 3Dmol.js.",
        "AutoDock Vina 1.2.7, Python and Python packages are obtained at first launch.",
        "Python package terms are available with installed package metadata.",
        ("Team edition includes the v4 compound library for internal research." if team
         else "Research databases are not embedded."),
        "Consult each source before redistribution.",
        "Data sources and references are listed in docs/Reference-KO.md.",
    ]
    for path in LICENSES:
        text.extend([path, (ROOT / path).read_text(encoding="utf-8")])
    return "\n\n".join(text)


def runtime_files():
    def tracked_paths(*options):
        listing = subprocess.check_output(
            ["git", "ls-files", "-z", *options, "--", "*.py", "static"], cwd=ROOT
        ).decode().split("\0")
        return [p for p in listing if p and (p.startswith("static/") or
                ("/" not in p and not p.startswith("test_")))]

    untracked = tracked_paths("--others", "--exclude-standard")
    if untracked:
        raise ValueError("Untracked application files: " + ", ".join(untracked))
    files = tracked_paths()
    required = {"panel_parallel.py", "pocket_policy.py", "static/result-split.js", "static/result-split.css",
                "preflight.py", "static/preflight.css", "static/preflight.js",
                "receptor_context.py", "static/receptor-context.js", "static/receptor-context.css",
                "analysis_reports.py", "repeat_api.py", "evaluation_worker.py",
                "static/workbench-report.html", "static/workbench-report.js"}
    if required.difference(files):
        raise ValueError(f"Missing application files: {sorted(required.difference(files))}")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        if "--require-clean" in sys.argv or os.environ.get("GITHUB_ACTIONS") == "true":
            raise ValueError("Release builds require a clean working tree")
        print("Local build includes uncommitted tracked changes.", file=sys.stderr)
    return files


def check_windows_lock(lock):
    """Install the packaged lock into an empty target, even on a non-Windows builder."""
    uv = ROOT / "windows/uv.exe" if os.name == "nt" else "uv"
    with tempfile.TemporaryDirectory() as target:
        subprocess.run(
            [uv, "pip", "install", "--target", target,
             "--python-platform", "x86_64-pc-windows-msvc", "--python-version", "3.11",
             "--only-binary", ":all:", "--require-hashes", "-r", lock],
            env=dict(os.environ, UV_NO_CONFIG="1"),
            check=True,
        )
    print("Windows x64 package hashes and dependencies OK", flush=True)


def build():
    if VERSION in {"0.3.0-rc.8", "0.3.0-rc.9"}:
        raise ValueError("Withdrawn release: PDB lookup fails (R-01)")
    if hashlib.sha256((ROOT / "windows/uv.exe").read_bytes()).hexdigest() != "36d6a6f3f23f538a97159440df12708d52759a2725080fba6799436688edb17e":
        raise ValueError("Unexpected uv executable")
    team = None
    if "--team-library" in sys.argv:
        source = Path(sys.argv[sys.argv.index("--team-library") + 1])
        team = source.read_bytes()
        if hashlib.sha256(team).hexdigest() != RUNTIME["LIBRARY_ZIP_SHA256"]:
            raise ValueError("Expected the verified v4 team snapshot")
    files = runtime_files()
    DIST.mkdir(parents=True, exist_ok=True)
    for name in ("QuickStart-KO.pdf", "QuickStart-EN.pdf", "Release-Notes.md"):
        shutil.copyfile(ROOT / "docs" / name, DIST / name)
    (DIST / "Third-Party-Notices.txt").write_text(notices(team is not None), encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        shutil.copyfile(ROOT / "windows/setup.go", folder / "setup.go")
        with zipfile.ZipFile(
            folder / "payload.zip", "w", zipfile.ZIP_DEFLATED
        ) as archive:
            for rel in files:
                archive.write(ROOT / rel, rel)
            for rel in (
                "tools/benchmark_parallel.py", "tools/af2_v1_anchors.tsv", "tools/Vina-LICENSE",
                "README.md", "README.ko.md", "docs/Results.md", "docs/Reference-KO.md",
                "docs/cluster-audit.md", "docs/Release-Notes.md",
                "docs/Pocket-validation.md", "docs/curation-v4-validation.md",
                "docs/QuickStart-EN.pdf", "docs/QuickStart-KO.pdf",
            ):
                archive.write(ROOT / rel, rel)
            for rel in ("requirements.lock", "PocketDock.cmd"):
                archive.writestr(
                    rel,
                    (ROOT / "windows" / rel).read_text().replace("\n", "\r\n").encode(),
                )
            for rel in (
                "QuickStart-KO.pdf",
                "QuickStart-EN.pdf",
                "Release-Notes.md",
                "Third-Party-Notices.txt",
            ):
                archive.write(DIST / rel, rel)
            # Keep the private installer below Notion's single-upload limit.
            archive.write(ROOT / "windows/uv.exe", "tools/uv.exe",
                          compress_type=zipfile.ZIP_BZIP2 if team else zipfile.ZIP_DEFLATED)
            if team:
                archive.writestr("tools/" + RUNTIME["LIBRARY_ZIP_NAME"], team, zipfile.ZIP_STORED)
        with zipfile.ZipFile(folder / "payload.zip") as check:
            assert check.testzip() is None
            assert {"windows_update.py", "static/help.html", "static/pocket-review.js", "pocket_review.py", "static/projects.html", "static/projects.js", "projects.py", "research_backup.py"} <= set(check.namelist())
            assert not any(
                name.startswith("data/") or name.endswith(".sqlite")
                for name in check.namelist()
            )
            unpacked = folder / "smoke"
            check.extractall(unpacked)
        check_windows_lock(unpacked / "requirements.lock")
        subprocess.run(
            [sys.executable, "-I", ROOT / "windows/smoke.py", unpacked],
            check=True,
            cwd=unpacked,
        )
        exe = DIST / "PocketDock-Setup.exe"
        subprocess.run(
            ["go", "build", "-trimpath", f"-ldflags=-s -w -X main.version={VERSION}", "-o", exe, "setup.go"],
            env=dict(os.environ, GOOS="windows", GOARCH="amd64", CGO_ENABLED="0"),
            cwd=folder,
            check=True,
        )
        payload = (folder / "payload.zip").read_bytes()
        if payload not in exe.read_bytes():
            raise RuntimeError("Embedded payload not found")
    # Bind verification to this exact installed payload, even with several RCs present.
    payload_id = hashlib.sha256(payload).hexdigest()[:24]
    verify = (r"""@echo off
setlocal
chcp 65001 >nul
set "PY=%LOCALAPPDATA%\Programs\PocketDockRC\@BUILD@\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo 이 폴더의 PocketDock-Setup.exe로 먼저 설치하고 앱을 열어 주세요.
  pause
  exit /b 1
)
"%PY%" -I -X utf8 "%~dp0verify_windows.py"
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
""").replace("@BUILD@", f"{VERSION}-{payload_id}")
    (DIST / "PocketDock-Verify.cmd").write_bytes(verify.replace("\n", "\r\n").encode())
    shutil.copyfile(ROOT / "windows/verify_windows.py", DIST / "verify_windows.py")
    names = [
        "PocketDock-Verify.cmd", "verify_windows.py",
        "PocketDock-Setup.exe",
        "QuickStart-KO.pdf",
        "QuickStart-EN.pdf",
        "Release-Notes.md",
        "Third-Party-Notices.txt",
    ]
    if team:
        benchmark = r"""@echo off
setlocal
chcp 65001 >nul
set "APP=%LOCALAPPDATA%\Programs\PocketDockRC\@BUILD@"
set "POCKETDOCK_DATA=%LOCALAPPDATA%\PocketDock\data"
set "OUT=%~dp0PocketDock-Benchmark-%RANDOM%-%RANDOM%.jsonl"
if not exist "%APP%\.venv\Scripts\python.exe" (
  echo 이 폴더의 PocketDock-Setup.exe로 먼저 설치해 주세요.
  pause
  exit /b 1
)
echo 설치와 라이브러리 준비를 마치고 서버 창을 닫은 뒤 실행하세요.
echo CPU 50%%로 BRD4 10종과 50종을 순차 및 자동 모드로 비교합니다.
echo 이 창을 열어 두세요. 기록은 이 폴더에 저장됩니다.
choice /M "Start benchmark"
if errorlevel 2 exit /b 0
"%APP%\.venv\Scripts\python.exe" -I -X utf8 "%APP%\tools\benchmark_parallel.py" --sizes 10 50 --targets O60885 --cpu 50 --repeat 1 --exports --output "%OUT%"
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" (echo 비교 완료) else (echo 비교 실패. 위 내용을 확인해 주세요.)
echo %OUT%
pause
exit /b %RESULT%
"""
        benchmark = benchmark.replace("@BUILD@", f"{VERSION}-{payload_id}")
        (DIST / "PocketDock-Benchmark.cmd").write_bytes(benchmark.replace("\n", "\r\n").encode())
        names.append("PocketDock-Benchmark.cmd")
    with (DIST / "SHA256SUMS.txt").open("w", encoding="utf-8") as sums:
        for name in names:
            print(
                hashlib.sha256((DIST / name).read_bytes()).hexdigest(),
                name,
                sep="  ",
                file=sums,
            )
    with zipfile.ZipFile(
        DIST.parent / (DIST.name + ".zip"), "w", zipfile.ZIP_DEFLATED
    ) as bundle:
        for name in names + ["SHA256SUMS.txt"]:
            bundle.write(DIST / name, name)


if __name__ == "__main__":
    build()
