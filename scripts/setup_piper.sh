#!/usr/bin/env bash
# Piper TTS (offline, on demand, no daemon) into the existing .venv-tts. Idempotent.
#   bash scripts/setup_piper.sh
# Rollback: .venv-tts/bin/pip uninstall -y piper-tts onnxruntime && rm -rf tts/
set -euo pipefail
REPO="${REPO:-/home/pi/edge-assistant-rpi}"
VENV="$REPO/.venv-tts"
VOICE=id_ID-news_tts-medium
[ -x "$VENV/bin/piper" ] || "$VENV/bin/pip" install -q --disable-pip-version-check piper-tts
mkdir -p "$REPO/tts" && cd "$REPO/tts"
BASE=https://huggingface.co/rhasspy/piper-voices/resolve/main
[ -f voices.json ] || curl -4 -fsSL -o voices.json "$BASE/voices.json"
for ext in onnx onnx.json; do
  [ -f "$VOICE.$ext" ] || curl -4 -fsSL -o "$VOICE.$ext" "$BASE/id/id_ID/news_tts/medium/$VOICE.$ext"
done
python3 - "$VOICE" <<'PY'
import hashlib, json, sys
files = json.load(open("voices.json"))[sys.argv[1]]["files"]
for name, meta in files.items():
    if name.endswith((".onnx", ".onnx.json")):
        local = name.rsplit("/", 1)[1]
        ok = hashlib.md5(open(local, "rb").read()).hexdigest() == meta["md5_digest"]
        print(local, "md5 OK" if ok else "MD5 MISMATCH")
        if not ok:
            raise SystemExit(1)
PY
rm -f voices.json
S=$(date +%s%N)
echo "Tes Piper." | "$VENV/bin/piper" -m "$VOICE.onnx" -f /tmp/piper-test.wav >/dev/null 2>&1
echo "piper ok: $(( ($(date +%s%N) - S) / 1000000 )) ms, $(stat -c %s /tmp/piper-test.wav) bytes"
