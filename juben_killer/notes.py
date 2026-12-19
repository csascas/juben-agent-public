"""主持人笔记工具：提供笔记的查询、创建、精确替换与删除能力。"""
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from .game_state import GameState


NOTES_TOOL = {
    "type": "function",
    "function": {
        "name": "notes",
        "description": (
            "管理公共笔记（list/view/create/str_replace/delete）。改删前须先 view；old_str 不含行号。"
            "【防剧透红线】仅记已公开事实或待解疑点，禁写未揭示答案/手册机密。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "enum": ["list", "view", "create", "str_replace", "delete"],
                },
                "note_id": {"type": "string", "description": "view/str_replace/delete 必填"},
                "title": {"type": "string", "description": "create 必填"},
                "content": {"type": "string", "description": "create 初始正文"},
                "old_str": {"type": "string", "description": "str_replace 原文（精确匹配，不含行号）"},
                "new_str": {"type": "string", "description": "str_replace 新文本（空串即删除）"},
                "replace_all": {"type": "boolean", "description": "str_replace 替换全部匹配"},
                "expected_revision": {"type": "integer", "description": "可选，需匹配 view 版本"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class NoteToolSession:
    """单个 HostAgent 的笔记查看状态。"""

    viewed_revisions: Dict[str, int] = field(default_factory=dict)


def _failure(message: str) -> Dict[str, Any]:
    return {"ok": False, "error": message}


def _required_string(args: Dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{key} 不能为空")
    return value


def _optional_string(args: Dict[str, Any], key: str,
                     default: Optional[str] = None) -> Optional[str]:
    value = args.get(key, default)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} 必须是字符串")
    return value


def _number_lines(content: str) -> str:
    lines = content.splitlines()
    return "\n".join(f"{index:4d} | {line}" for index, line in enumerate(lines, start=1))


def _validate_expected_revision(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("expected_revision 必须是整数")
    return value


def _handle_list(state) -> Dict[str, Any]:
    notes = state.notes_snapshot()
    summaries = [
        {
            "id": note["id"],
            "title": note["title"],
            "revision": note["revision"],
            "created_at": note["created_at"],
            "updated_at": note["updated_at"],
            "content_length": len(note["content"]),
        }
        for note in notes
    ]
    return {"ok": True, "count": len(summaries), "notes": summaries}


def _handle_view(args: Dict[str, Any], session: NoteToolSession,
                 state) -> Dict[str, Any]:
    note_id = _required_string(args, "note_id")
    note = state.get_note(note_id)
    if note is None:
        raise ValueError("笔记不存在")

    revision = int(note["revision"])
    session.viewed_revisions[note_id] = revision
    return {
        "ok": True,
        "note": note,
        "numbered_content": _number_lines(note["content"]),
    }


def _handle_create(args: Dict[str, Any], state) -> Dict[str, Any]:
    title = _required_string(args, "title")
    content = _optional_string(args, "content", "") or ""
    return {"ok": True, "note": state.create_note(title, content)}


def _handle_str_replace(args: Dict[str, Any], session: NoteToolSession,
                        state) -> Dict[str, Any]:
    note_id = _required_string(args, "note_id")
    old_str = _required_string(args, "old_str")
    new_str = _optional_string(args, "new_str")
    if new_str is None:
        raise ValueError("new_str 不能为空；要删除文本请传入空字符串")
    replace_all = args.get("replace_all", False)
    expected_revision = _validate_expected_revision(args.get("expected_revision"))

    viewed_revision = session.viewed_revisions.get(note_id)
    if viewed_revision is None:
        raise ValueError("请先使用 notes(command=\"view\") 查看笔记后再修改")

    current = state.get_note(note_id)
    if current is None:
        session.viewed_revisions.pop(note_id, None)
        raise ValueError("笔记不存在")
    current_revision = int(current["revision"])
    if current_revision != viewed_revision:
        session.viewed_revisions.pop(note_id, None)
        raise ValueError("笔记已被修改，请重新 view 后再编辑")
    if expected_revision is not None and expected_revision != viewed_revision:
        raise ValueError("expected_revision 与已查看的 revision 不一致")

    note = state.replace_note_text(
        note_id,
        old_str,
        new_str,
        replace_all=replace_all,
        expected_revision=viewed_revision,
    )
    session.viewed_revisions.pop(note_id, None)
    return {"ok": True, "note": note}


def _handle_delete(args: Dict[str, Any], session: NoteToolSession,
                   state) -> Dict[str, Any]:
    note_id = _required_string(args, "note_id")
    expected_revision = _validate_expected_revision(args.get("expected_revision"))

    viewed_revision = session.viewed_revisions.get(note_id)
    if viewed_revision is None:
        raise ValueError("请先使用 notes(command=\"view\") 查看笔记后再删除")

    current = state.get_note(note_id)
    if current is None:
        session.viewed_revisions.pop(note_id, None)
        raise ValueError("笔记不存在")
    current_revision = int(current["revision"])
    if current_revision != viewed_revision:
        session.viewed_revisions.pop(note_id, None)
        raise ValueError("笔记已被修改，请重新 view 后再删除")
    if expected_revision is not None and expected_revision != viewed_revision:
        raise ValueError("expected_revision 与已查看的 revision 不一致")

    deleted = state.delete_note(note_id)
    session.viewed_revisions.pop(note_id, None)
    if not deleted:
        raise ValueError("笔记不存在")
    return {"ok": True, "deleted": True, "note_id": note_id}


def execute_note_tool(args: Dict[str, Any], session: NoteToolSession,
                      state: GameState) -> Dict[str, Any]:
    """执行 notes 工具；业务错误统一返回 {"ok": false, "error": ...}。"""
    try:
        if not isinstance(args, dict):
            raise ValueError("工具参数必须是对象")
        command = _required_string(args, "command")
        if command == "list":
            return _handle_list(state)
        if command == "view":
            return _handle_view(args, session, state)
        if command == "create":
            return _handle_create(args, state)
        if command == "str_replace":
            return _handle_str_replace(args, session, state)
        if command == "delete":
            return _handle_delete(args, session, state)
        raise ValueError(f"不支持的 command：{command}")
    except (ValueError, TypeError, KeyError) as exc:
        return _failure(str(exc) or "笔记操作失败")
    except Exception as exc:
        return _failure(f"笔记操作失败：{exc}")
