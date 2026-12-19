#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RGB OpenVPN Tester & Ranker (Windows Desktop App)
-------------------------------------------------
Tests multiple .ovpn config files sequentially using your custom openvpn.exe path,
measuring Ping, Jitter, Download, Upload, Connection Stability, and Geo-IP.
"""

from __future__ import annotations

import csv
import ctypes
import math
import os
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from PyQt6.QtCore import (
    QObject,
    QRectF,
    Qt,
    QThread,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

# ---------------------------------------------------------------------------
# Constants & Defaults
# ---------------------------------------------------------------------------

APP_NAME = "OpenVPN RGB Tester"
APP_VERSION = "1.0.0"

DEFAULT_OPENVPN_PATHS = [
    r"C:\Program Files\OpenVPN\bin\openvpn.exe",
    r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe",
]

PING_TARGETS: List[Tuple[str, int]] = [
    ("1.1.1.1", 443),
    ("8.8.8.8", 443),
    ("9.9.9.9", 443),
]

DOWNLOAD_URLS = [
    "https://speed.cloudflare.com/__down?bytes=50000000",
    "https://speed.cloudflare.com/__down?bytes=25000000",
    "https://proof.ovh.net/files/100Mb.dat",
    "https://proof.ovh.net/files/10Mb.dat",
]

DOWNLOAD_THREADS = 4
UPLOAD_THREADS = 4

UPLOAD_URLS = [
    "https://speed.cloudflare.com/__up",
]

IP_ENDPOINTS = [
    ("https://ipwho.is/", lambda d: (d.get("ip", ""), d.get("country", ""), d.get("city", "")) if d.get("success", True) else ("", "", "")),
    ("https://ipinfo.io/json", lambda d: (d.get("ip", ""), d.get("country", ""), d.get("city", ""))),
    ("http://ip-api.com/json/?fields=status,country,city,query", lambda d: (d.get("query", ""), d.get("country", ""), d.get("city", "")) if d.get("status", "success") == "success" else ("", "", "")),
    ("https://api.ip.sb/geoip", lambda d: (d.get("ip", ""), d.get("country", ""), d.get("city", ""))),
    ("https://ifconfig.co/json", lambda d: (d.get("ip", ""), d.get("country", ""), d.get("city", ""))),
]

PLAIN_IP_ENDPOINTS = [
    "https://api.ipify.org",
    "https://icanhazip.com",
    "https://checkip.amazonaws.com",
    "https://1.1.1.1/cdn-cgi/trace",
]

TEST_MODES = {
    "easy": {"label": "آسان", "sub": "سریع • ۵ ثانیه", "duration": 5},
    "medium": {"label": "متوسط", "sub": "متعادل • ۱۰ ثانیه", "duration": 10},
    "accurate": {"label": "دقیق", "sub": "کامل • ۲۰ ثانیه", "duration": 20},
}

CONNECT_TIMEOUT_SEC = 30
COOLDOWN_SEC = 3.0


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_admin() -> bool:
    if not is_windows():
        return os.geteuid() == 0 if hasattr(os, "geteuid") else True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def detect_default_openvpn_path() -> str:
    for p in DEFAULT_OPENVPN_PATHS:
        if Path(p).exists():
            return p
    return DEFAULT_OPENVPN_PATHS[0]


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class TestResult:
    file_path: str
    file_name: str
    status: str = "ناموفق"
    success: bool = False
    ping_ms: Optional[float] = None
    jitter_ms: Optional[float] = None
    download_mbps: Optional[float] = None
    upload_mbps: Optional[float] = None
    stability_pct: float = 0.0
    score: float = 0.0
    ip: str = ""
    country: str = ""
    city: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Scoring & Network Testing Helpers
# ---------------------------------------------------------------------------

def compute_quality_score(
    ping_ms: Optional[float],
    jitter_ms: Optional[float],
    download_mbps: Optional[float],
    upload_mbps: Optional[float],
    stability_pct: float,
) -> float:
    """Compute a 0..100 composite score tailored to VPN quality."""
    # Ping component (lower is better; <=20ms -> 100, >=350ms -> 0)
    if ping_ms is not None and ping_ms >= 0:
        ping_score = max(0.0, min(100.0, 100.0 - (ping_ms - 20.0) * (100.0 / 330.0)))
    else:
        ping_score = 0.0

    # Jitter component (lower is better; <=2ms -> 100, >=60ms -> 0)
    if jitter_ms is not None and jitter_ms >= 0:
        jitter_score = max(0.0, min(100.0, 100.0 - (jitter_ms - 2.0) * (100.0 / 58.0)))
    else:
        jitter_score = 0.0

    # Download component (log-like curve; 100 Mbps+ -> 100)
    dl = max(0.0, download_mbps or 0.0)
    dl_score = max(0.0, min(100.0, (dl / 100.0) ** 0.55 * 100.0))

    # Upload component (50 Mbps+ -> 100)
    ul = max(0.0, upload_mbps or 0.0)
    ul_score = max(0.0, min(100.0, (ul / 50.0) ** 0.55 * 100.0))

    stab_score = max(0.0, min(100.0, stability_pct))

    total = (
        0.28 * ping_score
        + 0.17 * jitter_score
        + 0.25 * dl_score
        + 0.12 * ul_score
        + 0.18 * stab_score
    )
    return round(total, 1)


def tcp_ping_once(host: str, port: int, timeout: float = 1.5) -> Optional[float]:
    start = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return elapsed_ms
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


def fetch_ip_info(timeout: float = 3.5, retries: int = 1, max_total_sec: float = 8.0) -> Tuple[str, str, str]:
    """Query public IP & location with a strict total time budget so it never hangs."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json,text/plain,*/*",
        "Cache-Control": "no-cache",
    }
    session = requests.Session()
    session.trust_env = False
    hard_deadline = time.monotonic() + max(2.0, max_total_sec)

    for attempt in range(max(1, retries)):
        if time.monotonic() >= hard_deadline:
            break

        # Pass 1: Geo-IP JSON services
        for url, parser in IP_ENDPOINTS:
            rem = hard_deadline - time.monotonic()
            if rem <= 0.5:
                break
            req_timeout = (min(2.5, rem), min(timeout, rem))
            try:
                resp = session.get(url, timeout=req_timeout, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    ip, country, city = parser(data)
                    if ip:
                        return str(ip).strip(), str(country or "").strip(), str(city or "").strip()
            except Exception:
                continue

        # Pass 2: Plain-text IP endpoints (including 1.1.1.1 trace which needs no DNS!)
        for url in PLAIN_IP_ENDPOINTS:
            rem = hard_deadline - time.monotonic()
            if rem <= 0.5:
                break
            req_timeout = (min(2.0, rem), min(3.0, rem))
            try:
                resp = session.get(url, timeout=req_timeout, headers=headers)
                if resp.status_code == 200:
                    body = resp.text.strip()
                    if "cdn-cgi/trace" in url:
                        ip_val, loc_val = "", ""
                        for line in body.splitlines():
                            if line.startswith("ip="):
                                ip_val = line[3:].strip()
                            elif line.startswith("loc="):
                                loc_val = line[4:].strip()
                        if ip_val:
                            return ip_val, loc_val, ""
                    elif body and len(body) <= 45 and " " not in body:
                        return body, "", ""
            except Exception:
                continue

        if attempt + 1 < retries and (hard_deadline - time.monotonic()) > 2.0:
            time.sleep(1.0)

    return "", "", ""

def run_ping_jitter_phase(
    duration_sec: float,
    stop_event: threading.Event,
    proc: Optional[subprocess.Popen],
) -> Tuple[Optional[float], Optional[float], float, bool]:
    """
    Collect TCP latency samples over duration_sec.
    Returns (avg_ping_ms, jitter_ms, success_rate_pct, dropped_tunnel).
    """
    samples: List[float] = []
    attempts = 0
    dropped = False
    deadline = time.monotonic() + max(1.0, duration_sec)
    target_idx = 0

    while time.monotonic() < deadline:
        if stop_event.is_set():
            break
        if proc is not None and proc.poll() is not None:
            dropped = True
            break

        host, port = PING_TARGETS[target_idx % len(PING_TARGETS)]
        target_idx += 1
        attempts += 1

        remaining = max(0.3, min(1.5, deadline - time.monotonic()))
        rtt = tcp_ping_once(host, port, timeout=remaining)
        if rtt is not None:
            samples.append(rtt)

        sleep_time = min(0.25, max(0.0, deadline - time.monotonic()))
        if sleep_time > 0:
            stop_event.wait(sleep_time)

    if not attempts:
        return None, None, 0.0, dropped

    success_rate = (len(samples) / attempts) * 100.0
    if not samples:
        return None, None, success_rate, dropped

    avg_ping = statistics.mean(samples)
    if len(samples) >= 2:
        diffs = [abs(samples[i] - samples[i - 1]) for i in range(1, len(samples))]
        jitter = statistics.mean(diffs)
    else:
        jitter = 0.0

    return round(avg_ping, 1), round(jitter, 1), round(success_rate, 1), dropped


def _compute_trimmed_mbps(byte_samples: List[Tuple[float, int]]) -> Optional[float]:
    """
    Given cumulative (elapsed_sec, total_bytes) samples sampled regularly,
    discard the initial TCP slow-start ramp-up and return a realistic Mbps
    matching Speedtest-style steady-state throughput.
    """
    if len(byte_samples) < 2:
        return None

    # Compute interval rates (Mbps)
    rates: List[float] = []
    for i in range(1, len(byte_samples)):
        t0, b0 = byte_samples[i - 1]
        t1, b1 = byte_samples[i]
        dt = t1 - t0
        db = b1 - b0
        if dt >= 0.05 and db >= 0:
            rates.append((db * 8.0) / (dt * 1_000_000.0))

    if not rates:
        t0, b0 = byte_samples[0]
        t1, b1 = byte_samples[-1]
        if t1 > t0 and b1 > b0:
            return round(((b1 - b0) * 8.0) / ((t1 - t0) * 1_000_000.0), 2)
        return None

    # Drop the first ~25% of intervals (TCP slow-start ramp-up) when we have enough samples
    if len(rates) >= 5:
        cut = max(1, len(rates) // 4)
        steady = rates[cut:]
    else:
        steady = rates

    # Sort and compute upper-trimmed mean (closer to real Speedtest.net peak sustained speed)
    steady_sorted = sorted(steady)
    if len(steady_sorted) >= 6:
        # Discard bottom 20% and top 10%
        lo = len(steady_sorted) // 5
        hi = len(steady_sorted) - max(1, len(steady_sorted) // 10)
        core = steady_sorted[lo:hi]
    else:
        core = steady_sorted

    if not core:
        core = steady_sorted
    return round(statistics.mean(core), 2)


def run_download_phase(
    duration_sec: float,
    stop_event: threading.Event,
    proc: Optional[subprocess.Popen],
) -> Tuple[Optional[float], bool]:
    """
    Multi-stream download test (4 parallel connections) with non-blocking shutdown
    so a stalled socket can NEVER freeze the app.
    """
    deadline = time.monotonic() + max(1.5, duration_sec)
    hard_exit = deadline + 1.5
    lock = threading.Lock()
    state = {"bytes": 0, "dropped": False, "first_byte_t": None}

    def worker(worker_id: int) -> None:
        session = requests.Session()
        session.trust_env = False
        url_idx = worker_id % 2
        while time.monotonic() < deadline and not stop_event.is_set():
            if proc is not None and proc.poll() is not None:
                with lock:
                    state["dropped"] = True
                break
            url = DOWNLOAD_URLS[url_idx % len(DOWNLOAD_URLS)]
            url_idx += 1
            try:
                rem = max(0.8, deadline - time.monotonic())
                with session.get(
                    url,
                    stream=True,
                    timeout=(min(3.0, rem + 0.5), min(3.5, rem + 0.5)),
                    headers={
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                        "User-Agent": "Mozilla/5.0",
                    },
                ) as resp:
                    if resp.status_code != 200:
                        continue
                    for chunk in resp.iter_content(chunk_size=131072):
                        if stop_event.is_set() or time.monotonic() >= deadline:
                            break
                        if proc is not None and proc.poll() is not None:
                            with lock:
                                state["dropped"] = True
                            break
                        if chunk:
                            now = time.monotonic()
                            with lock:
                                if state["first_byte_t"] is None:
                                    state["first_byte_t"] = now
                                state["bytes"] += len(chunk)
            except Exception:
                if url_idx >= worker_id + len(DOWNLOAD_URLS) * 2:
                    break
                continue

    samples: List[Tuple[float, int]] = []
    ex = ThreadPoolExecutor(max_workers=DOWNLOAD_THREADS)
    try:
        futures = [ex.submit(worker, i) for i in range(DOWNLOAD_THREADS)]
        while time.monotonic() < deadline and not stop_event.is_set():
            stop_event.wait(0.2)
            with lock:
                t0 = state["first_byte_t"]
                b = state["bytes"]
                dropped = state["dropped"]
            if dropped:
                break
            if t0 is not None:
                samples.append((time.monotonic() - t0, b))
        for f in futures:
            rem = max(0.05, hard_exit - time.monotonic())
            if rem <= 0.1:
                break
            try:
                f.result(timeout=rem)
            except Exception:
                pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    with lock:
        t0 = state["first_byte_t"]
        total_bytes = state["bytes"]
        dropped = state["dropped"]

    if t0 is not None and total_bytes > 0:
        final_t = time.monotonic() - t0
        if not samples or final_t > samples[-1][0] + 0.02:
            samples.append((final_t, total_bytes))

    if total_bytes <= 0 or t0 is None:
        return None, dropped

    mbps = _compute_trimmed_mbps(samples)
    if mbps is None:
        elapsed = max(0.05, time.monotonic() - t0)
        mbps = round((total_bytes * 8.0) / (elapsed * 1_000_000.0), 2)
    return mbps, dropped


def run_upload_phase(
    duration_sec: float,
    stop_event: threading.Event,
    proc: Optional[subprocess.Popen],
) -> Tuple[Optional[float], bool]:
    """
    Multi-stream upload test (4 parallel connections) using fixed Content-Length
    payloads (no chunked-encoding stall) and non-blocking shutdown.
    """
    deadline = time.monotonic() + max(1.5, duration_sec)
    hard_exit = deadline + 1.5
    lock = threading.Lock()
    state = {"bytes": 0, "dropped": False, "first_byte_t": None}

    payload_size = 512 * 1024  # 512 KB per parallel POST (4 concurrent = 2 MB in flight)
    payload = os.urandom(payload_size)

    def worker(worker_id: int) -> None:
        session = requests.Session()
        session.trust_env = False
        url = UPLOAD_URLS[0]
        consecutive_errors = 0

        while time.monotonic() < deadline and not stop_event.is_set():
            if proc is not None and proc.poll() is not None:
                with lock:
                    state["dropped"] = True
                break
            try:
                rem = max(0.8, deadline - time.monotonic())
                start_req = time.monotonic()
                resp = session.post(
                    url,
                    data=payload,
                    timeout=(min(3.0, rem + 0.5), min(4.0, rem + 1.0)),
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(payload_size),
                        "Connection": "keep-alive",
                        "User-Agent": "Mozilla/5.0",
                    },
                )
                if 200 <= resp.status_code < 400:
                    with lock:
                        if state["first_byte_t"] is None:
                            state["first_byte_t"] = start_req
                        state["bytes"] += payload_size
                    consecutive_errors = 0
                else:
                    consecutive_errors += 1
                    if consecutive_errors >= 2:
                        break
            except Exception:
                consecutive_errors += 1
                if consecutive_errors >= 2:
                    break

    samples: List[Tuple[float, int]] = []
    ex = ThreadPoolExecutor(max_workers=UPLOAD_THREADS)
    try:
        futures = [ex.submit(worker, i) for i in range(UPLOAD_THREADS)]
        while time.monotonic() < deadline and not stop_event.is_set():
            stop_event.wait(0.2)
            with lock:
                t0 = state["first_byte_t"]
                b = state["bytes"]
                dropped = state["dropped"]
            if dropped:
                break
            if t0 is not None:
                samples.append((time.monotonic() - t0, b))
        for f in futures:
            rem = max(0.05, hard_exit - time.monotonic())
            if rem <= 0.1:
                break
            try:
                f.result(timeout=rem)
            except Exception:
                pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    with lock:
        t0 = state["first_byte_t"]
        total_bytes = state["bytes"]
        dropped = state["dropped"]

    if t0 is not None and total_bytes > 0:
        final_t = time.monotonic() - t0
        if not samples or final_t > samples[-1][0] + 0.02:
            samples.append((final_t, total_bytes))

    if total_bytes <= 0 or t0 is None:
        return None, dropped

    mbps = _compute_trimmed_mbps(samples)
    if mbps is None:
        elapsed = max(0.05, time.monotonic() - t0)
        mbps = round((total_bytes * 8.0) / (elapsed * 1_000_000.0), 2)
    return mbps, dropped

def extract_openvpn_error(log_path: Path) -> str:
    """Read the OpenVPN log and return a clear human-readable reason if it failed."""
    if not log_path.exists():
        return "فایل لاگ OpenVPN ایجاد نشد (مسیر exe یا دسترسی Admin را بررسی کنید)"
    try:
        content = log_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    if not content.strip():
        return "OpenVPN بدون خروجی بسته شد"

    low = content.lower()
    if "auth_failed" in low:
        return "خطای نام کاربری یا رمز عبور (AUTH_FAILED)"
    if "all tap-windows adapters" in low or "currently in use" in low or "adapter is busy" in low:
        return "آداپتور OpenVPN مشغول است (اتصال قبلی یا OpenVPN GUI را ببندید)"
    if "cannot open tun/tap" in low or "wintun" in low and "error" in low:
        return "خطا در باز کردن آداپتور TUN/TAP (نیاز به Run as Admin یا درایور)"
    if "options error" in low:
        for line in reversed(content.splitlines()):
            if "options error" in line.lower():
                return f"خطای تنظیمات فایل ovpn: {line.strip()[:120]}"
    if "tls error" in low or "tls handshake failed" in low:
        return "خطای TLS / عدم پاسخ سرور VPN"
    if "connection reset" in low or "connection refused" in low:
        return "اتصال توسط سرور رد یا قطع شد"
    if "network unreachable" in low or "unreachable" in low:
        return "عدم دسترسی شبکه به سرور VPN"
    if "exiting due to fatal error" in low or "error" in low:
        for line in reversed(content.splitlines()):
            if "error" in line.lower() or "fatal" in line.lower() or "exiting" in line.lower():
                return f"خطای OpenVPN: {line.strip()[:130]}"

    tail = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if tail:
        return f"Timeout اتصال (آخرین خط لاگ: {tail[-1][:110]})"
    return "Timeout یا بسته شدن غیرمنتظره OpenVPN"


def terminate_process(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Background Worker Thread
# ---------------------------------------------------------------------------

class TesterWorker(QObject):
    log_signal = pyqtSignal(str)
    status_signal = pyqtSignal(str)
    progress_signal = pyqtSignal(int, int, str)  # current_index, total, phase_text
    result_signal = pyqtSignal(object)  # TestResult
    finished_signal = pyqtSignal(bool)  # stopped_by_user

    def __init__(
        self,
        openvpn_exe: str,
        ovpn_files: List[str],
        duration_sec: int,
        creds_file: str = "",
        username: str = "",
        password: str = "",
    ) -> None:
        super().__init__()
        self.openvpn_exe = openvpn_exe.strip()
        self.ovpn_files = list(ovpn_files)
        self.duration_sec = max(3, int(duration_sec))
        self.creds_file = creds_file.strip()
        self.username = username
        self.password = password
        self._temp_creds_path: Optional[Path] = None
        self._stop_event = threading.Event()
        self._current_proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()

    def request_stop(self) -> None:
        self._stop_event.set()
        with self._proc_lock:
            terminate_process(self._current_proc)

    def _set_proc(self, proc: Optional[subprocess.Popen]) -> None:
        with self._proc_lock:
            self._current_proc = proc

    def _create_temp_creds(self) -> Optional[Path]:
        if not (self.username and self.password):
            return None
        try:
            temp_path = Path(tempfile.gettempdir()) / f"ovpn_rgb_auth_{os.getpid()}_{int(time.time())}.txt"
            temp_path.write_text(f"{self.username}\n{self.password}\n", encoding="utf-8")
            try:
                os.chmod(temp_path, 0o600)
            except Exception:
                pass
            return temp_path
        except Exception as exc:
            self.log_signal.emit(f"خطا در ایجاد فایل موقت یوزر/پسورد: {exc}")
            return None

    def _cleanup_temp_creds(self) -> None:
        if self._temp_creds_path is not None:
            try:
                if self._temp_creds_path.exists():
                    self._temp_creds_path.unlink()
            except Exception:
                pass
            self._temp_creds_path = None

    def run(self) -> None:
        total = len(self.ovpn_files)
        stopped = False
        self._temp_creds_path = self._create_temp_creds()
        if self._temp_creds_path is not None:
            self.log_signal.emit("یوزر و پسورد واردشده برای همه فایل‌ها اعمال می‌شود.")

        try:
            # Capture baseline IP once before looping
            baseline_ip, _, _ = fetch_ip_info(timeout=2.5, retries=1, max_total_sec=4.0)
            if baseline_ip:
                self.log_signal.emit(f"IP فعلی پیش از تست: {baseline_ip}")

            for idx, file_path in enumerate(self.ovpn_files, start=1):
                if self._stop_event.is_set():
                    stopped = True
                    break

                file_name = Path(file_path).name
                self.progress_signal.emit(idx - 1, total, f"در حال اتصال: {file_name}")
                self.status_signal.emit(f"[{idx}/{total}] اتصال به {file_name} ...")
                self.log_signal.emit(f"━━━ [{idx}/{total}] شروع تست: {file_name} ━━━")

                result = self._test_single_file(file_path, file_name, baseline_ip)
                if self._stop_event.is_set():
                    stopped = True
                    break

                self.result_signal.emit(result)
                self.progress_signal.emit(idx, total, f"تکمیل شد: {file_name}")

                if idx < total and not self._stop_event.is_set():
                    self.status_signal.emit("استراحت کوتاه پیش از فایل بعدی...")
                    self._stop_event.wait(COOLDOWN_SEC)
        finally:
            self._set_proc(None)
            self._cleanup_temp_creds()
            self.finished_signal.emit(stopped)

    def _test_single_file(
        self,
        file_path: str,
        file_name: str,
        baseline_ip: str,
    ) -> TestResult:
        res = TestResult(file_path=file_path, file_name=file_name)
        safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(file_path).stem)
        log_path = Path(tempfile.gettempdir()) / f"ovpn_rgb_{safe_stem}_{os.getpid()}.log"
        if log_path.exists():
            try:
                log_path.unlink()
            except Exception:
                pass

        # Resolve credentials file: UI username/password > explicit creds.txt > creds.txt beside .ovpn
        creds = ""
        if self._temp_creds_path is not None and self._temp_creds_path.exists():
            creds = str(self._temp_creds_path)
        elif self.creds_file:
            creds = self.creds_file
        else:
            candidate = Path(file_path).parent / "creds.txt"
            if candidate.exists():
                creds = str(candidate)

        cmd = [
            self.openvpn_exe,
            "--config",
            file_path,
            "--log",
            str(log_path),
        ]
        if creds and Path(creds).exists():
            cmd.extend(["--auth-user-pass", creds])

        creationflags = 0
        if is_windows():
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            self._set_proc(proc)

            # 1) Wait for OpenVPN tunnel initialization
            connected = False
            start_wait = time.monotonic()
            while (time.monotonic() - start_wait) < CONNECT_TIMEOUT_SEC:
                if self._stop_event.is_set():
                    res.status = "متوقف شد"
                    return res

                if proc.poll() is not None:
                    res.error = extract_openvpn_error(log_path)
                    break

                if log_path.exists():
                    try:
                        txt = log_path.read_text(encoding="utf-8", errors="ignore")
                        if "Initialization Sequence Completed" in txt:
                            connected = True
                            break
                        if "AUTH_FAILED" in txt:
                            res.error = "خطای نام کاربری / رمز عبور (AUTH_FAILED)"
                            break
                    except Exception:
                        pass

                elapsed_wait = time.monotonic() - start_wait
                if elapsed_wait > 9 and baseline_ip:
                    now_ip, _, _ = fetch_ip_info(timeout=2.0, retries=1, max_total_sec=3.0)
                    if now_ip and now_ip != baseline_ip:
                        connected = True
                        break

                self._stop_event.wait(0.8)

            if not connected:
                res.status = "خطای اتصال"
                if not res.error:
                    res.error = extract_openvpn_error(log_path)
                self.log_signal.emit(f"  ✖ {file_name}: {res.error}")
                return res

            # Route & DNS stabilization on Windows Wintun/TAP adapter
            self._stop_event.wait(2.5)
            if self._stop_event.is_set():
                return res

            # 2) IP & Geo-location (with retry for slower VPN tunnels)
            ip, country, city = fetch_ip_info(timeout=3.5, retries=2, max_total_sec=8.5)
            res.ip = ip
            res.country = country
            res.city = city
            if ip:
                loc = " / ".join(x for x in (country, city) if x)
                self.log_signal.emit(f"  ✔ متصل شد • IP: {ip}" + (f" ({loc})" if loc else ""))
            else:
                self.log_signal.emit("  ✔ متصل شد (دریافت لوکیشن IP انجام نشد)")

            # Allocate total duration across Ping/Jitter, Download, Upload
            dur = float(self.duration_sec)
            ping_dur = max(1.5, dur * 0.25)
            dl_dur = max(2.8, dur * 0.43)
            ul_dur = max(2.4, dur * 0.32)

            # 3) Ping & Jitter
            self.status_signal.emit(f"تست پینگ و جیتر: {file_name} ...")
            ping_ms, jitter_ms, ping_ok_pct, drop1 = run_ping_jitter_phase(
                ping_dur, self._stop_event, proc
            )
            if self._stop_event.is_set():
                return res

            # 4) Download
            self.status_signal.emit(f"تست دانلود: {file_name} ...")
            self.log_signal.emit("  • شروع تست دانلود...")
            dl_mbps, drop2 = run_download_phase(dl_dur, self._stop_event, proc)
            if self._stop_event.is_set():
                return res

            # 5) Upload
            self.status_signal.emit(f"تست آپلود: {file_name} ...")
            self.log_signal.emit("  • شروع تست آپلود...")
            ul_mbps, drop3 = run_upload_phase(ul_dur, self._stop_event, proc)
            if self._stop_event.is_set():
                return res

            dropped = drop1 or drop2 or drop3

            # Compute Stability %
            stability = ping_ok_pct
            if jitter_ms is not None and ping_ms and ping_ms > 0:
                jitter_ratio = jitter_ms / ping_ms
                penalty = min(35.0, jitter_ratio * 40.0)
                stability -= penalty
            if dl_mbps is None:
                stability -= 12.0
            if ul_mbps is None:
                stability -= 8.0
            if dropped:
                stability = min(stability, 30.0)
            stability = round(max(0.0, min(100.0, stability)), 1)

            res.ping_ms = ping_ms
            res.jitter_ms = jitter_ms
            res.download_mbps = dl_mbps
            res.upload_mbps = ul_mbps
            res.stability_pct = stability
            res.success = not dropped and (ping_ms is not None or dl_mbps is not None)
            res.status = "موفق" if res.success else ("قطع اتصال" if dropped else "ضعیف/ناپایدار")
            res.score = compute_quality_score(
                ping_ms, jitter_ms, dl_mbps, ul_mbps, stability
            )

            self.log_signal.emit(
                f"  ★ امتیاز: {res.score} | Ping: {ping_ms} ms | Jitter: {jitter_ms} ms | "
                f"DL: {dl_mbps} Mbps | UL: {ul_mbps} Mbps | Stability: {stability}%"
            )
            return res

        except FileNotFoundError:
            res.status = "یافت نشد"
            res.error = f"فایل openvpn.exe در مسیر مشخص‌شده یافت نشد."
            self.log_signal.emit(f"  ✖ {res.error}")
            return res
        except Exception as exc:
            res.status = "خطا"
            res.error = str(exc)
            self.log_signal.emit(f"  ✖ خطا در {file_name}: {exc}")
            return res
        finally:
            terminate_process(proc)
            self._set_proc(None)
            try:
                if log_path.exists():
                    log_path.unlink()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Custom Gaming RGB UI Widgets
# ---------------------------------------------------------------------------

class RGBStrip(QWidget):
    """Thin animated RGB gradient bar across the top of the app."""

    def __init__(self, height: int = 4, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self._phase = 0.0

    def advance(self, step: float = 0.015) -> None:
        self._phase = (self._phase + step) % 1.0
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        grad = QLinearGradient(0, 0, w, 0)
        colors = [
            QColor("#00F0FF"),  # Cyber Cyan
            QColor("#7C3AED"),  # Electric Violet
            QColor("#FF2D95"),  # Neon Magenta
            QColor("#00FF9C"),  # Gaming Emerald
            QColor("#00F0FF"),
        ]
        n = len(colors) - 1
        for i in range(n + 1):
            pos = ((i / n) + self._phase) % 1.0
            grad.setColorAt(pos, colors[i])
        painter.fillRect(QRectF(0, 0, w, h), QBrush(grad))


class DropZoneFrame(QFrame):
    """Modern Drag & Drop target for .ovpn files and folders."""

    files_dropped = pyqtSignal(list)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._hovered = False
        self.setObjectName("DropZone")
        self.setProperty("hovered", False)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._hovered = True
            self.setProperty("hovered", True)
            self.style().unpolish(self)
            self.style().polish(self)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._hovered = False
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event: QDropEvent) -> None:
        self._hovered = False
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)

        collected: List[str] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if not local:
                continue
            p = Path(local)
            if p.is_file() and p.suffix.lower() == ".ovpn":
                collected.append(str(p))
            elif p.is_dir():
                for child in sorted(p.rglob("*.ovpn")):
                    collected.append(str(child))

        if collected:
            self.files_dropped.emit(collected)
        event.acceptProposedAction()


class SortableNumericItem(QTableWidgetItem):
    """Table item that sorts by its numeric UserRole value rather than text."""

    def __init__(self, text: str, sort_value: float) -> None:
        super().__init__(text)
        self.setData(Qt.ItemDataRole.UserRole, float(sort_value))

    def __lt__(self, other: QTableWidgetItem) -> bool:
        v1 = self.data(Qt.ItemDataRole.UserRole)
        v2 = other.data(Qt.ItemDataRole.UserRole)
        if v1 is not None and v2 is not None:
            return float(v1) < float(v2)
        return super().__lt__(other)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

DARK_RGB_STYLESHEET = """
QWidget {
    background-color: #090B12;
    color: #E8ECF8;
    font-family: "Segoe UI", "Vazirmatn", "Tahoma", sans-serif;
    font-size: 13px;
}

QFrame#Card {
    background-color: #111420;
    border: 1px solid #22273B;
    border-radius: 14px;
}

QFrame#DropZone {
    background-color: #0E111C;
    border: 2px dashed #2E3554;
    border-radius: 14px;
}

QFrame#DropZone[hovered="true"] {
    background-color: #121B2E;
    border: 2px dashed #00F0FF;
}

QLabel#AppTitle {
    font-size: 20px;
    font-weight: 800;
    color: #FFFFFF;
}

QLabel#AppSubtitle {
    font-size: 12px;
    color: #8B95B5;
}

QLabel#SectionLabel {
    font-size: 12px;
    font-weight: 700;
    color: #00F0FF;
}

QLabel#Muted {
    color: #8B95B5;
    font-size: 12px;
}

QLabel#BadgeAdminOk {
    background-color: #0D2920;
    color: #00FF9C;
    border: 1px solid #00B873;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}

QLabel#BadgeAdminWarn {
    background-color: #2E1919;
    color: #FF6B8A;
    border: 1px solid #E11D48;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}

QLineEdit {
    background-color: #0A0D16;
    border: 1px solid #272E47;
    border-radius: 9px;
    padding: 8px 12px;
    color: #F0F4FF;
    selection-background-color: #7C3AED;
}

QLineEdit:focus {
    border: 1px solid #00F0FF;
}

QPushButton {
    background-color: #191E30;
    border: 1px solid #2C3450;
    border-radius: 9px;
    padding: 8px 14px;
    color: #EAEFFF;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #222840;
    border-color: #00F0FF;
}

QPushButton:disabled {
    background-color: #111420;
    border-color: #1D2234;
    color: #555E7A;
}

QPushButton#ModeCard {
    background-color: #0F1320;
    border: 1px solid #262D48;
    border-radius: 12px;
    padding: 12px 16px;
    text-align: center;
    font-size: 13px;
    font-weight: 700;
    color: #B4BDD8;
}

QPushButton#ModeCard:hover {
    border-color: #7C3AED;
    color: #FFFFFF;
}

QPushButton#ModeCard:checked {
    background-color: #171530;
    border: 2px solid #00F0FF;
    color: #FFFFFF;
}

QPushButton#FilterPill {
    background-color: #121625;
    border: 1px solid #252B44;
    border-radius: 14px;
    padding: 5px 12px;
    font-size: 11.5px;
    font-weight: 600;
    color: #9AA5C4;
}

QPushButton#FilterPill:hover {
    border-color: #A855F7;
    color: #FFFFFF;
}

QPushButton#FilterPill:checked {
    background-color: #1E173B;
    border: 1px solid #FF2D95;
    color: #FFFFFF;
}

QPushButton#BtnStart {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #00C2FF, stop:0.5 #7C3AED, stop:1 #FF2D95);
    border: none;
    border-radius: 10px;
    padding: 10px 24px;
    color: #FFFFFF;
    font-size: 13.5px;
    font-weight: 800;
}

QPushButton#BtnStart:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #00E5FF, stop:0.5 #9333EA, stop:1 #FF4DA6);
}

QPushButton#BtnStart:disabled {
    background: #1D2234;
    color: #5C6582;
}

QPushButton#BtnStop {
    background-color: #2B121D;
    border: 1px solid #E11D48;
    border-radius: 10px;
    padding: 10px 20px;
    color: #FF6B8A;
    font-weight: 700;
}

QPushButton#BtnStop:hover {
    background-color: #3D1628;
    border-color: #FF2D95;
    color: #FFFFFF;
}

QPushButton#BtnStop:disabled {
    background-color: #121520;
    border-color: #212638;
    color: #4D5670;
}

QPushButton#BtnReset {
    background-color: #151926;
    border: 1px solid #2E3654;
    border-radius: 10px;
    padding: 10px 18px;
    color: #B4BDD8;
    font-weight: 600;
}

QPushButton#BtnReset:hover {
    border-color: #00FF9C;
    color: #00FF9C;
}

QProgressBar {
    background-color: #0B0E18;
    border: 1px solid #232940;
    border-radius: 7px;
    height: 12px;
    text-align: center;
    color: #FFFFFF;
    font-size: 10px;
}

QProgressBar::chunk {
    border-radius: 6px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #00F0FF, stop:0.5 #A855F7, stop:1 #00FF9C);
}

QTableWidget {
    background-color: #0D101B;
    alternate-background-color: #111524;
    border: 1px solid #22273B;
    border-radius: 12px;
    gridline-color: #1B2033;
    color: #E8ECF8;
    selection-background-color: #1F2745;
    selection-color: #FFFFFF;
}

QHeaderView::section {
    background-color: #14192A;
    color: #9AA5C4;
    border: none;
    border-bottom: 1px solid #2A314D;
    padding: 8px 6px;
    font-size: 11.5px;
    font-weight: 700;
}

QPlainTextEdit#LogBox {
    background-color: #080A11;
    border: 1px solid #1E2438;
    border-radius: 10px;
    color: #9AD8FF;
    font-family: "Consolas", "Cascadia Code", monospace;
    font-size: 11.5px;
    padding: 6px;
}
"""


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1120, 790)
        self.setMinimumSize(920, 680)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        self.ovpn_files: List[str] = []
        self.results: List[TestResult] = []
        self.selected_mode: str = "medium"
        self.active_sort_key: str = "score"
        self.only_success_filter: bool = False

        self.worker_thread: Optional[QThread] = None
        self.worker: Optional[TesterWorker] = None

        self._build_ui()
        self._init_rgb_timer()

    def _init_rgb_timer(self) -> None:
        self._rgb_timer = QTimer(self)
        self._rgb_timer.timeout.connect(lambda: self.rgb_strip.advance(0.012))
        self._rgb_timer.start(45)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Animated RGB Top Strip
        self.rgb_strip = RGBStrip(height=4)
        root.addWidget(self.rgb_strip)

        body = QVBoxLayout()
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(12)
        root.addLayout(body)

        # --- Header ---
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("OPENVPN  //  RGB SPEED & STABILITY TESTER")
        title_lbl.setObjectName("AppTitle")
        sub_lbl = QLabel("تست هوشمند و رتبه‌بندی فایل‌های OpenVPN بر اساس پینگ، جیتر، دانلود، آپلود و پایداری اتصال")
        sub_lbl.setObjectName("AppSubtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        header.addLayout(title_col, 1)

        admin_ok = is_admin()
        self.admin_badge = QLabel("Admin فعال" if admin_ok else "نیاز به Run as Admin")
        self.admin_badge.setObjectName("BadgeAdminOk" if admin_ok else "BadgeAdminWarn")
        header.addWidget(self.admin_badge)

        if not admin_ok and is_windows():
            btn_elevate = QPushButton("اجرا با Admin")
            btn_elevate.clicked.connect(self._relaunch_as_admin)
            header.addWidget(btn_elevate)

        body.addLayout(header)

        # --- Top Config Card (OpenVPN Exe + Optional Creds) ---
        cfg_card = QFrame()
        cfg_card.setObjectName("Card")
        cfg_layout = QGridLayout(cfg_card)
        cfg_layout.setContentsMargins(14, 12, 14, 12)
        cfg_layout.setHorizontalSpacing(10)
        cfg_layout.setVerticalSpacing(8)

        lbl_exe = QLabel("مسیر OpenVPN (openvpn.exe):")
        lbl_exe.setObjectName("SectionLabel")
        self.exe_edit = QLineEdit(detect_default_openvpn_path())
        self.exe_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.exe_edit.setPlaceholderText(r"C:\Program Files\OpenVPN\bin\openvpn.exe")
        btn_exe = QPushButton("انتخاب برنامه")
        btn_exe.clicked.connect(self._browse_openvpn_exe)

        lbl_creds = QLabel("فایل creds.txt (اختیاری):")
        lbl_creds.setObjectName("Muted")
        self.creds_edit = QLineEdit()
        self.creds_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.creds_edit.setPlaceholderText("اگر خالی باشد، creds.txt کنار فایل‌های ovpn خودکار شناسایی می‌شود")
        btn_creds = QPushButton("انتخاب creds")
        btn_creds.clicked.connect(self._browse_creds)

        cfg_layout.addWidget(lbl_exe, 0, 0)
        cfg_layout.addWidget(self.exe_edit, 0, 1)
        cfg_layout.addWidget(btn_exe, 0, 2)

        lbl_auth = QLabel("یوزر و پسورد (برای همه فایل‌ها):")
        lbl_auth.setObjectName("SectionLabel")
        auth_row = QHBoxLayout()
        auth_row.setSpacing(8)
        self.user_edit = QLineEdit()
        self.user_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.user_edit.setPlaceholderText("Username (نام کاربری)")
        self.pass_edit = QLineEdit()
        self.pass_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("Password (رمز عبور)")
        self.btn_toggle_pass = QPushButton("نمایش")
        self.btn_toggle_pass.setCheckable(True)
        self.btn_toggle_pass.setFixedWidth(74)
        self.btn_toggle_pass.clicked.connect(self._toggle_password_visibility)
        auth_row.addWidget(self.user_edit, 1)
        auth_row.addWidget(self.pass_edit, 1)
        auth_row.addWidget(self.btn_toggle_pass)

        cfg_layout.addWidget(lbl_auth, 1, 0)
        cfg_layout.addLayout(auth_row, 1, 1, 1, 2)

        cfg_layout.addWidget(lbl_creds, 2, 0)
        cfg_layout.addWidget(self.creds_edit, 2, 1)
        cfg_layout.addWidget(btn_creds, 2, 2)
        cfg_layout.setColumnStretch(1, 1)

        body.addWidget(cfg_card)

        # --- Middle Row: Drop Zone + 3 Clickable Test Modes ---
        mid_row = QHBoxLayout()
        mid_row.setSpacing(12)

        # Drag & Drop Area
        self.drop_zone = DropZoneFrame()
        self.drop_zone.files_dropped.connect(self._add_files)
        dz_layout = QVBoxLayout(self.drop_zone)
        dz_layout.setContentsMargins(16, 14, 16, 14)
        dz_layout.setSpacing(6)

        dz_title = QLabel("فایل‌های .ovpn یا پوشه را اینجا بکشید و رها کنید (Drag & Drop)")
        dz_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_title.setStyleSheet("font-weight: 700; color: #FFFFFF; font-size: 13px;")

        self.files_count_lbl = QLabel("هیچ فایلی انتخاب نشده است")
        self.files_count_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.files_count_lbl.setObjectName("Muted")

        dz_btns = QHBoxLayout()
        dz_btns.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_btns.setSpacing(8)
        btn_add_files = QPushButton("انتخاب فایل‌های OVPN")
        btn_add_files.clicked.connect(self._browse_ovpn_files)
        btn_add_folder = QPushButton("انتخاب پوشه")
        btn_add_folder.clicked.connect(self._browse_ovpn_folder)
        btn_clear_files = QPushButton("پاک کردن لیست")
        btn_clear_files.clicked.connect(self._clear_file_list)
        dz_btns.addWidget(btn_add_files)
        dz_btns.addWidget(btn_add_folder)
        dz_btns.addWidget(btn_clear_files)

        dz_layout.addWidget(dz_title)
        dz_layout.addWidget(self.files_count_lbl)
        dz_layout.addLayout(dz_btns)
        mid_row.addWidget(self.drop_zone, 3)

        # 3 Clickable Test Modes Card
        mode_card = QFrame()
        mode_card.setObjectName("Card")
        mode_vbox = QVBoxLayout(mode_card)
        mode_vbox.setContentsMargins(14, 12, 14, 12)
        mode_vbox.setSpacing(8)

        mode_title = QLabel("حالت و مدت تست برای هر سرور:")
        mode_title.setObjectName("SectionLabel")
        mode_vbox.addWidget(mode_title)

        modes_row = QHBoxLayout()
        modes_row.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_buttons: Dict[str, QPushButton] = {}

        for key in ("easy", "medium", "accurate"):
            info = TEST_MODES[key]
            btn = QPushButton(f"{info['label']}\n{info['sub']}")
            btn.setObjectName("ModeCard")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            if key == self.selected_mode:
                btn.setChecked(True)
            btn.clicked.connect(lambda checked, k=key: self._set_mode(k))
            self.mode_group.addButton(btn)
            self.mode_buttons[key] = btn
            modes_row.addWidget(btn)

        mode_vbox.addLayout(modes_row, 1)
        mid_row.addWidget(mode_card, 2)

        body.addLayout(mid_row)

        # --- Action Controls & Progress ---
        ctrl_card = QFrame()
        ctrl_card.setObjectName("Card")
        ctrl_layout = QHBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(14, 10, 14, 10)
        ctrl_layout.setSpacing(10)

        self.btn_start = QPushButton("▶  شروع تست")
        self.btn_start.setObjectName("BtnStart")
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.clicked.connect(self._start_tests)

        self.btn_stop = QPushButton("■  توقف")
        self.btn_stop.setObjectName("BtnStop")
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_tests)

        self.btn_reset = QPushButton("↻  ریست از اول")
        self.btn_reset.setObjectName("BtnReset")
        self.btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset.clicked.connect(self._reset_all)

        prog_col = QVBoxLayout()
        prog_col.setSpacing(4)
        self.status_lbl = QLabel("آماده برای شروع تست")
        self.status_lbl.setObjectName("Muted")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        prog_col.addWidget(self.status_lbl)
        prog_col.addWidget(self.progress_bar)

        self.btn_export = QPushButton("خروجی CSV")
        self.btn_export.clicked.connect(self._export_csv)

        ctrl_layout.addWidget(self.btn_start)
        ctrl_layout.addWidget(self.btn_stop)
        ctrl_layout.addWidget(self.btn_reset)
        ctrl_layout.addLayout(prog_col, 1)
        ctrl_layout.addWidget(self.btn_export)

        body.addWidget(ctrl_card)

        # --- Ranking Filters & Search Bar ---
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)

        lbl_sort = QLabel("رتبه‌بندی:")
        lbl_sort.setObjectName("SectionLabel")
        filter_row.addWidget(lbl_sort)

        self.sort_group = QButtonGroup(self)
        self.sort_group.setExclusive(True)
        sort_defs = [
            ("score", "بهترین کیفیت"),
            ("ping", "کمترین Ping"),
            ("jitter", "کمترین Jitter"),
            ("download", "بیشترین Download"),
            ("upload", "بیشترین Upload"),
            ("stability", "بیشترین پایداری"),
        ]
        for key, label in sort_defs:
            pill = QPushButton(label)
            pill.setObjectName("FilterPill")
            pill.setCheckable(True)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            if key == self.active_sort_key:
                pill.setChecked(True)
            pill.clicked.connect(lambda checked, k=key: self._apply_sort(k))
            self.sort_group.addButton(pill)
            filter_row.addWidget(pill)

        filter_row.addSpacing(8)
        self.btn_only_ok = QPushButton("فقط موفق‌ها")
        self.btn_only_ok.setObjectName("FilterPill")
        self.btn_only_ok.setCheckable(True)
        self.btn_only_ok.clicked.connect(self._toggle_only_success)
        filter_row.addWidget(self.btn_only_ok)

        filter_row.addStretch(1)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("جستجو در نام فایل / کشور...")
        self.search_edit.setFixedWidth(210)
        self.search_edit.textChanged.connect(self._refresh_table)
        filter_row.addWidget(self.search_edit)

        body.addLayout(filter_row)

        # --- Results Table ---
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "رتبه",
            "فایل OVPN",
            "وضعیت",
            "امتیاز",
            "Ping (ms)",
            "Jitter (ms)",
            "Download (Mbps)",
            "Upload (Mbps)",
            "پایداری (%)",
            "IP / موقعیت",
        ])
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(False)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in range(2, 9):
            header_view.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)

        body.addWidget(self.table, 3)

        # --- Live Log Box ---
        log_header = QHBoxLayout()
        lbl_log = QLabel("گزارش زنده:")
        lbl_log.setObjectName("Muted")
        log_header.addWidget(lbl_log)
        log_header.addStretch(1)
        body.addLayout(log_header)

        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("LogBox")
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(115)
        self.log_box.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        body.addWidget(self.log_box)

    # ------------------------------------------------------------------
    # UI Slots & Actions
    # ------------------------------------------------------------------

    def _log(self, text: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.log_box.appendPlainText(f"[{ts}] {text}")
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _relaunch_as_admin(self) -> None:
        if not is_windows():
            return
        try:
            script = sys.executable if getattr(sys, "frozen", False) else f'"{sys.executable}" "{os.path.abspath(__file__)}"'
            if getattr(sys, "frozen", False):
                ctypes.windll.shell32.ShellExecuteW(None, "runas", script, "", None, 1)
            else:
                ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{os.path.abspath(__file__)}"', None, 1)
            self.close()
        except Exception as exc:
            QMessageBox.warning(self, "خطا", f"امکان اجرای مجدد با دسترسی Administrator وجود نداشت:\n{exc}")

    def _browse_openvpn_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "انتخاب فایل openvpn.exe",
            str(Path(self.exe_edit.text()).parent) if self.exe_edit.text() else "",
            "Executable Files (*.exe);;All Files (*)",
        )
        if path:
            self.exe_edit.setText(path)

    def _toggle_password_visibility(self, checked: bool) -> None:
        if checked:
            self.pass_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_toggle_pass.setText("مخفی")
        else:
            self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_toggle_pass.setText("نمایش")

    def _browse_creds(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "انتخاب فایل creds.txt",
            "",
            "Text Files (*.txt);;All Files (*)",
        )
        if path:
            self.creds_edit.setText(path)

    def _browse_ovpn_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "انتخاب فایل‌های OpenVPN",
            "",
            "OpenVPN Config (*.ovpn);;All Files (*)",
        )
        if paths:
            self._add_files(paths)

    def _browse_ovpn_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "انتخاب پوشه حاوی فایل‌های .ovpn")
        if folder:
            found = [str(p) for p in sorted(Path(folder).rglob("*.ovpn"))]
            if found:
                self._add_files(found)
            else:
                QMessageBox.information(self, "پیام", "هیچ فایل .ovpn در این پوشه یافت نشد.")

    def _add_files(self, paths: List[str]) -> None:
        existing = set(self.ovpn_files)
        added = 0
        for p in paths:
            norm = str(Path(p).resolve())
            if Path(norm).suffix.lower() == ".ovpn" and norm not in existing:
                self.ovpn_files.append(norm)
                existing.add(norm)
                added += 1
        self._update_files_label()
        if added:
            self._log(f"{added} فایل OVPN اضافه شد (مجموع: {len(self.ovpn_files)}).")

    def _clear_file_list(self) -> None:
        if self.worker_thread is not None and self.worker_thread.isRunning():
            return
        self.ovpn_files.clear()
        self._update_files_label()

    def _update_files_label(self) -> None:
        n = len(self.ovpn_files)
        if n == 0:
            self.files_count_lbl.setText("هیچ فایلی انتخاب نشده است")
            self.files_count_lbl.setStyleSheet("color: #8B95B5;")
        else:
            self.files_count_lbl.setText(f"{n} فایل OVPN آماده تست است")
            self.files_count_lbl.setStyleSheet("color: #00FF9C; font-weight: 700;")

    def _set_mode(self, mode_key: str) -> None:
        self.selected_mode = mode_key
        dur = TEST_MODES[mode_key]["duration"]
        self._log(f"حالت تست روی «{TEST_MODES[mode_key]['label']}» ({dur} ثانیه) تنظیم شد.")

    def _start_tests(self) -> None:
        exe = self.exe_edit.text().strip()
        if not exe or not Path(exe).exists():
            QMessageBox.warning(
                self,
                "مسیر OpenVPN نامعتبر است",
                "لطفاً مسیر صحیح برنامه openvpn.exe را در کادر بالا وارد یا انتخاب کنید.",
            )
            return

        if not self.ovpn_files:
            QMessageBox.warning(
                self,
                "فایلی انتخاب نشده",
                "لطفاً حداقل یک فایل .ovpn را بکشید و رها کنید یا از دکمه انتخاب فایل استفاده کنید.",
            )
            return

        if is_windows() and not is_admin():
            reply = QMessageBox.question(
                self,
                "دسترسی Administrator",
                "OpenVPN معمولاً برای تغییر روتینگ شبکه نیاز به دسترسی Administrator دارد.\n"
                "آیا با همین حالت ادامه می‌دهید؟",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.results.clear()
        self._refresh_table()
        self.progress_bar.setRange(0, len(self.ovpn_files))
        self.progress_bar.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)

        username = self.user_edit.text().strip()
        password = self.pass_edit.text()
        if bool(username) != bool(password):
            QMessageBox.warning(
                self,
                "اطلاعات ورود ناقص است",
                "لطفاً هم نام کاربری و هم رمز عبور را وارد کنید، یا هر دو را خالی بگذارید تا از فایل creds.txt استفاده شود.",
            )
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
            return

        duration_sec = TEST_MODES[self.selected_mode]["duration"]
        creds = self.creds_edit.text().strip()

        self._log(
            f"شروع تست {len(self.ovpn_files)} فایل | حالت: {TEST_MODES[self.selected_mode]['label']} ({duration_sec} ثانیه)"
        )

        self.worker_thread = QThread(self)
        self.worker = TesterWorker(
            exe,
            self.ovpn_files,
            duration_sec,
            creds,
            username=username,
            password=password,
        )
        self.worker.moveToThread(self.worker_thread)

        self.worker_thread.started.connect(self.worker.run)
        self.worker.log_signal.connect(self._log)
        self.worker.status_signal.connect(self.status_lbl.setText)
        self.worker.progress_signal.connect(self._on_progress)
        self.worker.result_signal.connect(self._on_result)
        self.worker.finished_signal.connect(self._on_finished)
        self.worker.finished_signal.connect(self.worker_thread.quit)

        self.worker_thread.start()

    def _stop_tests(self) -> None:
        if self.worker is not None:
            self.btn_stop.setEnabled(False)
            self.status_lbl.setText("در حال توقف و قطع اتصال OpenVPN...")
            self._log("درخواست توقف ثبت شد...")
            self.worker.request_stop()

    def _reset_all(self) -> None:
        if self.worker is not None and self.worker_thread is not None and self.worker_thread.isRunning():
            self.worker.request_stop()
            self.worker_thread.wait(3000)

        self.ovpn_files.clear()
        self.results.clear()
        self.search_edit.clear()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("ریست انجام شد • آماده برای شروع دوباره")
        self.log_box.clear()
        self._update_files_label()
        self._refresh_table()
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)

    def _on_progress(self, current: int, total: int, phase_text: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(current)
        self.progress_bar.setFormat(f"{current}/{total}")

    def _on_result(self, res: TestResult) -> None:
        self.results.append(res)
        self._refresh_table()

    def _on_finished(self, stopped: bool) -> None:
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        if stopped:
            self.status_lbl.setText("تست توسط کاربر متوقف شد.")
            self._log("فرآیند تست متوقف شد.")
        else:
            ok_count = sum(1 for r in self.results if r.success)
            self.status_lbl.setText(f"پایان تست • {ok_count} از {len(self.results)} سرور موفق")
            self._log(f"تست همه فایل‌ها به پایان رسید ({ok_count}/{len(self.results)} موفق).")

    def _apply_sort(self, key: str) -> None:
        self.active_sort_key = key
        self._refresh_table()

    def _toggle_only_success(self, checked: bool) -> None:
        self.only_success_filter = checked
        self._refresh_table()

    def _filtered_sorted_results(self) -> List[TestResult]:
        query = self.search_edit.text().strip().lower()
        items = list(self.results)

        if self.only_success_filter:
            items = [r for r in items if r.success]

        if query:
            items = [
                r
                for r in items
                if query in r.file_name.lower()
                or query in r.country.lower()
                or query in r.city.lower()
                or query in r.ip.lower()
            ]

        key = self.active_sort_key
        if key == "score":
            items.sort(key=lambda r: (r.success, r.score), reverse=True)
        elif key == "ping":
            items.sort(key=lambda r: (0 if r.ping_ms is not None else 1, r.ping_ms if r.ping_ms is not None else 9e9))
        elif key == "jitter":
            items.sort(key=lambda r: (0 if r.jitter_ms is not None else 1, r.jitter_ms if r.jitter_ms is not None else 9e9))
        elif key == "download":
            items.sort(key=lambda r: r.download_mbps if r.download_mbps is not None else -1.0, reverse=True)
        elif key == "upload":
            items.sort(key=lambda r: r.upload_mbps if r.upload_mbps is not None else -1.0, reverse=True)
        elif key == "stability":
            items.sort(key=lambda r: (r.success, r.stability_pct), reverse=True)

        return items

    def _refresh_table(self) -> None:
        rows = self._filtered_sorted_results()
        self.table.setRowCount(len(rows))

        for row_idx, r in enumerate(rows):
            rank_item = SortableNumericItem(str(row_idx + 1), row_idx + 1)
            rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if row_idx == 0 and r.success:
                rank_item.setForeground(QColor("#00FF9C"))
                rank_item.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))

            file_item = QTableWidgetItem(r.file_name)
            if r.error:
                file_item.setToolTip(r.error)

            status_item = QTableWidgetItem(r.status)
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if r.success:
                status_item.setForeground(QColor("#00FF9C"))
            elif "قطع" in r.status or "خطا" in r.status:
                status_item.setForeground(QColor("#FF5C8A"))
            else:
                status_item.setForeground(QColor("#FBBF24"))

            score_item = SortableNumericItem(f"{r.score:.1f}", r.score)
            score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            score_item.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            if r.score >= 75:
                score_item.setForeground(QColor("#00F0FF"))
            elif r.score >= 50:
                score_item.setForeground(QColor("#A855F7"))
            else:
                score_item.setForeground(QColor("#8B95B5"))

            ping_txt = f"{r.ping_ms:.1f}" if r.ping_ms is not None else "—"
            jitter_txt = f"{r.jitter_ms:.1f}" if r.jitter_ms is not None else "—"
            dl_txt = f"{r.download_mbps:.2f}" if r.download_mbps is not None else "—"
            ul_txt = f"{r.upload_mbps:.2f}" if r.upload_mbps is not None else "—"
            stab_txt = f"{r.stability_pct:.1f}%"

            ping_item = SortableNumericItem(ping_txt, r.ping_ms if r.ping_ms is not None else 9e9)
            jitter_item = SortableNumericItem(jitter_txt, r.jitter_ms if r.jitter_ms is not None else 9e9)
            dl_item = SortableNumericItem(dl_txt, r.download_mbps if r.download_mbps is not None else -1.0)
            ul_item = SortableNumericItem(ul_txt, r.upload_mbps if r.upload_mbps is not None else -1.0)
            stab_item = SortableNumericItem(stab_txt, r.stability_pct)

            for item in (ping_item, jitter_item, dl_item, ul_item, stab_item):
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            loc_parts = [p for p in (r.ip, r.country, r.city) if p]
            loc_item = QTableWidgetItem(" | ".join(loc_parts) if loc_parts else "—")
            loc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            self.table.setItem(row_idx, 0, rank_item)
            self.table.setItem(row_idx, 1, file_item)
            self.table.setItem(row_idx, 2, status_item)
            self.table.setItem(row_idx, 3, score_item)
            self.table.setItem(row_idx, 4, ping_item)
            self.table.setItem(row_idx, 5, jitter_item)
            self.table.setItem(row_idx, 6, dl_item)
            self.table.setItem(row_idx, 7, ul_item)
            self.table.setItem(row_idx, 8, stab_item)
            self.table.setItem(row_idx, 9, loc_item)

    def _export_csv(self) -> None:
        if not self.results:
            QMessageBox.information(self, "خروجی CSV", "هنوز نتیجه‌ای برای ذخیره وجود ندارد.")
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "ذخیره نتایج تست VPN",
            "openvpn_test_results.csv",
            "CSV Files (*.csv)",
        )
        if not path:
            return

        rows = self._filtered_sorted_results()
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "Rank",
                    "File",
                    "Status",
                    "Score",
                    "Ping_ms",
                    "Jitter_ms",
                    "Download_Mbps",
                    "Upload_Mbps",
                    "Stability_pct",
                    "IP",
                    "Country",
                    "City",
                    "Error",
                ])
                for i, r in enumerate(rows, start=1):
                    writer.writerow([
                        i,
                        r.file_name,
                        r.status,
                        r.score,
                        r.ping_ms if r.ping_ms is not None else "",
                        r.jitter_ms if r.jitter_ms is not None else "",
                        r.download_mbps if r.download_mbps is not None else "",
                        r.upload_mbps if r.upload_mbps is not None else "",
                        r.stability_pct,
                        r.ip,
                        r.country,
                        r.city,
                        r.error,
                    ])
            self._log(f"نتایج در فایل CSV ذخیره شد: {path}")
            QMessageBox.information(self, "موفق", f"نتایج با موفقیت ذخیره شد:\n{path}")
        except Exception as exc:
            QMessageBox.critical(self, "خطا", f"خطا در ذخیره فایل CSV:\n{exc}")

    def closeEvent(self, event) -> None:
        if self.worker is not None and self.worker_thread is not None and self.worker_thread.isRunning():
            self.worker.request_stop()
            self.worker_thread.wait(3000)
        event.accept()


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyleSheet(DARK_RGB_STYLESHEET)
    app.setApplicationName(APP_NAME)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()