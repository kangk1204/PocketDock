"""Windows first start and loopback-only service. Bootstrap uses only stdlib."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from runtime_paths import LIBRARY_ZIP_LIMIT, LIBRARY_ZIP_NAME, VERSION, V3_VERSION

ROOT = Path(__file__).resolve().parent
DATA = (
    Path(os.environ["POCKETDOCK_DATA"])
    if "POCKETDOCK_DATA" in os.environ
    else ROOT / "data"
)
URL = "http://127.0.0.1:8078"


def running():
    try:
        with urllib.request.urlopen(URL + "/api/health", timeout=2) as response:
            health = json.load(response)
            if health.get("app") != "PocketDock":
                return False
            if health.get("version") != VERSION:
                raise SystemExit(f"다른 버전의 PocketDock이 실행 중입니다. 작업을 마치고 기존 서버를 종료한 뒤 {VERSION}을 다시 여세요.")
            return True
    except (OSError, ValueError, AttributeError):
        return False


def run(*args):
    subprocess.run(args, check=True, cwd=ROOT)


def prepare():
    print("[2/4] Python 패키지와 계산 엔진 확인", flush=True)
    lock = ROOT / "requirements.lock"
    marker = ROOT / ".venv" / "installed.sha256"
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    if not marker.exists() or marker.read_text().strip() != digest:
        run(
            ROOT / "tools/uv.exe",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--only-binary",
            ":all:",
            "--require-hashes",
            "-r",
            lock,
        )
        run(ROOT / "tools/uv.exe", "pip", "check", "--python", sys.executable)
        # Process freshly installed pywin32 .pth files before importing the lock layer.
        import site

        site.addsitedir(str(ROOT / ".venv" / "Lib" / "site-packages"))
        marker.write_text(digest)
    from downloads import receive
    from runtime_paths import VINA

    checksum = "e0c4b2715e0c1a74f6e92d0f3be0328ac97542eafbc111e6b1efad897a73cce5"
    if not VINA.exists() or hashlib.sha256(VINA.read_bytes()).hexdigest() != checksum:
        receive(
            "https://github.com/forlilab/AutoDock-Vina/releases/download/v1.2.7/vina_1.2.7_win.exe",
            VINA,
            checksum=checksum,
            label="계산 엔진",
        )
    run(VINA, "--version")
    run(sys.executable, "-c", "import app, meeko.cli.mk_prepare_receptor, websockets, win32job")
    from evaluation_worker import check_worker

    print("계산 프로세스 시작 확인 중", flush=True)
    check_worker(DATA)
    print("계산 프로세스 시작 확인 완료", flush=True)


def open_when_ready(server, stop, installing):
    for _ in range(90):
        if stop.is_set():
            return
        if server.started and running() and not stop.is_set():
            if installing:
                try:
                    from windows_update import finish

                    finish(ROOT, DATA)
                except Exception as exc:
                    print("설치 마무리 중 오류가 발생했습니다.", exc, flush=True)
                    print("다음에는 이 파일을 실행하세요.", ROOT / "PocketDock.cmd", flush=True)
            webbrowser.open(URL)
            return
        stop.wait(1)
    print("브라우저에서 직접 열어 주세요.", URL)


def import_team_library():
    archive = ROOT / "tools" / LIBRARY_ZIP_NAME
    if not archive.is_file():
        folder = os.environ.get("POCKETDOCK_SETUP_DIR")
        if not folder or not Path(folder).is_absolute():
            return
        archive = Path(folder) / LIBRARY_ZIP_NAME
    from fastapi import HTTPException
    from library_api import current_version, install_library

    if current_version() not in (None, V3_VERSION):
        return
    try:
        with archive.open("rb") as stream:
            payload = stream.read(LIBRARY_ZIP_LIMIT + 1)
        install_library(payload)
        print("연구팀 화합물 목록 v4를 불러왔습니다.", flush=True)
    except FileNotFoundError:
        return
    except (HTTPException, OSError) as exc:
        print("화합물 목록 ZIP을 열지 못했습니다.", getattr(exc, "detail", str(exc)), flush=True)


def main():
    import msvcrt

    snapshot = sys.argv[1:2] in (["--backup"], ["--restore"])
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "startup.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if snapshot:
                raise SystemExit("PocketDock을 종료한 후 다시 시도하세요.")
            if running():
                webbrowser.open(URL)
                return
            raise SystemExit("다른 PocketDock 창에서 시작 중입니다.")
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", 8078))
            except OSError:
                if snapshot:
                    raise SystemExit("8078 포트를 사용 중입니다. 서버를 종료한 후 다시 시도하세요.")
                if running():
                    webbrowser.open(URL)
                    return
                raise SystemExit("8078 포트를 다른 프로그램이 사용 중입니다.")
        if snapshot:
            import research_backup
            return research_backup.main(DATA)
        prepare()
        if "--check" in sys.argv:
            return
        import uvicorn

        from catalog import DB

        if not DB.exists():
            if shutil.disk_usage(DATA).free < 4 * 1024**3:
                raise SystemExit("데이터 저장에 4 GB 이상 필요합니다.")
            print("[3/4] 단백질 목록과 포켓 자료 준비 중 · 남은 시간은 현재 파일 기준입니다.", flush=True)
            run(sys.executable, "catalog.py")
        print("[4/4] 로컬 앱 시작 · 서버 창을 열어 두세요.", flush=True)
        if sys.argv[1:] == ["--install"]:
            import_team_library()
        if not (DATA / "libraries/current").exists():
            print(
                "화합물 라이브러리를 준비합니다. 워크벤치는 먼저 사용할 수 있습니다.",
                flush=True,
            )
            (DATA / "library-error.txt").unlink(missing_ok=True)
            worker = subprocess.Popen(
                [sys.executable, "launcher.py", "--library"], cwd=ROOT,
                env=dict(os.environ, POCKETDOCK_FIRST_BUILD="1"),
            )
        else:
            worker = None
        from app import app

        app.state.library_worker = worker
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8078))
        app.state.server = server
        stop = threading.Event()
        opener = threading.Thread(target=open_when_ready, args=(server, stop, sys.argv[1:] == ["--install"]))
        opener.start()
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            opener.join()
            if worker and worker.poll() is None:
                worker.terminate()
                worker.wait()


if __name__ == "__main__":
    if "--library" in sys.argv:
        import runpy

        for module, step in [("library_sources", "공급사·시험 자료 수집"),
                             ("library_catalog", "화합물 목록 생성")]:
            if (DATA / "libraries/current").exists():
                break
            sys.argv = [module + ".py"]
            try:
                runpy.run_module(module, run_name="__main__")
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                reason = f"HTTP {status}" if status else type(exc).__name__
                (DATA / "library-error.txt").write_text(f"{step} 중 오류 ({reason})", encoding="utf-8")
                if status == 403:
                    raise SystemExit(
                        "외부 사이트에서 화합물 자료 다운로드를 거부했습니다(HTTP 403). "
                        "서버 창을 열어 두세요. 라이브러리 → 화합물 목록 ZIP 열기에서 "
                        "연구팀 Notion의 복구용 화합물 목록 v4 ZIP을 선택하세요."
                    ) from None
                raise
    else:
        main()
