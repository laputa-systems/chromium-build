"""Runtime collection and ELF audit contracts for the Helium package."""

import hashlib
import json
import os
import platform
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import linux_runtime

STAGE = runpy.run_path(str(SCRIPTS / "stage-runtime.py"))
PACKAGE = runpy.run_path(str(SCRIPTS / "package-runtime.py"))
INSTALL = runpy.run_path(str(SCRIPTS / "runtime_install.py"))
CC = os.environ.get("CC", "cc")
GLIBC_ROOT = Path("/opt/chromium-glibc/lib")
HOST_LINUX_ARCH = platform.machine()
HOST_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}.get(HOST_LINUX_ARCH, HOST_LINUX_ARCH)


def compile_program(
    directory: Path,
    name: str,
    source: str,
    arguments: list[str] | None = None,
    compiler: str | None = None,
) -> Path:
    source_path = directory / f"{name}.c"
    source_path.write_text(source, encoding="utf-8")
    output = directory / name
    subprocess.run(
        [compiler or CC, str(source_path), "-o", str(output), *(arguments or [])],
        check=True,
        capture_output=True,
    )
    return output


def compile_shared(directory: Path, name: str, source: str, arguments: list[str] | None = None) -> Path:
    source_path = directory / f"{name}.c"
    source_path.write_text(source, encoding="utf-8")
    output = directory / f"{name}.so"
    subprocess.run(
        [CC, "-shared", "-fPIC", str(source_path), "-o", str(output), *(arguments or [])],
        check=True,
        capture_output=True,
    )
    return output


def glibc_program(directory: Path, name: str = "glibc-helper") -> Path:
    if not (GLIBC_ROOT / "libc.so.6").exists():
        raise unittest.SkipTest("the pinned glibc host sysroot is unavailable")
    source = directory / f"{name}.c"
    source.write_text("void _start(void){for(;;);}\n", encoding="utf-8")
    output = directory / name
    subprocess.run(
        [
            CC,
            "-nostdlib",
            "-Wl,-e,_start",
            "-Wl,--no-as-needed",
            "-Wl,--dynamic-linker=/lib64/ld-linux-x86-64.so.2",
            str(source),
            f"-L{GLIBC_ROOT}",
            "-l:libc.so.6",
            "-o",
            str(output),
        ],
        check=True,
        capture_output=True,
    )
    return output


def glibc_shared(directory: Path, name: str = "libglibc.so", soname: str | None = None) -> Path:
    if not (GLIBC_ROOT / "libc.so.6").exists():
        raise unittest.SkipTest("the pinned glibc host sysroot is unavailable")
    source = directory / f"{name}.c"
    source.write_text("int glibc_helper(void){return 0;}\n", encoding="utf-8")
    output = directory / name
    arguments = [
        "-nostdlib",
        "-shared",
        "-fPIC",
        "-Wl,--no-as-needed",
        f"-L{GLIBC_ROOT}",
        "-l:libc.so.6",
    ]
    if soname:
        arguments.append(f"-Wl,-soname,{soname}")
    subprocess.run([CC, *arguments, str(source), "-o", str(output)], check=True, capture_output=True)
    return output


