#!/bin/sh
set -eu

if [ "$1" = --namespace ]; then
    /sbin/ip link set lo up
    /bin/mount --bind "$4" /tmp
    for library in /lib/libEGL.so.* /lib/libGLESv2.so.* /lib/libgallium-*.so \
        /lib/libvulkan.so.* /lib/libvk_swiftshader.so \
        /usr/lib/libEGL.so.* /usr/lib/libGLESv2.so.* /usr/lib/libgallium-*.so \
        /usr/lib/libvulkan.so.* /usr/lib/libvk_swiftshader.so; do
        if [ -f "$library" ] && [ ! -L "$library" ]; then
            /bin/mount --bind /dev/null "$library"
        fi
    done
    exec /bin/setpriv --reuid 65534 --regid 65534 --clear-groups \
        /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin TMPDIR=/tmp PYTHONPATH="$2" \
        /usr/bin/python3 -B "$2/graphics.py" "$3" "$4"
fi

archive=$1
work=$2
scratch=$(pwd)
printf '%s  %s\n' 0103d7fded225b8c03883cb82fd15887939facafaba33d75d7831dcb2fa926e7 "$archive" |
    sha256sum -c -
mkdir "$work"
python3 -B -m tarfile --filter data -e "$archive" "$work"
package=chromium-156.0.8078.79-r2-linux-x86_64-musl

for variant in intact without-egl without-vulkan; do
    if [ "$variant" = without-egl ]; then
        rm "$work/$package/libEGL.so" "$work/$package/libGLESv2.so" \
            "$work/$package/lib/libEGL.so.1" "$work/$package/lib/libGLESv2.so.2" \
            "$work/$package/lib/libgallium-26.1.6.so"
    elif [ "$variant" = without-vulkan ]; then
        rm "$work/$package/libvulkan.so.1" "$work/$package/libvk_swiftshader.so"
    fi
    mkdir "$work/$variant"
    doas chown 65534:65534 "$work/$variant"
    status=0
    doas unshare --net --pid --fork --mount-proc /bin/sh "$scratch/graphics.sh" \
        --namespace "$scratch" "$work/$package/chromium" "$work/$variant" \
        > "$work/$variant.log" || status=$?
    cat "$work/$variant.log"
    [ "$status" -eq 0 ] || exit "$status"
done
