#!/usr/bin/env python3
import json
import os
from pathlib import Path
from typing import Optional


def extract_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("text"), dict) and isinstance(item["text"].get("value"), str):
                    parts.append(item["text"]["value"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return " ".join(p.strip() for p in parts if p and p.strip()).strip()
    return ""


def load_index_titles(codex_home: Path) -> dict[str, str]:
    """读取 ~/.codex/session_index.jsonl，返回 session_id -> thread_name 映射。"""
    titles: dict[str, str] = {}
    index_path = codex_home / "session_index.jsonl"
    try:
        with index_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                sid = obj.get("id")
                name = obj.get("thread_name")
                if isinstance(sid, str) and isinstance(name, str) and sid.strip() and name.strip():
                    titles[sid.strip()] = name.strip()
    except OSError:
        pass
    return titles


def format_time(value: str) -> str:
    """把 ISO 时间戳转为本地时间 YYYY-MM-DD HH:MM。"""
    if not value:
        return "-"
    try:
        from datetime import datetime, timezone
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        # 截断超长小数秒，兼容 Python 3.9 的 fromisoformat
        if "." in raw:
            head, tail = raw.split(".", 1)
            digits = ""
            i = 0
            while i < len(tail) and tail[i].isdigit():
                digits += tail[i]
                i += 1
            raw = head + ("." + digits[:6] if digits else "") + tail[i:]
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return value


def parse_session_file(path: Path, index_titles: Optional[dict] = None) -> tuple:
    session_id = ""
    explicit_title = ""
    fallback_title = ""
    first_ts = ""
    meta_ts = ""
    last_ts = ""
    cwd = ""

    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if not isinstance(obj, dict):
                    continue

                line_ts = ""
                for ts_key in ("timestamp", "created_at", "ts"):
                    if isinstance(obj.get(ts_key), str) and obj[ts_key]:
                        line_ts = obj[ts_key]
                        break
                if line_ts:
                    if not first_ts:
                        first_ts = line_ts
                    last_ts = line_ts

                # 尝试提取 session_id / id
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if obj.get("type") == "session_meta" and not meta_ts:
                    v = payload.get("timestamp")
                    if isinstance(v, str) and v.strip():
                        meta_ts = v.strip()
                if obj.get("type") == "session_meta" and not cwd:
                    v = payload.get("cwd")
                    if isinstance(v, str) and v.strip():
                        cwd = v.strip()
                    else:
                        roots = payload.get("runtime_workspace_roots")
                        if isinstance(roots, list):
                            for root in roots:
                                if isinstance(root, str) and root.strip():
                                    cwd = root.strip()
                                    break
                for candidate in (
                    obj.get("session_id"),
                    obj.get("conversation_id"),
                    payload.get("session_id"),
                    payload.get("id"),
                    obj.get("id") if obj.get("type") in ("session_meta", "meta", "session") else None,
                ):
                    if isinstance(candidate, str) and candidate.strip() and not session_id:
                        session_id = candidate.strip()
                        break

                # 尝试提取显式 title（不用 "name"：工具定义等 payload 也带 name，如 "exec"）
                if not explicit_title:
                    for title_key in ("title", "session_name"):
                        for container in (obj, payload):
                            val = container.get(title_key)
                            if isinstance(val, str) and val.strip():
                                explicit_title = val.strip()
                                break
                        if explicit_title:
                            break

                # 提取首条用户消息作为兜底标题
                if not fallback_title:
                    role = obj.get("role") or payload.get("role")
                    msg_type = obj.get("type") or payload.get("type")
                    if role == "user" or msg_type in ("user_message", "input_text"):
                        raw_content = (
                            obj.get("content")
                            or payload.get("content")
                            or payload.get("message")
                            or obj.get("text")
                            or payload.get("text")
                        )
                        text = extract_text(raw_content)
                        # 跳过系统注入的前缀块，取用户真实输入
                        if text and not text.startswith((
                            "<environment_context",
                            "<user_instructions",
                            "<skills_instructions",
                            "<turn_context",
                        )):
                            fallback_title = " ".join(text.split())

    except OSError as exc:
        return path.stem, f"<读取失败: {exc}>", "", "", "", ""

    if not session_id:
        # 常见文件名格式如 rollout-2026-12-16T10-00-00-<uuid>.jsonl
        parts = path.stem.split("-")
        session_id = "-".join(parts[-5:]) if len(parts) >= 5 else path.stem

    title = (
        (index_titles or {}).get(session_id)
        or explicit_title
        or (
            (fallback_title[:80] + "…") if len(fallback_title) > 80 else fallback_title
        )
        or path.stem
    )

    created = meta_ts or first_ts
    updated = last_ts
    if not updated:
        try:
            from datetime import datetime
            updated = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
        except OSError:
            updated = ""

    return session_id, format_time(created), format_time(updated), cwd or "-", title


def main() -> None:
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    sessions_dir = codex_home / "sessions"

    if not sessions_dir.exists():
        print(f"未找到 sessions 目录: {sessions_dir}")
        return

    files = sorted(
        sessions_dir.rglob("*.jsonl"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )

    if not files:
        print(f"在 {sessions_dir} 下未找到任何 .jsonl 会话文件")
        return

    index_titles = load_index_titles(codex_home)

    rows = []
    for path in files:
        sid, created, updated, cwd, title = parse_session_file(path, index_titles)
        rows.append((sid, created, updated, cwd, title, str(path)))

    id_width = max(len("SESSION_ID"), *(len(r[0]) for r in rows))
    time_width = 16
    cwd_width = max(len("CWD"), *(len(r[3]) for r in rows))
    print(f"{'SESSION_ID':<{id_width}}  {'CREATED_AT':<{time_width}}  {'UPDATED_AT':<{time_width}}  {'CWD':<{cwd_width}}  TITLE")
    print(f"{'-' * id_width}  {'-' * time_width}  {'-' * time_width}  {'-' * cwd_width}  {'-' * 40}")
    for sid, created, updated, cwd, title, _ in rows:
        print(f"{sid:<{id_width}}  {created:<{time_width}}  {updated:<{time_width}}  {cwd:<{cwd_width}}  {title}")


if __name__ == "__main__":
    main()