def write_stage_inputs(root: Path) -> tuple[Path, Path, Path]:
    out = root / "out"
    source = root / "src"
    out.mkdir()
    (source / "chrome/app/theme/chromium/linux").mkdir(parents=True)
    (source / "chrome/app/theme/chromium/linux/product_logo_256.png").write_bytes(b"icon")
    (out / "helium").write_bytes(b"browser")
    for name in ("helium_crashpad_handler", "chrome_sandbox", "libEGL.so", "libGLESv2.so"):
        (out / name).write_bytes(name.encode())
    for name in ("chrome_100_percent.pak", "chrome_200_percent.pak", "resources.pak", "icudtl.dat", "v8_context_snapshot.bin"):
        (out / name).write_bytes(name.encode())
    (out / "locales").mkdir()
    for name in ("en-US.pak", "de.pak"):
        (out / "locales" / name).write_bytes(name.encode())
    runtime_deps = out / "helium.runtime_deps"
    runtime_deps.write_text("helium\nlocales/en-US.pak\nlocales/de.pak\n", encoding="utf-8")
    return out, source, runtime_deps


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_archive(
    root: Path,
    version: str = "0.20.3.1",
    *,
    product: str = "helium",
    manifest_schema: int = 1,
    include_manifest: bool = True,
    acceptance_product: str = "helium",
    corrupt_file: bool = False,
    extra: dict[str, bytes] | None = None,
    symlink: str | None = None,
) -> Path:
    desktop_name = "chromium" if product == "chromium" else "helium"
    executable = "chrome" if desktop_name == "chromium" else "helium"
    launcher = "chromium" if desktop_name == "chromium" else "helium-wrapper"
    arch_name = {"amd64": "x86_64", "arm64": "aarch64"}.get(HOST_ARCH, HOST_LINUX_ARCH)
    revision = "-r1" if desktop_name == "chromium" else ""
    root_name = f"{desktop_name}-{version}{revision}-linux-{arch_name}-musl"
    payload = root / root_name
    payload.mkdir(parents=True)
    (payload / executable).write_bytes(b"#!/bin/sh\nexit 0\n")
    (payload / executable).chmod(0o755)
    (payload / launcher).write_text("#!/bin/sh\nprintf 'Helium 0.20.3.1\\n'\n", encoding="utf-8")
    (payload / launcher).chmod(0o755)
    (payload / "helium.desktop").write_text("[Desktop Entry]\nName=Helium\n", encoding="utf-8")
    for name, content in (extra or {}).items():
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    if symlink:
        (payload / symlink).symlink_to("../../outside")
    files = []
    for path in sorted(payload.rglob("*")):
        if path.is_file():
            files.append(
                {
                    "path": path.relative_to(payload).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": file_digest(path),
                    "mode": oct(path.stat().st_mode & 0o7777),
                }
            )
    manifest = {
        "schema": manifest_schema,
        "status": "complete",
        "product": product,
        "product_version": version,
        "architecture": HOST_ARCH,
        "launcher": launcher,
        "executable": executable,
        "files": files,
    }
    if include_manifest:
        (payload / "package-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if corrupt_file:
        (payload / executable).write_bytes(b"corrupt")
    archive = root / f"{root_name}.tar.xz"
    with tarfile.open(archive, "w:xz") as bundle:
        bundle.add(payload, arcname=root_name)
    archive_digest = file_digest(archive)
    (archive.with_name(archive.name + ".sha256")).write_text(f"{archive_digest}  {archive.name}\n", encoding="utf-8")
    (archive.with_name(archive.name + ".acceptance.json")).write_text(
        json.dumps(
            {
                "schema": 1,
                "status": "complete",
                "product": acceptance_product,
                "product_version": version,
                "architecture": HOST_ARCH,
                "archive": archive.name,
                "archive_root": root_name,
                "archive_sha256": archive_digest,
                "checks": {"package_audit": True},
            }
        ),
        encoding="utf-8",
    )
    return archive


def require_musl(program: Path, root: Path) -> None:
    info = linux_runtime.inspect_elf(program, root)
    if info.interpreter != linux_runtime.MUSL_INTERPRETERS[HOST_ARCH]:
        raise unittest.SkipTest("the local compiler does not target musl")


def make_elf_archive(root: Path, revision: int = 6) -> Path:
    version = "0.20.3.1"
    arch_name = {"amd64": "x86_64", "arm64": "aarch64"}.get(HOST_ARCH, HOST_LINUX_ARCH)
    root_name = f"helium-{version}-r{revision}-linux-{arch_name}-musl"
    payload = root / root_name
    lib = payload / "lib"
    lib.mkdir(parents=True)
    compile_shared(lib, "libb", "int b_value(void){return 42;}\n")
    compile_shared(
        lib,
        "liba",
        '#include <dlfcn.h>\nint a_call(void){void *h=dlopen("libb.so", RTLD_NOW);'
        ' if (!h) return -1; int (*f)(void)=dlsym(h, "b_value"); return f ? f() : -2;}\n',
    )
    program = compile_program(
        payload,
        "helium",
        "int a_call(void); int main(void){return a_call()==42 ? 0 : 1;}\n",
        [f"-L{lib}", "-Wl,--no-as-needed", "-l:liba.so"],
    )
    require_musl(program, payload)
    sandbox = compile_program(payload, "chrome_sandbox", "int main(void){return 0;}\n")
    sandbox.chmod(0o4755)
    (payload / "resources.pak").write_bytes(b"pak data\n")
    (payload / "helium.desktop").write_text("[Desktop Entry]\nName=Helium\n", encoding="utf-8")
    launcher = payload / "helium-wrapper"
    launcher.write_text(
        '#!/bin/sh\nLD_LIBRARY_PATH="$root/lib"\nexec "$root/helium" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    files = [
        {
            "path": path.relative_to(payload).as_posix(),
            "size": path.stat().st_size,
            "sha256": file_digest(path),
            "mode": oct(path.stat().st_mode & 0o7777),
        }
        for path in sorted(payload.rglob("*"))
        if path.is_file()
    ]
    manifest = {
        "schema": 1,
        "status": "complete",
        "product": "helium",
        "product_version": version,
        "architecture": HOST_ARCH,
        "launcher": "helium-wrapper",
        "executable": "helium",
        "stage": "/work/stage/helium-wayland-release",
        "host_requirements": ["libc.musl-x86_64.so.1"],
        "bundled_libraries": ["liba.so", "libb.so"],
        "files": files,
    }
    (payload / "package-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    archive = root / f"{root_name}.tar.xz"
    with tarfile.open(archive, "w:xz") as bundle:
        bundle.add(payload, arcname=root_name)
    archive_digest = file_digest(archive)
    (archive.with_name(archive.name + ".sha256")).write_text(
        f"{archive_digest}  {archive.name}\n", encoding="utf-8"
    )
    return archive


def fake_home(root: Path) -> tuple[Path, Path, Path]:
    home = root / "home"
    (home / ".local/opt").mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    return home, home / ".local/opt/helium-wayland-release", home / ".local/bin"


class RuntimeCollectionTests(unittest.TestCase):
    def test_all_locales_required_entries_and_metadata_are_collected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out, source, runtime_deps = write_stage_inputs(root)
            files, generated, omitted = STAGE["collect_helium_files"](out / "helium", runtime_deps, source)
        self.assertEqual(files[Path("locales/en-US.pak")], out / "locales/en-US.pak")
        self.assertIn(Path("locales/de.pak"), files)
        self.assertIn(Path("helium.png"), files)
        self.assertIn(Path("helium.desktop"), generated)
        reasons = {entry["path"]: entry["reason"] for entry in omitted}
        self.assertIn("chromedriver", reasons)
        self.assertIn("libqt6_shim.so", reasons)
        self.assertIn("libvulkan.so.1", reasons)

    def test_arm64_seeds_only_the_pure_nss_modules(self):
        self.assertEqual(STAGE["system_seeds"]("arm64"), STAGE["NSS_SEEDS"])
        for name in STAGE["MESA_SEEDS"]:
            self.assertIn(name, STAGE["system_seeds"]("amd64"))
        for name in STAGE["NSS_SEEDS"]:
            self.assertIn(name, STAGE["system_seeds"]("amd64"))

    def test_missing_runtime_dependency_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out, source, runtime_deps = write_stage_inputs(root)
            runtime_deps.unlink()
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "runtime dependency list"):
                STAGE["collect_helium_files"](out / "helium", runtime_deps, source)

    def test_absolute_and_traversal_runtime_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "deps"
            for value in ("/etc/passwd", "../outside", "locales/../../outside"):
                path.write_text(value + "\n", encoding="utf-8")
                with self.assertRaises(linux_runtime.RuntimeAuditError):
                    linux_runtime.read_runtime_deps(path)

    def test_escaping_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out, source, runtime_deps = write_stage_inputs(root)
            outside = root / "outside"
            outside.write_bytes(b"outside")
            (out / "linked").symlink_to(outside)
            runtime_deps.write_text("linked\n", encoding="utf-8")
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "escapes"):
                STAGE["collect_helium_files"](out / "helium", runtime_deps, source)

    def test_conflicting_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first"
            second = root / "second"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            files = {}
            STAGE["add_file"](files, Path("browser"), first, (root,))
            with self.assertRaisesRegex(RuntimeError, "duplicate destination"):
                STAGE["add_file"](files, Path("browser"), second, (root,))


