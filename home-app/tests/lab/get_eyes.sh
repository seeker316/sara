#!/bin/bash
# Downloads the offline photo model for the lab (about 3 GB) into ~/.cache/sara-local/eyes:
# Qwen3-VL 4B (Apache 2.0, by Qwen) and llama.cpp (MIT), the program that runs it. Checksums are verified.
set -euo pipefail
eyes=${XDG_CACHE_HOME:-$HOME/.cache}/sara-local/eyes
mkdir -p "$eyes"; cd "$eyes"
get() { # address, file, sha256
  [ -s "$2" ] && return; echo "$2"
  curl -4 -fL --retry 5 -C - --progress-bar -o "$2.part" "$1/$2"
  echo "$3  $2.part" | sha256sum -c --quiet || { rm "$2.part"; echo "$2 is damaged, run this again"; exit 1; }
  mv "$2.part" "$2"
}
get https://github.com/ggml-org/llama.cpp/releases/download/b13815 llama-b13815-bin-ubuntu-vulkan-x64.tar.gz 715a5c621501890590ccc23770e27d3538c2d058800d3d6482eb9d7d74c041a4
[ -d llama ] || { rm -rf llama.new; mkdir llama.new; tar -xzf llama-b13815-bin-ubuntu-vulkan-x64.tar.gz -C llama.new --strip-components=1; mv llama.new llama; }
qwen=https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF/resolve/main
get $qwen mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf 30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d
get $qwen Qwen3VL-4B-Instruct-Q4_K_M.gguf 66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a
echo "Done. Start tests/lab/run.sh again."
