"""Exercise the workstation desktop's input, audio, PDF and DevTools paths under the owned Sway session."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import socket
import struct
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from browser_test_support import CdpConnection, WebSocket
from desktop_wayland import FIXTURE_SIZE, HeadlessSway, verify_png
from script_support import JsonObject

TYPED_TEXT = "hydrogen desktop"
PDF_COLOR = (204, 51, 102)
PAGE_COLOR = (11, 16, 32)
OMNIBOX_TEXT = "chrome://version"
OMNIBOX_URL = "chrome://version/"
COLOR_TOLERANCE = 60
LEFT_BUTTON = 0x110
TIMEOUT = 20.0
KEYMAP_SETTLE_MS = "500"
NET_LOG_IDLE_SECONDS = 45.0
HELIUM_HOSTS = ("imput.net", "helium.computer")

ALSA_CONFIG = """\
pcm.discard { type null }
pcm.capture { type file slave.pcm "discard" file "@FILE@" format "raw" }
pcm.!default { type plug slave.pcm "capture" }
"""


class DesktopCheckError(RuntimeError):
    pass


class VirtualPointer:
    """A wlr-virtual-pointer client, so clicks take the compositor's input path."""

    def __init__(self, path: Path) -> None:
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.connection.settimeout(TIMEOUT)
        self.connection.connect(str(path))
        self.request(1, 1, struct.pack("=I", 2))
        self.request(1, 0, struct.pack("=I", 3))
        name, version = self.find_global(b"zwlr_virtual_pointer_manager_v1")
        interface = b"zwlr_virtual_pointer_manager_v1\0"
        self.request(2, 0, struct.pack("=II", name, len(interface)) + interface + struct.pack("=II", min(version, 1), 4))
        self.request(4, 0, struct.pack("=II", 0, 5))

    def request(self, target: int, opcode: int, payload: bytes) -> None:
        self.connection.sendall(struct.pack("=II", target, (8 + len(payload)) << 16 | opcode) + payload)

    def read(self, count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = self.connection.recv(count - len(data))
            if not chunk:
                raise DesktopCheckError("the compositor closed the virtual pointer connection")
            data += chunk
        return data

    def find_global(self, wanted: bytes) -> tuple[int, int]:
        found = None
        while True:
            target, word = struct.unpack("=II", self.read(8))
            payload = self.read((word >> 16) - 8)
            if target == 3:
                break
            if target == 2 and word & 0xFFFF == 0:
                name, length = struct.unpack_from("=II", payload)
                if payload[8 : 8 + length - 1] == wanted:
                    found = name, struct.unpack_from("=I", payload, 8 + (length + 3) // 4 * 4)[0]
        if found is None:
            raise DesktopCheckError(f"the compositor does not offer {wanted.decode()}")
        return found

    def move(self, x: int, y: int) -> None:
        self.request(5, 1, struct.pack("=5I", self.now(), x, y, *FIXTURE_SIZE))
        self.request(5, 4, b"")

    def click(self, x: int, y: int) -> None:
        self.move(x, y)
        for state in (1, 0):
            time.sleep(0.1)
            self.request(5, 2, struct.pack("=3I", self.now(), LEFT_BUTTON, state))
            self.request(5, 4, b"")

    def close(self) -> None:
        self.connection.close()

    @staticmethod
    def now() -> int:
        return time.monotonic_ns() // 1_000_000 & 0xFFFFFFFF


def wait_for(description: str, probe: Callable[[], object], timeout: float = TIMEOUT) -> object:
    deadline = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() > deadline:
            raise DesktopCheckError(f"timed out waiting for {description}")
        time.sleep(0.2)


def evaluate(connection: CdpConnection, expression: str) -> object:
    result = connection.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
    if "exceptionDetails" in result:
        raise DesktopCheckError(f"evaluation failed: {result['exceptionDetails']}")
    return result.get("result", {}).get("value")


def write_alsa_config(output: Path) -> tuple[Path, Path]:
    capture = output / "alsa-output.raw"
    capture.unlink(missing_ok=True)
    config = output / "asound.conf"
    config.write_text(ALSA_CONFIG.replace("@FILE@", str(capture)), encoding="utf-8")
    return config, capture


def open_page(port: int, url: str) -> tuple[str, CdpConnection]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe=':/?=&')}", method="PUT")
    with urllib.request.urlopen(request, timeout=10) as response:
        target = json.load(response)
    return target["id"], CdpConnection(WebSocket(target["webSocketDebuggerUrl"]))


