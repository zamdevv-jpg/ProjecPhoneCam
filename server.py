#!/usr/bin/env python3
"""
PhoneCam - pakai HP sebagai webcam lewat WiFi, tanpa install app di HP.

Dua port:
  HTTPS 8443  halaman kamera untuk HP. Browser HP hanya mengizinkan
              getUserMedia di secure context, jadi wajib HTTPS.
  HTTP  8765  preview dan stream MJPEG untuk OBS Browser Source.
              HTTP dipakai supaya OBS tidak kena error sertifikat.

Tanpa dependensi eksternal: cukup Python 3 dan openssl untuk bikin
sertifikat self-signed (biasanya sudah ada lewat Git for Windows).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
CERT_DIR = os.path.join(ROOT, "certs")
CERT_FILE = os.path.join(CERT_DIR, "cert.pem")
KEY_FILE = os.path.join(CERT_DIR, "key.pem")

HTTPS_PORT = 8443
HTTP_PORT = 8765
MAX_FRAME_BYTES = 12 * 1024 * 1024
LIVE_WINDOW = 2.5  # detik tanpa frame dianggap offline


class FrameStore:
    """Frame terakhir dari HP, plus statistik kiriman."""

    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.jpeg: bytes | None = None
        self.seq = 0
        self.w = 0
        self.h = 0
        self.ts = 0.0
        self.total_frames = 0
        self.total_bytes = 0
        self.times: deque[float] = deque(maxlen=40)

    def put(self, data: bytes, w: int, h: int) -> None:
        with self.cv:
            now = time.time()
            self.jpeg = data
            self.seq += 1
            self.w = w
            self.h = h
            self.ts = now
            self.total_frames += 1
            self.total_bytes += len(data)
            self.times.append(now)
            self.cv.notify_all()

    def wait(self, last_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        with self.cv:
            if self.seq == last_seq:
                self.cv.wait(timeout)
            return self.seq, self.jpeg

    def status(self) -> dict:
        with self.cv:
            now = time.time()
            age = (now - self.ts) if self.ts else None
            fps = 0.0
            if len(self.times) >= 2:
                span = self.times[-1] - self.times[0]
                if span > 0:
                    fps = (len(self.times) - 1) / span
            return {
                "live": self.ts > 0 and (now - self.ts) < LIVE_WINDOW,
                "w": self.w,
                "h": self.h,
                "fps": round(fps, 1),
                "age_ms": int(age * 1000) if age is not None else None,
                "frames": self.total_frames,
                "bytes": self.total_bytes,
            }


STORE = FrameStore()
PHONE_URL = ""
_last_frame_log = 0.0
_active_ip = ""


def read_page(name: str) -> str:
    with open(os.path.join(ROOT, name), "r", encoding="utf-8") as f:
        return f.read()


def _int(values: list[str] | None) -> int:
    try:
        return int(values[0]) if values else 0
    except (TypeError, ValueError):
        return 0


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PhoneCam/1.0"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass

    # ---------- util ----------

    def send_body(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_text(self, code: int, text: str, ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_body(code, text.encode("utf-8"), ctype)

    # ---------- GET ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/":
                html = read_page("phone.html").replace("__HTTPS_PORT__", str(HTTPS_PORT))
                self.send_text(200, html, "text/html; charset=utf-8")
            elif path in ("/view", "/view/"):
                html = read_page("view.html").replace("__PHONE_URL__", PHONE_URL)
                self.send_text(200, html, "text/html; charset=utf-8")
            elif path == "/status":
                self.send_text(200, json.dumps(STORE.status()), "application/json")
            elif path == "/stream":
                self.stream_mjpeg()
            elif path == "/frame":
                self.send_text(405, "kirim frame pakai POST")
            elif path == "/favicon.ico":
                self.send_body(204, b"", "image/x-icon")
            else:
                self.send_text(404, "tidak ada")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLError, OSError):
            pass

    def stream_mjpeg(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        seq, jpeg = STORE.wait(-1, timeout=0.01)
        last = seq
        if jpeg is not None:
            self.write_part(jpeg)

        while True:
            seq, jpeg = STORE.wait(last, timeout=2.0)
            if seq == last or jpeg is None:
                continue
            last = seq
            self.write_part(jpeg)

    def write_part(self, jpeg: bytes) -> None:
        head = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n"
        self.wfile.write(head)
        self.wfile.write(jpeg)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    # ---------- POST ----------

    def do_POST(self) -> None:  # noqa: N802
        global _last_frame_log, _active_ip
        parsed = urlparse(self.path)
        if parsed.path != "/frame":
            self.send_text(404, "tidak ada")
            return

        length = _int([self.headers.get("Content-Length") or "0"])
        if length <= 0 or length > MAX_FRAME_BYTES:
            self.close_connection = True
            self.send_text(400, "ukuran frame tidak valid")
            return

        data = self.rfile.read(length)
        if not data:
            self.close_connection = True
            self.send_text(400, "frame kosong")
            return

        q = parse_qs(parsed.query)
        w, h = _int(q.get("w")), _int(q.get("h"))
        STORE.put(data, w, h)

        now = time.time()
        ip = self.client_address[0]
        if ip != _active_ip or now - _last_frame_log > 60:
            _active_ip = ip
            _last_frame_log = now
            size_kb = len(data) / 1024
            print(f"  kamera aktif: {ip} - {w}x{h} ({size_kb:.0f} KB/frame)", flush=True)

        self.send_response(204)
        self.end_headers()


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, BrokenPipeError, OSError)):
            return
        super().handle_error(request, client_address)


def bind_server(port_start: int, tries: int = 8) -> tuple[QuietServer, int]:
    last_error: OSError | None = None
    for port in range(port_start, port_start + tries):
        try:
            return QuietServer(("0.0.0.0", port), Handler), port
        except OSError as exc:
            last_error = exc
    raise OSError(f"tidak ada port kosong di {port_start}-{port_start + tries - 1}: {last_error}")


# ---------- jaringan & sertifikat ----------

VIRTUAL_HINTS = (
    "virtualbox", "vmware", "hyper-v", "vethernet", "wsl", "bluetooth",
    "loopback", "tailscale", "zerotier", "hamachi", "tap-", "tun",
)
USB_IP_PREFIXES = (
    "192.168.42.",   # Android RNDIS tethering
    "192.168.137.",  # Windows ICS
    "192.168.49.",   # Android tethering lain
    "192.168.43.",   # hotspot Android
    "172.20.10.",    # iPhone USB tethering
    "10.42.0.",      # Linux USB tethering
)


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def local_ipv4s() -> list[tuple[str, str]]:
    """Semua IPv4 lokal + nama adapter. Pakai psutil kalau ada, kalau tidak pakai stdlib."""
    found: dict[str, str] = {}
    try:
        import psutil  # type: ignore

        for name, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET:
                    found.setdefault(addr.address, name)
    except Exception:
        pass

    if not found:
        try:
            infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
            for info in infos:
                found.setdefault(info[4][0], "")
        except OSError:
            pass
        found.setdefault(lan_ip(), "")

    return [
        (ip, name)
        for ip, name in found.items()
        if not ip.startswith(("127.", "169.254.", "0."))
    ]


def looks_usb(ip: str, name: str) -> bool:
    low = name.lower()
    if any(hint in low for hint in ("ndis", "rndis", "apple mobile", "usb")):
        return True
    return any(ip.startswith(prefix) for prefix in USB_IP_PREFIXES)


def display_ipv4s() -> list[tuple[str, str]]:
    """Buang adapter virtual dari daftar URL yang ditampilkan."""
    items = [
        (ip, name)
        for ip, name in local_ipv4s()
        if not any(hint in name.lower() for hint in VIRTUAL_HINTS)
    ]
    return items or local_ipv4s()


def find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    for path in (
        r"C:\Program Files\Git\usr\bin\openssl.exe",
        r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe",
    ):
        if os.path.exists(path):
            return path
    return None


def cert_text(openssl: str) -> str:
    try:
        return subprocess.run(
            [openssl, "x509", "-in", CERT_FILE, "-noout", "-text"],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except Exception:
        return ""


def ensure_cert(ips: list[str]) -> None:
    """Sertifikat harus mencakup semua IP lokal supaya WiFi dan USB sama-sama jalan."""
    os.makedirs(CERT_DIR, exist_ok=True)
    ips = sorted({ip for ip in ips if ip})

    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        openssl_candidate = find_openssl()
        if not openssl_candidate:
            return
        text = cert_text(openssl_candidate)
        if text and all(f"IP Address:{ip}" in text for ip in ips):
            return

    openssl = find_openssl()
    if not openssl:
        sys.exit(
            "openssl tidak ditemukan.\n"
            "Install Git for Windows (openssl ikut terpasang) atau OpenSSL, lalu jalankan lagi."
        )

    san_ips = list(dict.fromkeys(ips + ["127.0.0.1"]))
    san = "subjectAltName=" + ",".join([f"IP:{ip}" for ip in san_ips] + ["DNS:localhost"])
    subprocess.run(
        [
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", KEY_FILE, "-out", CERT_FILE, "-days", "3650",
            "-subj", "/CN=phonecam", "-addext", san,
        ],
        check=True, capture_output=True,
    )
    print(f"  sertifikat baru untuk: {', '.join(san_ips)}", flush=True)


# ---------- USB lewat adb ----------

def find_adb() -> str | None:
    found = shutil.which("adb")
    if found:
        return found
    for path in (
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expanduser(r"~\platform-tools\adb.exe"),
        r"C:\platform-tools\adb.exe",
    ):
        if os.path.exists(path):
            return path
    return None


def setup_adb_reverse(ports: list[int]) -> tuple[bool, str]:
    """Teruskan localhost HP -> localhost PC lewat kabel USB (adb reverse)."""
    adb = find_adb()
    if not adb:
        return False, "adb tidak ditemukan. Install Android platform-tools atau pakai USB tethering biasa."

    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=20).stdout
    except Exception as exc:
        return False, f"adb gagal dijalankan: {exc}"

    devices: list[str] = []
    unauthorized = False
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            if parts[1] == "device":
                devices.append(parts[0])
            elif parts[1] == "unauthorized":
                unauthorized = True

    if not devices:
        if unauthorized:
            return False, "HP belum mengizinkan USB debugging. Terima prompt 'Allow USB debugging' di HP."
        return False, "belum ada HP terdeteksi. Colok kabel dan aktifkan USB debugging."
    if len(devices) > 1:
        return False, "lebih dari satu HP terdeteksi. Cabut yang lain lalu jalankan ulang."

    serial = devices[0]
    for port in ports:
        proc = subprocess.run(
            [adb, "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"],
            capture_output=True, text=True, timeout=20,
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip() or "error tidak diketahui"
            return False, f"adb reverse port {port} gagal: {msg}"

    return True, f"HP {serial}: port {', '.join(str(p) for p in ports)} diteruskan lewat USB"


def copy_to_clipboard(text: str) -> None:
    try:
        subprocess.run(["clip"], input=text.encode("ascii", "ignore"), check=True, timeout=5)
    except Exception:
        pass


# ---------- main ----------

def main() -> None:
    global HTTPS_PORT, HTTP_PORT, PHONE_URL

    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="PhoneCam - HP sebagai webcam lewat WiFi atau USB")
    parser.add_argument("--https-port", type=int, default=HTTPS_PORT, help="port HTTPS untuk HP (default 8443)")
    parser.add_argument("--http-port", type=int, default=HTTP_PORT, help="port HTTP untuk preview/OBS (default 8765)")
    parser.add_argument("--ip", help="paksa satu IP untuk URL HP")
    parser.add_argument("--usb", action="store_true", help="teruskan port lewat USB (adb reverse), tanpa WiFi")
    parser.add_argument("--no-open", action="store_true", help="jangan buka browser otomatis")
    args = parser.parse_args()

    if args.ip:
        addresses = [(args.ip, "manual")]
        cert_ips = [args.ip] + [ip for ip, _ in local_ipv4s()]
    else:
        addresses = display_ipv4s() or [(lan_ip(), "LAN")]
        cert_ips = [ip for ip, _ in local_ipv4s()] or [lan_ip()]
    ensure_cert(cert_ips)

    try:
        httpd, HTTP_PORT = bind_server(args.http_port)
        httpsd, HTTPS_PORT = bind_server(args.https_port)
    except OSError as exc:
        sys.exit(f"{exc}\nCoba --http-port 9000 --https-port 9443.")

    if HTTP_PORT != args.http_port:
        print(f"  port {args.http_port} tidak tersedia, pindah ke {HTTP_PORT}", flush=True)
    if HTTPS_PORT != args.https_port:
        print(f"  port {args.https_port} tidak tersedia, pindah ke {HTTPS_PORT}", flush=True)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERT_FILE, KEY_FILE)
    httpsd.socket = ctx.wrap_socket(httpsd.socket, server_side=True)

    urls = [(name, ip, f"https://{ip}:{HTTPS_PORT}/") for ip, name in addresses]
    usb_urls = [item for item in urls if looks_usb(item[1], item[0])]
    other_urls = [item for item in urls if not looks_usb(item[1], item[0])]
    ordered_urls = usb_urls + other_urls
    phone_url = ordered_urls[0][2] if ordered_urls else f"https://{lan_ip()}:{HTTPS_PORT}/"

    usb_ok = False
    usb_note = ""
    if args.usb:
        usb_ok, usb_note = setup_adb_reverse([HTTP_PORT, HTTPS_PORT])
        if usb_ok:
            phone_url = f"http://localhost:{HTTP_PORT}/"

    view_url = f"http://127.0.0.1:{HTTP_PORT}/view"
    PHONE_URL = phone_url

    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    threading.Thread(target=httpsd.serve_forever, daemon=True).start()

    print()
    print("  PhoneCam")
    print("  " + "-" * 64)
    if args.usb:
        print(f"  USB: {usb_note}")
    print("  HP (kamera):")
    if usb_ok:
        print(f"    {'USB / adb':<18} {phone_url}   <- pakai ini")
    for name, ip, url in urls:
        label = (name or "LAN")[:18]
        mark = "   <- USB tethering" if looks_usb(ip, name) else ""
        print(f"    {label:<18} {url}{mark}")
    print("  " + "-" * 64)
    print(f"  Preview PC    {view_url}")
    print(f"  OBS           {view_url}?clean=1")
    print("  " + "-" * 64)
    print("  1. Buka URL HP di Chrome")
    if usb_ok:
        print("  2. Mode USB: tidak ada peringatan sertifikat")
    else:
        print("  2. Tap Lanjutan > Lanjutkan (sertifikat lokal)")
    print("  3. Izinkan kamera, tap Mulai kamera")
    print()
    print("  URL HP dikopi ke clipboard. Ctrl+C untuk stop.")
    print()

    copy_to_clipboard(phone_url)
    if not args.no_open:
        threading.Timer(1.0, webbrowser.open, [view_url]).start()

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n  berhenti", flush=True)
    finally:
        httpd.shutdown()
        httpsd.shutdown()


if __name__ == "__main__":
    main()
