#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
uv venv --allow-existing --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements.txt
mkdir -p tools
if [[ ! -x tools/vina ]]; then
  case "$(uname -s)" in Darwin) os=mac ;; Linux) os=linux ;; *) echo "Requires macOS or Linux" >&2; exit 1 ;; esac
  case "$(uname -m)" in arm64|aarch64) arch=aarch64 ;; x86_64) arch=x86_64 ;; *) echo "Unsupported architecture" >&2; exit 1 ;; esac
  curl -fL --retry 2 "https://github.com/forlilab/AutoDock-Vina/releases/download/v1.2.7/vina_1.2.7_${os}_${arch}" -o tools/vina.tmp
  chmod +x tools/vina.tmp
  mv tools/vina.tmp tools/vina
fi
tools/vina --version
if [[ ! -f data/catalog.sqlite ]]; then .venv/bin/python catalog.py; fi
if ! .venv/bin/python - <<'PYCODE'
import json
from pathlib import Path

folder = Path("data/libraries")
try:
    version = (folder / "current").read_text().strip()
    release = json.loads((folder / (version + ".json")).read_text())
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(release.get("procurement") != "individual-sku-v1" or release.get("filter_version", 1) < 3)
PYCODE
then
  .venv/bin/python library_sources.py
  .venv/bin/python library_catalog.py
fi