def capture_pixels(fixture: HeadlessSway, output_name: str, path: Path) -> list[tuple[int, int, int]]:
    from PIL import Image

    fixture.run([str(fixture.grim), "-o", output_name, str(path)], 10)
    verify_png(path)
    return list(Image.open(path).convert("RGB").resize((160, 112), Image.Resampling.NEAREST).getdata())


def color_share(pixels: list[tuple[int, int, int]], color: tuple[int, int, int]) -> float:
    matches = sum(sum(abs(pixel[index] - color[index]) for index in range(3)) <= COLOR_TOLERANCE for pixel in pixels)
    return matches / len(pixels)


def element_point(connection: CdpConnection, window: JsonObject, selector: str) -> tuple[int, int]:
    box = evaluate(
        connection,
        f"(() => {{ const b = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
        " return [b.x + b.width / 2, b.y + b.height / 2, innerWidth, innerHeight]; })()",
    )
    if not isinstance(box, list):
        raise DesktopCheckError(f"{selector} has no box")
    x, y, width, height = box
    rect, inner = window["rect"], window["window_rect"]
    left = rect["x"] + inner["x"] + (inner["width"] - width) / 2
    top = rect["y"] + inner["y"] + inner["height"] - height
    return round(left + x), round(top + y)


def count_samples(capture: Path) -> tuple[int, int]:
    received = nonzero = 0
    if capture.is_file():
        with capture.open("rb") as stream:
            while chunk := stream.read(1 << 20):
                received += len(chunk)
                nonzero += len(chunk) - chunk.count(0)
    return received, nonzero


def check_input_and_audio(port: int, page: Path, fixture: HeadlessSway, pointer: VirtualPointer, window: JsonObject, capture: Path) -> JsonObject:
    _, connection = open_page(port, page.as_uri())
    try:
        wait_for("the desktop page", lambda: evaluate(connection, "document.readyState === 'complete' && Boolean(window.desktop)"))
        pointer.click(*element_point(connection, window, "#field"))
        wait_for("pointer focus", lambda: evaluate(connection, "document.activeElement.id === 'field'"))
        wtype = shutil.which("wtype")
        if wtype is None:
            raise DesktopCheckError("wtype is missing")
        fixture.run([wtype, "-s", KEYMAP_SETTLE_MS, "-d", "20", TYPED_TEXT], 10)
        wait_for("typed text", lambda: evaluate(connection, "document.querySelector('#field').value") == TYPED_TEXT)
        pointer.click(*element_point(connection, window, "#play"))
        wait_for("audio playback", lambda: evaluate(connection, "window.desktop.audio === 'ended'"))
        events = evaluate(connection, "window.desktop")
    finally:
        connection.close()
    if not isinstance(events, dict) or not events["pointer"]["trusted"] or not events["key"]["trusted"]:
        raise DesktopCheckError(f"input events were not trusted browser events: {events}")
    received, nonzero = count_samples(capture)
    if not nonzero:
        raise DesktopCheckError(f"ALSA received {received} bytes with no nonzero sample")
    capture.unlink()
    return {"events": events, "typed": TYPED_TEXT, "alsa": {"bytes": received, "nonzero_bytes": nonzero}}


def check_omnibox(port: int, page: Path, fixture: HeadlessSway, output_name: str, output: Path) -> JsonObject:
    _, connection = open_page(port, page.as_uri())
    screenshot = output / "desktop-omnibox.png"
    try:
        wait_for("the page under the address bar", lambda: evaluate(connection, "document.readyState === 'complete' && Boolean(window.desktop)"))
        page_share = wait_for("the page background", lambda: color_share(capture_pixels(fixture, output_name, screenshot), PAGE_COLOR))
        assert isinstance(page_share, float)
        wtype = shutil.which("wtype")
        if wtype is None:
            raise DesktopCheckError("wtype is missing")
        fixture.run([wtype, "-s", KEYMAP_SETTLE_MS, "-M", "ctrl", "-k", "l", "-m", "ctrl"], 10)
        fixture.run([wtype, "-s", KEYMAP_SETTLE_MS, "-d", "20", OMNIBOX_TEXT], 10)
        covered = wait_for(
            "address bar suggestions over the page",
            lambda: max(0.0, page_share - color_share(capture_pixels(fixture, output_name, screenshot), PAGE_COLOR) - 0.01),
        )
        fixture.run([wtype, "-s", KEYMAP_SETTLE_MS, "-k", "Return"], 10)
        wait_for("the address bar navigation", lambda: any(item.get("url") == OMNIBOX_URL for item in targets(port)))
    finally:
        connection.close()
    return {"typed": OMNIBOX_TEXT, "navigated": OMNIBOX_URL, "popup_share": covered, "screenshot": str(screenshot)}


