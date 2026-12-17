#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional


# ---------- Common: time, sorting, output ----------

def parse_time(value: str):
    """Parse an ISO timestamp into a timezone-aware datetime; return None if unparseable."""
    if not value or not isinstance(value, str):
        return None
    try:
        from datetime import datetime, timezone
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        # Truncate overly long fractional seconds for Python 3.9's fromisoformat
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
        return dt
    except (ValueError, TypeError):
        return None


def format_time(value: str) -> str:
    """Convert an ISO timestamp to local time formatted as YYYY-MM-DD HH:MM."""
    if not value:
        return "-"
    dt = parse_time(value)
    if dt is None:
        return value
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


SORT_FIELDS = ("session_id", "created_at", "updated_at", "cwd", "title")


def parse_sort_spec(spec: str) -> list:
    """Parse the --sort-by spec, e.g. "created_at-,updated_at+", into [(field, reverse), ...]."""
    result = []
    for raw_token in spec.split(","):
        token = raw_token.strip()
        if not token:
            raise argparse.ArgumentTypeError(f"Invalid sort field: {spec!r} (empty field)")
        reverse = False
        if token[-1] in "+-":
            reverse = token[-1] == "-"
            token = token[:-1].strip()
        field = token.lower()
        if not field:
            raise argparse.ArgumentTypeError(f"Invalid sort field: {raw_token.strip()!r}")
        if field not in SORT_FIELDS:
            hint = ""
            if field[0] in "+-" and field[1:] in SORT_FIELDS:
                hint = f" (use a suffix for direction, e.g. {field[1:]}-)"
            raise argparse.ArgumentTypeError(
                f"Unknown sort field: {token!r} (valid: {', '.join(SORT_FIELDS)}){hint}"
            )
        result.append((field, reverse))
    return result


def positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid positive integer: {value!r}")
    if n < 1:
        raise argparse.ArgumentTypeError(f"Must be a positive integer: {value!r}")
    return n


def sort_rows(rows: list, spec: list) -> None:
    """Sort rows in place by spec; fields are compared in order, ties broken by session_id ascending."""
    def key_for(row: dict, field: str):
        if field in ("created_at", "updated_at"):
            dt = parse_time(row.get(field) or "")
            return (1, dt.timestamp()) if dt is not None else (0, 0.0)
        return row.get(field) or ""

    rows.sort(key=lambda r: r["session_id"])
    for field, reverse in reversed(spec):
        rows.sort(key=lambda r: key_for(r, field), reverse=reverse)


def make_row(session_id: str, created: str, updated: str, cwd: str, title: str) -> dict:
    return {
        "session_id": session_id,
        "created_at": created,
        "updated_at": updated,
        "cwd": cwd,
        "title": title,
    }


def print_table(rows: list) -> None:
    id_width = max(len("SESSION_ID"), *(len(r["session_id"]) for r in rows))
    time_width = 16
    cwd_width = max(len("CWD"), *(len(r["cwd"] or "-") for r in rows))
    print(f"{'SESSION_ID':<{id_width}}  {'CREATED_AT':<{time_width}}  {'UPDATED_AT':<{time_width}}  {'CWD':<{cwd_width}}  TITLE")
    print(f"{'-' * id_width}  {'-' * time_width}  {'-' * time_width}  {'-' * cwd_width}  {'-' * 40}")
    for r in rows:
        created = format_time(r["created_at"])
        updated = format_time(r["updated_at"])
        cwd = r["cwd"] or "-"
        print(f"{r['session_id']:<{id_width}}  {created:<{time_width}}  {updated:<{time_width}}  {cwd:<{cwd_width}}  {r['title']}")


def rows_as_json(rows: list) -> str:
    out = [
        {
            "session_id": r["session_id"],
            "created_at": format_time(r["created_at"]),
            "updated_at": format_time(r["updated_at"]),
            "cwd": r["cwd"] or "-",
            "title": r["title"],
        }
        for r in rows
    ]
    return json.dumps(out, ensure_ascii=False, indent=2)


