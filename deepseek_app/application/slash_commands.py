"""斜杠指令的解析规则（前端与后端共用同一套语义）。

约定：任何**以 ``/`` 开头**的发言都按指令处理，永远不会进入 LLM 上下文。
指令由前端输入框负责执行（压缩 / 撤销压缩），HTTP 层只做一道守卫：
如果客户端仍然把这类文本当普通发言提交，直接返回 ``invalid_command``，
避免指令被写进对话历史。
"""
from __future__ import annotations

from typing import Tuple


#: 目前支持的指令名（不含前导斜杠），与前端注册表保持一致。
SUPPORTED_SLASH_COMMANDS: Tuple[str, ...] = ("compact", "undocompact")

#: 指令非法时统一使用的错误码。
INVALID_COMMAND_CODE = "invalid_command"


def is_slash_statement(value: object) -> bool:
    """判断一条发言是否以 ``/`` 开头（去空白后）。"""
    return str(value or "").strip().startswith("/")


def slash_command_name(value: object) -> str:
    """取指令名：``/compact`` → ``compact``；不是指令时返回空串。"""
    text = str(value or "").strip().lower()
    if not text.startswith("/"):
        return ""
    return text[1:].strip()


def is_supported_slash_command(value: object) -> bool:
    """判断是否为受支持的指令（大小写不敏感）。"""
    return slash_command_name(value) in SUPPORTED_SLASH_COMMANDS


def invalid_command_message(value: object) -> str:
    """按「已支持」与「不认识」区分提示文案。"""
    if is_supported_slash_command(value):
        return "指令不能作为发言发送，请在输入框的指令预选中执行。"
    supported = "、".join(f"/{name}" for name in SUPPORTED_SLASH_COMMANDS)
    return f"没有这条指令。当前可用指令：{supported}"
