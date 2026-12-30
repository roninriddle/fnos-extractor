#!/bin/sh
set -eu

repo_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
fnpack=${FNPACK:-fnpack}
case "$fnpack" in
    /*) ;;
    *) fnpack=$(command -v "$fnpack") ;;
esac
work_dir=$(mktemp -d "${TMPDIR:-/tmp}/fnos-extractor-fpk.XXXXXXXX")
trap 'rm -rf "$work_dir"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

stage="$work_dir/fnos-extractor"
cp -R "$repo_dir/packaging/fnos" "$stage"
platform=${FPK_PLATFORM:-x86}
case "$platform" in
    x86)
        wheel_arch=x86_64
        sevenzip_arch=x64
        sevenzip_sha=2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e
        ;;
    arm)
        wheel_arch=aarch64
        sevenzip_arch=arm64
        sevenzip_sha=edcc408aacce77da5223728f2eceb5e9f6dc713b8a9df934ad21e2a7f7560627
        ;;
    *) printf '%s\n' 'FPK_PLATFORM 应为 x86 或 arm。' >&2; exit 1 ;;
esac
sed "s/^platform=.*/platform=$platform/" "$repo_dir/packaging/fnos/manifest" > "$stage/manifest"
source_dir="$stage/app"
mkdir -p "$source_dir/bin" "$stage/wizard" "$source_dir/packaging/fnos"
cp "$stage/manifest" "$source_dir/packaging/fnos/manifest"
version=$(sed -n 's/^version=//p' "$stage/manifest")
printf '%s\n' "$version" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
cp "$repo_dir/app.py" "$repo_dir/extraction_guard.py" "$repo_dir/fnos_access.py" "$source_dir/"
cp -R "$repo_dir/templates" "$repo_dir/static" "$source_dir/"
cp "$stage/app/ui/images/icon_64.png" "$stage/ICON.PNG"
cp "$stage/app/ui/images/icon_256.png" "$stage/ICON_256.PNG"
cp "$stage/ICON_256.PNG" "$source_dir/static/images/fnos-extractor.png"
chmod 755 "$stage"/cmd/*

archive_cache=${FPK_DOWNLOAD_CACHE:-$work_dir}
mkdir -p "$archive_cache"
fetch_archive() {
    filename=$1
    url=$2
    checksum=$3
    if [ ! -f "$archive_cache/$filename" ]; then
        curl --fail --location --silent --show-error "$url" -o "$work_dir/$filename"
        printf '%s  %s\n' "$checksum" "$work_dir/$filename" | shasum -a 256 -c -
        if [ "$archive_cache" != "$work_dir" ]; then
            cp "$work_dir/$filename" "$archive_cache/$filename"
        fi
    else
        printf '%s  %s\n' "$checksum" "$archive_cache/$filename" | shasum -a 256 -c -
    fi
}

sdk_name=trim-web-app-0.7.0.tgz
fetch_archive "$sdk_name" 'https://registry.npmjs.org/@trimjs/web-app/-/web-app-0.7.0.tgz' \
    fbb0704664e9a5d23887183fb2132606e4fcd445b55d689840f2bb015fedb86a
tar -xOf "$archive_cache/$sdk_name" package/dist/index.js > "$source_dir/static/trim-web-app.js"

sevenzip_name="7z2606-linux-$sevenzip_arch.tar.xz"
fetch_archive "$sevenzip_name" "https://github.com/ip7z/7zip/releases/download/26.06/$sevenzip_name" "$sevenzip_sha"
tar -xOf "$archive_cache/$sevenzip_name" 7zzs > "$source_dir/bin/7z"
tar -xOf "$archive_cache/$sevenzip_name" License.txt > "$source_dir/bin/7-Zip-LICENSE.txt"
chmod 755 "$source_dir/bin/7z"

python3 -m pip --disable-pip-version-check install --target "$source_dir/vendor" \
    --platform "manylinux_2_34_$wheel_arch" --platform "manylinux_2_28_$wheel_arch" \
    --platform "manylinux2014_$wheel_arch" --python-version 3.11 \
    --only-binary=:all: --no-compile -r "$repo_dir/requirements.txt"

suffix=
for option do
    if [ "$option" = --nosign ]; then
        suffix=_unsigned
    fi
done
# 在临时目录创建包，防止误打入仓库内的本地配置或数据。
(cd "$stage" && "$fnpack" build "$@")
mkdir -p "$repo_dir/dist"
output="$repo_dir/dist/fnos-extractor_${version}_${platform}${suffix}.fpk"
cp "$stage/fnos-extractor.fpk" "$output"
printf '%s\n' "$output"
