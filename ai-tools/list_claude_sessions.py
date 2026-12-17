#!/usr/bin/env python3
import json
import os
from pathlib import Path


def extract_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in (None, "text") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return " ".join(p.strip() for p in parts if p and p.strip()).strip()
    return ""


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


def parse_session_file(path: Path) -> tuple:
    session_id = ""
    ai_title = ""
    custom_title = ""
    fallback_title = ""
    cwd = ""
    first_ts = ""
    last_ts = ""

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

                if obj.get("isSidechain"):
                    continue

                ts = obj.get("timestamp")
                if isinstance(ts, str) and ts.strip():
                    ts = ts.strip()
                    if not first_ts or ts < first_ts:
                        first_ts = ts
                    if not last_ts or ts > last_ts:
                        last_ts = ts

                sid = obj.get("sessionId")
                if isinstance(sid, str) and sid.strip() and not session_id:
                    session_id = sid.strip()

                if not cwd:
                    v = obj.get("cwd")
                    if isinstance(v, str) and v.strip():
                        cwd = v.strip()

                rec_type = obj.get("type")
                if rec_type == "custom-title":
                    v = obj.get("customTitle")
                    if isinstance(v, str) and v.strip():
                        custom_title = v.strip()
                elif rec_type == "ai-title":
                    v = obj.get("aiTitle")
                    if isinstance(v, str) and v.strip():
                        ai_title = v.strip()

                # 提取首条用户消息作为兜底标题
                if not fallback_title and rec_type == "user" and not obj.get("isMeta"):
                    msg = obj.get("message")
                    raw_content = msg.get("content") if isinstance(msg, dict) else None
                    text = extract_text(raw_content)
                    # 跳过本地命令等系统注入的前缀块，取用户真实输入
                    if text and not text.startswith((
                        "<local-command",
                        "<command-name",
                        "<command-message",
                        "<bash-stdout",
                        "<bash-stderr",
                        "<system-reminder",
                        "<environment_context",
                    )):
                        fallback_title = " ".join(text.split())

    except OSError as exc:
        return path.stem, f"<读取失败: {exc}>", "", "", ""

    if not session_id:
        session_id = path.stem

    title = (
        custom_title
        or ai_title
        or (
            (fallback_title[:80] + "…") if len(fallback_title) > 80 else fallback_title
        )
        or session_id
    )

    created = first_ts
    updated = last_ts
    try:
        st = path.stat()
        from datetime import datetime
        if not created:
            created = datetime.fromtimestamp(getattr(st, "st_birthtime", st.st_ctime)).astimezone().isoformat()
        if not updated:
            updated = datetime.fromtimestamp(st.st_mtime).astimezone().isoformat()
    except OSError:
        pass

    return session_id, format_time(created), format_time(updated), cwd or "-", title


def main() -> None:
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    projects_dir = claude_home / "projects"

    if not projects_dir.exists():
        print(f"未找到 projects 目录: {projects_dir}")
        return

    files = sorted(
        (p for p in projects_dir.glob("*/*.jsonl") if p.is_file()),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )

    if not files:
        print(f"在 {projects_dir} 下未找到任何 .jsonl 会话文件")
        return

    rows = []
    for path in files:
        sid, created, updated, cwd, title = parse_session_file(path)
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
