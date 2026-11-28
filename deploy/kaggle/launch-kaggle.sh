#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
if [ "$#" -ge 1 ];then OWNER="$1";else OWNER="$(printenv KAGGLE_USERNAME || :)";fi
if [ -z "$OWNER" ];then echo "Set KAGGLE_USERNAME (the account slug, not an API key)." >&2;exit 2;fi
if ! [[ "$OWNER" =~ ^[A-Za-z0-9_-]+$ ]];then echo "Invalid Kaggle username." >&2;exit 2;fi
if ! command -v kaggle >/dev/null 2>&1;then echo "Install Kaggle CLI using uv tool install kaggle." >&2;exit 3;fi
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT
cp "$ROOT/moneyprinterturbo_gpu.ipynb" "$TMP/"
python3 - "$ROOT/kernel-metadata.json" "$TMP/kernel-metadata.json" "$OWNER" <<'PY2'
import json,sys
src,dst,owner=sys.argv[1:]
with open(src,encoding="utf-8") as f: data=json.load(f)
data["id"]=owner+"/moneyprinterturbo-gpu-workspace"
with open(dst,"w",encoding="utf-8") as f:json.dump(data,f,indent=2)
PY2
kaggle kernels push -p "$TMP" --accelerator NvidiaTeslaT4 --timeout 1800
echo "Check: kaggle kernels status $OWNER/moneyprinterturbo-gpu-workspace"
