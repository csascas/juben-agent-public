"""本地会话持久化（JSON 清单），让对局跨服务重启存活。

背景：``SessionRegistry`` 原本是纯内存的，进程一关会话就全没了。存档
（``api_saves/{session_id}.bin``）虽然还在磁盘上，但它是按会话 ID 索引的，
会话没了就再也访问不到，表现就是「关闭服务后对局消失、保存/加载对局失效」。

这个模块把每个会话的「元数据 + 当前对局快照」写进
``api_sessions/{session_id}.json``，服务启动时由 ``SessionRegistry`` 读回，
从而让对局跨重启存活。

与存档（``api_saves/``）的职责差异：

- ``api_sessions/``：**会话当前状态**，随每次写操作自动落盘，保证不丢。
- ``api_saves/``：用户**显式保存的存档点**（pickle），用于回滚到某一章。

JSON 而非 pickle：会话清单是当前状态的镜像，用 JSON 可读、可控、无反序列化
风险；显式存档沿用既有 pickle 格式，不改动。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Mapping, Optional

#: 会话清单格式版本；未来结构变化时用于迁移/丢弃旧清单。
MANIFEST_VERSION = 1

#: 会话 ID 必须是 uuid4().hex，恢复时用它挡住路径穿越。
_SESSION_ID_RE = re.compile(r"\A[0-9a-fA-F]{8,64}\Z")

DEFAULT_DIR_NAME = "api_sessions"


def _atomic_write_json(path: str, payload: Mapping[str, Any]) -> None:
    """先写临时文件再 ``os.replace``，避免半截文件把会话写坏。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


class SessionStore:
    """会话清单的读写、列出与删除（每个会话一个 JSON 文件）。"""

    def __init__(self, project_root: str, dir_name: str = DEFAULT_DIR_NAME) -> None:
        self.directory = os.path.join(project_root, dir_name)

    def path(self, session_id: str) -> str:
        return os.path.join(self.directory, f"{session_id}.json")

    def write(
        self,
        session_id: str,
        *,
        owner_id: str = "",
        created_at: float,
        last_seen_at: float,
        snapshot: Mapping[str, Any],
    ) -> None:
        """把会话元数据与当前快照落盘（覆盖写）。"""
        payload = {
            "version": MANIFEST_VERSION,
            "session_id": session_id,
            "owner_id": str(owner_id or ""),
            "script_root": str(snapshot.get("script_root") or "juben"),
            "created_at": float(created_at),
            "last_seen_at": float(last_seen_at),
            "saved_at": time.time(),
            "snapshot": dict(snapshot),
        }
        _atomic_write_json(self.path(session_id), payload)

    def delete(self, session_id: str) -> None:
        try:
            os.remove(self.path(session_id))
        except FileNotFoundError:
            pass

    def load_all(self) -> List[Dict[str, Any]]:
        """读回全部会话清单，按创建时间升序；损坏或非法的直接跳过。"""
        if not os.path.isdir(self.directory):
            return []
        manifests: List[Dict[str, Any]] = []
        for name in sorted(os.listdir(self.directory)):
            if not name.endswith(".json"):
                continue
            try:
                with open(
                    os.path.join(self.directory, name), "r", encoding="utf-8"
                ) as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if data.get("version") != MANIFEST_VERSION:
                continue
            session_id = str(data.get("session_id") or "")
            if not _SESSION_ID_RE.match(session_id):
                continue
            if not isinstance(data.get("snapshot"), dict):
                continue
            manifests.append(data)
        manifests.sort(key=lambda item: float(item.get("created_at") or 0.0))
        return manifests

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        """按 ID 读取单个会话清单；不存在或损坏返回 None。"""
        if not is_valid_session_id(session_id):
            return None
        path = self.path(session_id)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
            return None
        if not isinstance(data.get("snapshot"), dict):
            return None
        return data

    def exists(self, session_id: str) -> bool:
        return os.path.isfile(self.path(session_id))


def is_valid_session_id(session_id: str) -> bool:
    return bool(_SESSION_ID_RE.match(str(session_id or "")))


__all__ = ["SessionStore", "MANIFEST_VERSION", "is_valid_session_id"]