def hidden_webui(browser_connection: CdpConnection) -> list[str]:
    infos = browser_connection.call("Target.getTargets", {"filter": [{}]})["targetInfos"]
    return sorted(info["url"] for info in infos if ".top-chrome" in info["url"])


def check_pdf(port: int, pdf: Path, fixture: HeadlessSway, output_name: str, output: Path) -> JsonObject:
    _, connection = open_page(port, pdf.as_uri())
    screenshot = output / "desktop-pdf.png"
    try:
        share = wait_for(
            "the rendered PDF page",
            lambda: next((value for value in [color_share(capture_pixels(fixture, output_name, screenshot), PDF_COLOR)] if value > 0.05), None),
        )
        embed = evaluate(connection, "document.contentType")
    finally:
        connection.close()
    return {"color_share": share, "content_type": embed, "screenshot": str(screenshot)}


def targets(port: int) -> list[JsonObject]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10) as response:
        return json.load(response)


def check_devtools(
    port: int, page: Path, fixture: HeadlessSway, pointer: VirtualPointer, window: JsonObject, output_name: str, output: Path
) -> JsonObject:
    _, connection = open_page(port, page.as_uri())
    try:
        wait_for("the inspected page", lambda: evaluate(connection, "document.readyState === 'complete' && Boolean(window.desktop)"))
        pointer.click(*element_point(connection, window, "#field"))
        wait_for("page focus", lambda: evaluate(connection, "document.hasFocus()"))
        wtype = shutil.which("wtype")
        if wtype is None:
            raise DesktopCheckError("wtype is missing")
        fixture.run([wtype, "-s", KEYMAP_SETTLE_MS, "-M", "ctrl", "-M", "shift", "-k", "i", "-m", "shift", "-m", "ctrl"], 10)
        target = wait_for(
            "a DevTools window",
            lambda: next((item for item in targets(port) if str(item.get("url", "")).startswith("devtools://")), None),
        )
        if not isinstance(target, dict):
            raise DesktopCheckError("no DevTools target")
        frontend = CdpConnection(WebSocket(target["webSocketDebuggerUrl"]))
        try:
            tabs = wait_for(
                "the DevTools panels",
                lambda: evaluate(
                    frontend,
                    "(() => { const found = []; const walk = root => { for (const node of root.querySelectorAll('*')) {"
                    " if (node.getAttribute('role') === 'tab') found.push(node.textContent.trim()); if (node.shadowRoot) walk(node.shadowRoot); } };"
                    " walk(document); return found.includes('Elements') && found.includes('Console') ? found : null; })()",
                ),
            )
        finally:
            frontend.close()
        capture_pixels(fixture, output_name, output / "desktop-devtools.png")
    finally:
        connection.close()
    return {"url": target["url"], "tabs": tabs, "screenshot": str(output / "desktop-devtools.png")}


def net_log_hosts(path: Path) -> dict[str, int]:
    hosts: dict[str, int] = {}
    for url in re.findall(r'"url":"([a-z]+://[^"]*)"', path.read_text(encoding="utf-8", errors="replace")):
        host = urllib.parse.urlsplit(url).hostname or ""
        hosts[host] = hosts.get(host, 0) + 1
    return hosts


def check_net_log(path: Path) -> JsonObject:
    text = path.read_text(encoding="utf-8", errors="replace")
    if '"constants"' not in text or '"events"' not in text:
        raise DesktopCheckError(f"{path} is not a net log")
    named = [host for host in HELIUM_HOSTS if host in text]
    if named:
        raise DesktopCheckError(f"the net log names Helium's hosts: {named}")
    return {"path": str(path), "bytes": len(text), "url_hosts": net_log_hosts(path), "helium_hosts": named}


def run_desktop_checks(
    args: argparse.Namespace,
    fixture: HeadlessSway,
    pointer: VirtualPointer,
    window: JsonObject,
    port: int,
    output_name: str,
    output: Path,
    capture: Path,
) -> JsonObject:
    page = args.fixtures / "desktop-workstation.html"
    return {
        "input": check_input_and_audio(port, page, fixture, pointer, window, capture),
        "omnibox": check_omnibox(port, page, fixture, output_name, output),
        "pdf": check_pdf(port, args.fixtures / "desktop.pdf", fixture, output_name, output),
        "devtools": check_devtools(port, page, fixture, pointer, window, output_name, output),
    }
