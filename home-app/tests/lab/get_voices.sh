#!/bin/bash
# Downloads the offline voices for the lab (about 270 MB) into ~/.cache/sara-local/voices.
set -euo pipefail
home=${XDG_CACHE_HOME:-$HOME/.cache}/sara-local
mkdir -p "$home/voices"; cd "$home/voices"
get() { [ -s "$2" ] || { echo "$2"; curl -4 -fL --retry 3 --progress-bar -o "$2.part" "$1/$2" && mv "$2.part" "$2"; }; }
kokoro=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1
piper=https://huggingface.co/rhasspy/piper-voices/resolve/main
get $kokoro kokoro-v1.0.int8.onnx; get $kokoro voices-v1.0.bin
for f in onnx onnx.json; do
  get $piper/hi/hi_IN/priyamvada/medium hi_IN-priyamvada-medium.$f; get $piper/en/en_US/lessac/medium en_US-lessac-medium.$f
done
uv pip install -q -p "$home/venv/bin/python" kokoro-onnx
echo "Done. Reload the lab page."
