"""Read-only local checks for a running research beta. No identifiers are exported."""

import hashlib
import json
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def check_package(folder):
    entries = {}
    for line in (folder / "SHA256SUMS.txt").read_text(encoding="utf8").splitlines():
        digest, filename = line.split("  ", 1)
        if Path(filename).name != filename or filename in entries:
            raise ValueError("Invalid package manifest")
        if hashlib.sha256((folder / filename).read_bytes()).hexdigest() != digest:
            raise ValueError("Package checksum mismatch")
        entries[filename] = digest
    return entries["PocketDock-Setup.exe"]


def read_api(path):
    with build_opener(ProxyHandler({})).open(
        "http://127.0.0.1:8078/api/" + path, timeout=12
    ) as response:
        return json.load(response)


def shortcut_ok(home):
    from win32com.client.dynamic import Dispatch
    from win32com.shell import shell, shellcon

    desktop = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    link = desktop / "PocketDock RC.lnk"
    return (
        link.is_file()
        and Path(Dispatch("WScript.Shell").CreateShortcut(str(link)).TargetPath)
        == home / "PocketDock.cmd"
    )


def main():
    folder = Path(__file__).resolve().parent
    home = Path(sys.prefix).parent
    version = home.name.rsplit("-", 1)[0]
    now = datetime.now(UTC)
    report = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "version": version,
        "checked_at": now.isoformat(),
        "automatic": {},
        "manual": {},
    }
    checks = report["automatic"]

    def check(name, task):
        try:
            checks[name] = "pass" if task() else "fail"
        except Exception as error:  # noqa: BLE001 - record independent Windows COM and HTTP failures
            checks[name] = type(error).__name__
        print(name, checks[name])

    def installer():
        report["setup_sha256"] = check_package(folder)
        return True

    def server():
        health = read_api("health")
        return (
            health.get("app") == "PocketDock"
            and health.get("version") == version
            and health.get("catalog")
        )

    def library():
        data = read_api("library/catalog")
        return (
            data.get("filter_version") == 4 and data.get("compounds", 0) > 0
            and (data.get("models") or {}).get("version") and "human" in data.get("categories", {})
        )

    def target_identity():
        hits = read_api("proteins?q=SPP1")
        return (
            bool(hits)
            and hits[0]["acc"] == "P10451"
            and hits[0]["match"] == "symbol"
            and not any(h["auto_select"] for h in hits if h["acc"] != "P10451" or not h["available"])
        )

    check("package", installer)
    check(
        "windows_11_x64",
        lambda: (
            platform.machine().upper() == "AMD64"
            and sys.getwindowsversion().build >= 22000
        ),
    )
    check("server", server)
    check("target_identity", target_identity)
    def pocket_preflight():
        info = read_api("coverage/Q02413")
        return (info["accession"] == "Q02413" and info["pockets"] == info["passed"] + info["excluded"]
                and info["excluded"] == sum(item["count"] for item in info["reasons"])
                and info["pockets"] > 0)

    check("pocket_preflight", pocket_preflight)
    check("desktop_shortcut", lambda: shortcut_ok(home))
    check("library_v4", library)
    check("projects", lambda: isinstance(read_api("projects")["items"], list))
    check("queue", lambda: isinstance(read_api("queue")["items"], list))
    check("panel_mode", lambda: read_api("settings")["preferences"]["panel_mode"] in ("auto", "serial"))
    print(
        "직접 확인한 항목만 Y를 누르세요. 실패는 N, 아직 확인하지 않았다면 Enter를 누르세요."
    )
    for key, question in [
        ("fresh", "일반 계정으로 새로 설치하고 앱을 열었나요?"),
        (
            "upgrade",
            "이전 버전에서 업데이트한 후 기존 기록, 메모, 화합물 목록이 그대로 있나요?",
        ),
        ("shortcut", "재부팅 후 바탕화면 바로가기로 다시 열었나요?"),
        ("import", "새 설치에서 공급사 접속 없이 연구팀 ZIP으로 목록을 불러왔나요?"),
        ("runs", "워크벤치와 작은 패널이 순서대로 완료됐나요?"),
        ("parallel", "자동 모드로 공통 포켓 50종을 실행해 대기열에서 여러 화합물의 진행률을 확인했나요?"),
        ("pause", "병렬 계산을 중단하고 재개한 뒤 누락이나 중복 없이 끝났나요?"),
        ("serial", "순차 모드에서 한 번에 한 화합물씩 계산하고 같은 점수와 포즈를 확인했나요?"),
        (
            "reports",
            "Excel과 오프라인 HTML의 구조 검토 정보가 같고 원본 성분을 켜고 끌 수 있나요?",
        ),
    ]:
        answer = input(question + " [Y/N/Enter] ").strip().lower()
        report["manual"][key] = {"y": "pass", "n": "fail"}.get(answer, "untested")
    path = folder / now.strftime("PocketDock-Check-%Y%m%d-%H%M%S.json")
    with path.open("x", encoding="utf8") as file:
        json.dump(report, file, indent=2)
    print("확인 기록을 저장했습니다.", path)
    return int(
        any(value != "pass" for value in checks.values())
        or "fail" in report["manual"].values()
    )


if __name__ == "__main__":
    sys.exit(main())
