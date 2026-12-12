# PocketDock Windows 설치 안내

Windows 11 x64용입니다. 설치 파일에 전자서명이 없으며 Windows에서의 실행 시험은 아직 남아 있습니다. 설치가 차단되면 기관의 전산 담당자에게 문의하세요.

## 처음 열기

SmartScreen이나 백신이 설치를 차단하면 보안 설정을 유지하고 설치 파일과 SHA256SUMS.txt를 기관 전산 담당자에게 전달하세요. 기존 버전에서 계산 중이면 작업을 마치고 서버를 종료한 뒤 새 버전을 실행하세요.


압축을 풀고 QuickStart-KO.pdf 또는 QuickStart-EN.pdf를 읽어 주세요. PowerShell에서 `Get-FileHash .\PocketDock-Setup.exe`로 계산한 값을 SHA256SUMS.txt와 대조할 수 있습니다. 송신자에게 별도로 받은 해시와도 비교하세요.

설치 창에서 Y를 입력하면 현재 사용자의 %LOCALAPPDATA%\Programs\PocketDockRC 아래 설치하고 바탕화면에 PocketDock RC 바로가기를 만듭니다. 바로가기를 만들지 못하면 설치 폴더의 PocketDock.cmd를 실행합니다. 최초 실행에 인터넷과 여유 공간 6 GB 이상이 필요합니다. Python과 계산 도구를 자동으로 준비합니다. 서버 창을 유지하고 http://127.0.0.1:8078 에서 이용하세요. 단백질 자료가 준비되면 먼저 워크벤치를 쓸 수 있습니다. 라이브러리는 별도로 준비됩니다.

## 새 버전으로 업데이트하기

작업을 마치고 검은 서버 창을 닫으세요. 새 ZIP의 압축을 풀고 PocketDock-Setup.exe를 실행한 뒤 Y를 누르세요.

새 앱이 응답하면 바탕화면의 PocketDock RC 바로가기가 바뀝니다. 그다음 이전 버전의 설치 폴더를 휴지통으로 옮깁니다. 설치 폴더에 별도 파일이 있거나 정리할 수 없는 경우에는 폴더가 남을 수 있습니다. 연구 기록과 화합물 목록은 %LOCALAPPDATA%\PocketDock\data에 유지됩니다. 다운로드한 ZIP은 직접 정리하세요.

## 화합물 목록 불러오기

연구팀에서 받은 PocketDock-Library-20261211.zip을 압축을 풀지 않은 채 PocketDock-Setup.exe와 같은 폴더에 두면 설치할 때 파일을 확인하고 불러옵니다. 기존 목록이 있으면 그대로 사용합니다.

HTTP 403이 표시되면 서버 창을 열어 두세요. 라이브러리 → 설정 → 화합물 목록 ZIP 열기에서 위 ZIP을 선택하세요. 앱을 다시 설치할 필요가 없습니다.

## 설치가 진행 중인지 확인하기

[3/4] 단계에서는 세 파일을 받은 뒤 검색용 데이터베이스를 만듭니다. 검은 창에서 현재 파일과 작업 단계를 확인하세요. 큰 파일은 약 3초마다 진행 상황이 갱신됩니다. 퍼센트와 남은 시간은 현재 파일 기준입니다. 전체 크기를 모르면 받은 용량과 속도, 경과 시간이 표시됩니다.

진행 막대 한 칸은 현재 파일의 10%입니다. 파일 검증, 압축 파일 내부 탐색, 데이터베이스 저장처럼 전체 작업량을 알기 어려운 구간에는 작업명과 경과 시간이 표시됩니다. 경과 시간만 늘어나면 해당 작업이 아직 끝나지 않았다는 뜻입니다. 자료 준비가 끝나면 7단계의 총 소요 시간이 표시됩니다.

파일이 100%에 도달해도 다음 작업이 남아 있을 수 있습니다. [4/4]가 표시될 때까지 창을 열어 두세요.

## 화합물 목록이 비어 있을 때

라이브러리에서 **화합물 목록 ZIP 열기**를 누르고 연구팀이 제공한 `PocketDock-Library-20261211.zip`을 선택하세요. 이 파일에는 2026년 12월 11일 기준 화합물 6,814종과 입체구조 자료가 있습니다. 구매 전 재고를 다시 확인하세요. 기존 목록이 있는 경우 새 파일을 적용하지 않습니다.

## 다시 실행하기

브라우저만 닫았으면 http://127.0.0.1:8078 을 여세요. 서버 창을 닫았거나 재부팅했다면 바탕화면 **PocketDock RC**를 두 번 클릭하세요. **결과 분석 → 워크벤치 → 최근 결과 열기**에서 단일 화합물의 결과를 확인하세요. **연구노트**에서는 실험을 묶고 메모를 남길 수 있습니다.

## 연구 기록 보호

