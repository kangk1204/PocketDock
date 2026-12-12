# PocketDock

[English](README.md) · [연구노트와 3D 이미지](docs/Reference-KO.md#연구노트와-3d-이미지)

PocketDock은 화합물이 사람 단백질에 어떤 자세로 결합할지 예측하는 프로그램입니다. 내 컴퓨터에서 화합물 한 종을 3D로 살펴보거나 여러 화합물을 비교할 수 있습니다. 여러 화합물의 결과는 Excel과 오프라인에서 열리는 HTML 보고서로 저장할 수 있습니다.

## 시작하기

**Windows 11 (x64)** · 설치용 ZIP을 받았다면 [한 페이지 설치 안내서](docs/QuickStart-KO.pdf)를 따라 하세요. 설치 파일에는 전자서명이 없으며 Windows에서의 실행 시험은 아직 남아 있습니다.

**macOS 또는 Linux** · Git, [uv](https://docs.astral.sh/uv/), curl을 설치한 뒤 터미널에서 아래 명령을 실행하세요. 처음 설치할 때는 인터넷으로 데이터를 받습니다.

```sh
git clone https://github.com/kangk1204/PocketDock.git
cd PocketDock
./setup.sh
./start.sh
```

터미널을 열어 둔 채 [PocketDock](http://127.0.0.1:8078/)을 여세요. 다음부터는 PocketDock 폴더에서 `./start.sh`만 실행하면 됩니다.

## 카페인으로 연습하기

**워크벤치**에서 단백질을 검색해 선택한 뒤 **카페인 예시 입력** → **자동 비교 실행**을 누르세요.

[결과 읽는 법](docs/Reference-KO.md#화면과-결과-확인) · [상세 사용법과 계산 기준](docs/Reference-KO.md) · [데이터 출처와 인용](docs/Reference-KO.md#데이터와-출처)
