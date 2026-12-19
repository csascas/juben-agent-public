"""Application service for a player-authored character relationship board."""
from __future__ import annotations

import copy
import math
import uuid
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from juben_killer.game_state import (
    GameState,
    RelationBoardRevisionConflict,
)


RELATION_CATEGORIES = {
    "family",
    "romance",
    "friend",
    "work",
    "hostile",
    "debt",
    "suspect",
    "other",
}
RELATION_DIRECTIONS = {"forward", "both", "none", "unknown"}
RELATION_CERTAINTIES = {"confirmed", "guess", "rumor"}
RELATION_STATUSES = {"current", "past", "unknown"}


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} 必须是对象")
    return value


def _list(value: Any, label: str) -> List[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    return value


def _text(
    value: Any,
    label: str,
    *,
    max_length: int,
    allow_empty: bool = True,
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} 必须是字符串")
    if not allow_empty and not value.strip():
        raise ValueError(f"{label} 不能为空")
    if len(value) > max_length:
        raise ValueError(f"{label} 不能超过 {max_length} 个字符")
    return value


def _choice(value: Any, label: str, allowed: Set[str]) -> str:
    text = _text(value, label, max_length=32, allow_empty=False)
    if text not in allowed:
        raise ValueError(f"{label} 不合法")
    return text


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数字")
    return number


def _reject_extra(
    value: Mapping[str, Any],
    allowed: Set[str],
    label: str,
) -> None:
    extra = set(value) - allowed
    if extra:
        names = ", ".join(sorted(str(name) for name in extra))
        raise ValueError(f"{label} 包含未知字段：{names}")


class RelationBoardService:
    """Validate and atomically replace the current session's private board."""

    MAX_NODES = 50
    MAX_EDGES = 100
    MAX_NODE_LABEL = 80
    MAX_ALIASES = 8
    MAX_ALIAS = 32
    MAX_EDGE_LABEL = 80
    MAX_EVIDENCE = 1000
    MAX_NOTE = 2000
    MAX_ID = 64

    def __init__(self, state: GameState) -> None:
        self._state = state

    def snapshot(self) -> Dict[str, Any]:
        """Return a detached JSON representation of the board."""
        return self._state.relation_board_snapshot()

    @classmethod
    def normalize_update(
        cls,
        expected_revision: int,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Validate and normalize a full board replacement."""
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected_revision 必须是大于等于 0 的整数")

        normalized_nodes = cls._normalize_nodes(nodes)
        node_ids = {node["id"] for node in normalized_nodes}
        normalized_edges = cls._normalize_edges(edges, node_ids)
        return {
            "nodes": normalized_nodes,
            "edges": normalized_edges,
        }

    def update(
        self,
        expected_revision: int,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Validate and atomically replace the board."""
        normalized = self.normalize_update(
            expected_revision,
            nodes,
            edges,
        )
        return self._state.update_relation_board(
            normalized["nodes"],
            normalized["edges"],
            expected_revision=expected_revision,
        )

    @classmethod
    def _normalize_nodes(
        cls,
        nodes: Any,
    ) -> List[Dict[str, Any]]:
        raw_nodes = _list(nodes, "nodes")
        if len(raw_nodes) > cls.MAX_NODES:
            raise ValueError(f"nodes 不能超过 {cls.MAX_NODES} 个")

        normalized: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        for index, raw in enumerate(raw_nodes):
            node = _mapping(raw, f"nodes[{index}]")
            _reject_extra(
                node,
                {"id", "player_id", "label", "aliases", "note", "position"},
                f"nodes[{index}]",
            )
            node_id = _text(
                node.get("id"),
                f"nodes[{index}].id",
                max_length=cls.MAX_ID,
                allow_empty=False,
            )
            if node_id in seen_ids:
                raise ValueError(f"节点 id 重复：{node_id}")
            seen_ids.add(node_id)

            player_id = node.get("player_id")
            if player_id is not None and (
                isinstance(player_id, bool) or not isinstance(player_id, int)
            ):
                raise ValueError(f"nodes[{index}].player_id 必须是整数或 null")

            aliases_raw = _list(node.get("aliases"), f"nodes[{index}].aliases")
            if len(aliases_raw) > cls.MAX_ALIASES:
                raise ValueError(
                    f"nodes[{index}].aliases 不能超过 {cls.MAX_ALIASES} 个"
                )
            aliases = []
            for alias_index, alias in enumerate(aliases_raw):
                normalized_alias = _text(
                    alias,
                    f"nodes[{index}].aliases[{alias_index}]",
                    max_length=cls.MAX_ALIAS,
                ).strip()
                if normalized_alias:
                    aliases.append(normalized_alias)

            position = _mapping(
                node.get("position"),
                f"nodes[{index}].position",
            )
            _reject_extra(
                position,
                {"x", "y"},
                f"nodes[{index}].position",
            )
            normalized.append(
                {
                    "id": node_id,
                    "player_id": player_id,
                    "label": _text(
                        node.get("label"),
                        f"nodes[{index}].label",
                        max_length=cls.MAX_NODE_LABEL,
                    ),
                    "aliases": aliases,
                    "note": _text(
                        node.get("note"),
                        f"nodes[{index}].note",
                        max_length=cls.MAX_NOTE,
                    ),
                    "position": {
                        "x": _number(
                            position.get("x"),
                            f"nodes[{index}].position.x",
                        ),
                        "y": _number(
                            position.get("y"),
                            f"nodes[{index}].position.y",
                        ),
                    },
                }
            )
        return normalized

    @classmethod
    def _normalize_edges(
        cls,
        edges: Any,
        node_ids: Set[str],
    ) -> List[Dict[str, Any]]:
        raw_edges = _list(edges, "edges")
        if len(raw_edges) > cls.MAX_EDGES:
            raise ValueError(f"edges 不能超过 {cls.MAX_EDGES} 个")

        normalized: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        for index, raw in enumerate(raw_edges):
            edge = _mapping(raw, f"edges[{index}]")
            _reject_extra(
                edge,
                {
                    "id",
                    "source_id",
                    "target_id",
                    "label",
                    "category",
                    "direction",
                    "certainty",
                    "status",
                    "evidence",
                    "note",
                },
                f"edges[{index}]",
            )
            edge_id = _text(
                edge.get("id"),
                f"edges[{index}].id",
                max_length=cls.MAX_ID,
                allow_empty=False,
            )
            if edge_id in seen_ids:
                raise ValueError(f"边 id 重复：{edge_id}")
            seen_ids.add(edge_id)

            source_id = _text(
                edge.get("source_id"),
                f"edges[{index}].source_id",
                max_length=cls.MAX_ID,
                allow_empty=False,
            )
            target_id = _text(
                edge.get("target_id"),
                f"edges[{index}].target_id",
                max_length=cls.MAX_ID,
                allow_empty=False,
            )
            if source_id not in node_ids:
                raise ValueError(f"edges[{index}].source_id 引用了不存在的节点")
            if target_id not in node_ids:
                raise ValueError(f"edges[{index}].target_id 引用了不存在的节点")

            normalized.append(
                {
                    "id": edge_id,
                    "source_id": source_id,
                    "target_id": target_id,
                    "label": _text(
                        edge.get("label"),
                        f"edges[{index}].label",
                        max_length=cls.MAX_EDGE_LABEL,
                    ),
                    "category": _choice(
                        edge.get("category"),
                        f"edges[{index}].category",
                        RELATION_CATEGORIES,
                    ),
                    "direction": _choice(
                        edge.get("direction"),
                        f"edges[{index}].direction",
                        RELATION_DIRECTIONS,
                    ),
                    "certainty": _choice(
                        edge.get("certainty"),
                        f"edges[{index}].certainty",
                        RELATION_CERTAINTIES,
                    ),
                    "status": _choice(
                        edge.get("status"),
                        f"edges[{index}].status",
                        RELATION_STATUSES,
                    ),
                    "evidence": _text(
                        edge.get("evidence"),
                        f"edges[{index}].evidence",
                        max_length=cls.MAX_EVIDENCE,
                    ),
                    "note": _text(
                        edge.get("note"),
                        f"edges[{index}].note",
                        max_length=cls.MAX_NOTE,
                    ),
                }
            )
        return normalized


def merge_relation_suggestion_into_board(
    existing_nodes: List[Dict[str, Any]],
    existing_edges: List[Dict[str, Any]],
    suggestion: Mapping[str, Any],
    *,
    node_indices: Optional[List[int]] = None,
    edge_indices: Optional[List[int]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Incrementally merge a host relation-board suggestion without overwriting existing work.

    - Deduplicates nodes by player_id, label, or alias (case-insensitive).
    - Places newly created nodes below existing nodes to avoid overlapping user layouts.
    - Coerces out-of-enum or overly long fields into safe defaults instead of failing with 400.
    """
    nodes = [copy.deepcopy(node) for node in (existing_nodes or [])]
    edges = [copy.deepcopy(edge) for edge in (existing_edges or [])]

    by_pid: Dict[int, Dict[str, Any]] = {}
    by_label: Dict[str, Dict[str, Any]] = {}
    by_alias: Dict[str, Dict[str, Any]] = {}

    def _index_node(node: Dict[str, Any]) -> None:
        pid = node.get("player_id")
        if isinstance(pid, int) and not isinstance(pid, bool):
            by_pid[pid] = node
        lbl = str(node.get("label") or "").strip().lower()
        if lbl:
            by_label[lbl] = node
        for alias in node.get("aliases") or []:
            akey = str(alias or "").strip().lower()
            if akey and akey not in by_alias:
                by_alias[akey] = node

    for node in nodes:
        _index_node(node)

    # Calculate non-overlapping origin below existing nodes
    if nodes:
        xs = [
            float((n.get("position") or {}).get("x", 120.0))
            for n in nodes
            if isinstance(n.get("position"), Mapping)
        ]
        ys = [
            float((n.get("position") or {}).get("y", 120.0))
            for n in nodes
            if isinstance(n.get("position"), Mapping)
        ]
        origin_x = min(xs) if xs else 120.0
        origin_y = (max(ys) + 180.0) if ys else 120.0
    else:
        origin_x = 120.0
        origin_y = 120.0

    added_nodes = 0

    def _clean_aliases(raw_aliases: Any) -> List[str]:
        if not isinstance(raw_aliases, (list, tuple)):
            return []
        cleaned: List[str] = []
        for item in raw_aliases:
            text = str(item or "").strip()[: RelationBoardService.MAX_ALIAS]
            if text and text not in cleaned:
                cleaned.append(text)
            if len(cleaned) >= RelationBoardService.MAX_ALIASES:
                break
        return cleaned

    def _merge_node_meta(
        target: Dict[str, Any],
        *,
        player_id: Optional[int],
        aliases: List[str],
        note: str,
    ) -> None:
        if player_id is not None and target.get("player_id") is None:
            target["player_id"] = player_id
            by_pid[player_id] = target
        if aliases:
            merged = list(target.get("aliases") or [])
            for a in aliases:
                if a not in merged and len(merged) < RelationBoardService.MAX_ALIASES:
                    merged.append(a)
            target["aliases"] = merged
            for a in merged:
                by_alias.setdefault(a.lower(), target)
        if note and not str(target.get("note") or "").strip():
            target["note"] = note[: RelationBoardService.MAX_NOTE]

    def ensure_node(
        label: str,
        player_id: Optional[int] = None,
        aliases: Optional[List[str]] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        nonlocal added_nodes
        clean_label = str(label or "").strip()[: RelationBoardService.MAX_NODE_LABEL]
        clean_aliases = _clean_aliases(aliases)
        clean_note = str(note or "").strip()[: RelationBoardService.MAX_NOTE]

        if player_id is not None and player_id in by_pid:
            node = by_pid[player_id]
            _merge_node_meta(node, player_id=player_id, aliases=clean_aliases, note=clean_note)
            return node

        key = clean_label.lower()
        if key and key in by_label:
            node = by_label[key]
            _merge_node_meta(node, player_id=player_id, aliases=clean_aliases, note=clean_note)
            return node
        if key and key in by_alias:
            node = by_alias[key]
            _merge_node_meta(node, player_id=player_id, aliases=clean_aliases, note=clean_note)
            return node
        for a in clean_aliases:
            ak = a.lower()
            if ak in by_label:
                node = by_label[ak]
                _merge_node_meta(node, player_id=player_id, aliases=clean_aliases, note=clean_note)
                return node

        col = added_nodes % 4
        row = added_nodes // 4
        added_nodes += 1
        new_node: Dict[str, Any] = {
            "id": f"node_{uuid.uuid4().hex[:10]}",
            "player_id": player_id,
            "label": clean_label or f"人物{len(nodes) + 1}",
            "aliases": clean_aliases,
            "note": clean_note,
            "position": {
                "x": float(origin_x + col * 260.0),
                "y": float(origin_y + row * 170.0),
            },
        }
        nodes.append(new_node)
        _index_node(new_node)
        return new_node

    raw_nodes = list(suggestion.get("nodes") or [])
    if node_indices is not None:
        allowed_node_idx = {int(i) for i in node_indices}
        raw_nodes = [
            item for idx, item in enumerate(raw_nodes) if idx in allowed_node_idx
        ]
    for raw_node in raw_nodes:
        if not isinstance(raw_node, Mapping):
            continue
        raw_pid = raw_node.get("player_id")
        pid_val = (
            int(raw_pid)
            if isinstance(raw_pid, int) and not isinstance(raw_pid, bool)
            else None
        )
        ensure_node(
            label=str(raw_node.get("label") or ""),
            player_id=pid_val,
            aliases=raw_node.get("aliases"),
            note=str(raw_node.get("note") or ""),
        )

    existing_edge_keys = {
        (
            str(e.get("source_id") or ""),
            str(e.get("target_id") or ""),
            str(e.get("label") or "").strip().lower(),
        )
        for e in edges
    }
    raw_edges = list(suggestion.get("edges") or [])
    if edge_indices is not None:
        allowed_edge_idx = {int(i) for i in edge_indices}
        raw_edges = [
            item for idx, item in enumerate(raw_edges) if idx in allowed_edge_idx
        ]
    for raw_edge in raw_edges:
        if not isinstance(raw_edge, Mapping):
            continue
        src_label = str(raw_edge.get("source_label") or "").strip()
        tgt_label = str(raw_edge.get("target_label") or "").strip()
        edge_label = str(raw_edge.get("label") or "").strip()[
            : RelationBoardService.MAX_EDGE_LABEL
        ]
        if not src_label or not tgt_label or not edge_label:
            continue
        src_node = ensure_node(src_label)
        tgt_node = ensure_node(tgt_label)
        if src_node["id"] == tgt_node["id"]:
            continue
        edge_key = (src_node["id"], tgt_node["id"], edge_label.lower())
        if edge_key in existing_edge_keys:
            continue
        existing_edge_keys.add(edge_key)

        raw_cat = str(raw_edge.get("category") or "other").strip().lower()
        category = raw_cat if raw_cat in RELATION_CATEGORIES else "other"
        raw_dir = str(raw_edge.get("direction") or "forward").strip().lower()
        direction = raw_dir if raw_dir in RELATION_DIRECTIONS else "forward"
        raw_cert = str(raw_edge.get("certainty") or "guess").strip().lower()
        certainty = raw_cert if raw_cert in RELATION_CERTAINTIES else "guess"
        raw_status = str(raw_edge.get("status") or "current").strip().lower()
        status = raw_status if raw_status in RELATION_STATUSES else "current"

        edges.append(
            {
                "id": f"edge_{uuid.uuid4().hex[:10]}",
                "source_id": src_node["id"],
                "target_id": tgt_node["id"],
                "label": edge_label,
                "category": category,
                "direction": direction,
                "certainty": certainty,
                "status": status,
                "evidence": str(raw_edge.get("evidence") or "")[
                    : RelationBoardService.MAX_EVIDENCE
                ],
                "note": str(raw_edge.get("note") or "")[
                    : RelationBoardService.MAX_NOTE
                ],
            }
        )

    return nodes, edges


__all__ = [
    "RelationBoardRevisionConflict",
    "RelationBoardService",
    "merge_relation_suggestion_into_board",
    "RELATION_CATEGORIES",
    "RELATION_DIRECTIONS",
    "RELATION_CERTAINTIES",
    "RELATION_STATUSES",
]
