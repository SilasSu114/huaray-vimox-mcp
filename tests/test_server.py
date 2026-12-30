"""Automated end-to-end tests for huaray-vimox-mcp (REST, Streamable HTTP MCP, Interactive Popup, Disk Resilience)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server as srv  # noqa: E402

TEST_PORT = 18765
BASE_URL = f"http://127.0.0.1:{TEST_PORT}"


def http_get(path: str) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(BASE_URL + path, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read(), dict(resp.headers)


def http_post_json(path: str, payload: dict, headers: dict[str, str] | None = None, timeout: float = 15.0) -> tuple[int, Any, dict[str, str]]:
    body = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(BASE_URL + path, data=body, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        data = json.loads(raw.decode("utf-8")) if raw else None
        return resp.status, data, dict(resp.headers)


def wait_server_ready(timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            code, body, _ = http_get("/api/status")
            if code == 200 and json.loads(body.decode("utf-8")).get("connected"):
                return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("Test server did not become ready in time")


def test_resilient_disk_write_unit() -> None:
    """Verify _write_bytes_resilient retries transient PermissionError and degrades gracefully on persistent failure."""
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "frame_00001.jpg"
        calls = {"n": 0}
        real_replace = os.replace

        def flaky_replace(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError(13, "Simulated Explorer lock", str(dst))
            real_replace(src, dst)

        with mock.patch("server.os.replace", side_effect=flaky_replace):
            saved, warn = srv._write_bytes_resilient(target, b"hello-jpeg", retries=3)
            assert saved == str(target), f"expected exact target after retry, got {saved}"
            assert warn is None, f"unexpected warning: {warn}"
            assert target.read_bytes() == b"hello-jpeg"

        # Persistent PermissionError should return (None, warning) without raising
        with mock.patch.object(Path, "write_bytes", side_effect=PermissionError(13, "Disk locked")):
            saved2, warn2 = srv._write_bytes_resilient(target, b"hello-jpeg", retries=2)
            assert saved2 is None
            assert warn2 and "磁盘保存受限" in warn2
    print("[PASS] Unit test: resilient disk write retry & graceful degradation")


def test_pure_png_fallback_unit() -> None:
    import numpy as np

    rgb = np.zeros((24, 32, 3), dtype=np.uint8)
    rgb[:, :, 1] = 180
    png = srv._encode_png_pure(rgb)
    assert png.startswith(b"\x89PNG\r\n\x1a\n"), "invalid PNG signature"
    assert len(png) > 50
    print("[PASS] Unit test: pure-Python PNG fallback")


def test_auto_swap_detector_unit() -> None:
    """Verify auto-swap captures once when a complete object stays still >=1s, ignores edge-clipped & stationary duplicates, and re-arms on swap."""
    import numpy as np

    def make_scene(box: tuple[int, int, int, int] | None, bg: int = 35, fg: int = 210) -> np.ndarray:
        arr = np.full((240, 320, 3), bg, dtype=np.uint8)
        if box is not None:
            x0, y0, x1, y1 = box
            arr[y0:y1, x0:x1] = fg
        return arr

    det = srv.AutoSwapDetector()
    det.configure(enabled=True, mode="strict", hold_sec=1.0, edge_margin_pct=4.0)
    t = 0.0

    # 1. Empty background for 2 seconds -> must NOT capture
    empty = make_scene(None)
    for _ in range(10):
        t += 0.2
        assert det.process(empty, t) is False
    assert det.state == "waiting_object"

    # 2. Edge-clipped (incomplete) object touching left border for 1.6s -> must NOT capture
    partial = make_scene((0, 70, 120, 170))
    for _ in range(8):
        t += 0.2
        assert det.process(partial, t) is False
    assert det.state == "partial"

    # 3. Complete centered Item A enters and stays stationary
    item_a = make_scene((95, 65, 225, 175))
    t += 0.2
    assert det.process(item_a, t) is False  # first frame starts dwell timer (0.0s)
    fired = False
    for _ in range(6):
        t += 0.2
        if det.process(item_a, t):
            fired = True
            break
    assert fired is True, "Complete stationary Item A should trigger auto-swap capture after 1.0s"
    assert det.trigger_count == 1

    # 4. Item A stays stationary for 2.4 more seconds -> must NOT re-trigger
    for _ in range(12):
        t += 0.2
        assert det.process(item_a, t) is False, "Stationary same item must not re-capture"
    assert det.trigger_count == 1

    # 5. Swap: remove Item A briefly, then place complete Item B centered
    t += 0.2
    assert det.process(empty, t) is False
    item_b = make_scene((80, 50, 240, 190), fg=175)
    t += 0.2
    assert det.process(item_b, t) is False
    fired_b = False
    for _ in range(7):
        t += 0.2
        if det.process(item_b, t):
            fired_b = True
            break
    assert fired_b is True, "Swapped Item B should trigger second auto-swap capture after 1.0s"
    assert det.trigger_count == 2

    # 6. Uneven white-table lighting gradient (left shadow 125 -> top-right bright 220) + small centered dark part
    det_shade = srv.AutoSwapDetector()
    det_shade.configure(enabled=True, mode="strict", hold_sec=1.0, edge_margin_pct=2.5)
    h, w = 240, 320
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    shaded_bg = np.clip(125.0 + 75.0 * (xx / w) + 25.0 * (1.0 - yy / h), 0, 255)
    shaded_empty = np.repeat(shaded_bg[:, :, None].astype(np.uint8), 3, axis=2)
    # Empty shaded table must NOT show a giant foreground box
    assert det_shade.process(shaded_empty, 0.0) is False
    assert det_shade.object_present is False, f"Shaded empty table falsely detected as object: bbox={det_shade.bbox_norm}, fg={det_shade.fg_ratio}"

    # Small centered component on shaded white table must get a TIGHT box (never touching edges)
    shaded_part = shaded_empty.copy()
    shaded_part[85:155, 130:190] = [60, 45, 45]
    assert det_shade.process(shaded_part, 0.2) is False
    assert det_shade.object_present is True and det_shade.object_complete is True, (
        f"Expected tight complete bbox on shaded table, got present={det_shade.object_present}, complete={det_shade.object_complete}, bbox={det_shade.bbox_norm}"
    )
    x0, y0, x1, y1 = det_shade.bbox_norm or [0, 0, 1, 1]
    assert x0 > 0.30 and x1 < 0.70 and y0 > 0.25 and y1 < 0.75, f"Bbox not tight around small part: {det_shade.bbox_norm}"
    # 7. Equal-luminance RED capacitor on dark purple-gray mat (invisible to grayscale, clear in RGB!)
    det_rgb = srv.AutoSwapDetector()
    det_rgb.configure(enabled=True, mode="strict", hold_sec=1.0, edge_margin_pct=2.5)
    mat_bg = np.full((240, 320, 3), [95, 85, 110], dtype=np.uint8)
    det_rgb.set_background(mat_bg)
    red_cap = mat_bg.copy()
    # Luminance of [195, 45, 45] ≈ 89.8 vs mat [95, 85, 110] ≈ 90.8 (Δgray ≈ 1.0!)
    red_cap[95:145, 130:185] = [195, 45, 45]
    assert det_rgb.process(red_cap, 0.0) is False
    assert det_rgb.object_present is True and det_rgb.object_complete is True, (
        f"RGB detector failed to see equal-luminance red capacitor: bbox={det_rgb.bbox_norm}, fg={det_rgb.fg_ratio}"
    )

    # 8. Tiny blue ceramic disc capacitor (~0.14% area!) on a busy purple ruler mat with white tick lines + sensor noise
    det_ruler = srv.AutoSwapDetector()
    det_ruler.configure(enabled=True, mode="strict", hold_sec=1.0, edge_margin_pct=2.0)
    rng = np.random.default_rng(42)
    ruler_base = np.full((360, 480, 3), [95, 85, 112], dtype=np.float32)
    # Draw crisp white horizontal & vertical ruler tick marks + bright ceiling reflection bar
    ruler_base[180:182, 40:440] = [230, 230, 235]
    ruler_base[30:330, 160:162] = [230, 230, 235]
    for x in range(60, 430, 16):
        ruler_base[170:192, x : x + 2] = [225, 225, 230]
    ruler_base[110:122, 260:420] = [220, 225, 215]  # fluorescent reflection

    # 5-frame empty calibration with realistic sensor noise + subtle flicker
    calib_frames = [
        np.clip(ruler_base + rng.normal(0, 3.0, ruler_base.shape), 0, 255).astype(np.uint8)
        for _ in range(5)
    ]
    det_ruler.set_background_frames(calib_frames, exposure_us=10000.0, gain=1.0)

    # Empty noisy ruler frame must NOT false-trigger
    empty_noisy = np.clip(ruler_base + rng.normal(0, 3.0, ruler_base.shape), 0, 255).astype(np.uint8)
    assert det_ruler.process(empty_noisy, 0.0) is False
    assert det_ruler.object_present is False, f"Noisy calibrated ruler mat falsely triggered: fg={det_ruler.fg_ratio}"

    # Tiny 18x18 blue disc (~0.18% of 480x360) placed right over the ruler lines!
    tiny_blue = empty_noisy.copy()
    tiny_blue[130:148, 200:218] = [30, 125, 240]
    t = 0.2
    assert det_ruler.process(tiny_blue, t) is False
    assert det_ruler.object_present is True and det_ruler.object_complete is True, (
        f"Missed tiny 0.18% blue cap on ruler mat: present={det_ruler.object_present}, complete={det_ruler.object_complete}, fg={det_ruler.fg_ratio}, bbox={det_ruler.bbox_norm}"
    )
    fired_tiny = False
    for _ in range(7):
        t += 0.2
        if det_ruler.process(tiny_blue, t):
            fired_tiny = True
            break
    assert fired_tiny is True, "Tiny blue cap did not trigger capture after 1.0s"

    # Direct tiny-to-tiny swap at the EXACT same spot (blue -> red, NO empty frame between!)
    tiny_red = empty_noisy.copy()
    tiny_red[130:148, 200:218] = [215, 45, 45]
    fired_swap = False
    for _ in range(12):
        t += 0.2
        if det_ruler.process(tiny_red, t):
            fired_swap = True
            break
    assert fired_swap is True, "Direct tiny-to-tiny swap at same position failed to trigger second capture"
    assert det_ruler.trigger_count == 2

    # 9. White/silver part on pure white background (tiny interior color diff, caught by edge/contour channel!)
    det_wow = srv.AutoSwapDetector()
    det_wow.configure(enabled=True, mode="strict", hold_sec=1.0, edge_margin_pct=2.0)
    white_bg = np.full((360, 480, 3), [225, 225, 225], dtype=np.uint8)
    det_wow.set_background_frames([white_bg, white_bg, white_bg])
    white_part = white_bg.copy()
    # White cap with almost identical fill [220,220,220] and subtle gray rim [165,165,165]
    white_part[140:200, 190:260] = [220, 220, 220]
    white_part[140:144, 190:260] = [165, 165, 165]
    white_part[196:200, 190:260] = [165, 165, 165]
    white_part[140:200, 190:194] = [165, 165, 165]
    white_part[140:200, 256:260] = [165, 165, 165]
    assert det_wow.process(white_part, 0.2) is False
    assert det_wow.object_present is True and det_wow.object_complete is True, (
        f"Missed white-on-white part via edge channel: fg={det_wow.fg_ratio}, bbox={det_wow.bbox_norm}"
    )
    print("[PASS] Unit test: AutoSwapDetector strict mode (ruler-noise/tiny-blue-0.18%/direct-tiny-swap/white-on-white/red-cap)")


def test_motion_mode_unit() -> None:
    """Verify new default 'motion' mode: change -> still 1s -> snap, dedup on shadow-pass, skip empty when bg set."""
    import numpy as np

    det = srv.AutoSwapDetector()
    det.configure(enabled=True, mode="motion", hold_sec=1.0, skip_empty=True)
    bg = np.full((240, 320, 3), [100, 95, 108], dtype=np.uint8)
    det.set_background_frames([bg, bg, bg])

    # 1. Start quiet on empty table -> should NOT capture
    t = 0.0
    for _ in range(8):
        t += 0.2
        assert det.process(bg, t) is False

    # 2. Hand puts a tiny blue capacitor down -> motion -> settles for 1.0s -> CAPTURES #1!
    hand = bg.copy()
    hand[100:240, 120:280] = [210, 175, 150]
    t += 0.2
    assert det.process(hand, t) is False
    assert det.state == "moving"

    item1 = bg.copy()
    item1[115:130, 150:166] = [30, 120, 235]  # tiny part!
    fired1 = False
    for _ in range(8):
        t += 0.2
        if det.process(item1, t):
            fired1 = True
            break
    assert fired1 is True and det.trigger_count == 1, "Motion mode failed to capture after hand placed tiny item"

    # 3. Passing shadow darkens briefly then leaves (returns to exact same item1) -> MUST DEDUP (skip)!
    shadow = np.clip(item1.astype(np.int32) - 45, 0, 255).astype(np.uint8)
    t += 1.0  # past cooldown
    assert det.process(shadow, t) is False
    for _ in range(8):
        t += 0.2
        assert det.process(item1, t) is False, "Shadow passing & leaving falsely triggered duplicate capture"
    assert det.trigger_count == 1

    # 4. User removes item1 -> empty desk stays still for 1.6s -> MUST SKIP EMPTY TABLE!
    t += 0.2
    assert det.process(hand, t) is False
    for _ in range(9):
        t += 0.2
        assert det.process(bg, t) is False, "Empty desk should be skipped when empty background is calibrated"
    assert det.trigger_count == 1

    # 5. User places item2 (even touching edge!) -> settles 1.0s -> CAPTURES #2!
    item2 = bg.copy()
    item2[5:40, 5:45] = [210, 45, 45]
    t += 0.2
    assert det.process(hand, t) is False
    fired2 = False
    for _ in range(8):
        t += 0.2
        if det.process(item2, t):
            fired2 = True
            break
    assert fired2 is True and det.trigger_count == 2, "Motion mode failed to capture item2"
    print("[PASS] Unit test: AutoSwapDetector default motion mode (place->1s snap / shadow-dedup / skip-empty / item2)")


def test_white_balance_unit() -> None:
    import numpy as np

    # 1. Software fallback when hardware BalanceWhiteAuto is unsupported
    wb = srv.WhiteBalanceProcessor(enabled=True, dehaze=False)
    wb.hw_mode = "unsupported"
    yellow_frame = np.full((120, 160, 3), [190, 180, 125], dtype=np.uint8)
    gains = wb.calibrate_once(yellow_frame)
    corrected = wb.apply(yellow_frame, update_gains=False)
    means = corrected.reshape(-1, 3).mean(axis=0)
    spread = float(means.max() - means.min())
    assert spread < 8.0, f"Software WB failed to neutralize yellow cast: means={means}, gains={gains}"

    # 2. Pure hardware mode (Continuous) MUST NOT run software multiplication (zero fighting!)
    wb_hw = srv.WhiteBalanceProcessor(enabled=True, dehaze=False)
    wb_hw.hw_mode = "Continuous"
    assert wb_hw.using_hw is True
    out_hw = wb_hw.apply(yellow_frame, update_gains=True)
    assert np.array_equal(out_hw, yellow_frame), "Hardware WB mode must NOT double-apply software scaling"

    # 3. Dehaze LUT gently deepens washed-out gray blacks while keeping white bright
    wb_dh = srv.WhiteBalanceProcessor(enabled=True, dehaze=True)
    wb_dh.hw_mode = "Continuous"
    hazy = np.array([[[65, 65, 65], [235, 235, 235]]], dtype=np.uint8)
    crisp = wb_dh.apply(hazy, update_gains=False)
    assert int(crisp[0, 0, 0]) < 52 and int(crisp[0, 1, 0]) > 220, f"Unexpected dehaze LUT output: {crisp}"
    print(f"[PASS] Unit test: WhiteBalanceProcessor (hw-bypass=exact, sw-gains={gains}, dehaze 65->{int(crisp[0,0,0])}, 235->{int(crisp[0,1,0])})")


def test_end_to_end_server() -> None:
    proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "server.py"),
            "--port",
            str(TEST_PORT),
            "--sim",
            "--interval",
            "1.0",
            "--no-browser",
            "--no-popup",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        wait_server_ready()

        # 1. Web UI & status (also verify no-store cache header so updates always load fresh)
        code, html, ui_hdrs = http_get("/")
        assert code == 200 and b"interactiveBar" in html, "UI missing interactive capture bar"
        cc = ui_hdrs.get("Cache-Control") or ui_hdrs.get("cache-control") or ""
        assert "no-store" in cc.lower(), f"Expected no-store Cache-Control on /, got {cc}"
        code, st_raw, _ = http_get("/api/status?ui=1")
        st = json.loads(st_raw.decode("utf-8"))
        assert st["connected"] is True and st["backend"] == "sim" and st["ui_active"] is True

        # 2. MCP initialize + tools/list
        code, init_resp, hdrs = http_post_json(
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test", "version": "1.0"}},
            },
        )
        assert code == 200
        sid = hdrs.get("Mcp-Session-Id") or hdrs.get("mcp-session-id")
        assert sid, "Missing Mcp-Session-Id header"
        mcp_hdr = {"Mcp-Session-Id": sid}

        # Notification returns 202
        code, _, _ = http_post_json("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, mcp_hdr)
        assert code == 202

        code, list_resp, _ = http_post_json("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, mcp_hdr)
        tools = [t["name"] for t in list_resp["result"]["tools"]]
        expected_tools = {
            "camera_status",
            "camera_connect",
            "camera_set_params",
            "open_preview_window",
            "capture_interactive",
            "capture_interactive_poll",
            "capture_control",
            "auto_swap_control",
            "get_latest_frame",
            "wait_next_capture",
            "get_recent_frames",
        }
        assert expected_tools.issubset(set(tools)), f"Missing MCP tools: {expected_tools - set(tools)}"
        print(f"[PASS] MCP handshake & tools/list ({len(tools)} tools)")

        # 3. Direct params update + direct snap
        _, resp, _ = http_post_json(
            "/mcp",
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "camera_set_params", "arguments": {"exposure_us": 20000, "gain": 2.5}}},
            mcp_hdr,
        )
        assert resp["result"]["isError"] is False
        st_after = json.loads(resp["result"]["content"][0]["text"])
        assert st_after["exposure_us"] == 20000 and st_after["gain"] == 2.5

        _, snap_resp, _ = http_post_json(
            "/mcp",
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "capture_control", "arguments": {"action": "snap"}}},
            mcp_hdr,
        )
        assert snap_resp["result"]["isError"] is False
        assert any(c["type"] == "image" for c in snap_resp["result"]["content"])
        print("[PASS] Direct params tuning & snap returns image block")

        # 4. Interactive capture: CONFIRM SINGLE
        holder: dict[str, Any] = {}

        def call_interactive_single() -> None:
            _, r, _ = http_post_json(
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "capture_interactive",
                        "arguments": {"prompt": "请拍一张测试图", "default_mode": "single", "timeout_sec": 15},
                    },
                },
                mcp_hdr,
                timeout=20.0,
            )
            holder["resp"] = r

        t = threading.Thread(target=call_interactive_single)
        t.start()
        req_id = None
        for _ in range(30):
            _, cur_raw, _ = http_get("/api/interactive/current")
            cur = json.loads(cur_raw.decode("utf-8")).get("request")
            if cur and cur["status"] == "pending":
                req_id = cur["request_id"]
                break
            time.sleep(0.1)
        assert req_id, "Interactive single request did not appear"
        http_post_json("/api/interactive/confirm", {"request_id": req_id, "mode": "single", "note": "已调好焦距"})
        t.join(timeout=10.0)
        content = holder["resp"]["result"]["content"]
        assert holder["resp"]["result"]["isError"] is False
        assert "已调好焦距" in content[0]["text"]
        assert sum(1 for c in content if c["type"] == "image") == 1
        print("[PASS] Interactive capture: confirm single + user note")

        # 5. Interactive capture: CONFIRM INTERVAL BURST (2 frames @ 0.5s)
        holder.clear()

        def call_interactive_burst() -> None:
            _, r, _ = http_post_json(
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "capture_interactive",
                        "arguments": {"prompt": "请连拍 2 张", "default_mode": "interval", "default_count": 2, "default_interval_sec": 0.5, "timeout_sec": 15},
                    },
                },
                mcp_hdr,
                timeout=20.0,
            )
            holder["resp"] = r

        t = threading.Thread(target=call_interactive_burst)
        t.start()
        req_id = None
        for _ in range(30):
            _, cur_raw, _ = http_get("/api/interactive/current")
            cur = json.loads(cur_raw.decode("utf-8")).get("request")
            if cur and cur["status"] == "pending":
                req_id = cur["request_id"]
                break
            time.sleep(0.1)
        assert req_id, "Interactive burst request did not appear"
        http_post_json("/api/interactive/confirm", {"request_id": req_id, "mode": "interval", "count": 2, "interval_sec": 0.5})
        t.join(timeout=12.0)
        content = holder["resp"]["result"]["content"]
        assert holder["resp"]["result"]["isError"] is False
        assert sum(1 for c in content if c["type"] == "image") == 2
        print("[PASS] Interactive capture: confirm interval burst (2 frames)")

        # 6. Interactive capture: CANCEL
        holder.clear()

        def call_interactive_cancel() -> None:
            _, r, _ = http_post_json(
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "capture_interactive", "arguments": {"prompt": "测试取消", "timeout_sec": 15}},
                },
                mcp_hdr,
                timeout=20.0,
            )
            holder["resp"] = r

        t = threading.Thread(target=call_interactive_cancel)
        t.start()
        req_id = None
        for _ in range(30):
            _, cur_raw, _ = http_get("/api/interactive/current")
            cur = json.loads(cur_raw.decode("utf-8")).get("request")
            if cur and cur["status"] == "pending":
                req_id = cur["request_id"]
                break
            time.sleep(0.1)
        assert req_id
        http_post_json("/api/interactive/cancel", {"request_id": req_id, "note": "还没换好工件"})
        t.join(timeout=10.0)
        assert holder["resp"]["result"]["isError"] is False
        assert "取消本次拍摄" in holder["resp"]["result"]["content"][0]["text"]
        print("[PASS] Interactive capture: user cancellation")

        # 7. Interactive capture: TIMEOUT -> waiting -> capture_interactive_poll
        _, wait_resp, _ = http_post_json(
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "capture_interactive", "arguments": {"prompt": "测试续等", "timeout_sec": 5}},
            },
            mcp_hdr,
            timeout=15.0,
        )
        assert wait_resp["result"]["isError"] is False
        wait_payload = json.loads(wait_resp["result"]["content"][0]["text"])
        assert wait_payload["status"] == "waiting"
        poll_req_id = wait_payload["request_id"]

        holder.clear()

        def call_poll() -> None:
            _, r, _ = http_post_json(
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "capture_interactive_poll", "arguments": {"request_id": poll_req_id, "timeout_sec": 10}},
                },
                mcp_hdr,
                timeout=15.0,
            )
            holder["resp"] = r

        t = threading.Thread(target=call_poll)
        t.start()
        time.sleep(0.4)
        http_post_json("/api/interactive/confirm", {"request_id": poll_req_id, "mode": "latest"})
        t.join(timeout=10.0)
        assert holder["resp"]["result"]["isError"] is False
        assert sum(1 for c in holder["resp"]["result"]["content"] if c["type"] == "image") == 1
        print("[PASS] Interactive capture: 45s timeout guard -> capture_interactive_poll -> reuse latest")

        # 8. Recent frames
        _, rec_resp, _ = http_post_json(
            "/mcp",
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "get_recent_frames", "arguments": {"count": 3}}},
            mcp_hdr,
        )
        assert rec_resp["result"]["isError"] is False
        assert sum(1 for c in rec_resp["result"]["content"] if c["type"] == "image") == 3
        print("[PASS] get_recent_frames (3 frames)")

        # 9. auto_swap_control MCP tool
        _, sw_start, _ = http_post_json(
            "/mcp",
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "auto_swap_control", "arguments": {"action": "start", "hold_sec": 1.0}}},
            mcp_hdr,
        )
        assert sw_start["result"]["isError"] is False
        assert "enabled" in sw_start["result"]["content"][0]["text"]
        _, sw_stop, _ = http_post_json(
            "/mcp",
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "auto_swap_control", "arguments": {"action": "stop"}}},
            mcp_hdr,
        )
        assert sw_stop["result"]["isError"] is False
        print("[PASS] auto_swap_control MCP start/stop")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    test_resilient_disk_write_unit()
    test_pure_png_fallback_unit()
    test_auto_swap_detector_unit()
    test_motion_mode_unit()
    test_white_balance_unit()
    test_end_to_end_server()
    print("\nALL TESTS PASSED!")
