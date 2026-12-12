# PocketDock 0.3.0-rc.1 · Research Beta

**Windows 실기 검증 전인 비서명 후보 빌드입니다.** 기관의 설치 정책을 따르세요. 연구 데이터로 사용하기 전에 격리된 Windows 11 x64 환경에서 설치와 예시 출력부터 확인하세요. 차단되면 보안 설정을 변경하지 말고 담당자에게 문의하세요.

## 처음 열기

압축을 풀고 QuickStart-KO.pdf 또는 QuickStart-EN.pdf를 읽어 주세요. PowerShell에서 `Get-FileHash .\PocketDock-Setup.exe`로 계산한 값을 SHA256SUMS.txt와 대조할 수 있습니다. 송신자에게 별도로 받은 해시와도 비교하세요.

이번 대체 설치 파일은 Windows x64용 자체 압축 해제 프로그램입니다. Y를 입력하면 현재 사용자의 %LOCALAPPDATA%\Programs\PocketDockRC 아래 설치하고 바탕화면에 PocketDock RC 바로가기를 만듭니다. 바로가기를 만들지 못하면 설치 폴더의 PocketDock.cmd를 실행합니다. 최초 실행에 인터넷과 여유 공간 6 GB 이상이 필요합니다. Python과 계산 도구를 자동으로 준비합니다. 서버 창을 유지하고 http://127.0.0.1:8078 에서 이용하세요. 단백질 자료가 준비되면 먼저 워크벤치를 쓸 수 있습니다. 라이브러리는 별도로 준비됩니다.

## 연구 기록 보호

일시 중단 완료 후 서버를 닫고 %LOCALAPPDATA%\PocketDock\data 전체를 백업하세요. 바로가기와 설치 폴더를 지워도 이 데이터는 남습니다. 다른 기기나 환경에서 기존 계산의 재개가 제한될 수 있습니다. 업데이트 전에 백업하세요. 기존 실행의 계산 엔진을 알 수 없으면 보고서에 미기록으로 표시합니다.

## 변경 사항과 한계

- 빠른 탐색 기본값과 표본 비율 안내, 공통 포켓 선정 근거, 한국어 도움말을 추가했습니다.
- 표본 결과에서 평가하지 않은 화합물은 미탐색으로 남습니다. 실험적 계층 탐색의 대규모 사용 제한은 유지합니다.
- 예측 점수와 포즈는 실험 활성, 독성, 구매 가능성을 보장하지 않습니다. 공급사별 구조와 실재고를 다시 확인하세요.
- ZIP을 풀면 HTML 및 Excel 보고서를 오프라인에서 볼 수 있습니다. 3D에는 WebGL이 필요합니다.
- 앱에서 새로운 자료를 받거나 재고를 확인할 때는 네트워크가 필요합니다. 공급사 및 공공 데이터 서비스의 변경 또는 연결 장애로 초기 구축이 지연될 수 있습니다.
- 연구 결과와 원본 데이터베이스는 설치 파일에 포함하지 않습니다. 외부 자료는 각 제공자의 이용 조건을 따릅니다.

## English

Unsigned Windows x64 self-extracting test build. Windows runtime verification is pending. Follow your institution's software policy and check the SHA-256 digest before use. Extract the ZIP, read QuickStart-EN.pdf and enter Y in the setup window. Start PocketDock RC from the desktop or open PocketDock.cmd in the installation directory. Back up %LOCALAPPDATA%\PocketDock\data after stopping the server. Removing the application directory and shortcut retains user data. The offline example is supplied separately. No claims of experimental efficacy or safety are made.
