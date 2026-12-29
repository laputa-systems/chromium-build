"""Exercise the workstation desktop's input, audio, PDF and DevTools paths under the owned Sway session."""

from __future__ import annotations

import argparse
import http.server
import json
import re
import shutil
import socket
import struct
import threading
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


class ChooserServer(http.server.ThreadingHTTPServer):
    uploaded: bytes | None


class ChooserHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        page = b"""<!doctype html><meta charset=utf-8>
<input id=file type=file><button id=upload>Upload</button>
<input id=cancel type=file>
<input id=multiple type=file multiple>
<output id=status>ready</output>
<p>chooser fixture</p>
<script>
const selected=document.querySelector('#file');
const cancelled=document.querySelector('#cancel');
const statusOutput=document.querySelector('#status');
selected.addEventListener('change',()=>statusOutput.value=selected.files[0]?.name||'cancelled');
document.querySelector('#upload').onclick=async()=>{const r=await fetch('/upload',{method:'POST',body:selected.files[0]});statusOutput.value='uploaded:'+r.status};
cancelled.addEventListener('change',()=>statusOutput.value='cancelled:'+cancelled.files[0]?.name);
</script>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def do_POST(self) -> None:
        if self.path != "/upload" or not isinstance(self.server, ChooserServer):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        self.server.uploaded = self.rfile.read(length)
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def mapped_app_window(fixture: HeadlessSway, app_id: str) -> JsonObject | None:
    tree = json.loads(fixture.run_ipc(["-t", "get_tree", "-r"]).stdout)
    pending = [tree]
    while pending:
        node = pending.pop()
        if node.get("type") == "con" and node.get("visible") and node.get("app_id") == app_id:
            return node
        pending.extend(node.get("nodes", []))
        pending.extend(node.get("floating_nodes", []))
    return None


def focus_picker(fixture: HeadlessSway, pointer: VirtualPointer) -> None:
    window = wait_for("Tinyland file picker", lambda: mapped_app_window(fixture, "view"))
    if not isinstance(window, dict):
        raise DesktopCheckError("the Tinyland picker returned no window")
    rect = window.get("rect", {})
    if not isinstance(rect, dict):
        raise DesktopCheckError(f"the Tinyland picker has no window rectangle: {rect}")
    if not all(isinstance(rect.get(key), int) for key in ("x", "y", "width", "height")):
        raise DesktopCheckError(f"the Tinyland picker has no usable window rectangle: {rect}")
    pointer.click(rect["x"] + rect["width"] // 2, rect["y"] + rect["height"] // 2)


def check_file_chooser(
    port: int,
    fixture: HeadlessSway,
    pointer: VirtualPointer,
    window: JsonObject,
    home: Path,
) -> JsonObject:
    payload = b"chooser upload payload\0with bytes\n"
    selected = home / "chooser-upload.bin"
    selected.write_bytes(payload)
    server = ChooserServer(("127.0.0.1", 0), ChooserHandler)
    server.uploaded = None
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    upload_name = selected.name
    saved = home / "chooser-page.html"
    connection: CdpConnection | None = None
    try:
        _, connection = open_page(server.server_address[1], f"http://127.0.0.1:{server.server_address[1]}/")
        wait_for("the chooser fixture page", lambda: evaluate(connection, "document.readyState === 'complete'"))
        pointer.click(*element_point(connection, window, "#file"))
        focus_picker(fixture, pointer)
        wtype = shutil.which("wtype")
        if wtype is None:
            raise DesktopCheckError("wtype is missing")
        fixture.run([wtype, "-s", "700", "-k", "Return"], 10)
        wait_for("the selected file in Chromium", lambda: evaluate(connection, "document.querySelector('#file').files[0]?.name") == upload_name)
        pointer.click(*element_point(connection, window, "#upload"))
        wait_for("the file bytes at the upload server", lambda: server.uploaded == payload)

        pointer.click(*element_point(connection, window, "#cancel"))
        focus_picker(fixture, pointer)
        fixture.run([wtype, "-s", "500", "-k", "Escape"], 10)
        wait_for("the cancelled picker to close", lambda: mapped_app_window(fixture, "view") is None)
        wait_for("browser after picker cancellation", lambda: evaluate(connection, "document.querySelector('#cancel').files.length") == 0)

        pointer.click(*element_point(connection, window, "#multiple"))
        focus_picker(fixture, pointer)
        fixture.run([wtype, "-s", "500", "-k", "space"], 10)
        fixture.run([wtype, "-s", "300", "-k", "Return"], 10)
        wait_for("the selected file in the multiple picker", lambda: evaluate(connection, "document.querySelector('#multiple').files.length") == 1)

        fixture.run([wtype, "-s", "500", "-M", "ctrl", "-k", "s", "-m", "ctrl"], 10)
        focus_picker(fixture, pointer)
        fixture.run([wtype, "-s", "500", "-d", "20", "chooser-page.html"], 10)
        fixture.run([wtype, "-s", "300", "-k", "Return"], 10)
        wait_for("the downloaded file", lambda: saved.is_file())
        if b"chooser fixture" not in saved.read_bytes():
            raise DesktopCheckError("Save As did not write the page contents")
    finally:
        if connection is not None:
            connection.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        if server_thread.is_alive():
            raise DesktopCheckError("the chooser fixture server did not stop")
    return {"uploaded": upload_name, "bytes": len(payload), "cancelled": True, "saved": saved.name}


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
    home: Path,
) -> JsonObject:
    page = args.fixtures / "desktop-workstation.html"
    return {
        "input": check_input_and_audio(port, page, fixture, pointer, window, capture),
        "file-chooser": check_file_chooser(port, fixture, pointer, window, home),
        "omnibox": check_omnibox(port, page, fixture, output_name, output),
        "pdf": check_pdf(port, args.fixtures / "desktop.pdf", fixture, output_name, output),
        "devtools": check_devtools(port, page, fixture, pointer, window, output_name, output),
    }
