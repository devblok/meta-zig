#!/usr/bin/env python3
"""Focused migration gate; does not import or invoke any Yocto tooling.

Optional source tests use LLVM21_ARCHIVE and ZIG_SOURCE_GIT for Zig 0.16,
and ZIG017_ARCHIVE (plus LLVM22_SOURCE) for Zig 0.17 (all read-only).
CMake tests configure synthetic projects with mock libraries, never compile.
All generated files live in disposable directories inside this worktree.
"""
import ast
import glob
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ZIG_REV = "7056ba9a5c750305726be862a51ff18e2318c138"
LLVM_RECIPE = ROOT / "recipes-devtools/zig-llvm/zig-llvm-native_21.1.8.bb"
ZIG_RECIPE = ROOT / "recipes-devtools/zig/zig-native_git.bb"
ZIG017_RECIPE = ROOT / "recipes-devtools/zig/zig-native_0.17.0.bb"
ZIG017_SHA256 = "b6c7f1728f043700d6529bac980800792f824256a9d2f1839b3d62beed0b8abd"
LLVM_BBAPPEND = ROOT / "recipes-devtools/llvm/llvm_git.bbappend"
CORE = ROOT.parent / "openembedded-core/meta"
ZIG_LICENSE_MD5 = "d934d7758eb646c9c6a2162d88427689"
PRIVATE_PATHS = {
    "prefix": "${ZIG_LLVM_PREFIX}",
    "exec_prefix": "${prefix}",
    **{name: "${prefix}/" + suffix for name, suffix in (
        ("bindir", "bin"), ("sbindir", "sbin"), ("libexecdir", "libexec"),
        ("libdir", "lib"), ("includedir", "include"), ("datadir", "share"),
        ("sysconfdir", "etc"), ("sharedstatedir", "com"),
        ("localstatedir", "var"),
    )},
}


def qualified_private_paths(text):
    """Guard literal declarations, not a BitBake parser or evaluator."""
    names = "|".join(PRIVATE_PATHS)
    matches = re.findall(rf'^({names}):class-native = "([^"]+)"$', text, re.M)
    if len(matches) != len(PRIVATE_PATHS) or dict(matches) != PRIVATE_PATHS:
        raise AssertionError("private paths must all use exact class-native overrides")
    if re.search(rf"^({names})\s*[.=]", text, re.M):
        raise AssertionError("plain install paths can be overwritten by deferred native")
    return dict(matches)


def run(*args, cwd=ROOT, check=True):
    return subprocess.run(args, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=60)


def recipe_patches(recipe):
    """Resolve file:// patches like FILESPATH: ${BP} directory, then files/.

    BPN drops the -native suffix (SPECIAL_PKGSUFFIX), so ${BP} of
    zig-native_0.17.0.bb is zig-0.17.0.
    """
    text = recipe.read_text()
    name, _, version = recipe.stem.partition("_")
    bp = recipe.parent / (name.removesuffix("-native") + "-" + version)
    found = []
    for filename in re.findall(r"file://([^;\s\"]+\.patch)", text):
        candidates = [bp / filename, recipe.parent / "files" / filename]
        found.append(next((p for p in candidates if p.is_file()), candidates[-1]))
    return found


def strict_status_re():
    qa = (CORE.parent / "meta/lib/oe/qa.py").read_text()
    pattern = re.search(r'strict_status_re = re\.compile\(r"([^"]+)"', qa).group(1)
    return re.compile(pattern, re.MULTILINE)


def patch_files(text):
    return re.findall(r"^--- a/(.+)$", text, re.M)


def apply_patch(path, directory):
    result = run("patch", "--batch", "--fuzz=0", "-p1", "-i", str(path),
                 cwd=directory)
    if "offset" in result.stdout or "fuzz" in result.stdout:
        raise AssertionError(result.stdout)


