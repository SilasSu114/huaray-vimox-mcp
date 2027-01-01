"""Huaray Industrial Camera MCP Server & Live Preview Workbench for ViMo X.

Features:
- Streamable HTTP MCP endpoint (http://127.0.0.1:8765/mcp) natively compatible with
  ViMo X ("Settings -> MCP -> Add Server", empty Bearer Token) and DeepSeek Harness.
- Smart Dual-Mode Preview Workbench:
  1. Embedded first: if you already opened http://127.0.0.1:8765/ in ViMo X right
     workbench ("Tools -> Browser"), /huaray-snap never pops up an external window
     and morphs the bottom dock into an in-place capture confirmation bar.
  2. Auto right-docked mini-window: if no preview tab is open when /huaray-snap runs,
     automatically opens a sleek dark right-docked Edge/Chrome --app mini-window
     (~460x740, always-on-top on the right edge) without blocking ViMo X chat.
- MV Viewer Zero-Conflict Standby & Auto-Release:
  Supports --lazy-connect (silent background startup without grabbing the camera) and
  automatic hardware release (--idle-release, default 15s; ~3.5s after closing the
  mini-window) so MV Viewer can use the industrial camera freely without manual unlock.
- Single-owner camera worker thread providing both ~10 FPS MJPEG live preview and
  fixed-interval / auto-swap capture without handle contention.
- Supports three explicit backends: huaray (Huaray / iRAYPLE IMV GigE & USB3),
  webcam (generic USB/built-in webcam via OpenCV), and sim (--sim software simulator).
- Resilient disk storage: retries transient Windows PermissionError locks and keeps
  in-memory frame buffers so MCP never aborts on disk lock.
"""

from __future__ import annotations

import argparse
import base64
import collections
import ctypes
import glob
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

try:
    from PIL import Image, ImageDraw

    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:
    HAS_CV2 = False


VERSION = "1.3.3"
BASE_DIR = Path(__file__).resolve().parent
UI_PATH = BASE_DIR / "ui.html"
CAPTURE_DIR = BASE_DIR / "captures"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_EXPOSURE_US = 10000.0
DEFAULT_GAIN = 1.0
DEFAULT_INTERVAL_SEC = 2.0
DEFAULT_EXPOSURE_RANGE = (16.0, 1_000_000.0)
DEFAULT_GAIN_RANGE = (1.0, 32.0)
DEFAULT_IDLE_RELEASE_SEC = 15.0
INTERVAL_MIN_SEC = 0.5
INTERVAL_MAX_SEC = 60.0
MAX_HISTORY = 50
PREVIEW_LOOP_SEC = 0.10  # ~10 FPS live preview
MCP_MAX_WAIT_SEC = 45.0  # Stay safely below ViMo X's 60s MCP tool timeout
INTERACTIVE_MAX_COUNT = 6


# =============================================================================
# Image Encoding & Resilient Disk Write
# =============================================================================


def _encode_png_pure(rgb: np.ndarray) -> bytes:
    """Pure-Python PNG fallback when neither Pillow nor OpenCV is installed."""
    h, w, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 4))
        + chunk(b"IEND", b"")
    )


def encode_image(rgb: np.ndarray, max_side: int | None = None, quality: int = 85) -> tuple[bytes, str, str, int, int]:
    """Encode HxWx3 uint8 RGB array to JPEG (preferred) or PNG. Returns (bytes, mime, ext, w, h)."""
    arr = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w = arr.shape[:2]
    if HAS_PIL:
        img = Image.fromarray(arr, mode="RGB")
        if max_side and max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
            img = img.resize((nw, nh), Image.Resampling.BILINEAR)
            w, h = nw, nh
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), "image/jpeg", ".jpg", w, h
    if HAS_CV2:
        if max_side and max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
            arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_AREA)
            w, h = nw, nh
        bgr = arr[:, :, ::-1]
        ok, enc = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if ok:
            return enc.tobytes(), "image/jpeg", ".jpg", w, h
    if max_side and max(w, h) > max_side:
        step = max(2, int(math.ceil(max(w, h) / float(max_side))))
        arr = np.ascontiguousarray(arr[::step, ::step, :])
        h, w = arr.shape[:2]
    return _encode_png_pure(arr), "image/png", ".png", w, h


