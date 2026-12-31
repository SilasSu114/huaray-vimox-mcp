"""Safely register & enable huaray-camera MCP server in ViMo X cordis.patch.yml.

Pure standard-library helper used by setup-all.bat so new machines get full
one-click installation (Skills + Silent Standby Auto-Start + ViMo X MCP config)
without touching any other ViMo X plugin settings.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any


DEFAULT_SERVER_ID = "huaray-camera"
DEFAULT_SERVER_URL = "http://127.0.0.1:8765/mcp"


def compute_credential_ref(server_id: str, url: str) -> str:
    """Match @smartmore/vimox-mcp-manager profile-config.js credentialRef derivation."""
    payload = json.dumps([server_id, url], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest().upper()
    return f"VIMOX_MCP_{digest}_TOKEN"


def default_vimox_patch_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "ViMo X" / "dsh" / "profiles" / "desktop" / "cordis.patch.yml"


def _build_server_lines(indent: str, server_id: str, url: str) -> list[str]:
    cred_ref = compute_credential_ref(server_id, url)
    inner = indent + "  "
    return [
        f"{indent}- id: {server_id}",
        f"{inner}name: {server_id}",
        f"{inner}transport: streamable-http",
        f"{inner}url: {url}",
        f"{inner}authentication: none",
        f"{inner}credentialRef: {cred_ref}",
        f"{inner}enabled: true",
    ]


def _normalize_url(url: str) -> str:
    return url.strip().strip('"').strip("'").rstrip("/")


def _find_top_level_blocks(lines: list[str]) -> list[tuple[int, int]]:
    starts = [i for i, ln in enumerate(lines) if ln.startswith("- ")]
    blocks: list[tuple[int, int]] = []
    for idx, s in enumerate(starts):
        e = starts[idx + 1] if idx + 1 < len(starts) else len(lines)
        blocks.append((s, e))
    return blocks


def upsert_vimox_mcp_yaml(
    text: str,
    server_id: str = DEFAULT_SERVER_ID,
    url: str = DEFAULT_SERVER_URL,
) -> tuple[str, dict[str, Any]]:
    """Insert or enable the MCP customServer entry in cordis.patch.yml text.

    Preserves all other plugin configurations and existing formatting verbatim.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    raw_lines = text.splitlines()
    norm_target = _normalize_url(url)

    # Locate "- id: vimox-mcp-manager" top-level entry
    mgr_range: tuple[int, int] | None = None
    for s, e in _find_top_level_blocks(raw_lines):
        block = raw_lines[s:e]
        if any(re.match(r"^-?\s*id:\s*['\"]?vimox-mcp-manager['\"]?\s*$", ln) for ln in block[:4]):
            mgr_range = (s, e)
            break

    # Case 4: No vimox-mcp-manager block exists yet -> append a clean block
    if mgr_range is None:
        new_block = [
            "- id: vimox-mcp-manager",
            '  name: "@smartmore/vimox-mcp-manager"',
            "  config:",
            "    presets:",
            "      - id: vimox-mcp",
            "        name: ViMo MCP",
            "        transport: streamable-http",
            "        url: https://vcloud.smartmore.com/v1/mcp",
            "    customServers:",
            *_build_server_lines("      ", server_id, url),
            "    presetEnabled: {}",
        ]
        out_lines = list(raw_lines)
        while out_lines and out_lines[-1].strip() == "":
            out_lines.pop()
        out_lines.extend(new_block)
        return newline.join(out_lines) + newline, {
            "action": "added_manager_block",
            "server_id": server_id,
            "url": url,
            "enabled": True,
        }

    s, e = mgr_range
    block = raw_lines[s:e]

    # Locate "customServers:" inside the vimox-mcp-manager block
    cs_idx: int | None = None
    cs_indent = 4
    for i, ln in enumerate(block):
        m = re.match(r"^(\s*)customServers:\s*(.*)$", ln)
        if m:
            cs_idx = i
            cs_indent = len(m.group(1))
            break

    if cs_idx is None:
        # Insert customServers under config:
        cfg_idx = next((i for i, ln in enumerate(block) if re.match(r"^\s*config:\s*$", ln)), None)
        if cfg_idx is None:
            block.append("  config:")
            cfg_idx = len(block) - 1
        cfg_indent = len(block[cfg_idx]) - len(block[cfg_idx].lstrip(" "))
        prop_indent = " " * (cfg_indent + 2)
        item_indent = " " * (cfg_indent + 4)
        insert_lines = [f"{prop_indent}customServers:", *_build_server_lines(item_indent, server_id, url)]
        block = block[: cfg_idx + 1] + insert_lines + block[cfg_idx + 1 :]
        out_lines = raw_lines[:s] + block + raw_lines[e:]
        return newline.join(out_lines) + newline, {
            "action": "added_custom_servers_key",
            "server_id": server_id,
            "url": url,
            "enabled": True,
        }

    # Case 2: customServers: []
    m_cs = re.match(r"^(\s*)customServers:\s*(.*)$", block[cs_idx])
    rest = (m_cs.group(2) if m_cs else "").strip()
    if rest == "[]":
        prop_indent = " " * cs_indent
        item_indent = " " * (cs_indent + 2)
        replacement = [f"{prop_indent}customServers:", *_build_server_lines(item_indent, server_id, url)]
        block = block[:cs_idx] + replacement + block[cs_idx + 1 :]
        out_lines = raw_lines[:s] + block + raw_lines[e:]
        return newline.join(out_lines) + newline, {
            "action": "added_server",
            "server_id": server_id,
            "url": url,
            "enabled": True,
        }

    # Find end of customServers list items
    cs_end = cs_idx + 1
    while cs_end < len(block):
        ln = block[cs_end]
        if ln.strip() == "":
            cs_end += 1
            continue
        indent = len(ln) - len(ln.lstrip(" "))
        if indent <= cs_indent:
            break
        cs_end += 1

    # Parse individual "- " items inside customServers
    item_lines = block[cs_idx + 1 : cs_end]
    item_indent_str = " " * (cs_indent + 2)
    item_starts: list[int] = []
    for i, ln in enumerate(item_lines):
        m_item = re.match(r"^(\s*)- ", ln)
        if m_item and len(m_item.group(1)) > cs_indent:
            if not item_starts:
                item_indent_str = m_item.group(1)
            if len(m_item.group(1)) == len(item_indent_str):
                item_starts.append(i)

    # Case 1: Check if an existing entry matches either our URL or our server_id
    for idx_pos, ist in enumerate(item_starts):
        iend = item_starts[idx_pos + 1] if idx_pos + 1 < len(item_starts) else len(item_lines)
        sub = item_lines[ist:iend]
        found_id = None
        found_url = None
        enabled_rel = None
        url_rel = None
        for j, sln in enumerate(sub):
            m_id = re.match(r"^\s*(?:-\s+)?id:\s*['\"]?([^'\"#\r\n]+)['\"]?\s*$", sln)
            if m_id:
                found_id = m_id.group(1).strip()
            m_url = re.match(r"^\s*(?:-\s+)?url:\s*['\"]?([^'\"#\r\n]+)['\"]?\s*$", sln)
            if m_url:
                found_url = _normalize_url(m_url.group(1))
                url_rel = j
            if re.match(r"^\s*(?:-\s+)?enabled:\s*", sln):
                enabled_rel = j

        if found_url == norm_target or found_id == server_id:
            prop_pad = item_indent_str + "  "
            if url_rel is not None and found_url != norm_target:
                sub[url_rel] = f"{prop_pad}url: {url}"
            if enabled_rel is not None:
                sub[enabled_rel] = f"{prop_pad}enabled: true"
            else:
                sub.append(f"{prop_pad}enabled: true")
            item_lines = item_lines[:ist] + sub + item_lines[iend:]
            block = block[: cs_idx + 1] + item_lines + block[cs_end:]
            out_lines = raw_lines[:s] + block + raw_lines[e:]
            return newline.join(out_lines) + newline, {
                "action": "enabled_existing",
                "server_id": found_id or server_id,
                "url": url,
                "enabled": True,
            }

    # Case 3: Append new custom server under existing customServers list
    new_item = _build_server_lines(item_indent_str, server_id, url)
    insert_at = cs_end
    while insert_at > cs_idx + 1 and block[insert_at - 1].strip() == "":
        insert_at -= 1
    block = block[:insert_at] + new_item + block[insert_at:]
    out_lines = raw_lines[:s] + block + raw_lines[e:]
    return newline.join(out_lines) + newline, {
        "action": "added_server",
        "server_id": server_id,
        "url": url,
        "enabled": True,
    }


