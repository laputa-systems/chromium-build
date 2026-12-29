"""Exercise the Workstation link dependencies in a disposable native builder container."""

import runpy
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import linux_runtime


def main() -> None:
    out = Path("/work/out/chromium-desktop-release")
    isolated = Path("/isolated")
    stage = isolated / "app"
    isolated.mkdir()
    (stage / "lib").mkdir(parents=True)
    loader = Path(linux_runtime.MUSL_INTERPRETERS["arm64"])
    (isolated / "lib").mkdir()
    shutil.copy2(loader, isolated / "lib")
    shutil.copytree("/usr/share/X11/xkb", isolated / "usr/share/X11/xkb", symlinks=True)
    shutil.copy2(out / "chrome_sandbox", stage)
    shutil.copy2(out / "libminigbm.so", stage / "lib")
    subprocess.run([
        "clang", Path(__file__).with_suffix(".c"), "-o", stage / "probe", f"-L{out}", "-Wl,--no-as-needed",
        "-lminigbm", "-lnspr4", "-lnss3", "-lnssutil3", "-lplc4", "-lplds4", "-lsmime3",
        "-lexpat", "-lxkbcommon", "-lasound", "-lffi", "-ludev", "-lz",
    ], check=True)
    collect = runpy.run_path(str(SCRIPTS / "stage-runtime.py"))["copy_system_closure"]
    print(collect(stage, "arm64", "probe", True))
    linux_runtime.apply_runpaths(stage)
    print(linux_runtime.audit_tree(stage, "arm64")["status"])
    # With no /proc/self/exe in the chroot, pass musl the executable path to resolve $ORIGIN.
    subprocess.run(["chroot", isolated, loader, "/app/probe"], check=True)


if __name__ == "__main__":
    main()
