# meta-zig — Wrynose migration

This branch provides the **Zig 0.17.0 native compiler** (default), the pinned
**Zig 0.16.x** compiler as a fallback, the existing `zig.bbclass` cross-build
interface, and `hello-zig`. It declares Wrynose
compatibility as a **static-validated migration candidate**, not as a claim of
successful Yocto builds or Pluto hardware qualification.

## Version selection

`conf/layer.conf` sets `ZIGVERSION ??= "0.17.0"` and
`PREFERRED_VERSION_zig-native ??= "${ZIGVERSION}%"`. Set
`ZIGVERSION = "0.16.0"` (local.conf or distro) to select the 0.16 fallback
recipe (`PV = "0.16.0+git"`) and its private LLVM 21.

| Zig | Recipe | LLVM/Clang/LLD |
| --- | --- | --- |
| 0.17.0 (default) | `zig-native_0.17.0.bb` | OE-Core's ordinary `llvm-native`, `clang-native`, `lld-native` (22.1.8) |
| 0.16.x | `zig-native_git.bb` | private `zig-llvm-native` 21.1.8 |

## Zig 0.17: OE-Core LLVM 22

Zig 0.17.0 requires LLVM 22.x, the release OE-Core Wrynose already builds for
mesa, libclc and clang. Reusing it avoids a second LLVM build in images that
need OE's LLVM anyway. The recipe fetches the ziglang.org release tarball
(SHA256 `b6c7f1728f043700d6529bac980800792f824256a9d2f1839b3d62beed0b8abd`)
and links LLVM, Clang and LLD statically:

- `llvm-native` and `clang-native` install their static component archives
  next to `libLLVM-22.so`/`libclang-cpp.so`, so `llvm-config --link-static`
  works. `lld-native` (OE-Core `lld_git.bb`, not built by images otherwise)
  supplies the static LLD libraries and headers.
