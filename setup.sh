#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
uv venv --allow-existing --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements.txt
mkdir -p tools
case "$(uname -s)" in Darwin) os=mac ;; Linux) os=linux ;; *) echo "Requires macOS or Linux" >&2; exit 1 ;; esac
case "$(uname -m)" in arm64|aarch64) arch=aarch64 ;; x86_64) arch=x86_64 ;; *) echo "Unsupported architecture" >&2; exit 1 ;; esac
asset="vina_1.2.7_${os}_${arch}"
case "$asset" in
  vina_1.2.7_linux_aarch64) expected=d30c18a7d5f6f8ea9146e1cbc0aa7ade0bbb105b54ece08b4e5a7fa53edb6c62 ;;
  vina_1.2.7_linux_x86_64) expected=f31f774f723bba7bbe6e9d1c47577020eea9a8da16424284c043d22593570644 ;;
  vina_1.2.7_mac_aarch64) expected=823c2bbacf26d72183861322345f0a89736aca66c8e81054c66f93af5ad623f1 ;;
  vina_1.2.7_mac_x86_64) expected=9f44ccbb163223613283a75d0be53235d9e63f4da08292cb7196144f9838b7f9 ;;
  *) echo "Unsupported Vina binary" >&2; exit 1 ;;
esac
verify_vina() {
  .venv/bin/python - "$1" "$expected" <<'PYCODE'
import hashlib
import sys

with open(sys.argv[1], "rb") as binary:
    raise SystemExit(hashlib.file_digest(binary, "sha256").hexdigest() != sys.argv[2])
PYCODE
}
if [[ ! -x tools/vina ]] || ! verify_vina tools/vina; then
  tmp="$(mktemp tools/vina.XXXXXXXX)"
  trap 'rm -f "$tmp"' EXIT
  curl -fL --retry 2 "https://github.com/forlilab/AutoDock-Vina/releases/download/v1.2.7/$asset" -o "$tmp"
  verify_vina "$tmp" || { echo "Vina SHA-256 verification failed" >&2; exit 1; }
  chmod +x "$tmp"
  mv "$tmp" tools/vina
  trap - EXIT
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