def _write_bytes_resilient(target: Path, data: bytes, retries: int = 3) -> tuple[str | None, str | None]:
    """Atomically write bytes with retry backoff to tolerate Windows Explorer/AV file locks.

    Returns (saved_path_or_none, warning_or_none).
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    last_exc: Exception | None = None
    for attempt in range(retries):
        tmp = target.parent / f".tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
            return str(target), None
        except OSError as exc:
            last_exc = exc
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            time.sleep(0.03 * (attempt + 1))

    # Fallback: write to a distinct filename if the target name was locked
    alt = target.with_name(f"{target.stem}_{uuid.uuid4().hex[:4]}{target.suffix}")
    try:
        alt.write_bytes(data)
        return str(alt), None
    except OSError as exc:
        last_exc = exc
        return None, f"磁盘保存受限（已保留内存帧供 AI 使用）：{last_exc}"


def _write_latest_best_effort(directory: Path, ext: str, data: bytes) -> None:
    """Best-effort update of latest.jpg/png; silently skipped if locked by File Explorer."""
    target = directory / f"latest{ext}"
    tmp = directory / f".tmp_latest_{uuid.uuid4().hex[:6]}"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# =============================================================================
# Standalone Popup Window Launcher (Edge / Chrome --app mode -> Browser fallback)
# =============================================================================


def _find_app_browser() -> str | None:
    """Find Edge or Chrome executable for standalone --app floating window mode."""
    if sys.platform == "win32":
        candidates = [
            os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        ]
        for path in candidates:
            if path and Path(path).is_file():
                return path
    for cmd in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def _get_right_dock_geometry() -> tuple[int, int, int, int]:
    """Compute a sleek right-docked mini-window rect (x, y, w, h) inside the primary work area."""
    work_left, work_top, work_right, work_bottom = 0, 0, 1920, 1040
    if sys.platform == "win32":
        try:
            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = _RECT()
            # SPI_GETWORKAREA = 0x0030 (excludes taskbar)
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                if rect.right > rect.left + 400 and rect.bottom > rect.top + 400:
                    work_left, work_top, work_right, work_bottom = rect.left, rect.top, rect.right, rect.bottom
        except Exception:
            pass

    work_w = work_right - work_left
    work_h = work_bottom - work_top
    win_w = min(460, max(380, int(work_w * 0.28)))
    win_h = min(760, max(560, work_h - 48))
    win_x = max(work_left + 12, work_right - win_w - 16)
    win_y = work_top + max(16, (work_h - win_h) // 2)
    return win_x, win_y, win_w, win_h


def _configure_win32_apis() -> tuple[Any, Any] | tuple[None, None]:
    """Return (user32, dwmapi) with explicit 64-bit safe ctypes argtypes/restype."""
    if sys.platform != "win32":
        return None, None
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_uint]
        user32.MessageBoxW.restype = ctypes.c_int

        dwmapi = getattr(ctypes.windll, "dwmapi", None)
        if dwmapi is not None:
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        return user32, dwmapi
    except Exception:
        return None, None


def _enum_titled_windows_win32(title_substr: str, prefer_app_window: bool = True) -> list[int]:
    """Return HWNDs of visible top-level windows whose title contains title_substr."""
    user32, _ = _configure_win32_apis()
    if user32 is None:
        return []
    app_matches: list[int] = []
    other_matches: list[int] = []
    try:
        from ctypes import wintypes

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                if title_substr in title:
                    is_tabbed_browser = ("Microsoft" in title and "Edge" in title) or ("Google Chrome" in title)
                    if not is_tabbed_browser:
                        app_matches.append(int(hwnd))
                    else:
                        other_matches.append(int(hwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    if prefer_app_window and app_matches:
        return app_matches
    return app_matches + other_matches


def _set_window_topmost_win32(
    hwnd: int,
    pinned: bool,
    geometry: tuple[int, int, int, int] | None = None,
) -> bool:
    """Apply (or remove) WS_EX_TOPMOST and optional dark titlebar/geometry on a Win32 HWND."""
    user32, dwmapi = _configure_win32_apis()
    if user32 is None or not hwnd:
        return False
    try:
        if not user32.IsWindow(hwnd):
            return False
        if dwmapi is not None:
            dark = ctypes.c_int(1)
            for attr in (20, 19):
                try:
                    dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(dark), ctypes.sizeof(dark))
                except Exception:
                    pass
        # HWND_TOPMOST = -1, HWND_NOTOPMOST = -2
        z_after = -1 if pinned else -2
        if geometry is not None:
            win_x, win_y, win_w, win_h = geometry
            flags = 0x0040 | 0x0020  # SWP_SHOWWINDOW | SWP_FRAMECHANGED (repaint Win10 dark titlebar)
            ok = bool(user32.SetWindowPos(hwnd, z_after, int(win_x), int(win_y), int(win_w), int(win_h), flags))
        else:
            flags = 0x0001 | 0x0002 | 0x0010 | 0x0020  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_FRAMECHANGED
            ok = bool(user32.SetWindowPos(hwnd, z_after, 0, 0, 0, 0, flags))
        # Verify actual extended style bit WS_EX_TOPMOST (0x00000008)
        ex_style = int(user32.GetWindowLongW(hwnd, -20))
        is_topmost = bool(ex_style & 0x00000008)
        return ok and (is_topmost == bool(pinned))
    except Exception:
        return False


def _confirm_close_dialog_win32(has_pending_capture: bool) -> bool:
    """Show a native topmost Windows close confirmation dialog.

    Returns True if the user confirms closing, False if they want to keep/reopen the mini-window.
    """
    user32, _ = _configure_win32_apis()
    if user32 is None:
        return True
    try:
        if has_pending_capture:
            msg = (
                "当前还有待确认的拍摄请求，确定要关闭预览小窗吗？\n\n"
                "· 点「是(Y)」：关闭小窗并取消本次拍摄（自动释放相机给 MV Viewer）\n"
                "· 点「否(N)」：立刻重新打开预览小窗继续拍摄"
            )
        else:
            msg = (
                "确定要关闭华睿相机预览小窗吗？\n\n"
                "· 点「是(Y)」：关闭小窗并自动释放相机给 MV Viewer\n"
                "· 点「否(N)」：保持预览小窗打开"
            )
        # MB_YESNO (0x4) | MB_ICONQUESTION (0x20) | MB_DEFBUTTON2 (0x100) | MB_TOPMOST (0x40000) | MB_SETFOREGROUND (0x10000)
        flags = 0x00000004 | 0x00000020 | 0x00000100 | 0x00040000 | 0x00010000
        res = int(user32.MessageBoxW(0, msg, "华睿相机工作台 · 确认关闭", flags))
        return res == 6  # IDYES = 6, IDNO = 7
    except Exception:
        return True


def _polish_popup_window_win32(
    win_x: int,
    win_y: int,
    win_w: int,
    win_h: int,
    existing_hwnds: set[int],
    pinned: bool = True,
    on_found: Any = None,
    title_substr: str = "华睿相机工作台",
) -> None:
    """Apply dark titlebar, right-docked geometry, and topmost pin once the app window appears."""
    if sys.platform != "win32":
        return
    try:
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            current = _enum_titled_windows_win32(title_substr, prefer_app_window=True)
            candidates = [h for h in current if h not in existing_hwnds] or current
            if candidates:
                hwnd = candidates[-1]
                if callable(on_found):
                    try:
                        on_found(hwnd)
                    except Exception:
                        pass
                _set_window_topmost_win32(hwnd, pinned=pinned, geometry=(win_x, win_y, win_w, win_h))
                # Re-assert after Chromium finishes initial paint/activation so z-order sticks
                time.sleep(0.55)
                _set_window_topmost_win32(hwnd, pinned=pinned, geometry=None)
                return
            time.sleep(0.15)
    except Exception:
        pass


def launch_preview_window(
    url: str,
    app_mode: bool = True,
    right_dock: bool = True,
    pinned: bool = True,
    on_hwnd_found: Any = None,
) -> dict[str, Any]:
    """Open the live preview workbench in a sleek right-docked mini-window (or default browser)."""
    if app_mode:
        browser = _find_app_browser()
        if browser:
            try:
                parsed = urllib.parse.urlsplit(url)
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                qs.setdefault("popup", ["1"])
                popup_url = urllib.parse.urlunsplit(
                    (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(qs, doseq=True), parsed.fragment)
                )
                win_x, win_y, win_w, win_h = _get_right_dock_geometry() if right_dock else (120, 80, 1180, 780)
                profile_root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "huaray-vimox-mcp"
                profile_dir = profile_root / "mini-window-profile"
                try:
                    profile_dir.mkdir(parents=True, exist_ok=True)
                except OSError:
                    profile_dir = Path(tempfile.gettempdir()) / "huaray-vimox-mcp-mini-profile"

                existing_hwnds = (
                    set(_enum_titled_windows_win32("华睿相机工作台", prefer_app_window=True))
                    if (sys.platform == "win32" and right_dock)
                    else set()
                )
                cmd = [
                    browser,
                    f"--app={popup_url}",
                    f"--user-data-dir={profile_dir}",
                    f"--window-size={win_w},{win_h}",
                    f"--window-position={win_x},{win_y}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--new-window",
                ]
                kwargs: dict[str, Any] = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                }
                if sys.platform == "win32":
                    kwargs["creationflags"] = (
                        getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    )
                subprocess.Popen(cmd, **kwargs)
                if sys.platform == "win32" and right_dock:
                    threading.Thread(
                        target=_polish_popup_window_win32,
                        args=(win_x, win_y, win_w, win_h, existing_hwnds, pinned, on_hwnd_found),
                        name="popup-window-polish",
                        daemon=True,
                    ).start()
                return {
                    "opened": True,
                    "mode": "app_window",
                    "browser": Path(browser).name,
                    "url": popup_url,
                    "pinned": bool(pinned),
                    "geometry": {"x": win_x, "y": win_y, "w": win_w, "h": win_h},
                }
            except Exception:
                pass
    try:
        webbrowser.open(url)
        return {"opened": True, "mode": "default_browser", "url": url}
    except Exception as exc:
        return {"opened": False, "mode": "failed", "error": str(exc), "url": url}


# =============================================================================
# Huaray SDK & Adapter Auto-Discovery (Zero Hardcoded Lab Paths/Serials)
# =============================================================================


def _locate_huaray_sdk_dll() -> str | None:
    """Auto-locate MVSDKmd.dll (Application\\x64 preferred over Runtime\\x64)."""
    env_candidates = [
        os.environ.get("VIMOX_HUARAY_SDK_PATH", "").strip(),
        os.environ.get("HUARAY_SDK_PATH", "").strip(),
    ]
    drive_candidates: list[str] = []
    for drive in ("C:", "D:", "E:"):
        drive_candidates.extend(
            [
                rf"{drive}\Program Files\HuarayTech\MV Viewer\Application\x64\MVSDKmd.dll",
                rf"{drive}\Program Files\HuarayTech\MV Viewer\Runtime\x64\MVSDKmd.dll",
                rf"{drive}\Program Files (x86)\HuarayTech\MV Viewer\Application\x64\MVSDKmd.dll",
            ]
        )
    for path in [*env_candidates, *drive_candidates]:
        if path and Path(path).is_file():
            return path
    return None


def _locate_huaray_adapter_backend() -> Path | None:
    """Auto-locate the Huaray Python adapter (HUARAY_BACKEND_DIR, local dir, or ViMo X projects)."""
    candidates: list[Path] = []
    env_backend = os.environ.get("HUARAY_BACKEND_DIR", "").strip()
    if env_backend:
        candidates.append(Path(env_backend))
    candidates.append(BASE_DIR)
    candidates.append(BASE_DIR / "backend")

    search_roots: list[Path] = []
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        search_roots.append(Path(appdata) / "ViMo X" / "vimox" / "projects")
    home_roaming = Path.home() / "AppData" / "Roaming" / "ViMo X" / "vimox" / "projects"
    if home_roaming not in search_roots:
        search_roots.append(home_roaming)

    for root in search_roots:
        if root.is_dir():
            for match in glob.glob(str(root / "*" / "source" / "software" / "backend")):
                candidates.append(Path(match))

    for backend in candidates:
        if (backend / "app" / "services" / "camera" / "huaray" / "huaray_camera.py").is_file():
            return backend
        if (backend / "huaray" / "huaray_camera.py").is_file():
            return backend
    return None


def _load_huaray_module() -> tuple[Any, str]:
    """Load HuarayCamera module and configure VIMOX_HUARAY_SDK_PATH + DLL search directory."""
    dll_path = _locate_huaray_sdk_dll()
    if dll_path:
        os.environ["VIMOX_HUARAY_SDK_PATH"] = dll_path
        dll_dir = str(Path(dll_path).parent)
        if dll_dir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(dll_dir)
            except OSError:
                pass

    backend = _locate_huaray_adapter_backend()
    if backend is None:
        raise RuntimeError(
            "未找到华睿 Python 适配模块（app/services/camera/huaray）。"
            "请确认本机已安装 Huaray MV Viewer 并在 ViMo X 工程中启用过华睿相机模块，"
            "或通过环境变量 HUARAY_BACKEND_DIR 指定适配层目录（无华睿相机时可使用 --webcam 或 --sim 模式）。"
        )
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))

    if (backend / "app" / "services" / "camera" / "huaray" / "huaray_camera.py").is_file():
        from app.services.camera import huaray as mod  # type: ignore
    else:
        import huaray as mod  # type: ignore

    # Runtime safety wrapper: skip ExposureAuto on Huaray models that only support manual exposure
    orig_apply = getattr(mod.HuarayCamera, "_apply_to_device", None)
    if orig_apply is not None and not getattr(mod.HuarayCamera, "_vimox_patched_exposure_auto", False):
        sdk = mod.huaray_camera.sdk

        def _safe_set_enum(handle: Any, feature_name: str, symbol: str) -> None:
            try:
                sdk._orig_set_enum_symbol(handle, feature_name, symbol)
            except sdk.HuaraySdkError:
                if feature_name == "ExposureAuto" and not sdk.feature_access(handle, "ExposureAuto").get("available", True):
                    return
                raise

        if not hasattr(sdk, "_orig_set_enum_symbol"):
            sdk._orig_set_enum_symbol = sdk.set_enum_symbol
            sdk.set_enum_symbol = _safe_set_enum
        mod.HuarayCamera._vimox_patched_exposure_auto = True

    return mod, dll_path or "(未检测到 MVSDKmd.dll)"


def _probe_huaray_ranges(mod: Any, cam: Any) -> tuple[tuple[float, float], tuple[float, float]]:
    """Dynamically probe hardware ExposureTime and Gain min/max ranges for any Huaray model."""
    exp_range = DEFAULT_EXPOSURE_RANGE
    gain_range = DEFAULT_GAIN_RANGE
    handle = getattr(cam, "_handle", None)
    sdk = getattr(getattr(mod, "huaray_camera", None), "sdk", None)
    if handle is None or sdk is None or not hasattr(sdk, "feature_range"):
        return exp_range, gain_range

    for fname in ("ExposureTime", "ExposureTimeAbs"):
        try:
            rng = sdk.feature_range(handle, fname)
            if isinstance(rng, (tuple, list)) and len(rng) >= 2 and float(rng[1]) > float(rng[0]):
                exp_range = (float(rng[0]), float(rng[1]))
                break
            if isinstance(rng, dict) and "min" in rng and "max" in rng and float(rng["max"]) > float(rng["min"]):
                exp_range = (float(rng["min"]), float(rng["max"]))
                break
        except Exception:
            continue

    for fname in ("Gain", "GainRaw"):
        try:
            rng = sdk.feature_range(handle, fname)
            if isinstance(rng, (tuple, list)) and len(rng) >= 2 and float(rng[1]) > float(rng[0]):
                gain_range = (float(rng[0]), float(rng[1]))
                break
            if isinstance(rng, dict) and "min" in rng and "max" in rng and float(rng["max"]) > float(rng["min"]):
                gain_range = (float(rng["min"]), float(rng["max"]))
                break
        except Exception:
            continue

    return exp_range, gain_range


# =============================================================================
# Optional USB Webcam & Explicit Software Simulator Backends
# =============================================================================


class WebcamCamera:
    """Optional generic USB/built-in webcam backend (requires opencv-python)."""

    def __init__(self, index: int = 0) -> None:
        self.index = int(index)
        self._cap: Any = None
        self.exposure_us = DEFAULT_EXPOSURE_US
        self.gain = DEFAULT_GAIN

    def open(self, exposure_us: float, gain: float) -> dict[str, Any]:
        if not HAS_CV2:
            raise RuntimeError("使用普通 USB 摄像头需要安装 opencv-python（执行：pip install opencv-python）。")
        backend = getattr(cv2, "CAP_DSHOW", 0) if sys.platform == "win32" else 0
        cap = cv2.VideoCapture(self.index, backend) if backend else cv2.VideoCapture(self.index)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            raise RuntimeError(f"无法打开 USB 摄像头 #{self.index}，请检查摄像头连接或是否被其他程序占用。")
        self._cap = cap
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        self.apply_params(exposure_us, gain)
        return {
            "model": f"USB Webcam #{self.index} ({w}x{h})" if w and h else f"USB Webcam #{self.index}",
            "serial": f"WEBCAM-{self.index}",
            "ip": "local",
            "transport": "UVC/DirectShow",
        }

    def apply_params(self, exposure_us: float, gain: float) -> None:
        self.exposure_us = exposure_us
        self.gain = gain
        if self._cap is not None and HAS_CV2:
            try:
                # Best-effort UVC gain/exposure hint (ignored cleanly if driver unsupported)
                self._cap.set(cv2.CAP_PROP_GAIN, float(gain))
            except Exception:
                pass

    def capture_rgb(self) -> np.ndarray:
        if self._cap is None:
            raise RuntimeError("USB 摄像头尚未连接。")
        ok, frame = self._cap.read()
        if not ok or frame is None:
            raise RuntimeError("从 USB 摄像头读取画面失败。")
        return np.ascontiguousarray(frame[:, :, ::-1], dtype=np.uint8)

    def close(self) -> None:
        cap, self._cap = self._cap, None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


class SimulatedCamera:
    """Explicit --sim software camera for hardware-free UI & MCP testing."""

    def __init__(self) -> None:
        self.exposure_us = DEFAULT_EXPOSURE_US
        self.gain = DEFAULT_GAIN
        self._seq = 0

    def open(self, exposure_us: float, gain: float) -> dict[str, Any]:
        self.exposure_us = exposure_us
        self.gain = gain
        return {
            "model": "SIM-IMV-Demo (仿真测试模式)",
            "serial": "SIM-0001",
            "ip": "127.0.0.1",
            "transport": "Simulator",
        }

    def apply_params(self, exposure_us: float, gain: float) -> None:
        self.exposure_us = exposure_us
        self.gain = gain

    def capture_rgb(self) -> np.ndarray:
        self._seq += 1
        w, h = 960, 720
        brightness = min(1.8, max(0.35, (self.exposure_us / 10000.0) ** 0.35 * (self.gain ** 0.25)))
        bg_val = int(min(220, max(20, 34 * brightness)))
        arr = np.full((h, w, 3), bg_val, dtype=np.uint8)

        # Moving industrial coin cell workpiece with periodic scratch defect
        cx = int(480 + 140 * math.sin(time.time() * 0.9))
        cy = int(360 + 60 * math.cos(time.time() * 0.7))
        yy, xx = np.ogrid[:h, :w]
        dist2 = (xx - cx) ** 2 + (yy - cy) ** 2
        outer = dist2 <= 115**2
        inner = dist2 <= 96**2
        arr[outer] = np.clip(np.array([150, 155, 165]) * brightness, 0, 255).astype(np.uint8)
        arr[inner] = np.clip(np.array([205, 210, 218]) * brightness, 0, 255).astype(np.uint8)

        has_defect = (self._seq // 18) % 2 == 1
        if has_defect:
            for t in range(-55, 56):
                px = cx + t
                py = cy + int(t * 0.35)
                arr[max(0, py - 3) : min(h, py + 4), max(0, px - 2) : min(w, px + 3)] = [210, 45, 45]

        if HAS_PIL:
            img = Image.fromarray(arr, mode="RGB")
            draw = ImageDraw.Draw(img)
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            status = "DEFECT (Simulated Scratch)" if has_defect else "OK (Simulated Normal)"
            draw.rectangle([16, 16, 560, 108], fill=(15, 20, 28))
            draw.text((28, 26), f"SIM CAMERA | Frame #{self._seq} | {ts}", fill=(120, 235, 175))
            draw.text((28, 52), f"Exp: {self.exposure_us:.0f} us | Gain: {self.gain:.1f} | {status}", fill=(235, 240, 248))
            draw.text((28, 78), "CR2032 3V  +  (Demo Workpiece)", fill=(180, 195, 215))
            draw.text((cx - 42, cy - 10), "CR2032 3V", fill=(55, 62, 72))
            arr = np.array(img, dtype=np.uint8)
        return arr

    def close(self) -> None:
        pass


# =============================================================================
# Data Models
# =============================================================================


@dataclass
class CapturedFrame:
    frame_id: int
    timestamp: str
    unix_ts: float
    trigger_reason: str  # "interval" | "manual" | "mcp_snap" | "interactive"
    width: int
    height: int
    exposure_us: float
    gain: float
    file_path: str
    mime_type: str
    mcp_bytes: bytes
    mcp_mime: str
    mcp_width: int
    mcp_height: int
    save_warning: str | None = None

    def to_meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "frame_id": self.frame_id,
            "timestamp": self.timestamp,
            "trigger_reason": self.trigger_reason,
            "width": self.width,
            "height": self.height,
            "exposure_us": self.exposure_us,
            "gain": self.gain,
            "file_path": self.file_path,
            "image_url": f"/api/captures/{self.frame_id}",
        }
        if self.save_warning:
            meta["save_warning"] = self.save_warning
        return meta


@dataclass
class InteractiveCaptureRequest:
    request_id: str
    prompt: str
    default_mode: str = "single"  # "single" | "interval" | "latest"
    default_count: int = 1
    default_interval_sec: float = 2.0
    status: str = "pending"  # "pending" | "capturing" | "completed" | "cancelled" | "failed" | "superseded"
    chosen_mode: str | None = None
    chosen_count: int = 1
    chosen_interval_sec: float = 2.0
    user_note: str = ""
    progress_done: int = 0
    progress_total: int = 0
    error: str | None = None
    frames: list[CapturedFrame] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    created_mono: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.time)
    window_closed: bool = False

    def to_public(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "prompt": self.prompt,
            "default_mode": self.default_mode,
            "default_count": self.default_count,
            "default_interval_sec": self.default_interval_sec,
            "status": self.status,
            "chosen_mode": self.chosen_mode,
            "chosen_count": self.chosen_count,
            "chosen_interval_sec": self.chosen_interval_sec,
            "user_note": self.user_note,
            "progress_done": self.progress_done,
            "progress_total": self.progress_total,
            "error": self.error,
            "frame_ids": [f.frame_id for f in self.frames],
            "created_at": datetime.fromtimestamp(self.created_at).strftime("%H:%M:%S"),
        }


def _apply_hw_white_balance(mod: Any, cam: Any, mode: str = "Continuous") -> str:
    """Best-effort enable hardware BalanceWhiteAuto on Huaray IMV cameras.

    Returns the effective mode string ('Continuous', 'Once', or 'unsupported').
    """
    handle = getattr(cam, "_handle", None)
    sdk = getattr(getattr(mod, "huaray_camera", None), "sdk", None)
    if handle is None or sdk is None or not hasattr(sdk, "set_enum_symbol"):
        return "unsupported"
    if hasattr(sdk, "feature_access"):
        try:
            acc = sdk.feature_access(handle, "BalanceWhiteAuto")
            if not acc.get("available", True) or not acc.get("writable", True):
                return "unsupported"
        except Exception:
            pass
    candidates = [mode] if mode in ("Once", "Off") else ["Continuous", "Once"]
    for candidate in candidates:
        try:
            sdk.set_enum_symbol(handle, "BalanceWhiteAuto", candidate)
            return candidate
        except Exception:
            continue
    return "unsupported"


def _downsample_rgb(rgb: np.ndarray, target_w: int = 240) -> np.ndarray:
    """Fast pure-numpy RGB downsampling (returns float32 H'xW'x3 array in [0, 255])."""
    h, w = rgb.shape[:2]
    step = max(1, int(round(w / float(target_w))))
    return np.ascontiguousarray(rgb[::step, ::step, :3], dtype=np.float32)


def _downsample_gray(rgb: np.ndarray, target_w: int = 240) -> np.ndarray:
    """Fast pure-numpy grayscale downsampling (returns float32 2D array in [0, 255])."""
    sub = _downsample_rgb(rgb, target_w=target_w)
    return 0.299 * sub[:, :, 0] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 2]


def _edge_mag(sub_rgb: np.ndarray) -> np.ndarray:
    """Fast pure-numpy gradient magnitude (catches white-on-white, silver, clear, and thin-lead parts)."""
    g = 0.299 * sub_rgb[:, :, 0] + 0.587 * sub_rgb[:, :, 1] + 0.114 * sub_rgb[:, :, 2]
    gx = np.zeros_like(g)
    gy = np.zeros_like(g)
    gx[:, 1:-1] = np.abs(g[:, 2:] - g[:, :-2]) * 0.5
    gy[1:-1, :] = np.abs(g[2:, :] - g[:-2, :]) * 0.5
    return gx + gy


def _build_dehaze_lut(black_floor: float = 12.0, gamma: float = 1.16) -> np.ndarray:
    """Precompute 256-entry uint8 LUT that gently deepens washed-out linear blacks without fighting exposure."""
    x = np.arange(256, dtype=np.float32)
    norm = np.clip((x - black_floor) / (255.0 - black_floor), 0.0, 1.0)
    out = np.power(norm, gamma) * 255.0
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


_DEHAZE_LUT = _build_dehaze_lut(black_floor=12.0, gamma=1.16)


class WhiteBalanceProcessor:
    """Hardware-first white balance (matches MV Viewer) + optional gentle dehaze contrast LUT.

    Key rule: When the industrial camera supports hardware BalanceWhiteAuto ('Continuous' or 'Once'),
    software Gray-World scaling is bypassed completely so hardware ISP and software never fight each other.
    Software Gray-World only runs as a fallback on cameras without hardware BalanceWhiteAuto (e.g. webcams).
    """

    def __init__(self, enabled: bool = True, dehaze: bool = True) -> None:
        self.enabled = bool(enabled)
        self.dehaze = bool(dehaze)
        self.gains = np.array([1.0, 1.0, 1.0], dtype=np.float32)
        self.locked = False
        self.hw_mode: str = "unknown"  # "Continuous" | "Once" | "Off" | "unsupported" | "unknown"

    @property
    def using_hw(self) -> bool:
        return self.hw_mode in ("Continuous", "Once")

    def _estimate_gains(self, rgb: np.ndarray, use_border: bool = False) -> np.ndarray:
        sub = _downsample_rgb(rgb, target_w=128)
        if use_border:
            h, w = sub.shape[:2]
            bw = max(4, w // 10)
            bh = max(4, h // 10)
            pixels = np.concatenate(
                [
                    sub[:bh, :, :].reshape(-1, 3),
                    sub[-bh:, :, :].reshape(-1, 3),
                    sub[:, :bw, :].reshape(-1, 3),
                    sub[:, -bw:, :].reshape(-1, 3),
                ],
                axis=0,
            )
        else:
            pixels = sub.reshape(-1, 3)

        lum = 0.299 * pixels[:, 0] + 0.587 * pixels[:, 1] + 0.114 * pixels[:, 2]
        valid = pixels[(lum > 22.0) & (lum < 245.0)]
        if valid.shape[0] < 32:
            return np.array([1.0, 1.0, 1.0], dtype=np.float32)

        means = np.maximum(np.mean(valid, axis=0), 1.0)
        avg_gray = float(np.mean(means))
        raw = avg_gray / means
        return np.clip(raw, 0.72, 1.48).astype(np.float32)

    def calibrate_once_sw(self, rgb: np.ndarray) -> list[float]:
        """Software fallback: lock RGB gains from the current neutral scene/white card."""
        self.gains = self._estimate_gains(rgb, use_border=False)
        self.locked = True
        self.enabled = True
        return [round(float(x), 3) for x in self.gains]

    def calibrate_once(self, rgb: np.ndarray) -> list[float]:
        """Backward-compatible alias for software one-shot calibration."""
        return self.calibrate_once_sw(rgb)

    def reset_sw_gains(self) -> None:
        self.gains = np.array([1.0, 1.0, 1.0], dtype=np.float32)

    def set_enabled(self, enabled: bool, unlock: bool = True) -> None:
        self.enabled = bool(enabled)
        if unlock:
            self.locked = False
        if not self.enabled or self.using_hw:
            self.gains = np.array([1.0, 1.0, 1.0], dtype=np.float32)

    def apply(self, rgb: np.ndarray, update_gains: bool = True) -> np.ndarray:
        out = rgb
        # Only run software Gray-World when hardware BalanceWhiteAuto is NOT handling it!
        if self.enabled and not self.using_hw:
            if update_gains and not self.locked:
                est = self._estimate_gains(rgb, use_border=True)
                self.gains = 0.85 * self.gains + 0.15 * est
            scaled = rgb.astype(np.float32) * self.gains[None, None, :]
            out = np.clip(scaled, 0, 255).astype(np.uint8)
        if self.dehaze:
            out = _DEHAZE_LUT[out]
        return out

    def to_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "dehaze": self.dehaze,
            "locked": self.locked,
            "hw_mode": self.hw_mode,
            "using_hw": self.using_hw,
            "gains": [round(float(x), 3) for x in self.gains],
        }


def _estimate_shaded_background(gray: np.ndarray) -> np.ndarray:
    """Estimate a smooth 2D lighting/vignetting background plane from the 4 border strips.

    Eliminates uneven overhead-lamp shadows on white tables without requiring manual calibration.
    Pure numpy, <1 ms on a 160x120 thumbnail.
    """
    h, w = gray.shape
    bw = max(3, min(8, w // 18))
    bh = max(3, min(8, h // 18))

    # Row/col medians along borders resist a small object touching one side of the border
    top_p = np.median(gray[:bh, :], axis=0)      # (w,)
    bot_p = np.median(gray[-bh:, :], axis=0)     # (w,)
    left_p = np.median(gray[:, :bw], axis=1)     # (h,)
    right_p = np.median(gray[:, -bw:], axis=1)   # (h,)

    # Mild 1D smoothing along each border (window = 7) to suppress noise
    k = 7
    pad = k // 2
    def _smooth1d(v: np.ndarray) -> np.ndarray:
        padded = np.pad(v, (pad, pad), mode="edge")
        return np.convolve(padded, np.ones(k, dtype=np.float32) / k, mode="valid")

    top_s = _smooth1d(top_p)
    bot_s = _smooth1d(bot_p)
    left_s = _smooth1d(left_p)
    right_s = _smooth1d(right_p)

    vy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    vx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    # Vertical bilinear plane from top/bottom borders
    bg_v = top_s[None, :] * (1.0 - vy) + bot_s[None, :] * vy
    # Residual horizontal shading adjustment from left/right borders
    left_res = left_s - (top_s[0] * (1.0 - vy[:, 0]) + bot_s[0] * vy[:, 0])
    right_res = right_s - (top_s[-1] * (1.0 - vy[:, 0]) + bot_s[-1] * vy[:, 0])
    bg = bg_v + left_res[:, None] * (1.0 - vx) + right_res[:, None] * vx
    return bg


def _morph_count_3x3(mask: np.ndarray, min_neighbors: int = 4) -> np.ndarray:
    """Fast pure-numpy 3x3 neighbor-count filter to erase isolated speckles while keeping small parts & contours."""
    p = np.pad(mask.astype(np.uint8), 1, mode="constant", constant_values=0)
    total = (
        p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
        + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
        + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
    )
    return total >= min_neighbors


def _filter_connected_blocks(mask: np.ndarray, block: int = 4, min_px_per_block: int = 3, min_blocks: int = 2) -> tuple[np.ndarray, list[float] | None, int]:
    """Filter isolated noise using a coarse 4x4 block grid and keep only real connected object clusters.

    On a 240x180 mask this runs on a 60x45 grid (<0.4 ms), preserves tiny 0.08%-area components
    (e.g. small blue ceramic capacitors, SMD resistors, thin leads) and prevents stray speckles
    from stretching the bounding box to the frame border.
    Returns (cleaned_mask, normalized_bbox_or_none, kept_block_count).
    """
    h, w = mask.shape
    bh = h // block
    bw = w // block
    if bh < 2 or bw < 2:
        return mask, None, 0

    cropped = mask[: bh * block, : bw * block]
    counts = cropped.reshape(bh, block, bw, block).sum(axis=(1, 3))
    active = counts >= min_px_per_block
    coords = np.argwhere(active)
    if coords.size == 0:
        return np.zeros_like(mask, dtype=bool), None, 0

    visited = np.zeros((bh, bw), dtype=bool)
    kept_blocks = np.zeros((bh, bw), dtype=bool)
    total_kept = 0

    for sy, sx in coords:
        sy_i, sx_i = int(sy), int(sx)
        if visited[sy_i, sx_i]:
            continue
        stack = [(sy_i, sx_i)]
        visited[sy_i, sx_i] = True
        comp: list[tuple[int, int]] = []
        while stack:
            cy, cx = stack.pop()
            comp.append((cy, cx))
            for dy in (-1, 0, 1):
                ny = cy + dy
                if ny < 0 or ny >= bh:
                    continue
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    nx = cx + dx
                    if 0 <= nx < bw and active[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
        if len(comp) >= min_blocks:
            total_kept += len(comp)
            for cy, cx in comp:
                kept_blocks[cy, cx] = True

    if total_kept == 0:
        return np.zeros_like(mask, dtype=bool), None, 0

    # Expand kept blocks back to pixel mask (with 1-block halo so fine leads attached to a component stay included)
    kb_u8 = kept_blocks.astype(np.uint8)
    p = np.pad(kb_u8, 1, mode="constant", constant_values=0)
    halo = (
        p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:]
        | p[1:-1, :-2] | p[1:-1, 1:-1] | p[1:-1, 2:]
        | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:]
    ).astype(bool)
    halo_px = np.repeat(np.repeat(halo, block, axis=0), block, axis=1)
    cleaned = np.zeros_like(mask, dtype=bool)
    cleaned[: bh * block, : bw * block] = cropped & halo_px

    ys, xs = np.where(cleaned)
    if ys.size == 0:
        return cleaned, None, 0
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    bbox_norm = [
        round(x0 / float(max(1, w - 1)), 4),
        round(y0 / float(max(1, h - 1)), 4),
        round(x1 / float(max(1, w - 1)), 4),
        round(y1 / float(max(1, h - 1)), 4),
    ]
    return cleaned, bbox_norm, total_kept


@dataclass
class AutoSwapDetector:
    """High-sensitivity pure-numpy background-subtraction detector for lab/industrial benches.

    Works on ANY fixed background (white paper, dark ruler calibration board, textured mat):
    - Multi-frame empty background calibration records per-pixel mean RGB, gradient edge map,
      AND per-pixel temporal noise tolerance (absorbs 50Hz lamp flicker and ruler tick shimmer).
    - Dual-channel foreground detection (RGB color distance OR gradient edge difference) catches:
      colored parts at equal luminance, tiny 0.08% electronic parts, and white/silver/clear parts on white mats.
    - Runs on raw pre-SW-AWB frames so software white-balance drift never invalidates the empty background.
    - Swap & motion detection operate directly on the foreground object region (IoU + local RGB diff),
      so swapping tiny components triggers reliably without requiring a large global-mean change.
    """

    enabled: bool = False
    mode: str = "motion"  # "motion" (default: change -> still >= hold_sec -> snap) | "strict" (full bbox + edge check)
    skip_empty: bool = True  # In motion mode: skip empty table when empty background is calibrated
    hold_sec: float = 1.0
    change_thresh: float = 10.0
    motion_thresh: float = 4.0
    fg_thresh: float = 24.0
    min_area_ratio: float = 0.0005
    max_area_ratio: float = 0.85
    edge_margin_pct: float = 2.0
    require_complete: bool = True
    cooldown_sec: float = 0.8

    # Runtime state
    state: str = "idle"
    status_text: str = "未开启"
    bg_frame: np.ndarray | None = None        # H'xW'x3 float32 RGB mean
    bg_color_noise: np.ndarray | None = None  # H'xW' float32 per-pixel color fluctuation
    bg_edge: np.ndarray | None = None         # H'xW' float32 gradient mean
    bg_edge_noise: np.ndarray | None = None   # H'xW' float32 per-pixel edge fluctuation
    bg_calib_frames: int = 0
    bg_exposure_us: float | None = None
    bg_gain: float | None = None
    prev_rgb: np.ndarray | None = None
    ref_rgb: np.ndarray | None = None
    ref_fg_mask: np.ndarray | None = None
    change_seen: bool = False
    motion_armed: bool = False  # In motion mode: True after real scene change occurred, waiting to settle
    stable_since: float | None = None
    last_trigger_ts: float = 0.0
    trigger_count: int = 0
    last_capture_id: int | None = None

    # Latest telemetry for UI
    object_present: bool = False
    object_complete: bool = False
    bbox_norm: list[float] | None = None
    fg_ratio: float = 0.0
    peak_diff: float = 0.0
    frame_diff: float = 0.0
    ref_diff: float = 0.0
    stable_elapsed_sec: float = 0.0

    def configure(
        self,
        enabled: bool | None = None,
        mode: str | None = None,
        skip_empty: bool | None = None,
        hold_sec: float | None = None,
        change_thresh: float | None = None,
        motion_thresh: float | None = None,
        fg_thresh: float | None = None,
        edge_margin_pct: float | None = None,
        require_complete: bool | None = None,
    ) -> None:
        if mode in ("motion", "strict"):
            self.mode = mode
        if skip_empty is not None:
            self.skip_empty = bool(skip_empty)
        if hold_sec is not None:
            self.hold_sec = round(max(0.3, min(10.0, float(hold_sec))), 2)
        if change_thresh is not None:
            self.change_thresh = round(max(2.0, min(60.0, float(change_thresh))), 1)
        if motion_thresh is not None:
            self.motion_thresh = round(max(0.5, min(30.0, float(motion_thresh))), 1)
        if fg_thresh is not None:
            self.fg_thresh = round(max(10.0, min(140.0, float(fg_thresh))), 1)
        if edge_margin_pct is not None:
            self.edge_margin_pct = round(max(0.0, min(15.0, float(edge_margin_pct))), 1)
        if require_complete is not None:
            self.require_complete = bool(require_complete)
        if enabled is not None:
            new_on = bool(enabled)
            if new_on and not self.enabled:
                self.reset_waiting()
                self.enabled = True
                self.state = "waiting_change" if self.mode == "motion" else "waiting_object"
                self.status_text = (
                    f"监控中：放入或更换物品后，静止 {self.hold_sec:.1f}s 自动截屏"
                    if self.mode == "motion"
                    else "等待完整物品进入画面"
                )
            elif not new_on:
                self.enabled = False
                self.motion_armed = False
                self.stable_since = None
                self.stable_elapsed_sec = 0.0
                self.state = "idle"
                self.status_text = "未开启"

    def set_background_frames(
        self,
        frames: list[np.ndarray],
        exposure_us: float | None = None,
        gain: float | None = None,
    ) -> None:
        if not frames:
            return
        stack = np.stack([_downsample_rgb(f, target_w=240) for f in frames], axis=0)
        bg_mean = np.mean(stack, axis=0).astype(np.float32)
        edges = np.stack([_edge_mag(s) for s in stack], axis=0)
        edge_mean = np.mean(edges, axis=0).astype(np.float32)
        if stack.shape[0] >= 2:
            c_noise = np.max(np.sqrt(np.sum((stack - bg_mean[None]) ** 2, axis=3)), axis=0).astype(np.float32)
            e_noise = np.max(np.abs(edges - edge_mean[None]), axis=0).astype(np.float32)
        else:
            c_noise = np.zeros(bg_mean.shape[:2], dtype=np.float32)
            e_noise = np.zeros(bg_mean.shape[:2], dtype=np.float32)

        self.bg_frame = bg_mean
        self.bg_color_noise = c_noise
        self.bg_edge = edge_mean
        self.bg_edge_noise = e_noise
        self.bg_calib_frames = int(stack.shape[0])
        self.bg_exposure_us = exposure_us
        self.bg_gain = gain
        self.prev_rgb = bg_mean.copy()
        self.reset_waiting()

    def set_background(self, rgb: np.ndarray, exposure_us: float | None = None, gain: float | None = None) -> None:
        self.set_background_frames([rgb], exposure_us=exposure_us, gain=gain)

    def clear_background(self) -> None:
        self.bg_frame = None
        self.bg_color_noise = None
        self.bg_edge = None
        self.bg_edge_noise = None
        self.bg_calib_frames = 0
        self.bg_exposure_us = None
        self.bg_gain = None
        self.reset_waiting()

    def reset_waiting(self) -> None:
        self.ref_rgb = None
        self.ref_fg_mask = None
        self.change_seen = True
        self.motion_armed = False
        self.stable_since = None
        self.stable_elapsed_sec = 0.0
        if self.enabled:
            if self.mode == "motion":
                self.state = "waiting_change"
                self.status_text = f"监控中：放入或更换物品后，静止 {self.hold_sec:.1f}s 自动截屏"
            else:
                self.state = "waiting_object"
                self.status_text = "等待完整物品进入画面"

    def _analyze_object(self, sub_rgb: np.ndarray) -> tuple[bool, bool, float, list[float] | None, np.ndarray, float, str]:
        h, w = sub_rgb.shape[:2]
        empty_mask = np.zeros((h, w), dtype=bool)
        if self.bg_frame is not None and self.bg_frame.shape == sub_rgb.shape:
            # Align subtle global exposure/flicker drift from 4 borders (median resists partial occlusion)
            raw_diff = sub_rgb - self.bg_frame
            bw = max(4, min(10, w // 18))
            bh = max(4, min(10, h // 18))
            border_pixels = np.concatenate(
                [
                    raw_diff[:bh, :, :].reshape(-1, 3),
                    raw_diff[-bh:, :, :].reshape(-1, 3),
                    raw_diff[:, :bw, :].reshape(-1, 3),
                    raw_diff[:, -bw:, :].reshape(-1, 3),
                ],
                axis=0,
            )
            border_drift = np.median(border_pixels, axis=0)
            adj = raw_diff - border_drift[None, None, :]
            color_dist = np.sqrt(np.sum(adj * adj, axis=2))

            cur_edge = _edge_mag(sub_rgb)
            edge_diff = np.abs(cur_edge - self.bg_edge) if self.bg_edge is not None else np.zeros((h, w), dtype=np.float32)

            c_noise = self.bg_color_noise if self.bg_color_noise is not None else 0.0
            e_noise = self.bg_edge_noise if self.bg_edge_noise is not None else 0.0
            c_thr = np.maximum(self.fg_thresh, c_noise * 2.2 + 12.0)
            e_thr = np.maximum(self.fg_thresh * 0.72, e_noise * 2.2 + 10.0)

            fg_color = _morph_count_3x3(color_dist > c_thr, min_neighbors=4)
            fg_edge = _morph_count_3x3(edge_diff > e_thr, min_neighbors=3)
            fg_raw = fg_color | fg_edge
            peak_diff = float(np.percentile(color_dist, 99.5))
        else:
            # Uncalibrated fallback: smooth 2D RGB shading model removes uneven table shadows
            bg_plane = np.stack(
                [_estimate_shaded_background(sub_rgb[:, :, c]) for c in range(3)],
                axis=2,
            )
            adj = sub_rgb - bg_plane
            color_dist = np.sqrt(np.sum(adj * adj, axis=2))
            eff_thr = max(self.fg_thresh, 30.0)
            fg_raw = _morph_count_3x3(color_dist > eff_thr, min_neighbors=5)
            peak_diff = float(np.percentile(color_dist, 99.5))

        raw_ratio = float(fg_raw.mean())
        if raw_ratio > self.max_area_ratio:
            return True, False, raw_ratio, [0.0, 0.0, 1.0, 1.0], fg_raw, peak_diff, "too_large"

        fg, bbox_norm, kept_blocks = _filter_connected_blocks(fg_raw, block=4, min_px_per_block=3, min_blocks=2)
        fg_ratio = float(fg.mean())
        if kept_blocks == 0 or bbox_norm is None or fg_ratio < self.min_area_ratio:
            return False, False, fg_ratio, None, empty_mask, peak_diff, "empty"
        if fg_ratio > self.max_area_ratio:
            return True, False, fg_ratio, [0.0, 0.0, 1.0, 1.0], fg, peak_diff, "too_large"

        if not self.require_complete:
            return True, True, fg_ratio, bbox_norm, fg, peak_diff, "complete"

        margin = self.edge_margin_pct / 100.0
        x0, y0, x1, y1 = bbox_norm
        touches_edge = (x0 <= margin) or (x1 >= (1.0 - margin)) or (y0 <= margin) or (y1 >= (1.0 - margin))
        if touches_edge:
            return True, False, fg_ratio, bbox_norm, fg, peak_diff, "touches_edge"
        return True, True, fg_ratio, bbox_norm, fg, peak_diff, "complete"

    def process(self, rgb: np.ndarray, now_mono: float) -> bool:
        """Process one raw RGB preview frame. Returns True exactly when auto-swap capture should fire."""
        sub_rgb = _downsample_rgb(rgb, target_w=240)
        present, complete, fg_ratio, bbox, fg_mask, peak_diff, obj_reason = self._analyze_object(sub_rgb)
        self.object_present = present
        self.object_complete = complete
        self.fg_ratio = round(fg_ratio, 4)
        self.peak_diff = round(peak_diff, 1)
        self.bbox_norm = bbox

        # Frame-to-frame motion check: works for BOTH large parts and tiny components
        is_moving = False
        if self.prev_rgb is not None and self.prev_rgb.shape == sub_rgb.shape:
            step_dist = np.sqrt(np.sum((sub_rgb - self.prev_rgb) ** 2, axis=2))
            self.frame_diff = float(np.mean(step_dist))
            moved_px = step_dist > max(16.0, self.motion_thresh * 5.0)
            global_moved = float(moved_px.mean()) > 0.004
            local_moved = False
            if present:
                fg_count = int(fg_mask.sum())
                if fg_count > 0:
                    local_moved = (float((moved_px & fg_mask).sum()) / float(fg_count)) > 0.08
            is_moving = global_moved or local_moved or (self.frame_diff > self.motion_thresh * 2.2)
        else:
            self.frame_diff = 0.0
        self.prev_rgb = sub_rgb

        # Swap difference vs previous captured object (IoU + object-region RGB diff, catches tiny swaps!)
        swapped_from_ref = False
        if self.ref_rgb is not None and self.ref_rgb.shape == sub_rgb.shape and self.ref_fg_mask is not None:
            union_mask = fg_mask | self.ref_fg_mask
            inter_count = int((fg_mask & self.ref_fg_mask).sum())
            union_count = int(union_mask.sum())
            iou = (inter_count / float(union_count)) if union_count > 0 else 1.0
            if union_count > 0:
                roi_dist = np.sqrt(np.sum((sub_rgb[union_mask] - self.ref_rgb[union_mask]) ** 2, axis=1))
                self.ref_diff = float(np.mean(roi_dist))
            else:
                self.ref_diff = 0.0
            swapped_from_ref = (not present) or (iou < 0.72) or (self.ref_diff >= max(20.0, self.change_thresh * 2.0))
        else:
            self.ref_diff = 0.0

        if not self.enabled:
            self.state = "idle"
            self.status_text = "未开启"
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            return False

        # Cooldown immediately after a capture
        if self.last_trigger_ts > 0 and (now_mono - self.last_trigger_ts) < self.cooldown_sec:
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            self.state = "waiting_swap"
            self.status_text = f"已抓拍 #{self.last_capture_id or ''}，冷却中..."
            return False

        # =====================================================================
        # MODE A (Default): "motion" — Scene changes -> stays still >= hold_sec -> SNAP!
        # Zero missed tiny/white/transparent parts; guards against duplicate shots & empty desk.
        # =====================================================================
        if self.mode == "motion":
            # Measure difference vs previous captured scene (aligned for mild flicker)
            diff_vs_ref = True
            if self.ref_rgb is not None and self.ref_rgb.shape == sub_rgb.shape:
                raw_ref = sub_rgb - self.ref_rgb
                h, w = sub_rgb.shape[:2]
                bw, bh = max(4, min(10, w // 18)), max(4, min(10, h // 18))
                b_drift = np.median(
                    np.concatenate(
                        [
                            raw_ref[:bh, :, :].reshape(-1, 3),
                            raw_ref[-bh:, :, :].reshape(-1, 3),
                            raw_ref[:, :bw, :].reshape(-1, 3),
                            raw_ref[:, -bw:, :].reshape(-1, 3),
                        ],
                        axis=0,
                    ),
                    axis=0,
                )
                ref_dist = np.sqrt(np.sum((raw_ref - b_drift[None, None, :]) ** 2, axis=2))
                changed_mask = _morph_count_3x3(ref_dist > max(20.0, self.fg_thresh * 0.9), min_neighbors=4)
                changed_ratio = float(changed_mask.mean())
                self.ref_diff = round(float(np.percentile(ref_dist, 99.5)), 1)
                diff_vs_ref = changed_ratio >= 0.0005

            if is_moving:
                self.motion_armed = True
                self.stable_since = None
                self.stable_elapsed_sec = 0.0
                self.state = "moving"
                self.status_text = "检测到画面变动，等待静止..."
                return False

            if not self.motion_armed:
                # Also arm if the settled scene clearly differs from the last captured frame (e.g. instant swap)
                if self.ref_rgb is not None and diff_vs_ref and (not (self.bg_frame is not None and self.skip_empty and not present)):
                    self.motion_armed = True
                else:
                    self.stable_since = None
                    self.stable_elapsed_sec = 0.0
                    self.state = "waiting_change"
                    if self.last_capture_id:
                        self.status_text = f"已截屏 #{self.last_capture_id}，等待下次变动..."
                    else:
                        self.status_text = f"监控中：放入或更换物品后，静止 {self.hold_sec:.1f}s 自动截屏"
                    return False

            # Armed and stationary -> count hold_sec
            if self.stable_since is None:
                self.stable_since = now_mono
            elapsed = max(0.0, now_mono - self.stable_since)
            self.stable_elapsed_sec = round(elapsed, 2)
            self.state = "stabilizing"
            self.status_text = f"画面已静止 {elapsed:.1f} / {self.hold_sec:.1f}s，即将截屏"

            if elapsed >= self.hold_sec:
                # Guard 1: If user calibrated empty background & skip_empty is enabled, skip empty table
                if self.bg_frame is not None and self.skip_empty and not present:
                    self.motion_armed = False
                    self.stable_since = None
                    self.stable_elapsed_sec = 0.0
                    self.state = "waiting_change"
                    self.status_text = "检测到空台面已跳过，等待放入下一件"
                    return False

                # Guard 2: Deduplicate if a passing shadow left and the scene returned to the previous capture
                if self.ref_rgb is not None and not diff_vs_ref:
                    self.motion_armed = False
                    self.stable_since = None
                    self.stable_elapsed_sec = 0.0
                    self.state = "waiting_change"
                    self.status_text = f"画面与上一张 (#{self.last_capture_id or ''}) 相同，已跳过重复截屏"
                    return False

                self.ref_rgb = sub_rgb.copy()
                self.ref_fg_mask = fg_mask.copy()
                self.motion_armed = False
                self.change_seen = False
                self.stable_since = None
                self.stable_elapsed_sec = 0.0
                self.last_trigger_ts = now_mono
                self.trigger_count += 1
                self.state = "waiting_change"
                self.status_text = "已自动截屏，等待下次变动"
                return True

            return False

        # =====================================================================
        # MODE B (Optional): "strict" — Calibrated complete-object + edge margin check
        # =====================================================================
        # After capturing an item, require an actual swap before arming again
        if self.ref_rgb is not None and not self.change_seen:
            if swapped_from_ref:
                self.change_seen = True
            else:
                self.stable_since = None
                self.stable_elapsed_sec = 0.0
                self.state = "waiting_swap"
                self.status_text = "已抓拍当前物品，等待更换下一件"
                return False

        if not present:
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            self.state = "waiting_object"
            self.status_text = "未检测到物品，等待放入"
            return False

        if not complete:
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            self.state = "partial"
            if obj_reason == "too_large":
                self.status_text = "画面被大面积遮挡（如手部进入）"
            else:
                self.status_text = "物品靠边未完整入镜，请居中"
            return False

        if is_moving:
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            self.state = "stabilizing"
            self.status_text = "物品移动中，等待放稳..."
            return False

        if self.stable_since is None:
            self.stable_since = now_mono
        elapsed = max(0.0, now_mono - self.stable_since)
        self.stable_elapsed_sec = round(elapsed, 2)
        self.state = "stabilizing"
        self.status_text = f"完整物品已静止 {elapsed:.1f} / {self.hold_sec:.1f}s"

        if elapsed >= self.hold_sec:
            self.ref_rgb = sub_rgb.copy()
            self.ref_fg_mask = fg_mask.copy()
            self.change_seen = False
            self.stable_since = None
            self.stable_elapsed_sec = 0.0
            self.last_trigger_ts = now_mono
            self.trigger_count += 1
            self.state = "waiting_swap"
            self.status_text = "已触发自动抓拍，等待更换下一件"
            return True

        return False

    def mark_captured(self, frame_id: int) -> None:
        self.last_capture_id = frame_id
        self.status_text = f"已自动抓拍 #{frame_id}，等待更换下一件"

    def to_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "skip_empty": self.skip_empty,
            "state": self.state,
            "status_text": self.status_text,
            "hold_sec": self.hold_sec,
            "change_thresh": self.change_thresh,
            "motion_thresh": self.motion_thresh,
            "fg_thresh": self.fg_thresh,
            "edge_margin_pct": self.edge_margin_pct,
            "require_complete": self.require_complete,
            "has_bg_ref": self.bg_frame is not None,
            "bg_calib_frames": self.bg_calib_frames,
            "object_present": self.object_present,
            "object_complete": self.object_complete,
            "bbox": self.bbox_norm,
            "fg_ratio": self.fg_ratio,
            "peak_diff": self.peak_diff,
            "frame_diff": round(self.frame_diff, 2),
            "ref_diff": round(self.ref_diff, 2),
            "stable_elapsed_sec": self.stable_elapsed_sec,
            "trigger_count": self.trigger_count,
            "last_capture_id": self.last_capture_id,
        }


# =============================================================================
# Core Camera & Interactive Capture Service
# =============================================================================


class CameraService:
    """Thread-safe camera manager + live MJPEG preview + fixed-interval & interactive capture."""

    def __init__(
        self,
        backend: str = "huaray",
        preferred_serial: str | None = None,
        webcam_index: int = 0,
        ui_url: str = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/",
        allow_auto_popup: bool = True,
        allow_explicit_popup: bool = True,
        allow_popup: bool | None = None,
        idle_release_sec: float = DEFAULT_IDLE_RELEASE_SEC,
    ) -> None:
        self._lock = threading.RLock()
        self._capture_cond = threading.Condition(self._lock)
        self._interactive_cond = threading.Condition(self._lock)

        self._backend = backend if backend in ("huaray", "webcam", "sim") else "huaray"
        self._preferred_serial = preferred_serial
        self._webcam_index = int(webcam_index)
        self._ui_url = ui_url.rstrip("/") + "/"
        self._allow_auto_popup = bool(allow_auto_popup)
        self._allow_explicit_popup = bool(allow_explicit_popup if allow_popup is None else allow_popup)
        self._idle_release_sec = max(0.0, float(idle_release_sec))
        self._ui_close_grace_sec = 2.5
        self._ui_close_wake_sec = 1.5

        self._huaray_mod: Any = None
        self._sdk_dll: str = _locate_huaray_sdk_dll() or ""
        self._camera: Any = None
        self._connected = False
        self._auto_released = False
        self._device_info: dict[str, Any] = {}
        self._last_error: str | None = None

        self._exposure_range = DEFAULT_EXPOSURE_RANGE
        self._gain_range = DEFAULT_GAIN_RANGE
        self._exposure_us = DEFAULT_EXPOSURE_US
        self._gain = DEFAULT_GAIN
        self._interval_sec = DEFAULT_INTERVAL_SEC
        self._auto_capture = False
        self._last_auto_ts = 0.0

        self._preview_jpeg: bytes | None = None
        self._preview_mime = "image/jpeg"
        self._preview_seq = 0
        self._preview_fps = 0.0

        self._capture_seq = 0
        self._history: collections.deque[CapturedFrame] = collections.deque(maxlen=MAX_HISTORY)

        # Auto-capture on item swap once a complete object stays stationary >= hold_sec
        self._auto_swap = AutoSwapDetector()

        # Continuous white balance (hardware BalanceWhiteAuto + software Gray-World fallback)
        self._wb = WhiteBalanceProcessor(enabled=True)

        # Interactive popup, pin-on-top & idle auto-release state
        self._ui_clients: dict[str, float] = {}
        self._last_ui_heartbeat = 0.0
        self._ui_closed_ts = 0.0
        self._last_activity_ts = time.monotonic()
        self._interactive_requests: dict[str, InteractiveCaptureRequest] = {}
        self._active_interactive_id: str | None = None
        self._popup_hwnd: int | None = None
        self._window_pinned: bool = True
        self._close_confirm_active: bool = False
        self._allow_close_confirm: bool = bool(allow_explicit_popup)

        self._stop_event = threading.Event()
        self._worker = threading.Thread(target=self._run_loop, name="camera-worker", daemon=True)

        CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        self._worker.start()

    @property
    def ui_url(self) -> str:
        with self._lock:
            return self._ui_url

    def set_ui_url(self, ui_url: str) -> None:
        with self._lock:
            self._ui_url = ui_url.rstrip("/") + "/"

    def touch_activity(self) -> None:
        self._last_activity_ts = time.monotonic()

    def note_ui_heartbeat(self, client_id: str | None = None) -> None:
        now = time.monotonic()
        cid = (client_id or "").strip() or "_default"
        with self._lock:
            self._ui_clients[cid] = now
            self._last_ui_heartbeat = now
            self._last_activity_ts = now
            self._ui_closed_ts = 0.0
            if self._active_interactive_id:
                req = self._interactive_requests.get(self._active_interactive_id)
                if req and req.status == "pending" and req.window_closed:
                    req.window_closed = False

    def note_ui_closed(
        self,
        client_id: str | None = None,
        is_popup: bool = False,
        had_gesture: bool = True,
    ) -> None:
        now = time.monotonic()
        cid = (client_id or "").strip()
        need_confirm = False
        has_pending = False
        pending_req_id: str | None = None
        with self._lock:
            if cid:
                self._ui_clients.pop(cid, None)
            else:
                self._ui_clients.clear()
            if not self._ui_clients:
                self._last_ui_heartbeat = 0.0
            self._ui_closed_ts = now
            active_req = (
                self._interactive_requests.get(self._active_interactive_id)
                if self._active_interactive_id
                else None
            )
            has_pending = bool(active_req and active_req.status == "pending")
            pending_req_id = active_req.request_id if has_pending and active_req else None
            # When Edge/Chrome skipped beforeunload (no prior click in the popup), ask via native Win32 MessageBox
            if (
                sys.platform == "win32"
                and self._allow_close_confirm
                and is_popup
                and not had_gesture
                and not self._ui_clients
                and not self._close_confirm_active
                and (has_pending or self._connected)
            ):
                self._close_confirm_active = True
                need_confirm = True
            self._interactive_cond.notify_all()

        if need_confirm:
            threading.Thread(
                target=self._run_close_confirm_guard,
                args=(pending_req_id, has_pending),
                name="popup-close-confirm",
                daemon=True,
            ).start()

    def _run_close_confirm_guard(self, pending_req_id: str | None, has_pending: bool) -> None:
        try:
            # Short wait to skip F5 refreshes (which reconnect within ~0.3s)
            time.sleep(0.55)
            if self.is_ui_active():
                return
            confirmed_close = _confirm_close_dialog_win32(has_pending_capture=has_pending)
            if confirmed_close:
                with self._lock:
                    if pending_req_id:
                        req = self._interactive_requests.get(pending_req_id)
                        if req and req.status == "pending":
                            req.status = "cancelled"
                            req.user_note = "用户确认关闭预览小窗"
                            req.updated_at = time.time()
                    self._ui_closed_ts = time.monotonic()
                    self._interactive_cond.notify_all()
            else:
                # User clicked No (accidental close!) -> immediately reopen right-docked pinned mini-window!
                if pending_req_id:
                    try:
                        self.reopen_interactive(pending_req_id)
                        return
                    except Exception:
                        pass
                try:
                    self.ensure_connected()
                except Exception:
                    pass
                self.open_preview()
        finally:
            with self._lock:
                self._close_confirm_active = False
                self._interactive_cond.notify_all()

    def set_window_pinned(self, pinned: bool | None = None) -> dict[str, Any]:
        with self._lock:
            target = (not self._window_pinned) if pinned is None else bool(pinned)
            self._window_pinned = target
            hwnd = self._popup_hwnd

        applied = False
        if sys.platform == "win32":
            if not hwnd:
                found = _enum_titled_windows_win32("华睿相机工作台", prefer_app_window=True)
                if found:
                    hwnd = found[-1]
                    with self._lock:
                        self._popup_hwnd = hwnd
            if hwnd:
                applied = _set_window_topmost_win32(hwnd, pinned=target, geometry=None)
                if not applied:
                    # Retry with freshly enumerated HWND in case window recreated
                    found = _enum_titled_windows_win32("华睿相机工作台", prefer_app_window=True)
                    if found:
                        hwnd = found[-1]
                        with self._lock:
                            self._popup_hwnd = hwnd
                        applied = _set_window_topmost_win32(hwnd, pinned=target, geometry=None)
        return {"pinned": self._window_pinned, "applied": applied, "has_window": bool(hwnd)}

    def is_ui_active(self, stale_sec: float = 3.5) -> bool:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, ts in self._ui_clients.items() if (now - ts) > stale_sec]
            for k in stale:
                self._ui_clients.pop(k, None)
            return bool(self._ui_clients)

    def configure_idle_release(self, idle_release_sec: float | None = None) -> dict[str, Any]:
        with self._lock:
            if idle_release_sec is not None:
                self._idle_release_sec = max(0.0, min(3600.0, float(idle_release_sec)))
            self.touch_activity()
            return self.status()

    def ensure_connected(self) -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            if self._connected:
                return self.status()
            return self.connect()

    def _clamp_params(self, exposure_us: float, gain: float) -> tuple[float, float]:
        emin, emax = self._exposure_range
        gmin, gmax = self._gain_range
        exp = max(emin, min(emax, float(exposure_us)))
        g = round(max(gmin, min(gmax, float(gain))), 2)
        return exp, g

    def list_devices(self, backend: str | None = None) -> list[dict[str, Any]]:
        target_backend = backend or self._backend
        if target_backend == "sim":
            return [
                {
                    "index": 0,
                    "backend": "sim",
                    "model": "SIM-IMV-Demo (仿真测试模式)",
                    "serial": "SIM-0001",
                    "ip": "127.0.0.1",
                    "transport": "Simulator",
                }
            ]
        if target_backend == "webcam":
            if not HAS_CV2:
                raise RuntimeError("枚举普通 USB 摄像头需要 opencv-python（pip install opencv-python）。")
            return [
                {
                    "index": self._webcam_index,
                    "backend": "webcam",
                    "model": f"USB Webcam #{self._webcam_index}",
                    "serial": f"WEBCAM-{self._webcam_index}",
                    "ip": "local",
                    "transport": "UVC/DirectShow",
                }
            ]
        mod, dll = _load_huaray_module()
        self._huaray_mod = mod
        self._sdk_dll = dll
        return [
            {
                "index": d.index,
                "backend": "huaray",
                "model": d.model,
                "serial": d.serial,
                "ip": d.ip,
                "transport": d.transport,
            }
            for d in mod.list_huaray_devices()
        ]

    def connect(
        self,
        serial: str | None = None,
        simulate: bool | None = None,
        backend: str | None = None,
        webcam_index: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if backend in ("huaray", "webcam", "sim"):
                self._backend = backend
            elif simulate is not None:
                self._backend = "sim" if simulate else "huaray"
            if webcam_index is not None:
                self._webcam_index = int(webcam_index)

            self._disconnect_locked()
            target_serial = serial or self._preferred_serial

            if self._backend == "sim":
                self._exposure_range = DEFAULT_EXPOSURE_RANGE
                self._gain_range = DEFAULT_GAIN_RANGE
                self._exposure_us, self._gain = self._clamp_params(self._exposure_us, self._gain)
                cam = SimulatedCamera()
                info = cam.open(self._exposure_us, self._gain)
                self._camera = cam
                self._device_info = info
                self._connected = True
                self._auto_released = False
                self._ui_closed_ts = 0.0
                self._last_error = None
                self.touch_activity()
                return self.status()

            if self._backend == "webcam":
                try:
                    self._exposure_range = DEFAULT_EXPOSURE_RANGE
                    self._gain_range = DEFAULT_GAIN_RANGE
                    cam = WebcamCamera(index=self._webcam_index)
                    info = cam.open(self._exposure_us, self._gain)
                    self._camera = cam
                    self._device_info = info
                    self._connected = True
                    self._auto_released = False
                    self._ui_closed_ts = 0.0
                    self._last_error = None
                    self.touch_activity()
                    return self.status()
                except Exception as exc:
                    self._last_error = str(exc)
                    self._connected = False
                    self._camera = None
                    raise RuntimeError(self._last_error) from exc

            # Real Huaray IMV camera
            try:
                mod, dll = _load_huaray_module()
                self._huaray_mod = mod
                self._sdk_dll = dll
                devices = mod.list_huaray_devices()
                if not devices:
                    raise RuntimeError("未枚举到华睿工业相机。请检查相机供电与网线/USB 连接，或先在 MV Viewer 中点击「断开」释放相机后再试。")
                chosen = devices[0]
                if target_serial:
                    for d in devices:
                        if d.serial == target_serial:
                            chosen = d
                            break
                cam = mod.HuarayCamera()
                exp_init, gain_init = self._clamp_params(self._exposure_us, self._gain)
                params = mod.CameraParams(
                    exposure_us=exp_init,
                    gain=gain_init,
                    trigger_mode="software",
                    extra={"timeout_ms": 2000},
                )
                cam.open(serial=chosen.serial, params=params)
                self._exposure_range, self._gain_range = _probe_huaray_ranges(mod, cam)
                if self._wb.enabled:
                    self._wb.hw_mode = _apply_hw_white_balance(mod, cam, "Continuous")
                    if self._wb.using_hw:
                        self._wb.reset_sw_gains()
                else:
                    self._wb.hw_mode = _apply_hw_white_balance(mod, cam, "Off")
                try:
                    cur = cam.get_current_params()
                    self._exposure_us = float(cur.exposure_us)
                    self._gain = float(cur.gain)
                except Exception:
                    self._exposure_us, self._gain = exp_init, gain_init
                self._camera = cam
                self._device_info = {
                    "model": chosen.model,
                    "serial": chosen.serial,
                    "ip": chosen.ip,
                    "transport": chosen.transport,
                }
                self._connected = True
                self._auto_released = False
                self._ui_closed_ts = 0.0
                self._last_error = None
                self.touch_activity()
            except Exception as exc:
                err_txt = str(exc)
                if "MV Viewer" not in err_txt:
                    err_txt = f"{err_txt}（若 MV Viewer 正在连接该相机，请先在 MV Viewer 点「断开」后再试）"
                self._last_error = err_txt
                self._connected = False
                self._camera = None
                raise RuntimeError(self._last_error) from exc
            return self.status()

    def _disconnect_locked(self) -> None:
        self._auto_capture = False
        self._auto_swap.enabled = False
        self._connected = False
        self._preview_fps = 0.0
        cam, self._camera = self._camera, None
        if cam is not None:
            try:
                cam.close()
            except Exception:
                pass
        self._device_info = {}

    def disconnect(self) -> dict[str, Any]:
        with self._lock:
            self._disconnect_locked()
            self._auto_released = False
            self._ui_closed_ts = 0.0
            self._last_error = None
            return self.status()

    def set_params(self, exposure_us: float | None = None, gain: float | None = None) -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            new_exp = self._exposure_us if exposure_us is None else float(exposure_us)
            new_gain = self._gain if gain is None else float(gain)
            new_exp, new_gain = self._clamp_params(new_exp, new_gain)

            if self._connected and self._camera is not None:
                try:
                    if self._backend in ("sim", "webcam"):
                        self._camera.apply_params(new_exp, new_gain)
                    else:
                        params = self._huaray_mod.CameraParams(
                            exposure_us=new_exp,
                            gain=new_gain,
                            trigger_mode="software",
                            extra={"timeout_ms": 2000},
                        )
                        self._camera.apply_params(params)
                        cur = self._camera.get_current_params()
                        new_exp = float(cur.exposure_us)
                        new_gain = float(cur.gain)
                    self._last_error = None
                except Exception as exc:
                    self._last_error = f"设置相机参数失败：{exc}"
                    raise RuntimeError(self._last_error) from exc

            self._exposure_us = new_exp
            self._gain = new_gain
            return self.status()

    def configure_wb(
        self,
        enabled: bool | None = None,
        calibrate_once: bool = False,
        dehaze: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            if dehaze is not None:
                self._wb.dehaze = bool(dehaze)
            if calibrate_once:
                if not self._connected or self._camera is None:
                    raise RuntimeError("相机尚未连接，无法执行一键白平衡校准。")
                if self._backend == "huaray":
                    hw_res = _apply_hw_white_balance(self._huaray_mod, self._camera, "Once")
                    self._wb.hw_mode = hw_res
                    if self._wb.using_hw:
                        # Hardware BalanceWhiteAuto=Once converges over 2-3 frames; never overlay SW gains on top!
                        self._wb.reset_sw_gains()
                        self._wb.enabled = True
                        self._wb.locked = True
                        for _ in range(3):
                            try:
                                self._grab_raw_rgb_locked()
                            except Exception:
                                break
                            time.sleep(0.05)
                        return self.status()
                # Software fallback only when hardware BalanceWhiteAuto is unsupported (e.g. webcam)
                raw = self._grab_raw_rgb_locked()
                self._wb.calibrate_once_sw(raw)
                return self.status()
            if enabled is not None:
                if self._connected and self._camera is not None and self._backend == "huaray":
                    self._wb.hw_mode = _apply_hw_white_balance(
                        self._huaray_mod,
                        self._camera,
                        "Continuous" if enabled else "Off",
                    )
                self._wb.set_enabled(bool(enabled), unlock=True)
            return self.status()

    def configure_capture(self, auto_capture: bool | None = None, interval_sec: float | None = None) -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            if interval_sec is not None:
                self._interval_sec = round(max(INTERVAL_MIN_SEC, min(INTERVAL_MAX_SEC, float(interval_sec))), 2)
            if auto_capture is not None:
                if auto_capture and not self._connected:
                    self.connect()
                self._auto_capture = bool(auto_capture)
                if self._auto_capture:
                    self._last_auto_ts = 0.0
            return self.status()

    def configure_auto_swap(
        self,
        enabled: bool | None = None,
        mode: str | None = None,
        skip_empty: bool | None = None,
        hold_sec: float | None = None,
        change_thresh: float | None = None,
        motion_thresh: float | None = None,
        fg_thresh: float | None = None,
        edge_margin_pct: float | None = None,
        require_complete: bool | None = None,
        calibrate_bg: bool = False,
        clear_bg: bool = False,
        reset: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            if (enabled or calibrate_bg) and not self._connected:
                self.connect()
            if calibrate_bg:
                if not self._connected or self._camera is None:
                    raise RuntimeError("相机尚未连接，无法采集背景基准。")
                bg_frames: list[np.ndarray] = []
                sample_count = 1 if self._backend == "sim" else 5
                for i in range(sample_count):
                    bg_frames.append(self._grab_raw_rgb_locked())
                    if i + 1 < sample_count:
                        time.sleep(0.04)
                self._auto_swap.set_background_frames(
                    bg_frames,
                    exposure_us=self._exposure_us,
                    gain=self._gain,
                )
            if clear_bg:
                self._auto_swap.clear_background()
            if reset:
                self._auto_swap.reset_waiting()
            self._auto_swap.configure(
                enabled=enabled,
                mode=mode,
                skip_empty=skip_empty,
                hold_sec=hold_sec,
                change_thresh=change_thresh,
                motion_thresh=motion_thresh,
                fg_thresh=fg_thresh,
                edge_margin_pct=edge_margin_pct,
                require_complete=require_complete,
            )
            return self.status()

    def _grab_raw_rgb_locked(self) -> np.ndarray:
        if not self._connected or self._camera is None:
            raise RuntimeError("相机未连接。")
        if self._backend in ("sim", "webcam"):
            return self._camera.capture_rgb()
        res = self._camera.capture_frame("rgb8")
        return res.image

    def _grab_rgb_locked(self) -> np.ndarray:
        raw = self._grab_raw_rgb_locked()
        if self._backend == "sim":
            return raw
        return self._wb.apply(raw, update_gains=True)

    def _save_captured_frame_locked(self, rgb: np.ndarray, reason: str) -> CapturedFrame:
        self._capture_seq += 1
        fid = self._capture_seq
        now = time.time()
        ts_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        file_ts = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S_%f")[:-3]

        full_bytes, full_mime, ext, orig_w, orig_h = encode_image(rgb, max_side=None, quality=92)
        mcp_bytes, mcp_mime, _, mcp_w, mcp_h = encode_image(rgb, max_side=1280, quality=85)

        target_path = CAPTURE_DIR / f"frame_{fid:05d}_{file_ts}{ext}"
        saved_path, save_warn = _write_bytes_resilient(target_path, full_bytes)
        _write_latest_best_effort(CAPTURE_DIR, ext, full_bytes)

        if len(self._history) == MAX_HISTORY:
            oldest = self._history[0]
            if oldest.file_path and not oldest.file_path.startswith("("):
                try:
                    Path(oldest.file_path).unlink(missing_ok=True)
                except OSError:
                    pass

        item = CapturedFrame(
            frame_id=fid,
            timestamp=ts_str,
            unix_ts=now,
            trigger_reason=reason,
            width=orig_w,
            height=orig_h,
            exposure_us=self._exposure_us,
            gain=self._gain,
            file_path=saved_path or "(内存缓存，磁盘写入暂被占用)",
            mime_type=full_mime,
            mcp_bytes=mcp_bytes,
            mcp_mime=mcp_mime,
            mcp_width=mcp_w,
            mcp_height=mcp_h,
            save_warning=save_warn,
        )
        self._history.append(item)
        self._capture_cond.notify_all()
        return item

    def snap_now(self, reason: str = "manual") -> CapturedFrame:
        with self._lock:
            self.touch_activity()
            if not self._connected:
                self.connect()
            rgb = self._grab_rgb_locked()
            prev_bytes, prev_mime, _, _, _ = encode_image(rgb, max_side=960, quality=75)
            self._preview_jpeg = prev_bytes
            self._preview_mime = prev_mime
            self._preview_seq += 1
            return self._save_captured_frame_locked(rgb, reason)

    def get_latest_frame(self, auto_snap_if_empty: bool = True) -> CapturedFrame:
        with self._lock:
            self.touch_activity()
            if self._history:
                return self._history[-1]
            if not auto_snap_if_empty:
                raise RuntimeError("当前尚无已抓拍图像，请先开启连续抓拍或执行单帧抓拍。")
            return self.snap_now(reason="mcp_snap")

    def get_recent_frames(self, count: int = 3) -> list[CapturedFrame]:
        count = max(1, min(INTERACTIVE_MAX_COUNT, int(count)))
        with self._lock:
            self.touch_activity()
            if not self._history:
                if not self._connected:
                    self.connect()
                if self._connected:
                    self.snap_now(reason="mcp_snap")
            return list(self._history)[-count:]

    def wait_next_frame(self, after_frame_id: int | None = None, timeout_sec: float = 15.0) -> CapturedFrame:
        timeout_sec = max(1.0, min(MCP_MAX_WAIT_SEC, float(timeout_sec)))
        deadline = time.monotonic() + timeout_sec
        with self._lock:
            self.touch_activity()
            if not self._connected:
                self.connect()
            target_after = self._capture_seq if after_frame_id is None else int(after_frame_id)
            if not self._auto_capture and not self._auto_swap.enabled:
                wait_s = min(timeout_sec, self._interval_sec)
                self._capture_cond.wait(timeout=wait_s)
                if self._history and self._history[-1].frame_id > target_after:
                    return self._history[-1]
                return self.snap_now(reason="mcp_snap")

            while True:
                if self._history and self._history[-1].frame_id > target_after:
                    return self._history[-1]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"等待下一帧超时（{timeout_sec:.1f}s），请检查相机连接和抓拍间隔设置。")
                self._capture_cond.wait(timeout=remaining)

    # -------------------------------------------------------------------------
    # Interactive Capture Confirmation Popup Engine
    # -------------------------------------------------------------------------

    def _remember_popup_hwnd(self, hwnd: int) -> None:
        with self._lock:
            self._popup_hwnd = int(hwnd)

    def open_preview(self, query: str = "") -> dict[str, Any]:
        url = self._ui_url + (f"?{query}" if query else "")
        if not self._allow_explicit_popup:
            return {"opened": False, "mode": "suppressed", "url": url}
        return launch_preview_window(
            url,
            app_mode=True,
            right_dock=True,
            pinned=self._window_pinned,
            on_hwnd_found=self._remember_popup_hwnd,
        )

    def ensure_preview_open(self, query: str = "", force: bool = False) -> dict[str, Any]:
        """Smart Dual-Mode wakeup: reuse open embedded/mini workbench, or pop right-docked mini-window once."""
        url = self._ui_url + (f"?{query}" if query else "")
        if not self._allow_explicit_popup:
            return {"opened": False, "mode": "suppressed", "url": url}
        if not force and self.is_ui_active():
            return {"opened": False, "mode": "already_open", "url": url}
        if not force and not self._allow_auto_popup:
            return {"opened": False, "mode": "skipped", "url": url}
        return self.open_preview(query=query)

    def create_interactive_request(
        self,
        prompt: str = "",
        default_mode: str = "single",
        default_count: int = 1,
        default_interval_sec: float = 2.0,
        auto_popup: bool | None = None,
        force_popup: bool = False,
    ) -> tuple[InteractiveCaptureRequest, dict[str, Any]]:
        mode = default_mode if default_mode in ("single", "interval", "latest") else "single"
        count = max(1, min(INTERACTIVE_MAX_COUNT, int(default_count)))
        interval = round(max(0.5, min(15.0, float(default_interval_sec))), 2)
        if mode == "interval" and count < 2:
            count = 3

        # On-demand auto-connect when server is in standby/auto-released mode
        self.ensure_connected()

        req_id = uuid.uuid4().hex[:8]
        req = InteractiveCaptureRequest(
            request_id=req_id,
            prompt=(prompt or "AI 请求获取实时画面，请调整好工件与曝光后选择拍摄方式并确认").strip(),
            default_mode=mode,
            default_count=count,
            default_interval_sec=interval,
        )

        with self._lock:
            self.touch_activity()
            # Mark any previous pending request as superseded so only one decision bar shows
            if self._active_interactive_id:
                prev = self._interactive_requests.get(self._active_interactive_id)
                if prev and prev.status == "pending":
                    prev.status = "superseded"
                    prev.updated_at = time.time()
            self._interactive_requests[req_id] = req
            self._active_interactive_id = req_id
            # Keep memory bounded
            if len(self._interactive_requests) > 30:
                oldest_key = next(iter(self._interactive_requests))
                if oldest_key != req_id:
                    self._interactive_requests.pop(oldest_key, None)
            self._interactive_cond.notify_all()
            ui_active = self.is_ui_active()

        want_popup = self._allow_auto_popup if auto_popup is None else bool(auto_popup)
        popup_info: dict[str, Any] = {
            "opened": False,
            "mode": "already_open" if ui_active else "skipped",
            "url": self._ui_url,
        }
        if (want_popup or force_popup) and (force_popup or not ui_active):
            if self._allow_explicit_popup:
                popup_info = self.open_preview(query=f"capture_req={req_id}")
            else:
                popup_info = {"opened": False, "mode": "suppressed", "url": self._ui_url}
        return req, popup_info

    def get_active_interactive(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._active_interactive_id:
                return None
            req = self._interactive_requests.get(self._active_interactive_id)
            if not req or req.status not in ("pending", "capturing"):
                return None
            return req.to_public()

    def confirm_interactive(
        self,
        request_id: str,
        mode: str = "single",
        count: int = 1,
        interval_sec: float = 2.0,
        note: str = "",
    ) -> dict[str, Any]:
        chosen_mode = mode if mode in ("single", "interval", "latest") else "single"
        chosen_count = max(1, min(INTERACTIVE_MAX_COUNT, int(count)))
        chosen_interval = round(max(0.5, min(15.0, float(interval_sec))), 2)
        if chosen_mode == "single":
            chosen_count = 1
        elif chosen_mode == "latest":
            chosen_count = 1

        with self._lock:
            self.touch_activity()
            req = self._interactive_requests.get(request_id)
            if req is None:
                raise KeyError(f"未找到拍摄请求：{request_id}")
            if req.status != "pending":
                raise RuntimeError(f"该拍摄请求当前状态为 {req.status}，无法重复确认。")
            req.status = "capturing"
            req.chosen_mode = chosen_mode
            req.chosen_count = chosen_count
            req.chosen_interval_sec = chosen_interval
            req.user_note = (note or "").strip()
            req.progress_done = 0
            req.progress_total = chosen_count
            req.updated_at = time.time()
            self._interactive_cond.notify_all()
            snapshot = req.to_public()

        # Run capture asynchronously so the browser button never hangs and live preview keeps flowing
        threading.Thread(
            target=self._execute_interactive_capture,
            args=(request_id,),
            name=f"interactive-cap-{request_id}",
            daemon=True,
        ).start()
        return snapshot

    def _execute_interactive_capture(self, request_id: str) -> None:
        with self._lock:
            req = self._interactive_requests.get(request_id)
            if req is None:
                return
            mode = req.chosen_mode or "single"
            count = req.chosen_count
            interval = req.chosen_interval_sec

        captured: list[CapturedFrame] = []
        try:
            if mode == "latest":
                frame = self.get_latest_frame(auto_snap_if_empty=True)
                captured.append(frame)
                with self._lock:
                    req.progress_done = 1
                    req.updated_at = time.time()
            else:
                for idx in range(count):
                    # Allow user to cancel mid-burst
                    with self._lock:
                        if req.status == "cancelled":
                            return
                    frame = self.snap_now(reason="interactive")
                    captured.append(frame)
                    with self._lock:
                        req.progress_done = idx + 1
                        req.frames = list(captured)
                        req.updated_at = time.time()
                    if idx + 1 < count:
                        # Wait without holding camera lock so live preview stays ~10 FPS
                        end_t = time.monotonic() + interval
                        while time.monotonic() < end_t:
                            if self._stop_event.is_set():
                                return
                            with self._lock:
                                if req.status == "cancelled":
                                    return
                            time.sleep(min(0.1, max(0.01, end_t - time.monotonic())))

            with self._lock:
                if req.status != "cancelled":
                    req.frames = captured
                    req.status = "completed"
                    req.updated_at = time.time()
                self._interactive_cond.notify_all()
        except Exception as exc:
            with self._lock:
                req.error = str(exc)
                req.status = "failed"
                req.updated_at = time.time()
                self._interactive_cond.notify_all()

    def cancel_interactive(self, request_id: str, note: str = "") -> dict[str, Any]:
        with self._lock:
            self.touch_activity()
            req = self._interactive_requests.get(request_id)
            if req is None:
                raise KeyError(f"未找到拍摄请求：{request_id}")
            if req.status in ("pending", "capturing"):
                req.status = "cancelled"
                if note:
                    req.user_note = note.strip()
                req.updated_at = time.time()
                self._interactive_cond.notify_all()
            return req.to_public()

    def reopen_interactive(self, request_id: str) -> dict[str, Any]:
        """Re-wake standby camera and re-pop the mini-window for a still-pending interactive request."""
        with self._lock:
            req = self._interactive_requests.get(request_id)
            if req is None:
                raise KeyError(f"未找到拍摄请求：{request_id}")
            if req.status != "pending":
                return {"opened": False, "mode": "not_pending", "url": self._ui_url}
            req.window_closed = False
            req.created_mono = time.monotonic()
            self._ui_closed_ts = 0.0
            self.touch_activity()
            ui_active = self.is_ui_active()

        self.ensure_connected()
        if ui_active:
            return {"opened": False, "mode": "already_open", "url": self._ui_url}
        return self.open_preview(query=f"capture_req={request_id}")

    def wait_interactive_result(self, request_id: str, timeout_sec: float = MCP_MAX_WAIT_SEC) -> InteractiveCaptureRequest:
        wait_limit = max(1.0, min(MCP_MAX_WAIT_SEC, float(timeout_sec)))
        deadline = time.monotonic() + wait_limit
        with self._lock:
            req = self._interactive_requests.get(request_id)
            if req is None:
                raise KeyError(f"未找到拍摄请求：{request_id}")
            while req.status in ("pending", "capturing"):
                now_mono = time.monotonic()
                # Wake up quickly (~1.5s) if user closed the preview window while waiting (and no close-confirm dialog is open)
                if (
                    req.status == "pending"
                    and not self._close_confirm_active
                    and self._ui_closed_ts > req.created_mono
                    and (now_mono - self._ui_closed_ts) >= self._ui_close_wake_sec
                    and not self.is_ui_active()
                ):
                    req.window_closed = True
                    break
                remaining = deadline - now_mono
                if remaining <= 0:
                    break
                self._interactive_cond.wait(timeout=min(remaining, 0.25))
            return req

    # -------------------------------------------------------------------------
    # Status, History & Preview Worker
    # -------------------------------------------------------------------------

    def get_capture_by_id(self, frame_id: int) -> CapturedFrame | None:
        with self._lock:
            for item in self._history:
                if item.frame_id == frame_id:
                    return item
            return None

    def get_preview_frame(self) -> tuple[bytes | None, str, int]:
        with self._lock:
            return self._preview_jpeg, self._preview_mime, self._preview_seq

    def status(self) -> dict[str, Any]:
        with self._lock:
            latest = self._history[-1].to_meta() if self._history else None
            active_req = None
            if self._active_interactive_id:
                r = self._interactive_requests.get(self._active_interactive_id)
                if r and r.status in ("pending", "capturing"):
                    active_req = r.to_public()
            auto_swap_st = self._auto_swap.to_status()
            if (
                self._auto_swap.bg_frame is not None
                and self._auto_swap.bg_exposure_us is not None
                and (
                    abs(self._auto_swap.bg_exposure_us - self._exposure_us) > 1.0
                    or abs((self._auto_swap.bg_gain or self._gain) - self._gain) > 0.05
                )
            ):
                auto_swap_st["bg_stale_hint"] = "曝光或增益已变，建议清空台面重新点空背景"
            return {
                "version": VERSION,
                "connected": self._connected,
                "backend": self._backend,
                "simulate": self._backend == "sim",
                "has_pillow": HAS_PIL,
                "has_opencv": HAS_CV2,
                "device": dict(self._device_info),
                "sdk_dll": self._sdk_dll,
                "exposure_us": self._exposure_us,
                "exposure_range": [self._exposure_range[0], self._exposure_range[1]],
                "gain": self._gain,
                "gain_range": [self._gain_range[0], self._gain_range[1]],
                "auto_capture": self._auto_capture,
                "auto_swap": auto_swap_st,
                "white_balance": self._wb.to_status(),
                "interval_sec": self._interval_sec,
                "interval_range": [INTERVAL_MIN_SEC, INTERVAL_MAX_SEC],
                "preview_fps": round(self._preview_fps, 1),
                "total_captured": self._capture_seq,
                "history_count": len(self._history),
                "capture_dir": str(CAPTURE_DIR),
                "ui_url": self._ui_url,
                "ui_active": self.is_ui_active(),
                "window_pinned": self._window_pinned,
                "idle_release_sec": self._idle_release_sec,
                "auto_released": self._auto_released,
                "latest_frame": latest,
                "active_interactive": active_req,
                "last_error": self._last_error,
            }

    def history_meta(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)[-max(1, min(MAX_HISTORY, limit)) :]
            return [item.to_meta() for item in reversed(items)]

    def _run_loop(self) -> None:
        last_fps_ts = time.monotonic()
        fps_frames = 0
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            with self._lock:
                if self._connected and self._camera is not None:
                    try:
                        raw_rgb = self._grab_raw_rgb_locked()
                        rgb = raw_rgb if self._backend == "sim" else self._wb.apply(raw_rgb, update_gains=True)
                        prev_bytes, prev_mime, _, _, _ = encode_image(rgb, max_side=960, quality=72)
                        self._preview_jpeg = prev_bytes
                        self._preview_mime = prev_mime
                        self._preview_seq += 1
                        fps_frames += 1

                        now_mono = time.monotonic()
                        if now_mono - last_fps_ts >= 1.0:
                            self._preview_fps = fps_frames / (now_mono - last_fps_ts)
                            fps_frames = 0
                            last_fps_ts = now_mono

                        warn_msg: str | None = None
                        if self._auto_capture and (now_mono - self._last_auto_ts >= self._interval_sec):
                            frame = self._save_captured_frame_locked(rgb, reason="interval")
                            self._last_auto_ts = now_mono
                            warn_msg = frame.save_warning

                        if self._auto_swap.enabled and self._auto_swap.process(raw_rgb, now_mono):
                            swap_frame = self._save_captured_frame_locked(rgb, reason="auto_swap")
                            self._auto_swap.mark_captured(swap_frame.frame_id)
                            warn_msg = swap_frame.save_warning or warn_msg

                        self._last_error = warn_msg
                    except Exception as exc:
                        self._last_error = f"采图异常：{exc}"

                # Automatic camera release when idle / after closing preview window (frees camera for MV Viewer)
                if self._connected and self._idle_release_sec > 0:
                    now_mono = time.monotonic()
                    active_req = (
                        self._interactive_requests.get(self._active_interactive_id)
                        if self._active_interactive_id
                        else None
                    )
                    has_interactive = bool(
                        active_req
                        and (
                            active_req.status == "capturing"
                            or (active_req.status == "pending" and not active_req.window_closed)
                        )
                    )
                    busy = (
                        self.is_ui_active()
                        or self._close_confirm_active
                        or self._auto_capture
                        or self._auto_swap.enabled
                        or has_interactive
                    )
                    if not busy:
                        closed_ready = (
                            self._ui_closed_ts > 0.0
                            and (now_mono - self._ui_closed_ts) >= self._ui_close_grace_sec
                            and self._last_ui_heartbeat < self._ui_closed_ts
                            and (now_mono - self._last_activity_ts) >= self._ui_close_grace_sec
                        )
                        idle_ready = (now_mono - self._last_activity_ts) >= self._idle_release_sec
                        if closed_ready or idle_ready:
                            self._disconnect_locked()
                            self._auto_released = True
                            self._ui_closed_ts = 0.0
                            self._last_error = None
            elapsed = time.monotonic() - t0
            sleep_for = max(0.02, PREVIEW_LOOP_SEC - elapsed)
            self._stop_event.wait(sleep_for)

    def shutdown(self) -> None:
        self._stop_event.set()
        self._worker.join(timeout=2.0)
        self.disconnect()


# =============================================================================
# Streamable HTTP MCP Protocol Implementation
# =============================================================================

MCP_TOOLS = [
    {
        "name": "camera_status",
        "description": "获取相机连接状态、当前后端（huaray/webcam/sim）、型号/IP、硬件曝光与增益合法范围、固定间隔抓拍状态及最新帧信息。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "camera_connect",
        "description": "连接或断开相机。默认连接真实华睿工业相机（backend='huaray'）；仅在无华睿相机时可显式指定 backend='webcam' 或 backend='sim'。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["connect", "disconnect"], "default": "connect"},
                "backend": {"type": "string", "enum": ["huaray", "webcam", "sim"], "description": "相机后端：huaray（华睿真机）、webcam（普通USB摄像头）、sim（仿真测试）"},
                "serial": {"type": "string", "description": "可选，指定华睿相机序列号；留空自动选择第一台"},
                "webcam_index": {"type": "integer", "minimum": 0, "default": 0, "description": "可选，USB 摄像头编号（默认 0）"},
                "simulate": {"type": "boolean", "description": "兼容参数：设为 true 等同于 backend='sim'"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "camera_set_params",
        "description": "热更新相机手动曝光时间（微秒）、增益与白平衡开关（支持自动保持白平衡或一键白平衡校准消除泛黄/灰蒙）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "exposure_us": {"type": "number", "minimum": 1, "description": "曝光时间（微秒），例如 10000 表示 10ms"},
                "gain": {"type": "number", "minimum": 0.1, "description": "增益值（多数华睿相机从 1.0 起步，请勿传 0）"},
                "auto_wb": {"type": "boolean", "description": "是否持续保持自动白平衡（华睿真机优先纯硬件 Continuous，不叠加软件二次乘算）"},
                "wb_once": {"type": "boolean", "description": "设为 true 时执行一次白平衡校准"},
                "dehaze": {"type": "boolean", "description": "是否开启温和去灰通透（Gamma 暗部压实）"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "open_preview_window",
        "description": "唤起右侧贴边纯黑极简置顶小窗（约 460x740，无地址栏、不遮挡 ViMo X 对话）；若当前已在 ViMo X 右侧「工具 → 浏览器」或已有小窗中打开，则默认幂等复用不重复弹窗（传 force=true 可强制新开）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "default": False, "description": "是否无视已打开的预览页强制再开一个新小窗（默认 false）"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "capture_interactive",
        "description": (
            "智能双模交互拍图：若用户已在 ViMo X 右侧「工具 → 浏览器」或小窗中打开工作台，则绝不重复弹窗、直接原地切出确认条；"
            "若尚未打开任何预览页，则自动连接待机相机并在屏幕右侧贴边弹出纯黑极简置顶小窗（约 460x740），让用户边看实时画面边决定单张、连拍（1-6 张）、复用最新帧或取消；"
            "关闭小窗后约 3.5 秒自动释放相机句柄，不影响 MV Viewer 使用。单次最多阻塞 45 秒；若返回 waiting/capturing，请用 request_id 调用 capture_interactive_poll 继续等待。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "展示给用户的简短拍摄说明，例如：请对准待检工件正面，调好曝光后确认拍摄"},
                "default_mode": {"type": "string", "enum": ["single", "interval", "latest"], "default": "single", "description": "工作台默认选中的拍摄模式"},
                "default_count": {"type": "integer", "minimum": 1, "maximum": 6, "default": 1, "description": "连拍模式默认张数（1-6）"},
                "default_interval_sec": {"type": "number", "minimum": 0.5, "maximum": 15, "default": 2.0, "description": "连拍模式默认间隔秒数（0.5-15）"},
                "timeout_sec": {"type": "number", "minimum": 5, "maximum": 45, "default": 45, "description": "单次等待上限（秒，最大 45）"},
                "auto_popup": {
                    "type": "boolean",
                    "default": True,
                    "description": "默认 true（智能双模：若右侧工作台或小窗已打开则不重复弹；未打开时自动在右侧贴边弹出极简小窗）；传 false 则永不弹窗",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "capture_interactive_poll",
        "description": "继续等待用户尚未点完确认（或正在连拍中）的 capture_interactive 请求；若用户误关了预览小窗并要求重新打开，可传 reopen_popup=true 立即重新弹出贴边小窗。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request_id": {"type": "string", "description": "capture_interactive 返回的 request_id"},
                "timeout_sec": {"type": "number", "minimum": 5, "maximum": 45, "default": 45, "description": "继续等待的秒数（最大 45）"},
                "reopen_popup": {"type": "boolean", "default": False, "description": "设为 true 时，若当前没有活跃预览页则自动重新弹出右侧贴边小窗并唤醒相机"},
            },
            "required": ["request_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "capture_control",
        "description": "直接控制固定间隔连续抓拍（start 开启 / stop 暂停）或不弹窗立即单帧抓拍（snap）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "snap"]},
                "interval_sec": {"type": "number", "minimum": INTERVAL_MIN_SEC, "maximum": INTERVAL_MAX_SEC, "description": "固定抓拍间隔（秒），范围 0.5-60"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "auto_swap_control",
        "description": "控制“换件完整静止自动抓拍”：每次更换物品后，当完整物品进入镜头并静止超过 hold_sec（默认 1.0 秒）自动截取 1 张图，同一件保持不动不重复拍；支持空背景基准校准。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "calibrate_bg", "clear_bg", "reset", "status"]},
                "mode": {"type": "string", "enum": ["motion", "strict"], "default": "motion", "description": "motion（默认：画面变动后静止满 hold_sec 即截屏，0漏检）或 strict（严格完整入镜框选）"},
                "skip_empty": {"type": "boolean", "default": True, "description": "motion 模式下，若已校准空背景则自动跳过空台面"},
                "hold_sec": {"type": "number", "minimum": 0.3, "maximum": 10.0, "default": 1.0, "description": "静止等待秒数（默认 1.0 秒）"},
                "change_thresh": {"type": "number", "minimum": 2, "maximum": 60, "description": "换件变化灵敏度（越小越灵敏，默认 10）"},
                "motion_thresh": {"type": "number", "minimum": 0.5, "maximum": 30, "description": "静止判定阈值（默认 4）"},
                "fg_thresh": {"type": "number", "minimum": 10, "maximum": 140, "description": "前景与背景 RGB 色差阈值（默认 38，阴影重可调高）"},
                "edge_margin_pct": {"type": "number", "minimum": 0, "maximum": 15, "description": "完整入镜安全边距百分比（默认 2.5%）"},
                "require_complete": {"type": "boolean", "default": True, "description": "是否严格要求物品不靠边截断（关闭则换件静止即拍）"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_latest_frame",
        "description": "不弹窗直接获取最新一帧抓拍图像并返回给视觉模型；若尚未抓拍则自动现拍一帧。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "wait_next_capture",
        "description": "等待下一次固定间隔连续抓拍产出新帧并返回图像，适合持续监测动态画面变化。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "after_frame_id": {"type": "integer", "description": "上次已识别的 frame_id，传入后严格等待更新的帧"},
                "timeout_sec": {"type": "number", "minimum": 1, "maximum": 45, "default": 15, "description": "最长等待秒数（最大 45 秒）"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_recent_frames",
        "description": "一次获取最近多张连续抓拍图像（1-6 张），用于对比前后画面变化或批量识别。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "minimum": 1, "maximum": 6, "default": 3, "description": "拉取最近帧数（1-6）"},
            },
            "additionalProperties": False,
        },
    },
]


def _frame_to_mcp_content(frame: CapturedFrame) -> list[dict[str, Any]]:
    meta_text = json.dumps(frame.to_meta(), ensure_ascii=False, indent=2)
    b64 = base64.b64encode(frame.mcp_bytes).decode("ascii")
    return [
        {
            "type": "text",
            "text": (
                f"已获取相机抓拍帧 #{frame.frame_id}（{frame.timestamp}，原图 {frame.width}x{frame.height}，"
                f"曝光 {frame.exposure_us:.0f}us / 增益 {frame.gain:.2f}，保存位置：{frame.file_path}）：\n{meta_text}"
            ),
        },
        {
            "type": "image",
            "data": b64,
            "mimeType": frame.mcp_mime,
        },
    ]


def _interactive_to_mcp_content(
    req: InteractiveCaptureRequest,
    popup_info: dict[str, Any] | None = None,
    ui_url: str | None = None,
) -> list[dict[str, Any]]:
    if req.status == "completed":
        mode_label = {"single": "单张拍摄", "interval": f"间隔连拍（每 {req.chosen_interval_sec}s 共 {len(req.frames)} 张）", "latest": "复用最新帧"}.get(
            req.chosen_mode or "single", req.chosen_mode or "single"
        )
        header = f"用户已在实时预览工作台确认拍摄（方式：{mode_label}，request_id={req.request_id}）"
        if req.user_note:
            header += f"\n用户备注：{req.user_note}"
        blocks: list[dict[str, Any]] = [{"type": "text", "text": header}]
        for f in req.frames:
            blocks.extend(_frame_to_mcp_content(f))
        return blocks

    if req.status == "cancelled":
        msg = f"用户已在实时预览工作台取消本次拍摄（request_id={req.request_id}）。"
        if req.user_note:
            msg += f" 备注：{req.user_note}"
        msg += " 请尊重用户取消操作，不要擅自强制抓拍，询问用户下一步安排。"
        return [{"type": "text", "text": msg}]

    if req.status == "superseded":
        return [{"type": "text", "text": f"拍摄请求 {req.request_id} 已被更新的请求替代。"}]

    if req.status == "failed":
        raise RuntimeError(f"交互拍摄执行失败：{req.error or '未知错误'}")

    # Still pending or capturing after wait window (or user closed popup window)
    resolved_url = ui_url or (popup_info or {}).get("url") or f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/"
    if req.status == "pending" and req.window_closed:
        payload = {
            "status": "window_closed",
            "request_id": req.request_id,
            "message": "预览小窗已关闭，本次拍摄尚未确认（若不再拍摄，相机将在几秒后自动释放给 MV Viewer）。",
            "ui_url": resolved_url,
            "next_action": (
                f"请勿自动循环重弹窗口。立即告知用户预览小窗已关闭：若是误关，用户回复「重开」后请调用 "
                f"capture_interactive_poll(request_id='{req.request_id}', reopen_popup=true) 即可重新弹出小窗并恢复原确认条；"
                f"用户也可在本地直接按终端 O 键、双击 open-workbench.bat，或在 ViMo X 右侧「工具 → 浏览器」打开 {resolved_url} 恢复确认。"
            ),
        }
        return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

    payload: dict[str, Any] = {
        "status": "waiting" if req.status == "pending" else "capturing",
        "request_id": req.request_id,
        "progress": f"{req.progress_done}/{req.progress_total}" if req.status == "capturing" else "等待用户在工作台点击确认或取消",
        "popup": popup_info or {},
        "next_action": f"请调用 capture_interactive_poll(request_id='{req.request_id}') 继续等待用户操作完成，不要将此视为错误。",
    }
    if req.status == "pending":
        payload["embedded_hint"] = (
            f"请在 ViMo X 右侧工作台点击「工具 → 浏览器」打开 {resolved_url} 即可在嵌入式画面中确认拍摄。"
        )
    return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]


class McpDispatcher:
    def __init__(self, camera_service: CameraService) -> None:
        self.cam = camera_service
        self.sessions: set[str] = set()

    def handle_rpc(self, payload: dict[str, Any], session_id: str | None) -> tuple[int, dict[str, str], dict[str, Any] | None]:
        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params") or {}

        if req_id is None:
            return HTTPStatus.ACCEPTED, {}, None

        if method == "initialize":
            new_sid = session_id or uuid.uuid4().hex
            self.sessions.add(new_sid)
            client_ver = params.get("protocolVersion") or "2025-03-26"
            return (
                HTTPStatus.OK,
                {"Mcp-Session-Id": new_sid},
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": client_ver,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "huaray-vimox-mcp", "version": VERSION},
                        "instructions": (
                            "华睿工业相机 ViMo X 智能双模预览、交互拍图与换件自动截屏 MCP 服务。"
                            "推荐优先调用 capture_interactive：若用户已在 ViMo X 右侧「工具 → 浏览器」或小窗中打开工作台则绝不重复弹窗（原地切出确认条），"
                            "若尚未打开任何预览页则自动连接待机相机并在屏幕右侧贴边弹出纯黑极简置顶小窗，关闭小窗后约 3.5 秒自动释放相机以免占用 MV Viewer；"
                            "若用户需要换件后自动抓拍（变动后静止 1 秒自动截屏），调用 auto_swap_control（默认 mode='motion'，可配合 calibrate_bg 跳过空台面）再用 wait_next_capture 接收新图；"
                            "若用户要求直接免确认抓拍或固定间隔连续监测，可调用 capture_control、get_latest_frame、wait_next_capture 或 get_recent_frames；"
                            "若用户用完想立刻切回 MV Viewer 且工作台仍开着，可调用 camera_connect(action='disconnect') 立即释放相机句柄；"
                            "调用 camera_set_params 调节手动曝光、增益、纯硬件优先白平衡（auto_wb / wb_once）与去灰通透（dehaze）。"
                        ),
                    },
                },
            )

        if method == "ping":
            return HTTPStatus.OK, {}, {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return HTTPStatus.OK, {}, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            args = params.get("arguments") or {}
            try:
                content = self._call_tool(tool_name, args)
                return (
                    HTTPStatus.OK,
                    {},
                    {"jsonrpc": "2.0", "id": req_id, "result": {"content": content, "isError": False}},
                )
            except Exception as exc:
                return (
                    HTTPStatus.OK,
                    {},
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": [{"type": "text", "text": f"工具执行失败：{exc}"}], "isError": True},
                    },
                )

        return (
            HTTPStatus.OK,
            {},
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
        )

    def _call_tool(self, name: str, args: dict[str, Any]) -> list[dict[str, Any]]:
        if name == "camera_status":
            return [{"type": "text", "text": json.dumps(self.cam.status(), ensure_ascii=False, indent=2)}]

        if name == "camera_connect":
            action = args.get("action", "connect")
            if action == "disconnect":
                st = self.cam.disconnect()
            else:
                st = self.cam.connect(
                    serial=args.get("serial"),
                    simulate=args.get("simulate"),
                    backend=args.get("backend"),
                    webcam_index=args.get("webcam_index"),
                )
                self.cam.ensure_preview_open()
            return [{"type": "text", "text": json.dumps(st, ensure_ascii=False, indent=2)}]

        if name == "camera_set_params":
            st = self.cam.status()
            if args.get("exposure_us") is not None or args.get("gain") is not None:
                st = self.cam.set_params(exposure_us=args.get("exposure_us"), gain=args.get("gain"))
            if args.get("wb_once") or args.get("auto_wb") is not None or args.get("dehaze") is not None:
                st = self.cam.configure_wb(
                    enabled=args.get("auto_wb"),
                    calibrate_once=bool(args.get("wb_once", False)),
                    dehaze=args.get("dehaze"),
                )
            self.cam.ensure_preview_open()
            return [{"type": "text", "text": json.dumps(st, ensure_ascii=False, indent=2)}]

        if name == "open_preview_window":
            info = self.cam.ensure_preview_open(force=bool(args.get("force", False)))
            return [{"type": "text", "text": json.dumps(info, ensure_ascii=False, indent=2)}]

        if name == "capture_interactive":
            req, popup_info = self.cam.create_interactive_request(
                prompt=args.get("prompt", ""),
                default_mode=args.get("default_mode", "single"),
                default_count=args.get("default_count", 1),
                default_interval_sec=args.get("default_interval_sec", 2.0),
                auto_popup=args.get("auto_popup"),
            )
            done_req = self.cam.wait_interactive_result(
                req.request_id,
                timeout_sec=args.get("timeout_sec", MCP_MAX_WAIT_SEC),
            )
            return _interactive_to_mcp_content(done_req, popup_info, ui_url=self.cam.ui_url)

        if name == "capture_interactive_poll":
            request_id = str(args.get("request_id", "")).strip()
            if not request_id:
                raise ValueError("缺少必填参数 request_id")
            popup_info = None
            if bool(args.get("reopen_popup", False)):
                popup_info = self.cam.reopen_interactive(request_id)
            done_req = self.cam.wait_interactive_result(
                request_id,
                timeout_sec=args.get("timeout_sec", MCP_MAX_WAIT_SEC),
            )
            return _interactive_to_mcp_content(done_req, popup_info, ui_url=self.cam.ui_url)

        if name == "capture_control":
            action = args.get("action")
            if action == "snap":
                frame = self.cam.snap_now(reason="mcp_snap")
                return _frame_to_mcp_content(frame)
            if action == "start":
                st = self.cam.configure_capture(auto_capture=True, interval_sec=args.get("interval_sec"))
                self.cam.ensure_preview_open()
                return [{"type": "text", "text": "已开启固定间隔连续抓拍：\n" + json.dumps(st, ensure_ascii=False, indent=2)}]
            if action == "stop":
                st = self.cam.configure_capture(auto_capture=False, interval_sec=args.get("interval_sec"))
                return [{"type": "text", "text": "已暂停固定间隔连续抓拍：\n" + json.dumps(st, ensure_ascii=False, indent=2)}]
            raise ValueError(f"不支持的 action：{action}")

        if name == "auto_swap_control":
            action = args.get("action")
            if action == "status":
                return [{"type": "text", "text": json.dumps(self.cam.status()["auto_swap"], ensure_ascii=False, indent=2)}]
            if action == "start":
                st = self.cam.configure_auto_swap(
                    enabled=True,
                    mode=args.get("mode"),
                    skip_empty=args.get("skip_empty"),
                    hold_sec=args.get("hold_sec"),
                    change_thresh=args.get("change_thresh"),
                    motion_thresh=args.get("motion_thresh"),
                    fg_thresh=args.get("fg_thresh"),
                    edge_margin_pct=args.get("edge_margin_pct"),
                    require_complete=args.get("require_complete"),
                )
                self.cam.ensure_preview_open()
                return [{"type": "text", "text": "已开启换件完整静止自动抓拍：\n" + json.dumps(st["auto_swap"], ensure_ascii=False, indent=2)}]
            if action == "stop":
                st = self.cam.configure_auto_swap(enabled=False)
                return [{"type": "text", "text": "已停止换件自动抓拍：\n" + json.dumps(st["auto_swap"], ensure_ascii=False, indent=2)}]
            if action == "calibrate_bg":
                st = self.cam.configure_auto_swap(calibrate_bg=True)
                self.cam.ensure_preview_open()
                return [{"type": "text", "text": "已记录当前画面为空背景基准：\n" + json.dumps(st["auto_swap"], ensure_ascii=False, indent=2)}]
            if action == "clear_bg":
                st = self.cam.configure_auto_swap(clear_bg=True)
                return [{"type": "text", "text": "已清除背景基准（恢复边框中值自动估计）：\n" + json.dumps(st["auto_swap"], ensure_ascii=False, indent=2)}]
            if action == "reset":
                st = self.cam.configure_auto_swap(reset=True)
                return [{"type": "text", "text": "已重置换件状态，正在等待下一个完整物品：\n" + json.dumps(st["auto_swap"], ensure_ascii=False, indent=2)}]
            raise ValueError(f"不支持的 action：{action}")

        if name == "get_latest_frame":
            frame = self.cam.get_latest_frame(auto_snap_if_empty=True)
            return _frame_to_mcp_content(frame)

        if name == "wait_next_capture":
            frame = self.cam.wait_next_frame(
                after_frame_id=args.get("after_frame_id"),
                timeout_sec=args.get("timeout_sec", 15.0),
            )
            return _frame_to_mcp_content(frame)

        if name == "get_recent_frames":
            frames = self.cam.get_recent_frames(count=args.get("count", 3))
            if not frames:
                return [{"type": "text", "text": "暂无抓拍图像，请先连接相机并抓拍。"}]
            blocks: list[dict[str, Any]] = [
                {"type": "text", "text": f"共返回最近 {len(frames)} 帧抓拍图像（按时间先后顺序）："}
            ]
            for f in frames:
                blocks.extend(_frame_to_mcp_content(f))
            return blocks

        raise ValueError(f"未知工具：{name}")


# =============================================================================
# HTTP Server (Web UI + REST API + Streamable HTTP MCP)
# =============================================================================


def make_handler(cam: CameraService, mcp: McpDispatcher):
    class PluginHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            if self.path.startswith("/mcp") or self.command == "POST":
                sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {self.command} {self.path} - {fmt % args}\n")

        def _send_cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Mcp-Session-Id, Authorization")
            self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

        def _send_json(self, code: int, data: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_DELETE(self) -> None:
            if self.path.rstrip("/") == "/mcp":
                sid = self.headers.get("Mcp-Session-Id")
                if sid:
                    mcp.sessions.discard(sid)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path.rstrip("/") == "/mcp":
                self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
                self._send_cors()
                self.send_header("Allow", "POST, DELETE, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path in ("/", "/index.html"):
                html = UI_PATH.read_bytes() if UI_PATH.is_file() else b"<h1>ui.html missing</h1>"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.end_headers()
                self.wfile.write(html)
                return

            if path == "/api/status":
                if query.get("ui", [""])[0] == "1":
                    cam.note_ui_heartbeat(query.get("cid", [None])[0])
                self._send_json(HTTPStatus.OK, cam.status())
                return

            if path == "/api/interactive/current":
                cam.note_ui_heartbeat(query.get("cid", [None])[0])
                self._send_json(HTTPStatus.OK, {"request": cam.get_active_interactive()})
                return

            if path == "/api/devices":
                backend = query.get("backend", [None])[0]
                try:
                    self._send_json(HTTPStatus.OK, {"devices": cam.list_devices(backend=backend)})
                except Exception as exc:
                    self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc), "devices": []})
                return

            if path == "/api/history":
                self._send_json(HTTPStatus.OK, {"items": cam.history_meta(limit=24)})
                return

            if path == "/api/preview.jpg":
                data, mime, _ = cam.get_preview_frame()
                if not data:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/api/stream":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last_seq = -1
                try:
                    while True:
                        data, mime, seq = cam.get_preview_frame()
                        if data and seq != last_seq:
                            last_seq = seq
                            header = (
                                b"--frame\r\n"
                                + f"Content-Type: {mime}\r\n".encode("ascii")
                                + f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
                            )
                            self.wfile.write(header + data + b"\r\n")
                            self.wfile.flush()
                        else:
                            time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
                return

            if path.startswith("/api/captures/"):
                try:
                    fid = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid frame_id"})
                    return
                item = cam.get_capture_by_id(fid)
                if item is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "frame not found"})
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", item.mcp_mime)
                self.send_header("Content-Length", str(len(item.mcp_bytes)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(item.mcp_bytes)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path.rstrip("/") == "/mcp":
                try:
                    body = self._read_json_body()
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}},
                    )
                    return
                sid = self.headers.get("Mcp-Session-Id")
                if isinstance(body, list):
                    responses = []
                    headers: dict[str, str] = {}
                    for item in body:
                        _, h, resp = mcp.handle_rpc(item, sid)
                        headers.update(h)
                        if resp is not None:
                            responses.append(resp)
                    if not responses:
                        self.send_response(HTTPStatus.ACCEPTED)
                        self._send_cors()
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._send_json(HTTPStatus.OK, responses, headers)
                    return

                code, headers, resp = mcp.handle_rpc(body, sid)
                if resp is None:
                    self.send_response(code)
                    self._send_cors()
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send_json(code, resp, headers)
                return

            if path == "/api/ui/closed":
                query = urllib.parse.parse_qs(parsed.query)
                cid = query.get("cid", [None])[0]
                is_popup = query.get("popup", ["0"])[0] == "1"
                had_gesture = query.get("gesture", ["1"])[0] == "1"
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    try:
                        raw_body = self.rfile.read(length)
                        parsed_b = json.loads(raw_body.decode("utf-8"))
                        if isinstance(parsed_b, dict):
                            if not cid:
                                cid = parsed_b.get("cid")
                            if "is_popup" in parsed_b:
                                is_popup = bool(parsed_b.get("is_popup"))
                            if "had_gesture" in parsed_b:
                                had_gesture = bool(parsed_b.get("had_gesture"))
                    except Exception:
                        pass
                cam.note_ui_closed(cid, is_popup=is_popup, had_gesture=had_gesture)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/window/pin":
                try:
                    pbody = self._read_json_body()
                except Exception:
                    pbody = {}
                pinned_arg = pbody.get("pinned") if isinstance(pbody, dict) else None
                res = cam.set_window_pinned(pinned=pinned_arg)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/open_preview":
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    try:
                        self.rfile.read(length)
                    except Exception:
                        pass
                try:
                    cam.ensure_connected()
                except Exception:
                    pass
                info = cam.open_preview()
                self._send_json(HTTPStatus.OK, info)
                return

            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"JSON 解析失败：{exc}"})
                return

            try:
                if path == "/api/connect":
                    self._send_json(
                        HTTPStatus.OK,
                        cam.connect(
                            serial=body.get("serial"),
                            simulate=body.get("simulate"),
                            backend=body.get("backend"),
                            webcam_index=body.get("webcam_index"),
                        ),
                    )
                elif path == "/api/disconnect":
                    self._send_json(HTTPStatus.OK, cam.disconnect())
                elif path == "/api/params":
                    self._send_json(HTTPStatus.OK, cam.set_params(exposure_us=body.get("exposure_us"), gain=body.get("gain")))
                elif path == "/api/wb/config":
                    self._send_json(
                        HTTPStatus.OK,
                        cam.configure_wb(
                            enabled=body.get("enabled"),
                            calibrate_once=bool(body.get("calibrate_once", False)),
                            dehaze=body.get("dehaze"),
                        ),
                    )
                elif path == "/api/capture/config":
                    self._send_json(
                        HTTPStatus.OK,
                        cam.configure_capture(auto_capture=body.get("auto_capture"), interval_sec=body.get("interval_sec")),
                    )
                elif path == "/api/auto_swap/config":
                    self._send_json(
                        HTTPStatus.OK,
                        cam.configure_auto_swap(
                            enabled=body.get("enabled"),
                            mode=body.get("mode"),
                            skip_empty=body.get("skip_empty"),
                            hold_sec=body.get("hold_sec"),
                            change_thresh=body.get("change_thresh"),
                            motion_thresh=body.get("motion_thresh"),
                            fg_thresh=body.get("fg_thresh"),
                            edge_margin_pct=body.get("edge_margin_pct"),
                            require_complete=body.get("require_complete"),
                            calibrate_bg=bool(body.get("calibrate_bg", False)),
                            clear_bg=bool(body.get("clear_bg", False)),
                            reset=bool(body.get("reset", False)),
                        ),
                    )
                elif path == "/api/capture/snap":
                    item = cam.snap_now(reason="manual")
                    self._send_json(HTTPStatus.OK, {"frame": item.to_meta(), "status": cam.status()})
                elif path == "/api/interactive/confirm":
                    req_id = str(body.get("request_id", "")).strip()
                    res = cam.confirm_interactive(
                        request_id=req_id,
                        mode=body.get("mode", "single"),
                        count=body.get("count", 1),
                        interval_sec=body.get("interval_sec", 2.0),
                        note=body.get("note", ""),
                    )
                    self._send_json(HTTPStatus.OK, {"request": res, "status": cam.status()})
                elif path == "/api/interactive/cancel":
                    req_id = str(body.get("request_id", "")).strip()
                    res = cam.cancel_interactive(request_id=req_id, note=body.get("note", ""))
                    self._send_json(HTTPStatus.OK, {"request": res, "status": cam.status()})
                elif path == "/api/idle_release/config":
                    self._send_json(
                        HTTPStatus.OK,
                        cam.configure_idle_release(idle_release_sec=body.get("idle_release_sec")),
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "status": cam.status()})

    return PluginHTTPHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Huaray Industrial Camera MCP Server for ViMo X")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--serial", default=None, help="Specify Huaray camera serial number (auto-picks first if omitted)")
    parser.add_argument("--sim", action="store_true", help="Explicit simulator mode for hardware-free testing")
    parser.add_argument("--webcam", action="store_true", help="Use generic USB/built-in webcam (requires opencv-python)")
    parser.add_argument("--webcam-index", type=int, default=0, help="USB webcam device index (default: 0)")
    parser.add_argument(
        "--lazy-connect",
        action="store_true",
        help="Do not open the camera at startup (standby mode so MV Viewer is unaffected until capture is requested)",
    )
    parser.add_argument(
        "--idle-release",
        type=float,
        default=DEFAULT_IDLE_RELEASE_SEC,
        help="Auto-release camera after N idle seconds when preview is closed and no auto capture is running (0 disables; default 15s)",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Explicitly launch right-docked preview mini-window on startup (disabled by default)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Backward-compatible no-op flag (browser auto-open on startup is disabled by default)",
    )
    parser.add_argument(
        "--no-popup",
        action="store_true",
        help="Disable launching external preview mini-windows even when capture_interactive or open_preview_window is called",
    )
    parser.add_argument("--auto-start", action="store_true", help="Start fixed-interval capture automatically after connect")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SEC, help="Default capture interval in seconds")
    parser.add_argument("--log-file", default=None, help="Redirect stdout/stderr to a log file (for silent background autostart)")
    args = parser.parse_args()

    # Guard stdout/stderr for silent pythonw / hidden VBS launches
    log_path_str = args.log_file
    if not log_path_str and (sys.stdout is None or sys.stderr is None):
        log_dir = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "huaray-vimox-mcp"
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path_str = str(log_dir / "server.log")
        except OSError:
            log_path_str = None
    if log_path_str:
        try:
            log_p = Path(log_path_str)
            log_p.parent.mkdir(parents=True, exist_ok=True)
            log_fh = open(log_p, "a", encoding="utf-8", errors="replace", buffering=1)
            sys.stdout = log_fh
            sys.stderr = log_fh
        except OSError:
            pass
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(errors="replace")
            except Exception:
                pass

    backend = "sim" if args.sim else ("webcam" if args.webcam else "huaray")
    ui_url = f"http://{args.host}:{args.port}/"
    mcp_url = f"http://{args.host}:{args.port}/mcp"

    cam = CameraService(
        backend=backend,
        preferred_serial=args.serial,
        webcam_index=args.webcam_index,
        ui_url=ui_url,
        allow_auto_popup=not args.no_popup,
        allow_explicit_popup=not args.no_popup,
        idle_release_sec=args.idle_release,
    )
    cam.configure_capture(interval_sec=args.interval)

    if args.lazy_connect and not args.auto_start:
        print(f"[OK] Standby mode (--lazy-connect, idle-release={args.idle_release:g}s): camera NOT occupied; MV Viewer works freely.")
    else:
        try:
            st = cam.connect(serial=args.serial, backend=backend, webcam_index=args.webcam_index)
            print(f"[OK] Camera connected: {st['device'].get('model')} ({st['device'].get('serial')})")
            if args.auto_start:
                cam.configure_capture(auto_capture=True)
                print(f"[OK] Auto interval capture enabled (every {args.interval}s)")
        except Exception as exc:
            print(f"[WARN] Camera not connected yet (server is ready; click Connect in UI): {exc}")

    if not HAS_PIL:
        print("[TIP] Pillow is not installed; using pure-Python PNG fallback. Run `pip install pillow` for faster JPEG encoding.")

    mcp = McpDispatcher(cam)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(cam, mcp))

    print("=" * 72)
    print(f"  huaray-vimox-mcp v{VERSION} (Smart Dual-Mode Workbench + MV Viewer Auto-Release)")
    print(f"  1. ViMo X 嵌入式工作台：右侧工作台 → 工具 → 浏览器 → 打开 {ui_url}")
    print(f"  2. 自动贴边小窗       ：未开右侧浏览器时，/huaray-snap 自动弹出右侧极简小窗")
    print(f"  3. 误关小窗快速重开   ：在本窗口按 [O] 键 / 双击 open-workbench.bat / 对话回复「重开」")
    print(f"  4. MV Viewer 零冲突   ：关闭小窗后自动释放相机（空闲阈值 {args.idle_release:g}s）")
    print(f"  5. ViMo X MCP 地址    ：{mcp_url} （Token 留空）")
    print(f"  6. Capture Folder     ：{CAPTURE_DIR}")
    print("=" * 72)

    if args.open_browser and not args.no_browser and not args.no_popup:
        threading.Timer(0.6, lambda: launch_preview_window(ui_url, app_mode=True)).start()

    # Interactive console hotkey: press O or Enter anytime in the BAT CMD window to reopen the mini-window
    stop_hotkeys = threading.Event()
    if sys.platform == "win32" and not args.no_popup and sys.stdin is not None:
        try:
            is_tty = bool(sys.stdin.isatty())
        except Exception:
            is_tty = False
        if is_tty:
            def _console_hotkey_loop() -> None:
                try:
                    import msvcrt  # type: ignore
                except Exception:
                    return
                while not stop_hotkeys.is_set():
                    try:
                        if msvcrt.kbhit():
                            ch = msvcrt.getwch()
                            if ch in ("o", "O", "\r"):
                                try:
                                    cam.ensure_connected()
                                except Exception:
                                    pass
                                res = cam.open_preview()
                                print(f"[UI] Reopened preview mini-window ({res.get('mode')}): {ui_url}")
                    except Exception:
                        return
                    stop_hotkeys.wait(0.15)

            threading.Thread(target=_console_hotkey_loop, name="console-hotkeys", daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down and releasing camera...")
    finally:
        stop_hotkeys.set()
        server.server_close()
        cam.shutdown()


if __name__ == "__main__":
    main()
