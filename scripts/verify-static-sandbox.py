#!/usr/bin/env python3
"""Check Linux sandbox startup and runtime RELRO from an extracted Chromium package."""

from __future__ import annotations

import argparse
import os
import platform
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import FrameType
from typing import Literal

from browser_test_support import (
    CdpConnection,
    WebSocket,
    record_process_group,
    terminate_process,
)
from desktop_test_fast import (
    close_browser,
    headless_environment_for,
    sandbox_observations,
    wait_devtools_line,
)
from linux_runtime import RuntimeAuditError, readelf_output
from runtime_install import InstallError, digest, require_regular_file
from script_support import ScriptFailure, fail_main


def verify_relro(helper: Path) -> None:
    elf = readelf_output(helper)
    entry = re.search(r"Entry point address:\s+(0x[0-9a-f]+)", elf)
    relro = [line.split() for line in elf.splitlines() if line.strip().startswith("GNU_RELRO ")]
    if entry is None or len(relro) != 1:
        raise ScriptFailure("expected an ELF entry point and exactly one PT_GNU_RELRO segment")
    address, size = (int(relro[0][field], 16) for field in (2, 5))
    page = os.sysconf("SC_PAGE_SIZE")
    if size <= 0 or (address + size) % page:
        raise ScriptFailure("PT_GNU_RELRO must end on a page boundary")
    start = address - address % page
    end = address + size
    result = subprocess.run(
        ["gdb", "-nx", "-batch", "-iex", "set auto-load off", "-ex", "set debuginfod enabled off",
         "-ex", "set disable-randomization off", "-ex", "set startup-with-shell off",
         "-ex", "break *main", "-ex", "run --get-api", "-ex", "info auxv", "-ex", "info proc mappings",
         "--args", str(helper)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "LC_ALL": "C"},
    )
    runtime_entry = re.search(r"\bAT_ENTRY\b[^\n]+\s(0x[0-9a-f]+)\s*$", result.stdout, re.MULTILINE)
    if result.returncode or runtime_entry is None or not re.search(r"^Breakpoint 1, .*\bmain \(", result.stdout, re.MULTILINE):
        raise ScriptFailure(f"could not inspect the helper at main\n{result.stdout}{result.stderr}")
    bias = int(runtime_entry[1], 16) - int(entry[1], 16)
    cursor = start + bias
    for match in re.finditer(r"^\s*(0x[0-9a-f]+)\s+(0x[0-9a-f]+)\s+0x\S+\s+0x\S+\s+(\S+)", result.stdout, re.MULTILINE):
        low, high = int(match[1], 16), int(match[2], 16)
        if high <= cursor or low >= end + bias:
            continue
        if low > cursor or match[3] != "r--p":
            raise ScriptFailure(f"PT_GNU_RELRO is not fully r--p at main: {match[0].strip()}")
        cursor = high
    if cursor < end + bias:
        raise ScriptFailure("PT_GNU_RELRO is not fully mapped at main")
    print(f"chrome_sandbox PT_GNU_RELRO [{start:#x}, {end:#x}) is r--p at main", flush=True)


def sandbox_status(connection: CdpConnection) -> dict[str, str]:
    target = connection.call("Target.createTarget", {"url": "chrome://sandbox/"})["targetId"]
    session = connection.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = connection.call("Runtime.evaluate", {
            "expression": "Array.from(document.querySelectorAll('tr'), row => Array.from(row.cells, cell => cell.innerText))",
            "returnByValue": True,
        }, session_id=session)
        rows = result["result"].get("value", [])
        status = {row[0]: row[1] for row in rows if len(row) == 2}
        if "Layer 1 Sandbox" in status:
            return status
        time.sleep(0.1)
    raise ScriptFailure("chrome://sandbox/ did not report sandbox status")


def verify_startup(launcher: Path, helper: Path, output: Path, mode: Literal["namespace", "setuid"]) -> None:
    log_path = output / f"{mode}.log"
    socket_root = Path.home() / ".s"
    socket_root.mkdir(mode=0o700, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix=f"{mode}-", dir=output) as directory,
        tempfile.TemporaryDirectory(prefix="chb-", dir=socket_root) as socket_directory,
    ):
        profile = Path(directory)
        environment = headless_environment_for({"PATH": os.defpath, "LANG": "C", "TMPDIR": socket_directory}, profile)
        environment["CHROME_DEVEL_SANDBOX"] = str(helper)
        arguments = [str(launcher), "--headless", "--remote-debugging-port=0",
                     f"--user-data-dir={profile / 'data'}"]
        if mode == "setuid":
            arguments.append("--disable-namespace-sandbox")
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen([*arguments, "about:blank"], env=environment, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        record_process_group(process, process.pid)
        closed = False
        try:
            endpoint = wait_devtools_line(log_path, process, 30)
            connection = CdpConnection(WebSocket(endpoint))
            try:
                status = sandbox_status(connection)
                expected = "SUID" if mode == "setuid" else "Namespace"
                if status.get("Layer 1 Sandbox") != expected or any(
                    status.get(name) != "Yes" for name in ("PID namespaces", "Network namespaces", "Seccomp-BPF sandbox")
                ):
                    raise ScriptFailure(f"unexpected {mode} sandbox status: {status}")
                renderers = sandbox_observations(connection, require_pid_namespace=True)["renderers"]
                close_browser(connection, process, process.pid)
                closed = True
            finally:
                connection.close()
        except RuntimeError as error:
            raise ScriptFailure(f"{mode}: {error} (see {log_path})") from error
        finally:
            if not closed:
                terminate_process(process)
    print(f"{mode}: {status}, {len(renderers)} sandboxed renderers, clean exit", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Example: verify-static-sandbox.py --package extracted --setuid-helper /opt/test/chrome-sandbox "
               "--output evidence. Ctrl-C cleans up and exits by signal (130). A second Ctrl-C stops immediately.",
    )
    parser.add_argument("--package", type=Path, required=True, help="extracted Chromium desktop package")
    parser.add_argument("--setuid-helper", type=Path, required=True, help="root-owned mode-4755 copy of its chrome_sandbox")
    parser.add_argument("--output", type=Path, required=True, help="directory for browser logs")
    if len(sys.argv) == 1:
        parser.print_help()
        return
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise ScriptFailure("the runtime gate requires Linux x86-64 or AArch64")
    if os.geteuid() == 0:
        raise ScriptFailure("run the browser checks as an ordinary user")
    helper = args.package.resolve() / "chrome_sandbox"
    launcher = helper.with_name("chromium")
    installed = args.setuid_helper.absolute()
    try:
        for path in (helper, launcher, installed):
            require_regular_file(path, path.name)
        info = installed.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o4755 or digest(installed) != digest(helper):
            raise ScriptFailure("the installed helper must be root-owned, mode 4755 and match the extracted chrome_sandbox")
        verify_relro(helper)
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=True)
        for mode in ("namespace", "setuid"):
            verify_startup(launcher, installed, output, mode)
    except (OSError, InstallError, RuntimeAuditError, subprocess.SubprocessError) as error:
        raise ScriptFailure(str(error)) from error


class Interrupted(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


def interrupt(signum: int, _frame: FrameType | None) -> None:
    signal.signal(signum, signal.SIG_DFL)
    raise Interrupted(signum)


if __name__ == "__main__":
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
        signal.signal(signum, interrupt)
    try:
        raise SystemExit(fail_main("verify-static-sandbox", main))
    except Interrupted as error:
        print("verify-static-sandbox: interrupted; browser logs are retained for diagnosis", file=sys.stderr)
        os.kill(os.getpid(), error.signum)