- Zig refuses an LLVM without every default backend. OE-Core's native list
  lacks AVR, Hexagon, Lanai, MSP430, Sparc, SystemZ, VE, WebAssembly and
  XCore, so `recipes-devtools/llvm/llvm_git.bbappend` sets
  `LLVM_TARGETS_TO_BUILD = "all"` (LLVM 22's `LLVM_ALL_TARGETS`, identical to
  Zig's required list) for the **native variant only**, and only while
  `ZIGVERSION` is 0.17 or newer. Target and nativesdk LLVM are unchanged.
  Enabling it rebuilds `llvm-native` and its dependents once.
- Patch `0002-cmake-honor-explicit-llvm-config.patch` (0.17-only, in
  `zig-0.17.0/`, the recipe's `${BP}`: `BPN` drops `-native`) makes Zig use
  the native sysroot's `llvm-config` and fail instead of searching PATH.
  Clang/LLD discovery is upstream's, hinted by that `llvm-config`'s library
  directory.
- Zig 0.17 compiles its bootstrap C (`zig1.c`, `zig2.c`) with `-Oz`, which
  GCC accepts only since 12. Patch `0003` uses `-Os` instead on older host
  GCC (e.g. 11.4 on Ubuntu 22.04, still a supported Wrynose host).
- `zig build` in 0.17 no longer accepts `--global-cache-dir`; `zig.bbclass`
  now exports `ZIG_GLOBAL_CACHE_DIR` instead, which every Zig version reads.
  Recipes that run `zig build` themselves must drop that flag too.

## Zig 0.16 fallback: private LLVM 21

Zig revision `7056ba9a5c750305726be862a51ff18e2318c138` is the preserved
0.16.x-era Codeberg source pin and needs LLVM/Clang/LLD **21**. The recipe uses
`nobranch=1` to validate that exact commit in any ref namespace, not the absent
`0.16.x` branch. The observed fetched cache retains it under PR refs 35981 and
35983; this does not prove future ref retention or actual fetch-task success.
Neither the compiler source pin nor its version was upgraded.
Wrynose's ordinary LLVM **22.1.8**
is not a substitute. `zig-native` retains its public recipe name and depends
on `zig-llvm-native`, built from the layer's existing LLVM **21.1.8** monolithic
release archive:

- SHA256: `4633a23617fa31a3ea51242586ea7fb1da7140e426bd62fc164261fe036aa142`
- Original recipe/patch provenance: meta-clang walnascar, vendored at
  `9880651562c713b28dbd99797a5d1b138955a7cf` and retained in this layer's history.
- The private recipe builds static LLVM, Clang and LLD component libraries,
  all default LLVM 21 backends (including ARM, NEON support and SPIRV), headers,
  CMake exports and the native tools referenced by those exports.
- The recipe confines installation/staging to
  `${STAGING_LIBDIR_NATIVE}/zig-llvm-21/{bin,lib,include,share,...}`. Its
  `:class-native` install-path overrides survive Wrynose's deferred `native`
  inheritance. The ordinary native staging root is retained for sstate's
  producer-root trimming and rebasing into a consumer's native sysroot.
  Tools, headers, libraries and CMake packages must remain private; the
  private binaries are not added to the general tool PATH.
- `zig-native` selects the private `llvm-config` explicitly. Its patched CMake
  finders reject a wrong LLVM version or missing backend and require every
  Clang/LLD library from the private prefix; they cannot fall back to a host
  or ordinary native provider. Default upstream discovery is unchanged when
  these private options are absent.
- The compression-library export patch is rebased from the vendored patch
  `0028`. It keeps zlib/zstd references independent of the producer's absolute
  sysroot and imported CMake compression targets. Target-driver, runtime,
  LLDB, SDK and cross-toolchain patches are not carried into this native-only
  dependency. The old executable-export suppression patch is unnecessary:
  native tools and exports are staged together in the private subtree.

There is **no global LLVM21 version/provider contract**. The old preferred
versions for `clang` and `clang-native` are removed. The `clang-layer` dependency
is deliberately retained; changing manifest/layer dependencies is outside
this component's scope. OE-Core supplies ordinary Wrynose compiler recipes.

## Canonical repository workflow

Use this layer in ordinary `repo init` / `repo sync` project checkouts from the
Pluto Wrynose manifest. Repo manages Git metadata under that workspace's own
`.repo`; do not attach another workspace's `.git` stores or use linked worktrees.
For development, use `repo start wrynose layers/meta-zig` only if that branch is
not already present. Local commits require separately approved publication
before remote consumers can sync their manifest pins. The deleted Scarthgap
workspace is not a dependency.

## Active and dormant metadata

`conf/layer.conf` discovers only:

- `recipes-devtools/zig-llvm/zig-llvm-native_*.bb`
- `recipes-devtools/zig/zig-native_*.bb`
- `recipes-examples/*/*.bb`

The complete old `recipes-devtools/clang/` suite and its broad
`clang_git.bbappend` remain in the checkout for provenance but are **not
exposed through BBFILES**. They are **not qualified for Wrynose**, target use,
SDK use, shared-source SPDX generation, or coexistence with ordinary LLVM.
Do not re-enable them as a workaround. This layer does not provide Zig in an
SDK, target LLVM21, compiler-rt, libc++, LLDB, OpenMP or a global clang override.

The active LLVM recipe owns its normal fetch/unpack/patch tasks and source
tree under `${UNPACKDIR}`. It does not reuse the obsolete `work-shared` source
provider, delete source tasks, or override SPDX shared-source detection.
Wrynose's normal SPDX3 dependency/task ordering applies. The `cmake` class
supplies the **cmake-native recipe dependency** and Ninja; the removed
`cmake-native` **class** is neither inherited nor copied into this layer.

Git sources now follow Wrynose's `${UNPACKDIR}/${BP}` default destination;
`hello-zig`'s local files use `${UNPACKDIR}`. The example uses the pinned Zig
series' `root_module` and `std.Io`/`std.process.Init` interfaces.

## Building projects with `zig.bbclass`

The public class variables and target mapping are preserved:

| Variable | Default | Purpose |
| --- | --- | --- |
| `TOOLCHAIN_zig` | `zig` | Existing toolchain identifier |
| `ZIG` | `${STAGING_BINDIR_NATIVE}/zig` | Native compiler |
| `ZIG_BUILD_MODE` | `ReleaseSafe` | Optimization mode |
| `ZIG_TARGET` | `zig_target_map(d)` | Cross-compilation triple |
| `ZIG_MCPU` | Empty | Optional `-Dcpu=` selection |
| `ZIG_OUT` | `${WORKDIR}/build` | Installation/build output |
| `ZIG_BUILD_ARGS` | Empty | Arguments to `zig build` |
| `EXTRA_ZIGBUILD` | Empty | Additional arguments |
| `ZIG_CACHE_DIR` | `${WORKDIR}/.zig-cache` | Per-recipe cache |
| `ZIG_GLOBAL_CACHE_DIR` | `${TMPDIR}/zig-cache` | Shared artifact cache |

The existing `B` default and layer `ZIGVERSION`/version variables are also
retained. Recipes continue to inherit `zig`, set their source and license,
and optionally customize these variables. For example:

```bitbake
inherit zig
ZIG_BUILD_MODE = "ReleaseFast"
ZIG_MCPU = "cortex_a9+neon"
```

For ARM with `TARGET_OS = "linux-gnueabi"`, `callconvention-hard` in
`TUNE_FEATURES` selects `arm-linux-gnueabihf`; soft-float still selects
`gnueabi`. The glibc version comes from the existing class logic, including
`GLIBCVERSION` fallback and wildcard stripping. Cortex-A9/NEON CPU selection
via `ZIG_MCPU` is unchanged; the class does not invent or override the tune.
The Pluto/BSP recipe remains responsible for its CPU setting.

The class now inherits `pkgconfig`, obtaining `pkgconf-native` and OE's
exported target-sysroot environment instead of hardcoding pkg-config paths
without a provider dependency. The configure/compile/install hooks, native
Zig staging dependency and cross-build arguments remain intact.

## Static validation gate

Run the focused tests without any Yocto setup or commands:

```sh
LLVM21_ARCHIVE=/path/to/llvm-project-21.1.8.src.tar.xz \
ZIG_SOURCE_GIT=/path/to/cached/codeberg.org.ziglang.zig.git \
ZIG017_ARCHIVE=/path/to/zig-0.17.0.tar.xz \
LLVM22_SOURCE=/path/to/llvm-project-22.1.8.src \
python3 tests/test_wrynose_static.py
git diff --check
zig fmt --check recipes-examples/hello-zig/files/*.zig
```

The source repository is read-only; the tests use the pinned revision, not
its current HEAD. Generated fixtures live in disposable directories inside
this worktree. The full gate needs both source inputs: without them the
source/CMake tests are explicitly skipped, not counted as qualification.

All seventeen current cases passed with every source input supplied and no
skips. The Zig 0.17 cases check the release checksum and license, zero-fuzz
application of both patches, that LLVM 22's `LLVM_ALL_TARGETS` equals Zig's
required backends, the version-gated native-only bbappend logic, and a mock
CMake fixture that selects the explicit `llvm-config` over a complete LLVM 22
on PATH and rejects LLVM 21, LLVM 23, a missing backend and a missing
`llvm-config`. `hello-zig` was cross-built for aarch64 and ARM hard-float with
the official x86_64 Zig 0.17.0 host binary outside the Yocto tree. Earlier
0.16-only notes follow.
The earlier seven-case gate missed the producer's deferred-inheritance path
problem. A reported Zig configure failure and read-only producer artifacts
showed LLVM installing into ordinary `usr/bin` while private-only staging
copied nothing. The install paths now use `:class-native` overrides; the new
literal metadata regression rejects the former plain assignments and permits
only those qualifiers beyond the earlier producer recipe's noncomment lines.
The exact Zig SHA/URI regression still permits only the earlier branch-validation
change relative to its published migration recipe. Actual fetch remains external.

Checks cover recipe discovery, class/path/provider boundaries, preservation
of the public class interface and ARM mapping, the release checksum and all
three LLVM-project license checksums plus Zig's license checksum, zero-fuzz
and zero-offset patch application, and synthetic CMake discovery with mock
static libraries. CMake tests prove private-path selection and rejection of
LLVM22, missing ARM support, missing llvm-config, and missing private
Clang/LLD libraries even when an ordinary prefix supplies matching names.
A separate synthetic CMake `NONE` fixture installs a mock tool, static libraries,
headers, CMake exports and data into a disposable producer image. Its two
inspected copy boundaries model private-only staging and native-root trimming,
then rebase the component into a different consumer sysroot. Tests check mock
self-relocation, imported tool/library/header paths and absence of ordinary LLVM
payloads; a negative ordinary-prefix installation reproduces the empty private
component. This is not a BitBake parser, execution of staging tasks, or proof of
real LLVM exports/sstate relocation. These fixtures **do not compile or link
LLVM or Zig**.

## Qualification still required

For 0.17: the `llvm-native` rebuild with all backends, `lld-native`, and the
static link of Zig against OE's MinSizeRel LLVM archives are unbuilt. Product
Zig code (`specterd`, `fan-control`) has not been compiled with 0.17.

No Yocto, BitBake, devtool, setup sourcing or other Yocto tooling was run for
this migration. Actual parsing/signatures, LLVM21 and pinned Zig compilation,
static linking, sysroot population/coexistence, sstate relocation, SPDX3
output, `hello-zig` cross-compilation and Pluto execution remain unverified.
The amended LLVM configure/install/sysroot-population and Zig configure/build/link
must be validated in a capable environment. Existing producer images/components,
consumer sysroots and caches were not repaired manually or cleaned; the observed
old failure artifacts do not prove a successful rebuild.
The all-backend monolithic build can require substantial RAM and disk.
Product, BSP, manifest and deployment migration/qualification are separate
coordinator-owned work. No SDK support or hardware behavior is claimed here.

## License

Layer metadata: MIT (see `LICENSE`). LLVM-project and Zig sources retain the
licenses and checksums specified by their recipes.
