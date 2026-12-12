import base64
import hashlib
import json
import os
import struct
import sys
import time
from pathlib import Path
from subprocess import Popen
from urllib.request import urlopen

from browser_test_support import (
    CdpConnection,
    WebSocket,
    launch_chromium,
    process_group_pids,
    process_sandbox_evidence,
    terminate_process,
)


def endpoint(profile: Path, process: Popen) -> tuple[str, str]:
    port_file = profile / "DevToolsActivePort"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and process.poll() is None:
        try:
            lines = port_file.read_text().splitlines()
        except FileNotFoundError:
            lines = []
        if len(lines) == 2:
            port, path = lines
            return f"http://127.0.0.1:{port}/json/version", f"ws://127.0.0.1:{port}{path}"
        time.sleep(0.1)
    raise RuntimeError(f"DevTools unavailable, browser exit={process.poll()}")


def run(browser: Path, output: Path) -> None:
    profile = output / "profile"
    log = output / "browser.log"
    process, _ = launch_chromium(
        browser,
        profile,
        [
            "--headless",
            "--no-first-run",
            "--no-default-browser-check",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            "--use-gl=angle",
            "--use-angle=swiftshader-webgl",
            "--enable-logging=stderr",
            "about:blank",
        ],
        log,
    )
    connection = None
    try:
        version_url, websocket = endpoint(profile, process)
        with urlopen(version_url, timeout=3) as response:
            print(f"browser={json.load(response)['Browser']}", flush=True)
        connection = CdpConnection(WebSocket(websocket))
        connection.call("Target.setDiscoverTargets", {"discover": True})
        target = connection.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = connection.call(
            "Target.attachToTarget", {"targetId": target, "flatten": True}
        )["sessionId"]
        connection.call("Page.enable", session_id=session)
        connection.call("Emulation.setDeviceMetricsOverride", {
            "width": 320, "height": 180, "deviceScaleFactor": 1, "mobile": False
        }, session_id=session)
        page = (
            "data:text/html,<body style='background:rgb(34,136,204);color:white'>"
            "<h1>Static graphics probe</h1><canvas></canvas>"
        )
        connection.call("Page.navigate", {"url": page}, session_id=session)
        connection.wait_event("Page.loadEventFired", session_id=session)
        value = connection.call("Runtime.evaluate", {
            "expression": """
                (() => {
                    const gl = document.querySelector('canvas').getContext('webgl');
                    const debug = gl?.getExtension('WEBGL_debug_renderer_info');
                    return {text: document.querySelector('h1').textContent,
                        webgl: !!gl, renderer: debug ?
                            gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : null};
                })()
            """,
            "returnByValue": True,
        }, session_id=session)["result"]["value"]
        assert value["text"] == "Static graphics probe", value
        print(json.dumps(value))

        screenshot = base64.b64decode(connection.call(
            "Page.captureScreenshot", {"format": "png"}, session_id=session
        )["data"], validate=True)
        assert screenshot[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack_from(">II", screenshot, 16)
        assert (width, height) == (320, 180)
        (output / "page.png").write_bytes(screenshot)
        print(f"png={width}x{height} size={len(screenshot)} sha256={hashlib.sha256(screenshot).hexdigest()}")

        features = connection.call("SystemInfo.getInfo")["gpu"]["featureStatus"]
        print(json.dumps(features, sort_keys=True))
        gpu_samples = []
        for _ in range(3):
            records = process_sandbox_evidence(process.pid)
            gpu_samples.append([
                (item["pid"], item.get("Seccomp")) for item in records
                if "--type=gpu-process" in item["cmdline"]
            ])
            time.sleep(1)
        print(f"gpu samples (pid, seccomp)={gpu_samples}")
        assert not any(event["method"] == "Target.targetCrashed" for event in connection.events)
        connection.call("Browser.close")
        assert process.wait(timeout=10) == 0
        deadline = time.monotonic() + 5
        survivors = process_group_pids(process.pid)
        while survivors and time.monotonic() < deadline:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                pass
            time.sleep(0.1)
            survivors = process_group_pids(process.pid)
        print(f"browser exit=0 survivors={survivors}", flush=True)
        assert not survivors
    finally:
        try:
            if connection is not None:
                connection.close()
        finally:
            terminate_process(process)


if __name__ == "__main__":
    browser, output = map(Path, sys.argv[1:])
    os.environ["HOME"] = str(output)
    run(browser, output)
