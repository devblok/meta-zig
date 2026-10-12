SUMMARY = "Zig programming language compiler - native"
DESCRIPTION = "Zig is a general-purpose programming language and toolchain for maintaining robust, optimal, and reusable software."
HOMEPAGE = "https://ziglang.org/"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://LICENSE;md5=d934d7758eb646c9c6a2162d88427689"

# Zig 0.17 statically links LLVM/Clang/LLD 22, the same release OE-Core
# Wrynose builds, so it reuses the ordinary native providers instead of a
# private LLVM. Zig needs every default LLVM backend; this layer's llvm
# bbappend widens llvm-native to "all" while ZIGVERSION selects 0.17.
DEPENDS = "llvm-native clang-native lld-native libxml2-native python3-native zlib-native zstd-native"

SRC_URI = "https://ziglang.org/download/${PV}/zig-${PV}.tar.xz \
           file://0001-fix-zig-wasm2c-path.patch \
           file://0002-cmake-honor-explicit-llvm-config.patch \
           file://0003-cmake-fall-back-to-Os-for-GCC-older-than-12.patch"
SRC_URI[sha256sum] = "b6c7f1728f043700d6529bac980800792f824256a9d2f1839b3d62beed0b8abd"

S = "${UNPACKDIR}/zig-${PV}"

inherit cmake native

EXTRA_OECMAKE = " \
    -DZIG_LLVM_CONFIG_EXECUTABLE='${STAGING_BINDIR_NATIVE}/llvm-config' \
    -DZIG_USE_LLVM_CONFIG=ON \
    -DZIG_STATIC_LLVM=ON \
    -DZIG_STATIC_ZLIB=ON \
    -DZIG_STATIC_ZSTD=ON \
    -DCMAKE_BUILD_TYPE=Release \
    -DZIG_TARGET_MCPU=baseline \
"

do_install() {
    install -d ${D}${bindir}
    install -m 755 ${B}/stage3/bin/zig ${D}${bindir}/zig

    # The standard library is required, not an optional installation artifact.
    cp -R ${B}/stage3/lib ${D}${prefix}/
}

# Zig is architecture-specific
INSANE_SKIP:${PN} = "arch"