class MetadataTests(unittest.TestCase):
    def test_discovery_and_providers(self):
        conf = (ROOT / "conf/layer.conf").read_text()
        block = re.search(r'BBFILES \+= "(.*?)"', conf, re.S)[1]
        patterns = block.replace("\\", "").replace("${LAYERDIR}", str(ROOT)).split()
        discovered = sorted(Path(p).relative_to(ROOT).as_posix()
                            for pattern in patterns for p in glob.glob(pattern))
        self.assertEqual(discovered, [
            "recipes-devtools/llvm/llvm_git.bbappend",
            "recipes-devtools/zig-llvm/zig-llvm-native_21.1.8.bb",
            "recipes-devtools/zig/zig-native_0.17.0.bb",
            "recipes-devtools/zig/zig-native_git.bb",
            "recipes-examples/hello-zig/hello-zig_1.0.bb",
        ])
        # The bbappend's target must exist in OE-Core under the same name.
        self.assertTrue((CORE / "recipes-devtools/clang/llvm_git.bb").is_file())
        self.assertIn('LAYERSERIES_COMPAT_zig = "wrynose"', conf)
        self.assertIn('LAYERDEPENDS_zig = "core clang-layer"', conf)
        self.assertEqual(re.findall(r"^PREFERRED_\w+.*$", conf, re.M),
                         ['PREFERRED_VERSION_zig-native ??= "${ZIGVERSION}%"'])
        for relative in discovered:
            text = (ROOT / relative).read_text()
            self.assertNotRegex(text, r"(?m)^(require|include|PROVIDES|BBCLASSEXTEND|BPN|PN)\s")
            self.assertNotIn("work-shared", text)
            self.assertNotIn("deltask", text)
            self.assertNotIn("[noexec]", text)
            self.assertNotIn("is_work_shared_spdx", text)
            for names in re.findall(r"^inherit (.+)$", text, re.M):
                for name in names.split():
                    self.assertNotEqual(name, "cmake-native")
                    candidates = [ROOT / "classes" / (name + ".bbclass")]
                    core = ROOT.parent / "openembedded-core/meta"
                    candidates += [core / d / (name + ".bbclass")
                                   for d in ("classes", "classes-recipe", "classes-global")]
                    self.assertTrue(any(p.is_file() for p in candidates), name)
            if relative.endswith(".bb"):
                for patch in recipe_patches(ROOT / relative):
                    self.assertTrue(patch.is_file(), patch)
                    self.assertEqual(len(strict_status_re().findall(patch.read_text())), 1, patch)

    def test_version_selection(self):
        conf = (ROOT / "conf/layer.conf").read_text()
        self.assertIn('ZIGVERSION ??= "0.17.0"', conf)
        for name, value in (("MAJOR", "0"), ("MINOR", "17"), ("PATCH", "0")):
            self.assertIn(f'ZIG_{name}_VER ??= "{value}"', conf)
        self.assertEqual(re.findall(r'^PV = "([^"]+)"$', ZIG_RECIPE.read_text(), re.M),
                         ["0.16.0+git"])
        self.assertNotRegex(ZIG017_RECIPE.read_text(), r"(?m)^PV\s")
        # PREFERRED_VERSION's trailing % is a prefix match on PV.
        versions = {"0.16.0+git": ZIG_RECIPE, "0.17.0": ZIG017_RECIPE}
        for zigversion, recipe in (("0.17.0", ZIG017_RECIPE), ("0.16.0", ZIG_RECIPE)):
            selected = [r for pv, r in versions.items() if pv.startswith(zigversion)]
            self.assertEqual(selected, [recipe])

    def test_patch_lookup_matches_oe_filespath(self):
        # recipe_patches() models these OE-Core definitions.
        conf = (CORE / "conf/bitbake.conf").read_text()
        suffixes = re.search(r'^SPECIAL_PKGSUFFIX = "([^"]+)"', conf, re.M)[1].split()
        self.assertIn("-native", suffixes)
        self.assertIn("prune_suffix(d.getVar('PN'), d.getVar('SPECIAL_PKGSUFFIX')", conf)
        self.assertIn('BP = "${BPN}-${PV}"', conf)
        base = (CORE / "classes-global/base.bbclass").read_text()
        self.assertIn('FILESPATH = "${@base_set_filespath(["${FILE_DIRNAME}/${BP}", '
                      '"${FILE_DIRNAME}/${BPN}", "${FILE_DIRNAME}/files"], d)}"', base)
        self.assertEqual([p.relative_to(ROOT).as_posix() for p in recipe_patches(ZIG017_RECIPE)], [
            "recipes-devtools/zig/files/0001-fix-zig-wasm2c-path.patch",
            "recipes-devtools/zig/zig-0.17.0/0002-cmake-honor-explicit-llvm-config.patch",
            "recipes-devtools/zig/zig-0.17.0/0003-cmake-fall-back-to-Os-for-GCC-older-than-12.patch",
        ])
        for patch in recipe_patches(ZIG017_RECIPE) + recipe_patches(ZIG_RECIPE):
            self.assertTrue(patch.is_file(), patch)

    def test_zig017_recipe_uses_oe_core_llvm(self):
        text = ZIG017_RECIPE.read_text()
        uris = re.search(r'SRC_URI = "([^"]+)"', text).group(1).replace("\\", " ").split()
        self.assertEqual(uris, [
            "https://ziglang.org/download/${PV}/zig-${PV}.tar.xz",
            "file://0001-fix-zig-wasm2c-path.patch",
            "file://0002-cmake-honor-explicit-llvm-config.patch",
            "file://0003-cmake-fall-back-to-Os-for-GCC-older-than-12.patch",
        ])
        self.assertIn(f'SRC_URI[sha256sum] = "{ZIG017_SHA256}"', text)
        self.assertIn(f"file://LICENSE;md5={ZIG_LICENSE_MD5}", text)
        self.assertIn('S = "${UNPACKDIR}/zig-${PV}"', text)
        depends = re.search(r'^DEPENDS = "([^"]+)"$', text, re.M).group(1).split()
        self.assertEqual(sorted(depends), sorted((
            "llvm-native", "clang-native", "lld-native", "libxml2-native",
            "python3-native", "zlib-native", "zstd-native")))
        self.assertNotIn("zig-llvm", text)
        for flag in ("-DZIG_LLVM_CONFIG_EXECUTABLE='${STAGING_BINDIR_NATIVE}/llvm-config'",
                     "-DZIG_USE_LLVM_CONFIG=ON", "-DZIG_STATIC_LLVM=ON",
                     "-DZIG_STATIC_ZLIB=ON", "-DZIG_STATIC_ZSTD=ON",
                     "-DZIG_TARGET_MCPU=baseline"):
            self.assertIn(flag, text)
        self.assertNotIn("ZIG_LLVM_PREFIX", text)
        self.assertNotIn("ZIG_SHARED_LLVM", text)
        # Both versions install the same native layout.
        def install(value):
            return [line for line in value[value.index("do_install()"):].splitlines()
                    if line.strip()]
        self.assertEqual(install(text), install(ZIG_RECIPE.read_text()))
        # OE-Core provides LLVM/Clang/LLD 22 as native recipes with static
        # archives installed (no LLVM_INSTALL_TOOLCHAIN_ONLY).
        clang_dir = CORE / "recipes-devtools/clang"
        self.assertIn('MAJOR_VER = "22"', (clang_dir / "common-clang.inc").read_text())
        for recipe in ("llvm_git.bb", "clang_git.bb", "lld_git.bb"):
            body = (clang_dir / recipe).read_text()
            self.assertRegex(body, r'BBCLASSEXTEND = "[^"]*\bnative\b')
            self.assertNotIn("LLVM_INSTALL_TOOLCHAIN_ONLY", body)
            self.assertNotIn("BUILD_SHARED_LIBS=ON", body)

    def test_llvm_native_backends_follow_zig_version(self):
        text = LLVM_BBAPPEND.read_text()
        core = (CORE / "recipes-devtools/clang/llvm_git.bb").read_text()
        self.assertIn('LLVM_TARGETS_TO_BUILD ?= "', core)
        self.assertIn("-DLLVM_TARGETS_TO_BUILD='${LLVM_TARGETS_TO_BUILD}'", core)
        self.assertEqual(text.count("python () {"), 1)
        body = text[text.index("python () {") + len("python () {"):text.rindex("}")]
        source = "def anonymous(d):\n" + body
        class Utils:
            @staticmethod
            def vercmp_string_op(a, b, op):
                assert op == ">="
                key = lambda v: [int(x) for x in re.findall(r"\d+", v)]
                return key(a) >= key(b)
        class Bb:
            utils = Utils
        class Data:
            def __init__(self, **values):
                self.values = values
            def getVar(self, key):
                return self.values.get(key)
            def setVar(self, key, value):
                self.values[key] = value
        namespace = {"bb": Bb}
        exec(compile(source, str(LLVM_BBAPPEND), "exec"), namespace)
        default = "AArch64;ARM;BPF;Mips;PowerPC;RISCV;X86;LoongArch;"
        for override, version, expected in (
            ("class-native", "0.17.0", "all"),
            ("class-native", "0.18.1", "all"),
            ("class-native", "0.16.0", default),
            ("class-native", None, default),
            ("class-target", "0.17.0", default),
            ("class-nativesdk", "0.17.0", default),
        ):
            with self.subTest(override=override, version=version):
                data = Data(CLASSOVERRIDE=override, ZIGVERSION=version,
                            LLVM_TARGETS_TO_BUILD=default)
                namespace["anonymous"](data)
                self.assertEqual(data.getVar("LLVM_TARGETS_TO_BUILD"), expected)

    def test_wrynose_dependency_and_task_interfaces(self):
        core = ROOT.parent / "openembedded-core/meta"
        conf = (core / "conf/bitbake.conf").read_text()
        self.assertIn('UNPACKDIR ??= "${WORKDIR}/sources"', conf)
        self.assertIn('BB_GIT_DEFAULT_DESTSUFFIX = "${BP}"', conf)
        self.assertIn('S = "${UNPACKDIR}/${BP}"', conf)
        cmake = (core / "classes-recipe/cmake.bbclass").read_text()
        self.assertIn('DEPENDS:prepend = "cmake-native "', cmake)
        self.assertIn('d.appendVar("DEPENDS", " ninja-native")', cmake)
        self.assertTrue(list((core / "recipes-devtools/cmake").glob("cmake-native_*.bb")))
        pkgconfig = (core / "classes-recipe/pkgconfig.bbclass").read_text()
        self.assertIn('DEPENDS:prepend = "pkgconf-native "', pkgconfig)
        pkgconf = next((core / "recipes-devtools/pkgconf").glob("pkgconf_*.bb")).read_text()
        self.assertRegex(pkgconf, r'BBCLASSEXTEND = "[^"]*native')
        native = (core / "classes-recipe/native.bbclass").read_text()
        self.assertIn('do_populate_sysroot[sstate-inputdirs] = "${SYSROOT_DESTDIR}/${STAGING_DIR_NATIVE}/"', native)
        staging = (core / "classes-global/staging.bbclass").read_text()
        self.assertIn('addtask populate_sysroot after do_install', staging)
        self.assertIn('for dir in ${SYSROOT_DIRS}', staging)
        spdx = (core / "classes/create-spdx-3.0.bbclass").read_text()
        order = spdx[spdx.index("addtask do_create_spdx after"):spdx.index('SSTATETASKS += "do_create_spdx"')]
        for task in ("do_unpack", "do_patch", "do_populate_sysroot", "do_create_recipe_spdx"):
            self.assertIn(task, order)
        cls = (ROOT / "classes/zig.bbclass").read_text()
        for interface in ("EXPORT_FUNCTIONS do_configure do_compile do_install",
                          'do_configure[depends] += "zig-native:do_populate_sysroot"'):
            self.assertIn(interface, cls)

    def test_pinned_source_fetch_policy(self):
        text = ZIG_RECIPE.read_text()
        revision = re.search(r'^SRCREV = "([^"]+)"', text, re.M).group(1)
        uris = re.search(r'SRC_URI = "([^"]+)"', text).group(1).split()
        git_uris = [uri for uri in uris if uri.startswith("git://")]
        self.assertEqual(revision, ZIG_REV)
        self.assertEqual(git_uris, [
            "git://codeberg.org/ziglang/zig.git;protocol=https;nobranch=1",
        ])
        original = run("git", "show",
                       "6672955:recipes-devtools/zig/zig-native_git.bb").stdout
        # No recipe behavior changes beyond the branch-validation parameter.
        def metadata(value):
            return [line for line in value.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
        # The explicit PV only lets PREFERRED_VERSION select this fallback.
        expected = original.replace("branch=0.16.x", "nobranch=1").replace(
            "\nSRCREV", '\nPV = "0.16.0+git"\nSRCREV', 1)
        self.assertEqual(metadata(text), metadata(expected))

    def test_private_paths_and_source_conventions(self):
        llvm = LLVM_RECIPE.read_text()
        zig = ZIG_RECIPE.read_text()
        private = 'ZIG_LLVM_PREFIX = "${STAGING_LIBDIR_NATIVE}/zig-llvm-21"'
        for text in (llvm, zig):
            self.assertIn(private, text)
            self.assertNotIn("clang-native", text)
        self.assertEqual(qualified_private_paths(llvm), PRIVATE_PATHS)
        self.assertIn('SYSROOT_DIRS = "${ZIG_LLVM_PREFIX}"', llvm)
        self.assertIn('SYSROOT_DIRS_NATIVE = ""', llvm)
        self.assertIn('SSTATE_SCAN_FILES:remove = "*-config"', llvm)
        for flag in ("BUILD_SHARED_LIBS=OFF", "LLVM_BUILD_LLVM_DYLIB=OFF",
                     "LLVM_LINK_LLVM_DYLIB=OFF", "LLVM_TARGETS_TO_BUILD=all",
                     "LLVM_INSTALL_TOOLCHAIN_ONLY=OFF", "LLVM_INSTALL_UTILS=ON"):
            self.assertIn(flag, llvm)
        for project in ("LLVM", "CLANG", "LLD"):
            self.assertIn(f"-D{project}_INSTALL_PACKAGE_DIR=lib/cmake/{project.lower()}", llvm)
        self.assertIn('S = "${UNPACKDIR}/llvm-project-${PV}.src"', llvm)
        self.assertIn('S = "${UNPACKDIR}/${BP}"', zig)
        self.assertIn(ZIG_REV, zig)
        self.assertIn("-DZIG_LLVM_CONFIG_EXECUTABLE='${ZIG_LLVM_PREFIX}/bin/llvm-config'", zig)
        self.assertIn("-DZIG_STATIC_LLVM=ON", zig)
        hello = (ROOT / "recipes-examples/hello-zig/hello-zig_1.0.bb").read_text()
        self.assertIn('S = "${UNPACKDIR}"', hello)
        cls = (ROOT / "classes/zig.bbclass").read_text()
        self.assertIn("inherit pkgconfig", cls)
        self.assertNotIn("export PKG_CONFIG", cls)
        self.assertIn("${@'-Dcpu=' + d.getVar('ZIG_MCPU')", cls)
        # Zig 0.17's `zig build` rejects --global-cache-dir; both versions
        # read the environment variable.
        self.assertIn("\nexport ZIG_GLOBAL_CACHE_DIR\n", cls)
        compile_ = cls[cls.index("zig_do_compile()"):cls.index("zig_do_install()")]
        self.assertNotIn("--global-cache-dir", compile_)

    def test_deferred_native_install_paths(self):
        core = ROOT.parent / "openembedded-core/meta"
        conf = (core / "conf/bitbake.conf").read_text()
        deferred = re.search(r'^BB_DEFER_BBCLASSES = "([^"]+)"$', conf, re.M)[1].split()
        self.assertIn("native", deferred)
        native = (core / "classes-recipe/native.bbclass").read_text()
        for line in ('base_prefix = "${STAGING_DIR_NATIVE}"',
                     'prefix = "${STAGING_DIR_NATIVE}${prefix_native}"',
                     'exec_prefix = "${STAGING_DIR_NATIVE}${prefix_native}"',
                     'bindir = "${STAGING_BINDIR_NATIVE}"',
                     'libdir = "${STAGING_LIBDIR_NATIVE}"',
                     'includedir = "${STAGING_INCDIR_NATIVE}"',
                     'CLASSOVERRIDE = "class-native"',
                     'do_populate_sysroot[sstate-inputdirs] = "${SYSROOT_DESTDIR}/${STAGING_DIR_NATIVE}/"'):
            self.assertIn(line, native)
        original = run("git", "show", "40fad22:" + str(LLVM_RECIPE.relative_to(ROOT))).stdout
        current = LLVM_RECIPE.read_text()
        with self.assertRaises(AssertionError):
            qualified_private_paths(original)
        for name in PRIVATE_PATHS:
            with self.subTest(path=name), self.assertRaises(AssertionError):
                qualified_private_paths(current.replace("\n" + name + ":class-native =",
                                                        "\n" + name + " ="))
        with self.assertRaises(AssertionError):
            qualified_private_paths(current.replace('prefix:class-native = "${ZIG_LLVM_PREFIX}"',
                                                    'prefix:class-native = "${STAGING_DIR_NATIVE}/usr"'))
        # No metadata behavior changes beyond qualifying the existing paths.
        def metadata(text):
            return [line for line in text.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
        expected = original
        for name in PRIVATE_PATHS:
            expected = expected.replace("\n" + name + " =", "\n" + name + ":class-native =")
        self.assertEqual(metadata(current), metadata(expected))

    def test_public_class_and_arm_mapping(self):
        cls = (ROOT / "classes/zig.bbclass").read_text()
        original = run("git", "show", "4623895:classes/zig.bbclass").stdout
        def function(text):
            return text[text.index("def zig_target_map"):text.index("zig_do_configure()")]
        self.assertEqual(ast.dump(ast.parse(function(cls))),
                         ast.dump(ast.parse(function(original))))
        api = r"^(?:TOOLCHAIN_zig|ZIG\w*|B|EXTRA_ZIGBUILD)\s.*$"
        self.assertEqual(re.findall(api, cls, re.M), re.findall(api, original, re.M))
        namespace = {}
        exec(compile(function(cls), "zig_target_map", "exec"), namespace)
        class Data:
            def __init__(self, **values):
                self.values = values
            def getVar(self, key):
                return self.values.get(key)
        for arch, tune, expected in (
            ("arm", "arm cortexa9 neon callconvention-hard", "arm-linux-gnueabihf.2.43"),
            ("arm", "arm cortexa9 neon", "arm-linux-gnueabi.2.43"),
            ("armeb", "callconvention-hard", "armeb-linux-gnueabihf.2.43"),
        ):
            with self.subTest(arch=arch, tune=tune):
                data = Data(TARGET_ARCH=arch, TARGET_OS="linux-gnueabi",
                            TUNE_FEATURES=tune, GLIBCVERSION="2.43%")
                self.assertEqual(namespace["zig_target_map"](data), expected)
        data = Data(TARGET_ARCH="arm", TARGET_OS="linux-gnueabi",
                    TUNE_FEATURES="callconvention-hard")
        self.assertEqual(namespace["zig_target_map"](data), "arm-linux-gnueabihf.2.39")


class InstallStagingTests(unittest.TestCase):
    """Synthetic CMake install/copy fixture, not actual Yocto staging or LLVM."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".migration-test-", dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.paths = qualified_private_paths(LLVM_RECIPE.read_text())
        self.producer = self.directory / "producer/recipe-sysroot-native"
        self.private_relative = Path("usr/lib/zig-llvm-21")
        self.private = self.producer / self.private_relative
        self.source = self.directory / "source"
        self.source.mkdir()
        config = self.source / "llvm-config"
        config.write_text('''#!/bin/sh
prefix=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd) || exit 1
case "$1" in
 --prefix) echo "$prefix" ;;
 --libdir) echo "$prefix/lib" ;;
 --includedir) echo "$prefix/include" ;;
 --version) echo 21.1.8 ;;
 *) exit 1 ;;
esac
''')
        config.chmod(0o755)
        (self.source / "header.h").write_text("/* mock header: no compilation */\n")
        (self.source / "data.txt").write_text("mock LLVM data\n")
        rules = ['cmake_minimum_required(VERSION 3.18)', 'project(private_install NONE)',
                 'install(PROGRAMS llvm-config DESTINATION "${CMAKE_INSTALL_BINDIR}")',
                 'install(FILES header.h DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/llvm")',
                 'install(FILES data.txt DESTINATION "${CMAKE_INSTALL_DATADIR}/llvm")']
        for package, folder, target in (("LLVM", "llvm", "LLVMCore"),
                                        ("Clang", "clang", "clangFrontend"),
                                        ("LLD", "lld", "lldELF")):
            (self.source / f"lib{target}.a").write_text("mock static library: no linking\n")
            export = self.source / f"{package}Config.cmake"
            export.write_text(f'''get_filename_component(_mock_prefix "${{CMAKE_CURRENT_LIST_DIR}}/../../.." ABSOLUTE)
set({package.upper()}_INCLUDE_DIRS "${{_mock_prefix}}/include")
add_library({target} STATIC IMPORTED)
set_target_properties({target} PROPERTIES IMPORTED_LOCATION "${{_mock_prefix}}/lib/lib{target}.a")
''')
            if package == "LLVM":
                with export.open("a") as f:
                    f.write('add_executable(llvm-config IMPORTED)\n'
                            'set_target_properties(llvm-config PROPERTIES IMPORTED_LOCATION "${_mock_prefix}/bin/llvm-config")\n')
            rules += [f'install(FILES lib{target}.a DESTINATION "${{CMAKE_INSTALL_LIBDIR}}")',
                      f'install(FILES {export.name} DESTINATION "${{CMAKE_INSTALL_LIBDIR}}/cmake/{folder}")']
        (self.source / "CMakeLists.txt").write_text("\n".join(rules) + "\n")

    def install_and_stage(self, name, install_prefix):
        case = self.directory / name
        build = case / "build"
        image = case / "image"
        args = ["-DCMAKE_INSTALL_PREFIX=" + str(install_prefix)]
        for name, cmake_name in (("bindir", "BINDIR"), ("libdir", "LIBDIR"),
                                 ("includedir", "INCLUDEDIR"), ("datadir", "DATADIR")):
            # Controlled literal suffixes guarded above; no metadata evaluation.
            args.append("-DCMAKE_INSTALL_" + cmake_name + "=" +
                        self.paths[name].removeprefix("${prefix}/"))
        run("cmake", "-S", str(self.source), "-B", str(build), *args)
        env = dict(os.environ, DESTDIR=str(image))
        result = subprocess.run(["cmake", "--install", str(build)], env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=60, check=True)
        self.assertIn("llvm-config", result.stdout)
        installed_private = image / self.private.relative_to("/")
        staging = case / "sysroot-destdir"
        # Model only the two inspected copy boundaries, not staging.bbclass.
        sstate_input = staging / self.producer.relative_to("/")
        sstate_input.mkdir(parents=True)
        if installed_private.is_dir():
            shutil.copytree(installed_private, sstate_input / self.private_relative)
        component = case / "component"
        shutil.copytree(sstate_input, component)
        marker = component / "sysroot-providers/zig-llvm-native"
        marker.parent.mkdir()
        marker.touch()
        consumer = case / "consumer/recipe-sysroot-native"
        shutil.copytree(component, consumer)
        return image, component, consumer

    def test_private_install_staging_and_consumer_relocation(self):
        image, component, consumer = self.install_and_stage("private", self.private)
        private = consumer / self.private_relative
        self.assertTrue((image / self.private.relative_to("/") / "bin/llvm-config").is_file())
        self.assertTrue((component / self.private_relative / "bin/llvm-config").is_file())
        for flag, expected in (("--prefix", private), ("--libdir", private / "lib"),
                               ("--includedir", private / "include")):
            self.assertEqual(run(str(private / "bin/llvm-config"), flag).stdout.strip(), str(expected))
        self.assertEqual(run(str(private / "bin/llvm-config"), "--version").stdout.strip(), "21.1.8")
        self.assertTrue((private / "include/llvm/header.h").is_file())
        self.assertTrue((private / "share/llvm/data.txt").is_file())
        self.assertFalse(self.producer.exists())
        for tree in (component, consumer):
            self.assertFalse((tree / "usr/bin/llvm-config").exists())
            self.assertFalse((tree / "usr/lib/libLLVMCore.a").exists())
            for path in tree.rglob("*"):
                if path.is_file() and path.suffix == ".cmake":
                    self.assertNotIn(str(self.producer), path.read_text())
        source = self.directory / "consumer-source"
        source.mkdir()
        (source / "CMakeLists.txt").write_text(f'''cmake_minimum_required(VERSION 3.18)
project(relocated_exports NONE)
find_package(LLVM CONFIG REQUIRED PATHS "{private}/lib/cmake/llvm" NO_DEFAULT_PATH)
find_package(Clang CONFIG REQUIRED PATHS "{private}/lib/cmake/clang" NO_DEFAULT_PATH)
find_package(LLD CONFIG REQUIRED PATHS "{private}/lib/cmake/lld" NO_DEFAULT_PATH)
foreach(target LLVMCore clangFrontend lldELF llvm-config)
  get_target_property(location ${{target}} IMPORTED_LOCATION)
  string(FIND "${{location}}" "{private}/" position)
  if(NOT position EQUAL 0 OR NOT EXISTS "${{location}}")
    message(FATAL_ERROR "missing/escaped relocated export: ${{location}}")
  endif()
endforeach()
foreach(path ${{LLVM_INCLUDE_DIRS}} ${{CLANG_INCLUDE_DIRS}} ${{LLD_INCLUDE_DIRS}})
  if(NOT path STREQUAL "{private}/include" OR NOT IS_DIRECTORY "${{path}}")
    message(FATAL_ERROR "escaped relocated headers: ${{path}}")
  endif()
endforeach()
''')
        run("cmake", "-S", str(source), "-B", str(self.directory / "consumer-build"))

    def test_ordinary_install_leaves_private_component_empty(self):
        image, component, consumer = self.install_and_stage("ordinary", self.producer / "usr")
        self.assertTrue((image / self.producer.relative_to("/") / "usr/bin/llvm-config").is_file())
        self.assertEqual([p.relative_to(component).as_posix() for p in component.rglob("*") if p.is_file()],
                         ["sysroot-providers/zig-llvm-native"])
        self.assertFalse((consumer / self.private_relative).exists())
        self.assertFalse((consumer / "usr/bin/llvm-config").exists())


@unittest.skipUnless(os.environ.get("LLVM21_ARCHIVE") and os.environ.get("ZIG_SOURCE_GIT"),
                     "set LLVM21_ARCHIVE and ZIG_SOURCE_GIT for source/CMake gate")
class SourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix=".migration-test-", dir=ROOT)
        cls.addClassCleanup(temporary.cleanup)
        cls.directory = Path(temporary.name)
        archive = Path(os.environ["LLVM21_ARCHIVE"])
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        assert digest == "4633a23617fa31a3ea51242586ea7fb1da7140e426bd62fc164261fe036aa142"
        cls.llvm_patch = next((ROOT / "recipes-devtools/zig-llvm/files").glob("*.patch"))
        wanted = set(patch_files(cls.llvm_patch.read_text()))
        wanted.update(("llvm/LICENSE.TXT", "clang/LICENSE.TXT", "lld/LICENSE.TXT"))
        with tarfile.open(archive) as tar:
            for name in wanted:
                data = tar.extractfile("llvm-project-21.1.8.src/" + name).read()
                dest = cls.directory / "llvm" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        cls.zig = cls.directory / "zig"
        cls.zig.mkdir()
        cls.original_modules = {}
        for path in ("CMakeLists.txt", "LICENSE", "cmake/Findllvm.cmake",
                     "cmake/Findclang.cmake", "cmake/Findlld.cmake"):
            data = run("git", "--no-optional-locks", "-C", os.environ["ZIG_SOURCE_GIT"],
                       "show", ZIG_REV + ":" + path).stdout
            dest = cls.zig / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(data)
            cls.original_modules[path] = data
        for patch in sorted((ROOT / "recipes-devtools/zig/files").glob("*.patch")):
            apply_patch(patch, cls.zig)

    def test_llvm_patch_and_license_checksums(self):
        apply_patch(self.llvm_patch, self.directory / "llvm")
        for name, expected in (("llvm", "8a15a0759ef07f2682d2ba4b893c9afe"),
                               ("clang", "ff42885ed2ab98f1ecb8c1fc41205343"),
                               ("lld", "ae7dc7c027b1fa89b5b013d391d3ee2b")):
            data = (self.directory / "llvm" / name / "LICENSE.TXT").read_bytes()
            self.assertEqual(hashlib.md5(data).hexdigest(), expected)
        self.assertEqual(hashlib.md5((self.zig / "LICENSE").read_bytes()).hexdigest(),
                         "d934d7758eb646c9c6a2162d88427689")

    def test_private_cmake_selection_and_failures(self):
        private = self.directory / "private"
        ordinary = self.directory / "ordinary"
        for prefix in (private, ordinary):
            (prefix / "bin").mkdir(parents=True)
            (prefix / "lib").mkdir()
            for header in ("clang/Frontend/ASTUnit.h", "lld/Common/Driver.h", "llvm/IR/IRBuilder.h"):
                dest = prefix / "include" / header
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.touch()
        libraries = ["LLVMCore"]
        for project in ("clang", "lld"):
            original = self.original_modules[f"cmake/Find{project}.cmake"]
            libraries += re.findall(r"FIND_AND_ADD_\w+_LIB\((\w+)\)", original)
        for prefix in (private, ordinary):
            for library in libraries:
                (prefix / "lib" / ("lib" + library + ".a")).touch()
        targets = "AArch64 AMDGPU ARM AVR BPF Hexagon Lanai LoongArch Mips MSP430 NVPTX PowerPC RISCV SPIRV Sparc SystemZ VE WebAssembly X86 XCore"
        script = self.directory / "CMakeLists.txt"
        script.write_text(f'''cmake_minimum_required(VERSION 3.18)
project(private_selection NONE)
set(CMAKE_FIND_LIBRARY_PREFIXES lib)
set(CMAKE_FIND_LIBRARY_SUFFIXES .a)
list(PREPEND CMAKE_MODULE_PATH "{self.zig}/cmake")
find_package(llvm 21 REQUIRED)
find_package(clang 21 REQUIRED)
find_package(lld 21 REQUIRED)
foreach(path ${{LLVM_INCLUDE_DIRS}} ${{CLANG_INCLUDE_DIRS}} ${{LLD_INCLUDE_DIRS}} ${{CLANG_LIBRARIES}} ${{LLD_LIBRARIES}})
  string(FIND "${{path}}" "{private}/" position)
  if(NOT position EQUAL 0)
    message(FATAL_ERROR "escaped private prefix: ${{path}}")
  endif()
endforeach()
''')
        config = private / "bin/llvm-config"
        def configure(case, version="21.1.8", built_targets=targets, explicit=True):
            config.write_text(f'''#!/bin/sh
case "$1" in
 --version) echo "{version}" ;;
 --targets-built) echo "{built_targets}" ;;
 --libs) echo "-lLLVMCore" ;;
 --libfiles) echo "{private}/lib/libLLVMCore.a" ;;
 --libdir) echo "{private}/lib" ;;
 --includedir) echo "{private}/include" ;;
 --system-libs) echo "-lz -lzstd" ;;
 --shared-mode) echo static ;;
 *) exit 1 ;;
esac
''')
            config.chmod(0o755)
            if not explicit:
                config.unlink()
            return run("cmake", "-S", str(self.directory), "-B", str(self.directory / case),
                       "-DZIG_USE_LLVM_CONFIG=ON", "-DZIG_STATIC_LLVM=ON",
                       "-DZIG_LLVM_PREFIX=" + str(private),
                       "-DZIG_LLVM_CONFIG_EXECUTABLE=" + str(config),
                       "-DCMAKE_PREFIX_PATH=" + str(ordinary), check=False)
        result = configure("valid")
        self.assertEqual(result.returncode, 0, result.stdout)
        for case, kwargs, message in (
            ("wrong-version", {"version": "22.1.8"}, "expected LLVM 21.x"),
            ("missing-arm", {"built_targets": targets.replace(" ARM", "")}, "missing target ARM"),
            ("missing-config", {"explicit": False}, "missing private llvm-config"),
        ):
            result = configure(case, **kwargs)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(message, result.stdout)
        for library in ("clangFrontend", "lldELF"):
            missing = private / "lib" / ("lib" + library + ".a")
            missing.unlink()
            result = configure("missing-" + library)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("Could not find", result.stdout)
            missing.touch()


@unittest.skipUnless(os.environ.get("ZIG017_ARCHIVE"),
                     "set ZIG017_ARCHIVE for the Zig 0.17 source/CMake gate")
class Zig017SourceTests(unittest.TestCase):
    """Zig 0.17 against OE-Core's ordinary native LLVM 22; mock CMake only."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix=".migration-test-", dir=ROOT)
        cls.addClassCleanup(temporary.cleanup)
        cls.directory = Path(temporary.name)
        archive = Path(os.environ["ZIG017_ARCHIVE"])
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        assert digest == ZIG017_SHA256
        cls.zig = cls.directory / "zig"
        cls.original_modules = {}
        with tarfile.open(archive) as tar:
            for path in ("CMakeLists.txt", "LICENSE", "cmake/Findllvm.cmake",
                         "cmake/Findclang.cmake", "cmake/Findlld.cmake"):
                data = tar.extractfile("zig-0.17.0/" + path).read().decode()
                dest = cls.zig / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(data)
                cls.original_modules[path] = data
        cls.patches = recipe_patches(ZIG017_RECIPE)
        for patch in cls.patches:
            apply_patch(patch, cls.zig)

    def test_source_license_and_patches(self):
        self.assertEqual([p.relative_to(ROOT).as_posix() for p in self.patches], [
            "recipes-devtools/zig/files/0001-fix-zig-wasm2c-path.patch",
            "recipes-devtools/zig/zig-0.17.0/0002-cmake-honor-explicit-llvm-config.patch",
            "recipes-devtools/zig/zig-0.17.0/0003-cmake-fall-back-to-Os-for-GCC-older-than-12.patch",
        ])
        self.assertEqual(hashlib.md5((self.zig / "LICENSE").read_bytes()).hexdigest(),
                         ZIG_LICENSE_MD5)
        cmake = (self.zig / "CMakeLists.txt").read_text()
        self.assertIn("COMMAND $<TARGET_FILE:zig-wasm2c>", cmake)
        self.assertIn("set(ZIG_VERSION_MINOR 17)", cmake)
        llvm = self.original_modules["cmake/Findllvm.cmake"]
        self.assertIn('VERSION_LESS 22 OR "${LLVM_CONFIG_VERSION}" VERSION_EQUAL 23', llvm)

    def test_bootstrap_flags_follow_host_gcc(self):
        # Evaluate the patched bootstrap flag block on its own; GCC 11 (Ubuntu
        # 22.04) rejects -Oz, GCC 12 and newer and Clang keep it.
        cmake = (self.zig / "CMakeLists.txt").read_text()
        start = cmake.index("if(MSVC)\n  set(ZIG_WASM2C_COMPILE_FLAGS")
        block = cmake[start:cmake.index("set(ZIG1_WASM_MODULE", start)]
        for compiler, version, flag in (("GNU", "11.4.0", "-Os"), ("GNU", "12.1.0", "-Oz"),
                                        ("GNU", "16.2.1", "-Oz"), ("Clang", "11.0.0", "-Oz")):
            script = self.directory / f"flags-{compiler}-{version}.cmake"
            script.write_text(f'set(CMAKE_C_COMPILER_ID "{compiler}")\n'
                              f'set(CMAKE_C_COMPILER_VERSION "{version}")\n'
                              'set(ZIG_HOST_TARGET_ARCH "x86_64")\n' + block +
                              'message(STATUS "ZIG1=${ZIG1_COMPILE_FLAGS}")\n'
                              'message(STATUS "ZIG2=${ZIG2_COMPILE_FLAGS}")\n')
            output = run("cmake", "-P", str(script)).stdout
            flags = re.findall(r"ZIG[12]=(.*)", output)
            self.assertEqual(len(flags), 2, output)
            for line in flags:
                self.assertIn(f" {flag} ", f" {line} ", (compiler, version, line))
                self.assertNotIn(" -Oz " if flag == "-Os" else " -Os ", f" {line} ")

    @unittest.skipUnless(os.environ.get("LLVM22_SOURCE"), "set LLVM22_SOURCE")
    def test_all_backends_equal_zig_requirements(self):
        llvm = Path(os.environ["LLVM22_SOURCE"]) / "llvm/CMakeLists.txt"
        all_targets = re.search(r"set\(LLVM_ALL_TARGETS\s+([^)]*)\)", llvm.read_text())[1].split()
        required = re.search(r'set\(ZIG_LLVM_REQUIRED_TARGETS "([^"]+)"\)',
                             self.original_modules["cmake/Findllvm.cmake"])[1].split(";")
        self.assertEqual(sorted(all_targets), sorted(required))
        self.assertEqual(len(required), 20)

    def test_explicit_llvm_config_selection_and_failures(self):
        native = self.directory / "native"
        decoy = self.directory / "decoy"
        for prefix in (native, decoy):
            (prefix / "bin").mkdir(parents=True)
            (prefix / "lib").mkdir()
            for header in ("clang/Frontend/ASTUnit.h", "lld/Common/Driver.h", "llvm/IR/IRBuilder.h"):
                dest = prefix / "include" / header
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.touch()
        libraries = ["LLVMCore"]
        for project in ("clang", "lld"):
            libraries += re.findall(r"FIND_AND_ADD_\w+_LIB\((\w+)\)",
                                    self.original_modules[f"cmake/Find{project}.cmake"])
        for prefix in (native, decoy):
            for library in libraries:
                (prefix / "lib" / ("lib" + library + ".a")).touch()
        targets = "AArch64 AMDGPU ARM AVR BPF Hexagon Lanai LoongArch Mips MSP430 NVPTX PowerPC RISCV SPIRV Sparc SystemZ VE WebAssembly X86 XCore"
        def write_config(prefix, version, built_targets):
            config = prefix / "bin/llvm-config"
            config.write_text(f'''#!/bin/sh
case "$1" in
 --version) echo "{version}" ;;
 --targets-built) echo "{built_targets}" ;;
 --libs) echo "-lLLVMCore" ;;
 --libfiles) echo "{prefix}/lib/libLLVMCore.a" ;;
 --libdir) echo "{prefix}/lib" ;;
 --includedir) echo "{prefix}/include" ;;
 --system-libs) echo "-lrt -ldl -lm -lz -lzstd -lxml2" ;;
 --shared-mode) echo static ;;
 *) exit 1 ;;
esac
''')
            config.chmod(0o755)
            return config
        # A complete LLVM 22 on PATH must never replace the explicit choice.
        write_config(decoy, "22.1.8", targets)
        script = self.directory / "CMakeLists.txt"
        script.write_text(f'''cmake_minimum_required(VERSION 3.18)
project(native_selection NONE)
set(CMAKE_FIND_LIBRARY_PREFIXES lib)
set(CMAKE_FIND_LIBRARY_SUFFIXES .a)
list(PREPEND CMAKE_MODULE_PATH "{self.zig}/cmake")
find_package(llvm REQUIRED)
find_package(clang REQUIRED)
find_package(lld REQUIRED)
foreach(path ${{LLVM_INCLUDE_DIRS}} ${{CLANG_INCLUDE_DIRS}} ${{LLD_INCLUDE_DIRS}} ${{LLVM_LIBRARIES}} ${{CLANG_LIBRARIES}} ${{LLD_LIBRARIES}})
  string(FIND "${{path}}" "{decoy}/" position)
  if(position EQUAL 0)
    message(FATAL_ERROR "selected PATH LLVM: ${{path}}")
  endif()
endforeach()
''')
        env = dict(os.environ, PATH=str(decoy / "bin") + os.pathsep + os.environ["PATH"])
        def configure(case, version="22.1.8", built_targets=targets, explicit=True):
            config = write_config(native, version, built_targets)
            if not explicit:
                config.unlink()
            return subprocess.run(
                ["cmake", "-S", str(self.directory), "-B", str(self.directory / case),
                 "-DZIG_USE_LLVM_CONFIG=ON", "-DZIG_STATIC_LLVM=ON",
                 "-DZIG_LLVM_CONFIG_EXECUTABLE=" + str(config)],
                cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=60)
        result = configure("valid")
        self.assertEqual(result.returncode, 0, result.stdout)
        cache = (self.directory / "valid/CMakeCache.txt").read_text()
        self.assertIn(f"LLD_LLDELF_LIB:FILEPATH={native}/lib/liblldELF.a", cache)
        self.assertIn(f"CLANG_CLANGOPTIONS_LIB:FILEPATH={native}/lib/libclangOptions.a", cache)
        for case, kwargs, message in (
            ("llvm21", {"version": "21.1.8"}, "expected LLVM 22.x but found 21.1.8"),
            ("llvm23", {"version": "23.1.0"}, "expected LLVM 22.x but found 23.1.0"),
            ("missing-hexagon", {"built_targets": targets.replace(" Hexagon", "")},
             "missing target Hexagon"),
            ("missing-config", {"explicit": False}, "missing llvm-config"),
        ):
            with self.subTest(case=case):
                result = configure(case, **kwargs)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(message, result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