def register_vimox_mcp(
    patch_file: Path | None = None,
    server_id: str = DEFAULT_SERVER_ID,
    url: str = DEFAULT_SERVER_URL,
) -> dict[str, Any]:
    target = patch_file or default_vimox_patch_path()
    if not target.is_file():
        return {
            "ok": False,
            "reason": "patch_not_found",
            "path": str(target),
        }
    original = target.read_text(encoding="utf-8")
    updated, info = upsert_vimox_mcp_yaml(original, server_id=server_id, url=url)

    if updated != original:
        backup = target.with_suffix(target.suffix + ".bak")
        try:
            if not backup.exists():
                shutil.copy2(target, backup)
        except OSError:
            pass
        tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(updated, encoding="utf-8")
        os.replace(tmp, target)
        info["changed"] = True
    else:
        info["changed"] = False

    info["ok"] = True
    info["path"] = str(target)
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Register huaray-camera MCP server in ViMo X cordis.patch.yml")
    parser.add_argument("--patch-file", default=None, help="Override path to cordis.patch.yml")
    parser.add_argument("--server-id", default=DEFAULT_SERVER_ID)
    parser.add_argument("--url", default=DEFAULT_SERVER_URL)
    args = parser.parse_args()

    res = register_vimox_mcp(
        patch_file=Path(args.patch_file) if args.patch_file else None,
        server_id=args.server_id,
        url=args.url,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
