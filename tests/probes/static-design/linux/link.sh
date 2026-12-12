#!/bin/sh
set -eu

clang=/opt/chromium-llvm/bin/clang
for probe in relro allocator sandbox crashpad; do
    "$clang" --target=x86_64-unknown-linux-musl --sysroot="$PWD/sysroot" \
        -rtlib=compiler-rt -fuse-ld=lld -fPIE -static-pie \
        -fno-builtin -pthread -Wl,-z,relro,-z,now,--build-id=sha1,--trace \
        "$probe.c" -o "$probe-static" > "$probe-static.link"
done
for probe in relro crashpad; do
    "$clang" --target=x86_64-unknown-linux-musl --sysroot="$PWD/sysroot" \
        -rtlib=compiler-rt -fuse-ld=lld -fPIE -pie \
        -Wl,-z,relro,-z,now,--build-id=sha1,--dynamic-linker="$PWD/sysroot/usr/lib/libc.so" \
        "$probe.c" -o "$probe-dynamic"
done