class ElfAuditTests(unittest.TestCase):
    def test_parser_rejects_missing_header_fields(self):
        with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "readelf output has no"):
            linux_runtime.parse_readelf(Path("x"), PurePosixPath("x"), "Class: ELF64\n")

    def test_musl_runtime_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            program = compile_program(
                root,
                "browser",
                "int main(void){return 0;}\n",
                ["-Wl,-rpath,$ORIGIN/lib"],
            )
            info = linux_runtime.inspect_elf(program, root)
            if info.interpreter != linux_runtime.MUSL_INTERPRETERS[HOST_ARCH]:
                self.skipTest("the local compiler does not target musl")
            report = linux_runtime.audit_tree(root, HOST_ARCH)
        self.assertEqual(report["status"], "complete")

    def test_nested_wrong_loader_helper_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "helpers"
            helper.mkdir()
            glibc_program(helper)
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "wrong ELF interpreter"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_transitive_glibc_dependency_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            glibc_shared(lib)
            program = compile_program(
                root,
                "browser",
                "int main(void){return 0;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-lglibc", "-Wl,-rpath,$ORIGIN/lib"],
            )
            info = linux_runtime.inspect_elf(program, root)
            if info.interpreter != linux_runtime.MUSL_INTERPRETERS[HOST_ARCH]:
                self.skipTest("the local compiler does not target musl")
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "glibc library"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_missing_library_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            compile_shared(lib, "libmissing", "int missing(void){return 1;}\n")
            program = compile_program(
                root,
                "browser",
                "int main(void){return 0;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-lmissing", "-Wl,-rpath,$ORIGIN/lib"],
            )
            info = linux_runtime.inspect_elf(program, root)
            if info.interpreter != linux_runtime.MUSL_INTERPRETERS[HOST_ARCH]:
                self.skipTest("the local compiler does not target musl")
            (lib / "libmissing.so").unlink()
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "missing runtime library"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_only_a_declared_system_gbm_may_be_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            compile_shared(lib, "libgbm", "int gbm(void){return 1;}\n", ["-Wl,-soname,libgbm.so.1"])
            program = compile_program(
                root,
                "browser",
                "int main(void){return 0;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-lgbm", "-Wl,-rpath,$ORIGIN/lib"],
            )
            require_musl(program, root)
            (lib / "libgbm.so").unlink()
            undeclared = linux_runtime.system_libraries({"host_requirements": ["libc.musl-x86_64.so.1"]})
            declared = linux_runtime.system_libraries({"host_requirements": ["libgbm.so.1", "libother.so"]})
            self.assertEqual(declared, {"libgbm.so.1"})
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "missing runtime library"):
                linux_runtime.audit_tree(root, HOST_ARCH, system_libraries=undeclared)
            report = linux_runtime.audit_tree(root, HOST_ARCH, system_libraries=declared)
        self.assertEqual(report["status"], "complete")

    def test_misplaced_soname_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            nested = root / "helpers"
            lib.mkdir()
            nested.mkdir()
            shutil.copy2(compile_shared(lib, "one", "int one(void){return 1;}\n", ["-Wl,-soname,libshared.so"]), lib / "libone.so")
            shutil.copy2(compile_shared(nested, "two", "int two(void){return 2;}\n", ["-Wl,-soname,libshared.so"]), nested / "libtwo.so")
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "SONAME"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_direct_browser_gnu_runtime_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            program = compile_program(
                root,
                "browser",
                "int main(void){return 0;}\n",
                ["-Wl,--no-as-needed", "-l:libstdc++.so.6"],
                compiler=shutil.which("cc") or CC,
            )
            info = linux_runtime.inspect_elf(program, root)
            if info.interpreter != linux_runtime.MUSL_INTERPRETERS[HOST_ARCH]:
                self.skipTest("the local compiler does not target musl")
            if "libstdc++.so.6" not in info.needed:
                self.skipTest("the local C++ runtime is not dynamically linked")
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "GNU C\\+\\+ runtime"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_ffmpeg_closure_gnu_runtime_is_allowed(self):
        libstdcxx = Path("/usr/lib/libstdc++.so.6")
        libgcc = Path("/usr/lib/libgcc_s.so.1")
        if not libstdcxx.is_file() or not libgcc.is_file():
            self.skipTest("the local C++ runtime is unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            shutil.copy2(libstdcxx, lib / "libstdc++.so.6")
            shutil.copy2(libgcc, lib / "libgcc_s.so.1")
            shared = compile_shared(
                lib,
                "avcodec",
                "int avcodec(void){return 1;}\n",
                ["-Wl,--no-as-needed", "-l:libstdc++.so.6", "-Wl,-soname,libavcodec.so.62"],
            )
            shutil.move(str(shared), lib / "libavcodec.so.62")
            linux_runtime.apply_runpaths(root)
            report = linux_runtime.audit_tree(root, HOST_ARCH)
        self.assertEqual(report["status"], "complete")
        self.assertIn("lib/libavcodec.so.62", cast(list[str], report["ffmpeg_gnu_closure"]))

    def test_missing_runpath_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            compile_shared(lib, "libdep", "int dep(void){return 1;}\n")
            program = compile_program(
                root,
                "browser",
                "int dep(void); int main(void){return dep()==1 ? 0 : 1;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-l:libdep.so"],
            )
            require_musl(program, root)
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "expected RUNPATH"):
                linux_runtime.audit_tree(root, HOST_ARCH)

    def test_wrong_runpath_is_rejected(self):
        for target in ("executable", "library"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                lib = root / "lib"
                lib.mkdir()
                library_arguments = ["-Wl,-rpath,$ORIGIN/elsewhere"] if target == "library" else []
                compile_shared(lib, "libdep", "int dep(void){return 1;}\n", library_arguments)
                executable_arguments = ["-Wl,-rpath,$ORIGIN/elsewhere"] if target == "executable" else ["-Wl,-rpath,$ORIGIN/lib"]
                program = compile_program(
                    root,
                    "browser",
                    "int dep(void); int main(void){return dep()==1 ? 0 : 1;}\n",
                    [f"-L{lib}", "-Wl,--no-as-needed", "-l:libdep.so", *executable_arguments],
                )
                require_musl(program, root)
                with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "expected RUNPATH"):
                    linux_runtime.audit_tree(root, HOST_ARCH)

    def test_absolute_runpath_is_rejected(self):
        for path in ("/usr/lib", "/work/lib"):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                lib = root / "lib"
                lib.mkdir()
                compile_shared(lib, "libdep", "int dep(void){return 1;}\n")
                program = compile_program(
                    root,
                    "browser",
                    "int dep(void); int main(void){return dep()==1 ? 0 : 1;}\n",
                    [f"-L{lib}", "-Wl,--no-as-needed", "-l:libdep.so", f"-Wl,-rpath,{path}"],
                )
                require_musl(program, root)
                with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "absolute"):
                    linux_runtime.audit_tree(root, HOST_ARCH)

    def test_runpaths_are_set_deterministically_and_keep_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "bundle"
            lib = root / "lib"
            lib.mkdir(parents=True)
            compile_shared(lib, "libdep", "int dep(void){return 1;}\n")
            compile_shared(root, "rootdep", "int dep(void); int rd(void){return dep();}\n", [f"-L{lib}", "-Wl,--no-as-needed", "-l:libdep.so"])
            compile_shared(root, "rootonly", "int ro(void){return 1;}\n")
            program = compile_program(
                root,
                "browser",
                "int dep(void); int main(void){return dep()==1 ? 0 : 1;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-l:libdep.so"],
            )
            require_musl(program, root)
            program.chmod(0o4755)
            data = root / "data.bin"
            data.write_bytes(b"not an elf\n")
            data.chmod(0o640)
            before = {path.relative_to(root).as_posix(): file_digest(path) for path in root.rglob("*") if path.is_file()}
            copy = Path(directory) / "copy"
            shutil.copytree(root, copy)
            linux_runtime.apply_runpaths(root)
            linux_runtime.apply_runpaths(copy)
            after = {path.relative_to(root).as_posix(): file_digest(path) for path in root.rglob("*") if path.is_file()}
            copied = {path.relative_to(copy).as_posix(): file_digest(path) for path in copy.rglob("*") if path.is_file()}
            self.assertEqual(after, copied)
            self.assertEqual(after["data.bin"], before["data.bin"])
            self.assertEqual(program.stat().st_mode & 0o7777, 0o4755)
            self.assertEqual(data.stat().st_mode & 0o7777, 0o640)
            self.assertEqual(linux_runtime.inspect_elf(program, root).runpath, ("$ORIGIN/lib",))
            self.assertEqual(linux_runtime.inspect_elf(root / "rootdep.so", root).runpath, ("$ORIGIN/lib",))
            self.assertEqual(linux_runtime.inspect_elf(root / "rootonly.so", root).runpath, ())
            self.assertEqual(linux_runtime.inspect_elf(lib / "libdep.so", root).runpath, ("$ORIGIN",))
            report = linux_runtime.audit_tree(root, HOST_ARCH)
            self.assertEqual(report["status"], "complete")
            before_second = {path.relative_to(root).as_posix(): file_digest(path) for path in root.rglob("*") if path.is_file()}
            self.assertEqual(linux_runtime.apply_runpaths(root), [])
            after_second = {path.relative_to(root).as_posix(): file_digest(path) for path in root.rglob("*") if path.is_file()}
            self.assertEqual(after_second, before_second)

    def test_symbols_move_to_their_own_files(self):
        source = "__attribute__((noinline)) int hidden_name(void){return 0;}\nint main(void){return hidden_name();}\n"
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory) / "stage"
            symbols = Path(directory) / "symbols"
            stage.mkdir()
            program = compile_program(stage, "browser", source, ["-g"])
            program.chmod(0o4755)
            helper = compile_program(stage, "chrome_sandbox", source, ["-g"])
            helper_digest = file_digest(helper)
            built = [PurePosixPath(name) for name in ("browser", "browser.c", "chrome_sandbox")]
            entries = STAGE["strip_built_files"](stage, built, symbols)
            debug = symbols / "browser.debug"
            self.assertEqual([entry["path"] for entry in entries], ["browser.debug"])
            self.assertEqual(entries[0]["sha256"], file_digest(debug))
            self.assertIn(b"hidden_name", debug.read_bytes())
            self.assertNotIn(b"hidden_name", program.read_bytes())
            self.assertIn(b"browser.debug", program.read_bytes())
            self.assertEqual(program.stat().st_mode & 0o7777, 0o4755)
            self.assertEqual(file_digest(helper), helper_digest)
            self.assertEqual(subprocess.run([str(program)], check=False).returncode, 0)

    def test_dlopen_uses_the_calling_library_runpath(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = root / "lib"
            lib.mkdir()
            compile_shared(lib, "libb", "int b_value(void){return 42;}\n")
            compile_shared(
                lib,
                "liba",
                '#include <dlfcn.h>\nint a_call(void){void *h=dlopen("libb.so", RTLD_NOW);'
                ' if (!h) return -1; int (*f)(void)=dlsym(h, "b_value"); return f ? f() : -2;}\n',
            )
            program = compile_program(
                root,
                "browser",
                "int a_call(void); int main(void){return a_call()==42 ? 0 : 1;}\n",
                [f"-L{lib}", "-Wl,--no-as-needed", "-l:liba.so"],
            )
            require_musl(program, root)
            linux_runtime.apply_runpaths(root)
            result = subprocess.run(
                [str(program)],
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_escaping_file_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "outside"
            outside.write_bytes(b"outside")
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "helper").symlink_to(outside)
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "symlink escapes"):
                linux_runtime.audit_tree(runtime, HOST_ARCH)


