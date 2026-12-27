#!/bin/bash
# Installs the "Hey Sara" detector (sherpa-onnx, Apache 2.0) in /opt/sara/wake. setup.sh runs this.
# Every file is checked against a fixed checksum. Talk still works without it.
set -euo pipefail
target=/opt/sara/wake version=sherpa-onnx-2.0.4-zh-en-2025-12-20
[ "$(cat $target/version 2>/dev/null)" = "$version" ] && exit 0
[ "$(uname -m) $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = "aarch64 3.13" ] ||
  { echo "Needs 64-bit Raspberry Pi OS with Python 3.13."; exit 1; }
umask 022
work=$(mktemp -d /opt/sara/wake-new.XXXX)
trap 'rm -rf "$work"' EXIT
mkdir "$work/get" "$work/wake" "$work/wake/lib" "$work/wake/model"
echo "Downloading the \"Hey Sara\" detector (51 MB, once)"
while read -r sum url; do
  curl -sSfL --retry 3 --max-time 600 -o "$work/get/${url##*/}" "$url"
  echo "$sum  $work/get/${url##*/}" | sha256sum -c --quiet
done <<LIST
e6d37cbc0c68f944e22dd920b26dcabf7a83c395ed05d99165c06ab8c1fc83e8 https://files.pythonhosted.org/packages/1d/98/85fec18177d519e7a78f5dfea45455334785c65a99017c4231559c0aaac4/sherpa_onnx-2.0.4-cp313-cp313-manylinux2014_aarch64.manylinux_2_17_aarch64.whl
a3660eb06de68740740877fc9362ef871f2ea37f9bc4b9daf1b6309f5ede54a0 https://files.pythonhosted.org/packages/5a/70/2f2e7e829a55e445dd63ab1833e4fdb7853f22eb35d165dff7175356ffec/sherpa_onnx_core-2.0.4-py3-none-manylinux2014_aarch64.whl
68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6 https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2
LIST
python3 -I - "$work" <<'PY'
import glob, os, sys, tarfile, zipfile
work = sys.argv[1]
for wheel in glob.glob(work + "/get/*.whl"):
    zipfile.ZipFile(wheel).extractall(work + "/wake/lib")
part = "-epoch-13-avg-2-chunk-16-left-64"
wanted = {"tokens.txt", "encoder" + part + ".int8.onnx", "decoder" + part + ".onnx", "joiner" + part + ".int8.onnx"}
with tarfile.open(glob.glob(work + "/get/*.tar.bz2")[0]) as model:
    for item in model:
        name = os.path.basename(item.name)
        if item.isfile() and name in wanted and item.name.count("/") == 1:
            wanted.remove(name)
            with open(work + "/wake/model/" + name, "wb") as out:
                out.write(model.extractfile(item).read())
assert not wanted, wanted
PY
echo "$version" > "$work/wake/version"
rm -rf "$target"
mv "$work/wake" "$target"
chmod -R a+rX "$target"
echo "Installed the \"Hey Sara\" detector."
