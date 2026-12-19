"""游戏状态机：追踪真人玩家选择的角色、当前剧本进度、各玩家发言历史。"""
import copy
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional


@dataclass
class ChatMessage:
    role: str          # "user"(真人玩家) / "player1".."playerN" / "host" / "system"
    content: str
    timestamp: float = field(default_factory=time.time)
    message_id: str = ""
    sender_username: str = ""
    act: int = -1                  # 消息产生时所处章节号（事件化时间线核心元数据）
    kind: str = "speech"           # "speech" | "chapter_unlock" | "tool_audit" | "system"
    visibility: str = "public"     # "public" | "host_only" | "private:player{pid}"


@dataclass
class Note:
    """主持人可维护的玩家笔记。"""

    id: str
    title: str
    content: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    revision: int = 1


class RelationBoardRevisionConflict(ValueError):
    """关系板写入时使用了过期的 revision。"""


class GameState:
    """一局游戏的可独立使用的状态容器。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.current_act: int = -1              # 当前已解锁章节号；-1 表示尚未开局
            self.human_player_id: Optional[int] = None  # 真人玩家选择的角色
            self.ai_player_ids: List[int] = []       # 其余玩家
            self.player_names: Dict[int, str] = {}   # {玩家编号: 显示名}
            self.host_messages: List[ChatMessage] = []    # 主持人区聊天记录
            self.discuss_messages: List[ChatMessage] = [] # 玩家讨论区聊天记录
            self._notes: Dict[str, Note] = {}
            self._relation_board: Dict[str, Any] = {
                "revision": 0,
                "nodes": [],
                "edges": [],
            }
            self._relation_board_suggestions: Dict[str, Dict[str, Any]] = {}
            self._ai_notebooks: Dict[int, str] = {}
            self._chapter_digests: Dict[str, Dict[int, str]] = {}
            self._ai_personas: Dict[int, str] = {}   # 开局锁定的 AI 玩家性格标签，整局不变
            self.hint_level: int = 0                 # 当前章节分级扶车等级 (0..3)，切章自动归零

    # ==================== 角色 ====================

    def set_roles(self, human_player_id: int, player_names: Dict[int, str]) -> None:
        with self.lock:
            self.human_player_id = human_player_id
            self.player_names = dict(player_names)
            self.ai_player_ids = [pid for pid in sorted(player_names.keys()) if pid != human_player_id]

    # ==================== 剧本推进 ====================

    def advance_to(self, act: int) -> bool:
        """单调推进到指定章节号（仅允许严格大于当前章节号，防止倒退），切章自动归零扶车等级。"""
        if isinstance(act, bool) or not isinstance(act, int):
            raise ValueError("章节号必须是整数")
        with self.lock:
            if act <= self.current_act:
                return False
            self.current_act = act
            self.hint_level = 0
            return True

    # ==================== 分级扶车状态机 ====================

    def bump_hint_level(self, max_level: int = 3) -> int:
        """递增当前章节的扶车等级（封顶 max_level），返回递增后的等级。"""
        cap = max(1, int(max_level))
        with self.lock:
            self.hint_level = min(cap, max(0, int(self.hint_level)) + 1)
            return self.hint_level

    def reset_hint_level(self) -> None:
        with self.lock:
            self.hint_level = 0

    # ==================== AI 玩家开局性格标签（整局冻结） ====================

    def set_ai_personas(self, personas: Optional[Mapping[Any, Any]]) -> Dict[int, str]:
        cleaned: Dict[int, str] = {}
        if isinstance(personas, Mapping):
            for pid, tag in personas.items():
                if str(pid).lstrip("-").isdigit() and isinstance(tag, str) and tag.strip():
                    cleaned[int(pid)] = tag.strip().lower()
        with self.lock:
            self._ai_personas = cleaned
            return dict(self._ai_personas)

    def get_ai_persona(self, player_id: int) -> Optional[str]:
        with self.lock:
            return self._ai_personas.get(int(player_id))

    def ai_personas_snapshot(self) -> Dict[int, str]:
        with self.lock:
            return {int(pid): str(tag) for pid, tag in self._ai_personas.items()}

    def restore_ai_personas(self, data: Optional[Mapping[Any, Any]]) -> None:
        self.set_ai_personas(data)

    # ==================== 聊天记录 ====================

    def append_host(self, role: str, content: str) -> None:
        with self.lock:
            self.host_messages.append(ChatMessage(role=role, content=content))

    def append_discuss(
        self,
        role: str,
        content: str,
        *,
        message_id: str = "",
        sender_username: str = "",
        act: Optional[int] = None,
        kind: Optional[str] = None,
        visibility: str = "public",
    ) -> None:
        with self.lock:
            resolved_act = self.current_act if act is None else int(act)
            resolved_kind = kind or ("system" if role == "system" else "speech")
            self.discuss_messages.append(
                ChatMessage(
                    role=role,
                    content=content,
                    message_id=message_id,
                    sender_username=sender_username,
                    act=resolved_act,
                    kind=resolved_kind,
                    visibility=str(visibility or "public"),
                )
            )

    def append_chapter_unlock(self, act: int, reason: str = "") -> bool:
        """在时间线写入不可变的章节解锁事件（幂等，同一章节不重复写入）。"""
        target_act = int(act)
        with self.lock:
            for existing in self.discuss_messages:
                if existing.kind == "chapter_unlock" and int(existing.act) == target_act:
                    return False
            self.discuss_messages.append(
                ChatMessage(
                    role="system",
                    content=str(reason or ""),
                    message_id=uuid.uuid4().hex,
                    act=target_act,
                    kind="chapter_unlock",
                    visibility="public",
                )
            )
            return True

    def append_tool_audit(self, summary: str) -> None:
        """写入仅主持人可见的跨回合工具执行审计摘要，消除主持人工具失忆。"""
        text = str(summary or "").strip()
        if not text:
            return
        with self.lock:
            self.discuss_messages.append(
                ChatMessage(
                    role="system",
                    content=text,
                    message_id=uuid.uuid4().hex,
                    act=self.current_act,
                    kind="tool_audit",
                    visibility="host_only",
                )
            )

    def append_whisper(
        self,
        target_pid: int,
        content: str,
        *,
        message_id: str = "",
    ) -> ChatMessage:
        """写入仅主持人与目标玩家可见的私密传音。"""
        text = str(content or "").strip()
        if not text:
            raise ValueError("私聊内容不能为空")
        with self.lock:
            msg = ChatMessage(
                role="host",
                content=text,
                message_id=message_id or uuid.uuid4().hex,
                act=self.current_act,
                kind="speech",
                visibility=f"private:player{int(target_pid)}",
            )
            self.discuss_messages.append(msg)
            return msg

    def has_chapter_unlock_events(self) -> bool:
        with self.lock:
            return any(m.kind == "chapter_unlock" for m in self.discuss_messages)

    def host_messages_snapshot(self) -> List[ChatMessage]:
        with self.lock:
            return list(self.host_messages)

    def discuss_messages_snapshot(self) -> List[ChatMessage]:
        with self.lock:
            return list(self.discuss_messages)

    # ==================== 玩家笔记 ====================

    @staticmethod
    def _note_to_dict(note: Note) -> Dict[str, Any]:
        return {
            "id": note.id,
            "title": note.title,
            "content": note.content,
            "created_at": note.created_at,
            "updated_at": note.updated_at,
            "revision": note.revision,
        }

    @staticmethod
    def _check_note_revision(note: Note, expected_revision: Optional[int]) -> None:
        if expected_revision is None:
            return
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
            raise ValueError("expected_revision 必须是整数")
        if note.revision != expected_revision:
            raise ValueError(
                f"笔记版本冲突：当前 revision={note.revision}，"
                f"期望 revision={expected_revision}"
            )

    def notes_snapshot(self) -> List[Dict[str, Any]]:
        """返回笔记快照，调用方不会拿到内部 Note 对象。"""
        with self.lock:
            return [self._note_to_dict(note) for note in self._notes.values()]

    def restore_notes(self, notes: List[Dict[str, Any]]) -> None:
        """从存档恢复笔记，保留原来的 ID、时间戳与 revision。"""
        restored: Dict[str, Note] = {}
        for raw in notes or []:
            if not isinstance(raw, dict):
                continue
            try:
                note_id = str(raw.get("id") or "")
                title = str(raw.get("title") or "").strip()
                content = raw.get("content", "")
                if not note_id or not title or not isinstance(content, str):
                    continue
                restored[note_id] = Note(
                    id=note_id,
                    title=title,
                    content=content,
                    created_at=float(raw.get("created_at") or time.time()),
                    updated_at=float(raw.get("updated_at") or time.time()),
                    revision=max(1, int(raw.get("revision") or 1)),
                )
            except (TypeError, ValueError):
                continue
        with self.lock:
            self._notes = restored

    def get_note(self, note_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            note = self._notes.get(str(note_id))
            return self._note_to_dict(note) if note is not None else None

    def create_note(self, title: str, content: str = "") -> Dict[str, Any]:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("笔记标题不能为空")
        if not isinstance(content, str):
            raise ValueError("笔记内容必须是字符串")

        now = time.time()
        with self.lock:
            while True:
                note_id = f"note-{uuid.uuid4().hex[:12]}"
                if note_id not in self._notes:
                    break
            note = Note(
                id=note_id,
                title=title.strip(),
                content=content,
                created_at=now,
                updated_at=now,
            )
            self._notes[note_id] = note
            return self._note_to_dict(note)

    def update_note(self, note_id: str, title: Optional[str] = None,
                    content: Optional[str] = None,
                    expected_revision: Optional[int] = None) -> Dict[str, Any]:
        if title is None and content is None:
            raise ValueError("title 和 content 至少要提供一项")
        if title is not None and (not isinstance(title, str) or not title.strip()):
            raise ValueError("笔记标题不能为空")
        if content is not None and not isinstance(content, str):
            raise ValueError("笔记内容必须是字符串")

        with self.lock:
            note = self._notes.get(str(note_id))
            if note is None:
                raise ValueError("笔记不存在")
            self._check_note_revision(note, expected_revision)
            if title is not None:
                note.title = title.strip()
            if content is not None:
                note.content = content
            note.updated_at = time.time()
            note.revision += 1
            return self._note_to_dict(note)

    def replace_note_text(self, note_id: str, old_str: str, new_str: str,
                          replace_all: bool = False,
                          expected_revision: Optional[int] = None) -> Dict[str, Any]:
        if not isinstance(old_str, str) or old_str == "":
            raise ValueError("old_str 不能为空")
        if not isinstance(new_str, str):
            raise ValueError("new_str 必须是字符串")
        if not isinstance(replace_all, bool):
            raise ValueError("replace_all 必须是布尔值")

        with self.lock:
            note = self._notes.get(str(note_id))
            if note is None:
                raise ValueError("笔记不存在")
            self._check_note_revision(note, expected_revision)

            match_count = note.content.count(old_str)
            if match_count == 0:
                raise ValueError("old_str 在笔记内容中未找到")
            if match_count > 1 and not replace_all:
                raise ValueError(
                    f"old_str 匹配到 {match_count} 处，请提供更精确的内容或设置 replace_all=true"
                )

            if replace_all:
                note.content = note.content.replace(old_str, new_str)
            else:
                note.content = note.content.replace(old_str, new_str, 1)
            note.updated_at = time.time()
            note.revision += 1
            return self._note_to_dict(note)

    def delete_note(self, note_id: str) -> bool:
        with self.lock:
            return self._notes.pop(str(note_id), None) is not None

    # ==================== 私人人物关系板 ====================

    def relation_board_snapshot(self) -> Dict[str, Any]:
        """返回独立的 JSON 数据，调用方不能碰到内部状态。"""
        with self.lock:
            return copy.deepcopy(self._relation_board)

    def update_relation_board(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        expected_revision: int,
    ) -> Dict[str, Any]:
        """原子替换整张关系板，并在成功后递增 revision。"""
        if isinstance(expected_revision, bool) or not isinstance(
            expected_revision, int
        ):
            raise ValueError("expected_revision 必须是整数")

        with self.lock:
            current_revision = int(self._relation_board.get("revision", 0))
            if current_revision != expected_revision:
                raise RelationBoardRevisionConflict(
                    "关系板版本冲突："
                    f"当前 revision={current_revision}，"
                    f"期望 revision={expected_revision}"
                )
            self._relation_board = {
                "revision": current_revision + 1,
                "nodes": copy.deepcopy(nodes),
                "edges": copy.deepcopy(edges),
            }
            return copy.deepcopy(self._relation_board)

    def restore_relation_board(
        self,
        board: Optional[Mapping[str, Any]],
    ) -> None:
        """从存档恢复关系板；旧快照或缺字段时恢复为空板。"""
        restored: Dict[str, Any] = {
            "revision": 0,
            "nodes": [],
            "edges": [],
        }
        if isinstance(board, Mapping):
            try:
                revision = int(board.get("revision") or 0)
            except (TypeError, ValueError):
                revision = 0
            nodes = board.get("nodes")
            edges = board.get("edges")
            restored = {
                "revision": max(0, revision),
                "nodes": (
                    [
                        copy.deepcopy(item)
                        for item in nodes
                        if isinstance(item, dict)
                    ]
                    if isinstance(nodes, list)
                    else []
                ),
                "edges": (
                    [
                        copy.deepcopy(item)
                        for item in edges
                        if isinstance(item, dict)
                    ]
                    if isinstance(edges, list)
                    else []
                ),
            }
        with self.lock:
            self._relation_board = restored

    # ==================== 主持人关系板草案建议 ====================

    def add_relation_suggestion(
        self,
        *,
        summary: str,
        nodes: Optional[List[Dict[str, Any]]] = None,
        edges: Optional[List[Dict[str, Any]]] = None,
        source: str = "host",
    ) -> Dict[str, Any]:
        clean_summary = str(summary or "").strip()
        if not clean_summary:
            raise ValueError("建议摘要不能为空")
        clean_source = str(source or "host").strip() or "host"
        now = time.time()
        with self.lock:
            suggestion_id = f"sugg-{uuid.uuid4().hex[:12]}"
            item = {
                "id": suggestion_id,
                "summary": clean_summary,
                "nodes": copy.deepcopy(list(nodes or [])),
                "edges": copy.deepcopy(list(edges or [])),
                "status": "pending",
                "source": clean_source,
                "act": int(self.current_act),
                "created_at": now,
            }
            self._relation_board_suggestions[suggestion_id] = item
            return copy.deepcopy(item)

    def relation_suggestions_snapshot(self) -> List[Dict[str, Any]]:
        with self.lock:
            items = [
                copy.deepcopy(item)
                for item in self._relation_board_suggestions.values()
            ]
        items.sort(key=lambda x: float(x.get("created_at") or 0.0), reverse=True)
        return items

    def get_relation_suggestion(self, suggestion_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._relation_board_suggestions.get(str(suggestion_id))
            return copy.deepcopy(item) if item is not None else None

    def set_relation_suggestion_status(
        self,
        suggestion_id: str,
        status: str,
    ) -> Optional[Dict[str, Any]]:
        with self.lock:
            item = self._relation_board_suggestions.get(str(suggestion_id))
            if item is None:
                return None
            item["status"] = str(status)
            return copy.deepcopy(item)

    def restore_relation_suggestions(
        self,
        items: Optional[List[Dict[str, Any]]],
    ) -> None:
        restored: Dict[str, Dict[str, Any]] = {}
        for raw in items or []:
            if not isinstance(raw, dict):
                continue
            sid = str(raw.get("id") or "").strip()
            if not sid:
                continue
            restored[sid] = copy.deepcopy(raw)
        with self.lock:
            self._relation_board_suggestions = restored

    # ==================== AI 玩家私有备忘录 ====================

    AI_NOTEBOOK_MAX_CHARS = 1500

    def get_ai_notebook(self, player_id: int) -> str:
        with self.lock:
            return str(self._ai_notebooks.get(int(player_id), ""))

    def set_ai_notebook(self, player_id: int, content: str) -> str:
        if not isinstance(content, str):
            raise ValueError("备忘录内容必须是字符串")
        text = content.strip()
        if len(text) > self.AI_NOTEBOOK_MAX_CHARS:
            raise ValueError(
                f"备忘录长度不能超过 {self.AI_NOTEBOOK_MAX_CHARS} 字"
            )
        with self.lock:
            self._ai_notebooks[int(player_id)] = text
            return text

    def ai_notebooks_snapshot(self) -> Dict[int, str]:
        with self.lock:
            return {int(pid): str(text) for pid, text in self._ai_notebooks.items()}

    def restore_ai_notebooks(self, data: Optional[Mapping[Any, Any]]) -> None:
        restored: Dict[int, str] = {}
        if isinstance(data, Mapping):
            for pid, content in data.items():
                if str(pid).lstrip("-").isdigit() and isinstance(content, str):
                    restored[int(pid)] = content[: self.AI_NOTEBOOK_MAX_CHARS]
        with self.lock:
            self._ai_notebooks = restored

    # ==================== L2 章节冻结摘要 ====================

    def get_chapter_digest(self, actor: str, act: int) -> Optional[str]:
        with self.lock:
            return self._chapter_digests.get(str(actor), {}).get(int(act))

    def set_chapter_digest(self, actor: str, act: int, digest: str) -> None:
        text = str(digest or "").strip()
        if not text:
            return
        with self.lock:
            self._chapter_digests.setdefault(str(actor), {})[int(act)] = text

    def delete_chapter_digests(self, actor: str, acts: List[int]) -> int:
        """删除指定 actor 的一批 L2 章节冻结摘要（用于 /undocompact 无损回滚）。"""
        removed = 0
        key = str(actor)
        with self.lock:
            bucket = self._chapter_digests.get(key)
            if not bucket:
                return 0
            for act in acts or []:
                try:
                    act_int = int(act)
                except (TypeError, ValueError):
                    continue
                if act_int in bucket:
                    del bucket[act_int]
                    removed += 1
            if not bucket:
                self._chapter_digests.pop(key, None)
        return removed

    def replace_actor_chapter_digests(
        self,
        actor: str,
        digests: Optional[Mapping[int, str]],
    ) -> None:
        """将指定 actor 的 L2 章节冻结摘要原子恢复为快照状态。"""
        key = str(actor)
        restored: Dict[int, str] = {}
        if isinstance(digests, Mapping):
            for act, text in digests.items():
                try:
                    act_int = int(act)
                except (TypeError, ValueError):
                    continue
                if isinstance(text, str) and text.strip():
                    restored[act_int] = text.strip()
        with self.lock:
            if restored:
                self._chapter_digests[key] = restored
            else:
                self._chapter_digests.pop(key, None)

    def actor_chapter_digests(self, actor: str) -> Dict[int, str]:
        with self.lock:
            return dict(self._chapter_digests.get(str(actor), {}))

    def chapter_digests_snapshot(self) -> Dict[str, Dict[str, str]]:
        with self.lock:
            return {
                str(actor): {str(act): str(text) for act, text in acts.items()}
                for actor, acts in self._chapter_digests.items()
            }

    def restore_chapter_digests(self, data: Optional[Mapping[Any, Any]]) -> None:
        restored: Dict[str, Dict[int, str]] = {}
        if isinstance(data, Mapping):
            for actor, acts in data.items():
                if not isinstance(acts, Mapping):
                    continue
                bucket: Dict[int, str] = {}
                for act, text in acts.items():
                    if str(act).lstrip("-").isdigit() and isinstance(text, str) and text.strip():
                        bucket[int(act)] = text.strip()
                if bucket:
                    restored[str(actor)] = bucket
        with self.lock:
            self._chapter_digests = restored