class PackageTests(unittest.TestCase):
    def test_archive_name_and_launcher_contract(self):
        self.assertEqual(PACKAGE["archive_name"]("0.20.3.1", 2), "helium-0.20.3.1-r2-linux-x86_64-musl")
        self.assertEqual(PACKAGE["archive_name"]("0.20.3.1", 2, "arm64"), "helium-0.20.3.1-r2-linux-aarch64-musl")
        self.assertEqual(PACKAGE["archive_name"]("156.0.8078.79", 1, "arm64", "chromium"), "chromium-156.0.8078.79-r1-linux-aarch64-musl")
        launcher = PACKAGE["HELIUM_LAUNCHER"]
        self.assertIn('exec "$root/helium" "$@"', launcher)
        self.assertNotIn("LD_LIBRARY_PATH", launcher)
        self.assertNotIn("LD_LIBRARY_PATH", PACKAGE["LAUNCHER"])
        self.assertIn('FONTCONFIG_FILE="$root/fontconfig/fonts.conf"', launcher)
        self.assertIn('GBM_BACKENDS_PATH="$root/lib/gbm"', launcher)
        self.assertIn("export FONTCONFIG_FILE FONTCONFIG_PATH GBM_BACKENDS_PATH", launcher)
        self.assertNotIn("GDK_BACKEND", launcher)
        self.assertNotIn("GTK_USE_PORTAL", launcher)
        self.assertNotIn("NO_AT_BRIDGE", launcher)
        self.assertNotIn("--disable-gpu", launcher)
        self.assertNotIn("--no-sandbox", launcher)

    def test_archive_verification_rejects_escaping_member(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "bad.tar.xz"
            payload = root / "payload"
            payload.write_text("x", encoding="utf-8")
            with tarfile.open(archive, "w:xz") as bundle:
                bundle.add(payload, arcname="../escape")
            with self.assertRaisesRegex(RuntimeError, "escapes its root"):
                PACKAGE["verify_archive"](archive, "expected-root", {"files": [], "architecture": HOST_ARCH})

    def test_repack_sets_runpaths_updates_manifest_and_is_reproducible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = make_elf_archive(root / "source")
            first = PACKAGE["repack_archive"](source, root / "first", root / "artifacts1", 7)
            second = PACKAGE["repack_archive"](source, root / "second", root / "artifacts2", 7)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            package = root / "first"
            self.assertEqual(linux_runtime.inspect_elf(package / "helium", package).runpath, ("$ORIGIN/lib",))
            self.assertEqual(linux_runtime.inspect_elf(package / "lib/liba.so", package).runpath, ("$ORIGIN",))
            self.assertEqual(linux_runtime.inspect_elf(package / "lib/libb.so", package).runpath, ("$ORIGIN",))
            self.assertEqual((package / "chrome_sandbox").stat().st_mode & 0o7777, 0o4755)
            self.assertNotIn("LD_LIBRARY_PATH", (package / "helium-wrapper").read_text(encoding="utf-8"))
            manifest = json.loads((package / "package-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["audit"]["status"], "complete")
            entries = {entry["path"]: entry for entry in manifest["files"]}
            for relative, entry in entries.items():
                self.assertEqual(file_digest(package / relative), entry["sha256"])
                self.assertEqual(oct((package / relative).stat().st_mode & 0o7777), entry["mode"])
            self.assertNotIn("package-manifest.json", entries)
            self.assertIn("lib/liba.so", entries)
            self.assertIn("helium-wrapper", entries)
            self.assertIn("resources.pak", entries)
            result = subprocess.run(
                [str(package / "helium")],
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            archive = first
            self.assertEqual(
                archive.with_name(archive.name + ".sha256").read_text(encoding="utf-8"),
                f"{file_digest(archive)}  {archive.name}\n",
            )
            self.assertEqual(archive.name, f"helium-0.20.3.1-r7-linux-{'x86_64' if HOST_ARCH == 'amd64' else 'aarch64'}-musl.tar.xz")

    def test_repack_adds_a_gbm_backend_that_needs_only_the_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = make_elf_archive(root / "source")
            backends = root / "backends"
            backends.mkdir()
            link = [f"-L{root / 'source' / source.name.removesuffix('.tar.xz') / 'lib'}", "-Wl,--no-as-needed", "-l:libb.so"]
            matching = compile_shared(backends, "matching", "int b_value(void); int backend(void){return b_value();}\n", link)
            PACKAGE["repack_archive"](source, root / "package", root / "artifacts", 7, matching)
            package = root / "package"
            info = linux_runtime.inspect_elf(package / linux_runtime.GBM_BACKEND, package)
            self.assertEqual(info.runpath, ("$ORIGIN/..",))
            manifest = json.loads((package / "package-manifest.json").read_text(encoding="utf-8"))
            self.assertIn("lib/gbm/dri_gbm.so", {entry["path"] for entry in manifest["files"]})
            compile_shared(backends, "libother", "int other(void){return 1;}\n")
            foreign = compile_shared(
                backends, "foreign", "int other(void); int backend(void){return other();}\n", [f"-L{backends}", "-Wl,--no-as-needed", "-l:libother.so"]
            )
            with self.assertRaisesRegex(linux_runtime.RuntimeAuditError, "missing runtime library libother.so"):
                PACKAGE["repack_archive"](source, root / "rejected", root / "artifacts", 8, foreign)

    def test_staged_digest_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "stage"
            stage.mkdir()
            (stage / "browser").write_bytes(b"browser")
            manifest = {"files": [{"path": "browser", "sha256": "0" * 64}]}
            with self.assertRaisesRegex(RuntimeError, "changed after staging"):
                PACKAGE["copy_staged"](stage, root / "package", manifest)


class InstallTests(unittest.TestCase):
    def test_verify_extract_strips_the_archive_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = make_archive(root)
            destination = root / "extracted"
            INSTALL["verify_extract"](archive, destination)
            self.assertTrue((destination / "helium").is_file())
            self.assertTrue((destination / "helium-wrapper").is_file())
            self.assertFalse((destination / "package-manifest.json").is_dir())

    def test_first_install_and_identical_rerun_keep_one_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = make_archive(root)
            home, prefix, bin_dir = fake_home(root)
            INSTALL["install"](archive, prefix, bin_dir, home, None)
            self.assertTrue((prefix / "helium-wrapper").is_file())
            self.assertEqual((bin_dir / "helium").resolve(), (prefix / "helium-wrapper").resolve())
            first_slot = prefix.resolve()
            INSTALL["install"](archive, prefix, bin_dir, home, None)
            self.assertEqual(prefix.resolve(), first_slot)
            self.assertEqual(len(list((Path(str(prefix) + ".versions")).iterdir())), 1)

    def test_upgrade_and_rollback_switch_owned_slots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = make_archive(root / "first", "0.20.3.1")
            second = make_archive(root / "second", "0.20.3.2")
            home, prefix, bin_dir = fake_home(root)
            INSTALL["install"](first, prefix, bin_dir, home, None)
            old_slot = prefix.resolve()
            INSTALL["install"](second, prefix, bin_dir, home, None)
            new_slot = prefix.resolve()
            self.assertNotEqual(old_slot, new_slot)
            self.assertEqual((Path(str(prefix) + ".previous")).resolve(), old_slot)
            INSTALL["rollback"](prefix, bin_dir, home, None)
            self.assertEqual(prefix.resolve(), old_slot)

    def test_checksum_corruption_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = make_archive(root)
            archive.write_bytes(archive.read_bytes() + b"changed")
            home, prefix, bin_dir = fake_home(root)
            with self.assertRaisesRegex(INSTALL["InstallError"], "checksum"):
                INSTALL["install"](archive, prefix, bin_dir, home, None)
            self.assertFalse(prefix.exists())
            self.assertFalse((bin_dir / "helium").exists())

    def test_missing_manifest_and_wrong_product_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(INSTALL["InstallError"], "manifest"), INSTALL["verified_archive"](make_archive(root / "missing", include_manifest=False)):
                pass
            with self.assertRaisesRegex(INSTALL["InstallError"], "not helium"), INSTALL["verified_archive"](make_archive(root / "wrong", acceptance_product="chromium")):
                pass

    def test_unsupported_schema_and_digest_mismatch_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(INSTALL["InstallError"], "schema"), INSTALL["verified_archive"](make_archive(root / "schema", manifest_schema=2)):
                pass
            with self.assertRaisesRegex(INSTALL["InstallError"], "digest"), INSTALL["verified_archive"](make_archive(root / "digest", corrupt_file=True)):
                pass

    def test_archive_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(INSTALL["InstallError"], "link escapes"), INSTALL["verified_archive"](make_archive(root, symlink="escape")):
                pass

    def test_foreign_prefix_and_launcher_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = make_archive(root)
            home, prefix, bin_dir = fake_home(root)
            prefix.mkdir()
            with self.assertRaisesRegex(INSTALL["InstallError"], "not a managed symlink"):
                INSTALL["install"](archive, prefix, bin_dir, home, None)
            prefix.rmdir()
            (bin_dir / "helium").write_text("foreign", encoding="utf-8")
            with self.assertRaisesRegex(INSTALL["InstallError"], "launcher exists"):
                INSTALL["install"](archive, prefix, bin_dir, home, None)

    def test_foreign_usr_bin_target_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home, prefix, bin_dir = fake_home(root)
            (home / "usr").mkdir()
            (home / "usr/bin").symlink_to(home / "elsewhere")
            with self.assertRaisesRegex(INSTALL["InstallError"], "usr/bin"):
                INSTALL["install"](make_archive(root), prefix, bin_dir, home, None)

    def test_broken_foreign_prefix_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home, prefix, bin_dir = fake_home(root)
            prefix.symlink_to(root / "outside")
            with self.assertRaisesRegex(INSTALL["InstallError"], "outside"):
                INSTALL["install"](make_archive(root), prefix, bin_dir, home, None)

    def test_failed_final_probe_restores_the_previous_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = make_archive(root / "first", "0.20.3.1")
            second = make_archive(root / "second", "0.20.3.2")
            home, prefix, bin_dir = fake_home(root)
            INSTALL["install"](first, prefix, bin_dir, home, None)
            old = prefix.resolve()
            probe = root / "probe"
            probe.write_text("#!/bin/sh\ncase \"$1\" in */bin/helium) exit 1;; esac\nexit 0\n", encoding="utf-8")
            probe.chmod(0o755)
            with self.assertRaisesRegex(INSTALL["InstallError"], "probe failed"):
                INSTALL["install"](second, prefix, bin_dir, home, probe)
            self.assertEqual(prefix.resolve(), old)
            self.assertEqual((bin_dir / "helium").resolve(), (old / "helium-wrapper").resolve())
            self.assertFalse((Path(str(prefix) + ".previous")).exists())

    def test_rollback_without_previous_slot_fails_without_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = make_archive(root)
            home, prefix, bin_dir = fake_home(root)
            INSTALL["install"](archive, prefix, bin_dir, home, None)
            active = prefix.resolve()
            with self.assertRaisesRegex(INSTALL["InstallError"], "no previous"):
                INSTALL["rollback"](prefix, bin_dir, home, None)
            self.assertEqual(prefix.resolve(), active)


if __name__ == "__main__":
    unittest.main()
