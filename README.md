# PocketDock

[한국어로 보기](README.ko.md) · [Projects and 3D images](docs/Results.md#projects-and-3d-images)

PocketDock runs on your computer and shows how a small molecule might fit into a human protein. Explore one compound in 3D or compare a panel of compounds. Export results to Excel and an interactive HTML report that opens offline.

## Get started

**Windows 11 (x64)** · If you received the Windows ZIP, follow the [one-page setup guide](docs/QuickStart-EN.pdf). The installer is unsigned and still awaits testing on Windows.

**macOS or Linux** · With Git, [uv](https://docs.astral.sh/uv/) and curl installed, run these commands in a terminal. The first setup downloads the data.

```sh
git clone https://github.com/kangk1204/PocketDock.git
cd PocketDock
./setup.sh
./start.sh
```

Open [PocketDock](http://127.0.0.1:8078/) and keep the terminal open. Next time, run only `./start.sh` from the PocketDock folder.

Use **환경설정** (Settings) to adjust CPU allocation (50% by default). In normal mode, closing the last tab requests a pause after 30 seconds. Choose continuous or overnight mode to keep processing with the server open. Find Excel and offline 3D reports in **연구노트** (Research notes).

## Try the caffeine example

The interface is in Korean. In **워크벤치** (Workbench), select a protein, click **카페인 예시 입력** (Load caffeine), then **자동 비교 실행** (Run comparison).

[Read your results](docs/Results.md) · [Technical guide in Korean](docs/Reference-KO.md) · [Data sources and citations](docs/Reference-KO.md#데이터와-출처)