일시 중단 완료 후 서버를 닫고 %LOCALAPPDATA%\PocketDock\data 전체를 백업하세요. 바로가기와 설치 폴더를 지워도 이 데이터는 남습니다. 다른 기기나 환경에서 기존 계산의 재개가 제한될 수 있습니다. 업데이트 전에 백업하세요. 기존 실행의 계산 엔진을 알 수 없으면 보고서에 미기록으로 표시합니다.

## 결과 읽기

- 빠른 탐색은 최대 150종을 계산합니다. 패널 전체를 계산하려면 표준 탐색을 선택하세요.
- 표의 점수는 대표 포즈 기준입니다. 다른 포켓을 선택하면 3D 화면과 해당 포즈의 수치가 바뀝니다.
- 구조와 포켓이 같은 화합물끼리 점수를 비교하세요. 구매 전 공급사에서 제품 구조와 재고를 확인하세요.
- ZIP을 풀면 HTML 및 Excel 보고서를 오프라인에서 볼 수 있습니다. 3D에는 WebGL이 필요합니다.
- 앱에서 새로운 자료를 받거나 재고를 확인할 때는 네트워크가 필요합니다. 공급사 및 공공 데이터 서비스의 변경 또는 연결 장애로 초기 구축이 지연될 수 있습니다.
- 연구 결과와 원본 데이터베이스는 설치 파일에 포함하지 않습니다. 외부 자료는 각 제공자의 이용 조건을 따릅니다.

## English

Unsigned Windows x64 self-extracting test build. Windows runtime verification is pending. Follow your institution's software policy and check the SHA-256 digest before use. Extract the ZIP, read QuickStart-EN.pdf and enter Y in the setup window. Start PocketDock RC from the desktop or open PocketDock.cmd in the installation directory. Back up %LOCALAPPDATA%\PocketDock\data after stopping the server. Removing the application directory and shortcut retains user data. The offline example is supplied separately. Compare scores within the same structure and pocket.

## 대표 포즈 비교

**Vina LE**는 Vina 점수의 부호를 바꿔 중원자 수로 나눈 값입니다. 작은 분자에 유리할 수 있으니 원래 점수와 함께 확인하세요.

**동일 포켓 상대 점수**가 양수이면 해당 화합물의 Vina 점수가 평균보다 낮습니다. 같은 실행에서 구조와 포켓이 같고 입력과 포즈가 일치한 화합물끼리 비교합니다. 한 종뿐이거나 모두 같은 점수라면 상대 점수는 비워 둡니다.

느슨한 필터를 선택했다면 **표준 필터 제외 사유**에서 당시 표준 기준에 맞지 않은 항목을 확인할 수 있습니다.

## 3D 포즈 보기

표에서 화합물을 선택한 뒤 **리간드 중심**과 **전체 구조**로 위치를 비교하세요. 단백질과 잔기를 개별적으로 숨기거나 **표면**에서 선택한 포켓 잔기의 윤곽을 볼 수 있습니다. **크게 보기**는 Esc로 닫습니다.

포켓 아래 숫자는 각 잔기와 리간드 사이에서 가장 가까운 두 중원자의 거리입니다. 5 Å 안에 있는 잔기를 최대 6개까지 표시합니다. 거리를 누르면 해당 위치를 확대합니다. 거리만으로 수소 결합이나 결합력을 판단할 수 없습니다.

## RC7에서 실행 기록 관리하기

워크벤치 기록에 SMILES 앞부분이나 SDF 제목과 입력 식별자가 표시됩니다. # 뒤 12자리는 입력 원문에서 계산하므로 같은 화합물도 표기 방식에 따라 달라집니다. 연구노트를 공유할 때는 리간드 정보도 포함되는지 확인하세요.

**연구노트**에서 실행을 찾고 **실험 메모**를 펼치세요. 프로젝트 이름과 메모를 입력하고 저장하세요. **노트 내보내기 (.txt)**은 화면에 표시된 기록의 메모를 텍스트로 내보냅니다.

전체 데이터를 백업하려면 PocketDock 서버를 종료하고 설치 폴더에서 PowerShell을 여세요. 아래 첫 줄은 사용자 폴더에 ZIP을 만듭니다. 두 번째 줄은 복원할 때만 실행하세요.

```powershell
.\PocketDock.cmd --backup "$HOME\PocketDock-$(Get-Date -Format yyyyMMdd).zip"
.\PocketDock.cmd --restore "$HOME\PocketDock-$(Get-Date -Format yyyyMMdd).zip" "$HOME\PocketDock-restored"
```

직접 만든 백업만 사용하세요. 복원할 폴더는 새 이름을 지정하세요. 파일 무결성과 SQLite 검사가 끝나면 복원본이 생깁니다. 앱은 계속 기존 데이터를 사용합니다. 복원본을 사용하려면 서버가 종료된 상태에서 `%LOCALAPPDATA%\PocketDock\data`를 다른 이름으로 보관하고 복원 폴더를 그 자리에 `data`로 옮기세요. ZIP에 연구 자료와 메모가 포함되므로 비공개로 보관하세요.