# ---------- Codex ----------

def extract_codex_text(content) -> str:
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
    """Read ~/.codex/session_index.jsonl and return a session_id -> thread_name mapping."""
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


def parse_codex_file(path: Path, index_titles: Optional[dict] = None) -> dict:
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

                # Try to extract session_id / id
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

                # Try to extract an explicit title (skip "name": tool-definition payloads also carry name, e.g. "exec")
                if not explicit_title:
                    for title_key in ("title", "session_name"):
                        for container in (obj, payload):
                            val = container.get(title_key)
                            if isinstance(val, str) and val.strip():
                                explicit_title = val.strip()
                                break
                        if explicit_title:
                            break

                # Use the first user message as a fallback title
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
                        text = extract_codex_text(raw_content)
                        # Skip system-injected prefix blocks and keep the user's real input
                        if text and not text.startswith((
                            "<environment_context",
                            "<user_instructions",
                            "<skills_instructions",
                            "<turn_context",
                        )):
                            fallback_title = " ".join(text.split())

    except OSError as exc:
        return make_row(path.stem, "", "", "", f"<read failed: {exc}>")

    if not session_id:
        # Typical filename format: rollout-2026-12-16T10-00-00-<uuid>.jsonl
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

    return make_row(session_id, created, updated, cwd, title)


def load_codex_rows():
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    sessions_dir = codex_home / "sessions"

    if not sessions_dir.exists():
        return None, f"Sessions directory not found: {sessions_dir}"

    files = sorted(
        sessions_dir.rglob("*.jsonl"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )

    if not files:
        return None, f"No .jsonl session files found under {sessions_dir}"

    index_titles = load_index_titles(codex_home)
    rows = [parse_codex_file(path, index_titles) for path in files]
    return rows, None


# ---------- Claude Code ----------

def extract_claude_text(content) -> str:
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


def parse_claude_file(path: Path) -> dict:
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

                # Use the first user message as a fallback title
                if not fallback_title and rec_type == "user" and not obj.get("isMeta"):
                    msg = obj.get("message")
                    raw_content = msg.get("content") if isinstance(msg, dict) else None
                    text = extract_claude_text(raw_content)
                    # Skip system-injected prefix blocks such as local commands, keep the user's real input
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
        return make_row(path.stem, "", "", "", f"<read failed: {exc}>")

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

    return make_row(session_id, created, updated, cwd, title)


def load_claude_rows():
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    projects_dir = claude_home / "projects"

    if not projects_dir.exists():
        return None, f"Projects directory not found: {projects_dir}"

    files = sorted(
        (p for p in projects_dir.glob("*/*.jsonl") if p.is_file()),
        key=lambda p: p.stat().st_mtime if p.exists() else 0,
        reverse=True,
    )

    if not files:
        return None, f"No .jsonl session files found under {projects_dir}"

    rows = [parse_claude_file(path) for path in files]
    return rows, None


# ---------- CLI ----------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="List Codex / Claude Code sessions")
    parser.add_argument("source", choices=("codex", "claude"), help="session source")
    parser.add_argument(
        "--sort-by",
        type=parse_sort_spec,
        default="updated_at-",
        metavar="SPEC",
        help="Sort fields, comma-separated; suffix - descending, + ascending (+ optional). "
             "Valid: session_id, created_at, updated_at, cwd, title. Default: updated_at-",
    )
    parser.add_argument(
        "--limit",
        type=positive_int,
        default=None,
        metavar="N",
        help="Only print the first N rows (after sorting)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output a JSON array instead of a table",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    loader = {"codex": load_codex_rows, "claude": load_claude_rows}[args.source]
    rows, err = loader()
    if err:
        if args.json:
            print(err, file=sys.stderr)
            print("[]")
        else:
            print(err)
        return

    sort_rows(rows, args.sort_by)

    if args.limit is not None:
        rows = rows[:args.limit]

    if args.json:
        print(rows_as_json(rows))
    else:
        print_table(rows)


if __name__ == "__main__":
    main()
