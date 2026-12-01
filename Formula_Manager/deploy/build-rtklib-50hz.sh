#!/bin/bash
# RTKLIB b34, built natively for the Formula Manager PPK service.
set -euo pipefail
dest=${1:-/opt/formula-manager/rtklib-b34-obs100hz}
commit=180043ee24b6d2b168f98b64be15f69d50046b1a
if [[ -x "$dest/convbin" && -x "$dest/rnx2rtkp" && -f "$dest/BUILD" ]] &&
   [[ $(cat "$dest/BUILD") == "$commit OBS_100HZ" ]]; then
    exit 0
fi
if [[ -e "$dest" ]]; then
    echo "Neúplná nebo neznámá sestava v $dest." >&2
    exit 1
fi
mkdir -p "$(dirname "$dest")"
stage=$(mktemp -d "$(dirname "$dest")/.rtklib-build-XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
repo="$stage/src"
git clone --quiet --filter=blob:none --single-branch --branch v2.4.3-b34 --depth 1 --no-checkout \
    https://github.com/tomojitakasu/RTKLIB.git "$repo"
test "$(git -C "$repo" rev-parse HEAD)" = "$commit"
git -C "$repo" sparse-checkout set --no-cone '/src/' '/app/consapp/convbin/' '/app/consapp/rnx2rtkp/' '/LICENSE.txt'
git -C "$repo" checkout --quiet --detach "$commit"
# The .pos header and stored job identify this processing profile.
sed -i 's/^#define PATCH_LEVEL "b34"/#define PATCH_LEVEL "b34-obs100hz"/' "$repo/src/rtklib.h"
grep -q '^#define PATCH_LEVEL "b34-obs100hz"' "$repo/src/rtklib.h"
mkdir "$stage/bin"
for tool in convbin rnx2rtkp; do
    project="$repo/app/consapp/$tool/gcc"
    make -C "$project" -j2 CC="cc -DOBS_100HZ -D_DEFAULT_SOURCE" LDLIBS="-lm -lrt -pthread" "$tool"
    install -m 0755 "$project/$tool" "$stage/bin/$tool"
done
install -m 0644 "$repo/LICENSE.txt" "$stage/bin/LICENSE.txt"
printf '%s OBS_100HZ\n' "$commit" > "$stage/bin/BUILD"
chmod 0755 "$stage/bin"
chmod 0644 "$stage/bin/BUILD"
mv -T -- "$stage/bin" "$dest"
