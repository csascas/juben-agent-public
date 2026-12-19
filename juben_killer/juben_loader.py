"""剧本加载器：扫描 juben/<剧本名>/ 目录，读取 .md 剧本，构建剧本树。"""
import html
import json
import os
import posixpath
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import unquote


SCRIPTS_DIR_NAME = "juben"
DEFAULT_SCRIPT_NAME = "猫岛谋杀循环"

NON_SCRIPT_DIRS = frozenset(
    {
        "web",
        "node_modules",
        "deepseek_app",
        "juben_killer",
        "scripts",
        "docs",
        "tests",
        "api_saves",
        "api_sessions",
        "api_rooms",
        "api_room_saves",
        "dist",
        "build",
        "memories",
        "__pycache__",
    }
)


def is_script_dir(path: str) -> bool:
    """判断目录是否为合法剧本目录：存在 0/ 子目录且至少含有一个 <数字>.md。"""
    if not path or not os.path.isdir(path):
        return False
    host_dir = os.path.join(path, "0")
    if not os.path.isdir(host_dir):
        return False
    try:
        return any(
            name.endswith(".md") and name[:-3].isdigit()
            for name in os.listdir(host_dir)
        )
    except OSError:
        return False


def _read_script_metadata(script_dir: str) -> Dict[str, Any]:
    path = os.path.join(script_dir, "script.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _script_aliases(script_dir: str) -> set:
    meta = _read_script_metadata(script_dir)
    aliases = set()
    for field in ("id", "name", "title"):
        val = meta.get(field)
        if isinstance(val, str) and val.strip():
            aliases.add(val.strip())
    legacy_ids = meta.get("legacy_ids")
    if isinstance(legacy_ids, list):
        for item in legacy_ids:
            if isinstance(item, str) and item.strip():
                aliases.add(item.strip())
    return aliases


def discover_script_dirs(project_root: str) -> List[Tuple[str, str]]:
    """发现项目下全部可用剧本目录，返回 ``[(script_root, abs_path), ...]``。

    优先扫描 ``<project_root>/juben/<剧本名>/``（新标准布局）；
    若 ``<project_root>/juben/`` 本身就是一个剧本目录（含 ``0/N.md``，兼容旧测试/单本布局），
    则将其作为 ``("juben", path)`` 返回；同时向下兼容项目根目录下的遗留剧本目录。
    """
    root = os.path.realpath(project_root)
    results: List[Tuple[str, str]] = []
    seen_keys = set()
    seen_paths = set()

    def _add(key: str, abs_path: str) -> None:
        real_path = os.path.realpath(abs_path)
        if key in seen_keys or real_path in seen_paths:
            return
        seen_keys.add(key)
        seen_paths.add(real_path)
        results.append((key, real_path))

    container = os.path.join(root, SCRIPTS_DIR_NAME)
    if os.path.isdir(container) and _is_inside(root, container):
        container_real = os.path.realpath(container)
        if is_script_dir(container_real):
            _add(SCRIPTS_DIR_NAME, container_real)
        else:
            try:
                entries = sorted(os.listdir(container_real))
            except OSError:
                entries = []
            for entry in entries:
                if entry.startswith("."):
                    continue
                cand = os.path.join(container_real, entry)
                cand_real = os.path.realpath(cand)
                if not _is_inside(container_real, cand_real) or cand_real == container_real:
                    continue
                if is_script_dir(cand_real):
                    _add(entry, cand_real)
            # 当 juben/ 已作为多剧本容器目录使用时，仅展示 juben/ 下的剧本，不把项目根目录杂项当成剧本
            if results:
                return results

    try:
        top_entries = sorted(os.listdir(root))
    except OSError:
        top_entries = []
    for entry in top_entries:
        if entry.startswith(".") or entry in NON_SCRIPT_DIRS or entry == SCRIPTS_DIR_NAME:
            continue
        cand = os.path.join(root, entry)
        cand_real = os.path.realpath(cand)
        if not _is_inside(root, cand_real) or cand_real == root:
            continue
        if is_script_dir(cand_real):
            _add(entry, cand_real)

    return results


def _pick_default_script(discovered: List[Tuple[str, str]]) -> Tuple[str, str]:
    for key, abs_path in discovered:
        aliases = _script_aliases(abs_path)
        if SCRIPTS_DIR_NAME in aliases or key == DEFAULT_SCRIPT_NAME:
            return key, abs_path
    return discovered[0]


def resolve_script_dir(project_root: str, script_root: str = "") -> Tuple[str, str]:
    """将 ``script_root`` 解析为 ``(规范标识, 绝对路径)`` 并严格限制在项目目录内。

    支持：
    1. 新布局剧本目录名：``"猫岛谋杀循环"`` -> ``<project_root>/juben/猫岛谋杀循环``
    2. 显式相对路径：``"juben/猫岛谋杀循环"`` -> 规范化为 ``"猫岛谋杀循环"``
    3. 遗留顶层目录：``"juben"``（若 ``juben/0/0.md`` 存在）或 ``"existing"``
    4. 旧存档/旧会话别名：``"juben"`` / ``"juben_shuangchi"`` / ``"juben_toulumen"``
       通过 ``script.json`` 的 ``id`` / ``legacy_ids`` / ``name`` 自动映射到新位置。
    """
    root = os.path.realpath(project_root)
    raw = str(script_root or "").strip()

    if not raw:
        discovered = discover_script_dirs(root)
        if discovered:
            return _pick_default_script(discovered)
        return SCRIPTS_DIR_NAME, os.path.join(root, SCRIPTS_DIR_NAME)

    if os.path.isabs(raw):
        raise ValueError("script_root 必须是项目内的相对目录")

    posix_raw = raw.replace("\\", "/")
    norm_posix = posixpath.normpath(posix_raw)
    if (
        not norm_posix
        or norm_posix in {".", ".."}
        or norm_posix.startswith("../")
        or "/../" in norm_posix
    ):
        raise ValueError("script_root 不能越过项目目录")

    parts = [p for p in norm_posix.split("/") if p]
    container = os.path.join(root, SCRIPTS_DIR_NAME)
    container_real = os.path.realpath(container) if os.path.exists(container) else container

    # 先检查符号链接越权，防止绕过目录边界
    cand_in_root = os.path.join(root, *parts)
    if os.path.lexists(cand_in_root):
        real_r = os.path.realpath(cand_in_root)
        if not _is_inside(root, real_r) or real_r == root:
            raise ValueError("script_root 不能越过项目目录")

    cand_in_container = os.path.join(container, *parts)
    if os.path.lexists(cand_in_container):
        real_c = os.path.realpath(cand_in_container)
        if not _is_inside(root, real_c) or real_c == root:
            raise ValueError("script_root 不能越过项目目录")

    # 1. 显式传入 "juben/<name>"
    if len(parts) >= 2 and parts[0] == SCRIPTS_DIR_NAME:
        sub_parts = parts[1:]
        cand = os.path.realpath(os.path.join(container, *sub_parts))
        if _is_inside(container_real, cand) and cand != container_real and is_script_dir(cand):
            canonical = "/".join(sub_parts)
            return canonical, cand

    # 2. 直接命中 juben/<name>（当 juben/ 作为剧本库容器时）
    if os.path.isdir(container) and _is_inside(root, container) and not is_script_dir(container):
        cand = os.path.realpath(os.path.join(container, *parts))
        if _is_inside(container_real, cand) and cand != container_real and is_script_dir(cand):
            return norm_posix, cand

    # 3. 直接命中项目根目录下的剧本目录（兼容旧单本 juben/ 或测试目录）
    cand_root_real = os.path.realpath(cand_in_root)
    if _is_inside(root, cand_root_real) and cand_root_real != root and is_script_dir(cand_root_real):
        return norm_posix, cand_root_real

    # 4. 通过 script.json 的 id / legacy_ids / name 做旧存档兼容映射
    discovered = discover_script_dirs(root)
    for key, abs_path in discovered:
        if norm_posix == key or norm_posix in _script_aliases(abs_path):
            return key, abs_path

    # 5. 传入默认 "juben" 且 juben/ 是多剧本容器但未显式声明 legacy_ids 时，选默认剧本
    if norm_posix == SCRIPTS_DIR_NAME and discovered:
        return _pick_default_script(discovered)

    # 6. 未找到合法剧本，返回边界内的路径供上层判断 404
    if os.path.isdir(cand_in_root) and _is_inside(root, cand_root_real) and cand_root_real != root:
        return norm_posix, cand_root_real
    if os.path.isdir(container) and not is_script_dir(container):
        return norm_posix, os.path.join(container, *parts)
    return norm_posix, cand_in_root


def default_script_root(project_root: str) -> str:
    """返回项目的默认剧本标识。"""
    key, _abs_dir = resolve_script_dir(project_root, "")
    return key


CHAPTER_PATTERN = re.compile(r"^(\d+)\.md$", re.IGNORECASE)


# 章节图片后缀白名单：大小写不敏感，仅匹配文件名末尾。
# 例: 2.jpg / 2.JPG / cover.png
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif")
_IMAGE_SUFFIX_PATTERN = re.compile(r"\.(jpg|jpeg|png|gif)$", re.IGNORECASE)

_HTML_IMAGE_PATTERN = re.compile(
    r"""<img\b[^>]*?\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)')[^>]*>""",
    re.IGNORECASE | re.DOTALL,
)
_MARKDOWN_IMAGE_PATTERN = re.compile(
    r"""!\[[^\]]*\]\(\s*(?:<([^>]+)>|([^)\s]+))\s*\)""",
    re.IGNORECASE,
)


def _normalise_image_ref(raw: str) -> str:
    """Normalize a local Markdown/HTML image reference to a POSIX path."""
    value = html.unescape(str(raw or "")).strip()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    value = re.split(r"[?#]", value, maxsplit=1)[0]
    if (
        not value
        or value.startswith(("/", "\\"))
        or re.match(r"^[a-z][a-z0-9+.-]*:", value, re.IGNORECASE)
    ):
        return ""
    value = unquote(value).replace("\\", "/")
    value = posixpath.normpath(value)
    if (
        value in {"", ".", ".."}
        or value.startswith("../")
        or "/../" in value
        or not _IMAGE_SUFFIX_PATTERN.search(value)
    ):
        return ""
    return value


def _is_inside(base: str, candidate: str) -> bool:
    try:
        base_path = os.path.realpath(base)
        candidate_path = os.path.realpath(candidate)
        return os.path.commonpath([base_path, candidate_path]) == base_path
    except ValueError:
        return False


def _extract_image_refs(content: str) -> List[str]:
    matches: List[Tuple[int, str]] = []
    for pattern in (_HTML_IMAGE_PATTERN, _MARKDOWN_IMAGE_PATTERN):
        for match in pattern.finditer(content or ""):
            raw = next((group for group in match.groups() if group), "")
            ref = _normalise_image_ref(raw)
            if ref:
                matches.append((match.start(), ref))

    refs: List[str] = []
    seen = set()
    for _, ref in sorted(matches, key=lambda item: item[0]):
        if ref in seen:
            continue
        seen.add(ref)
        refs.append(ref)
    return refs



class ScriptBundle:
    """剧本包：包含主持人剧本与所有玩家剧本。"""

    def __init__(self, root: str) -> None:
        self.root = root
        self.host_chapters: Dict[int, str] = {}      # {章节号: 内容}
        self.player_chapters: Dict[int, Dict[int, str]] = {}  # {玩家编号: {章节号: 内容}}
        # 剧本内置 system.md:
        #   主持人: <root>/0/system.md        (juben/0/system.md)
        #   玩家 N: <root>/<N>/system.md      (juben/N/system.md)
        # 读取时不做任何降级,缺文件则返回空串,留给上层按优先级补全。
        self._host_system_md: str = ""
        self._player_system_md: Dict[int, str] = {}

        # 章节图片资源：
        #   主持人: {章节act: [图片绝对路径, ...]}
        #   玩家:   {玩家pid: {章节act: [图片绝对路径, ...]}}
        self.host_chapter_images: Dict[int, List[str]] = {}
        self.host_chapter_image_entries: Dict[int, List[Tuple[str, str]]] = {}
        self.player_chapter_images: Dict[int, Dict[int, List[str]]] = {}
        # 接口使用的稳定名称与真实路径。名称对章节直属图片是文件名，对 Markdown
        # 相对资源是相对角色目录的 POSIX 路径。
        self.player_chapter_image_entries: Dict[
            int, Dict[int, List[Tuple[str, str]]]
        ] = {}

        # 剧本可选声明的登场人物名单: <root>/cast.json
        # 只用来给「已经出现在正文里」的名字挂上分组标签, 不引入正文没有的名字。
        self._cast_groups: List[Dict[str, Any]] = []

        self._load()

    def _list_md(self, folder: str) -> Dict[int, str]:
        """读取 folder 下所有 N.md，按 N 排序返回。"""
        result: Dict[int, str] = {}
        if not os.path.isdir(folder):
            return result
        for name in sorted(os.listdir(folder)):
            m = CHAPTER_PATTERN.match(name)
            if not m:
                continue
            idx = int(m.group(1))
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    result[idx] = f.read().strip()
        return result

    def _read_text_if_exists(self, path: str) -> str:
        """读取文件全文并 strip;不存在或失败时返回空串。"""
        if not path or not os.path.isfile(path):
            return ""
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def _list_images(self, folder: str) -> List[str]:
        """读取 folder 下所有白名单图片后缀的文件路径, 按文件名排序返回。

        容错:
        - folder 不存在 -> 返回 []
        - 子目录里有非图片文件 -> 跳过
        - 单个文件读权限失败 -> 跳过,不影响其他文件
        """
        result: List[str] = []
        if not os.path.isdir(folder):
            return result
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return result
        for name in names:
            # 只接受纯文件名(不带子路径), 跳过子目录
            if not _IMAGE_SUFFIX_PATTERN.search(name):
                continue
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                result.append(full)
        return result

    def _resolve_image_ref(
        self,
        player_dir: str,
        act: int,
        ref: str,
    ) -> str:
        """Resolve a reference relative to the Markdown file or legacy act folder."""
        parts = ref.split("/")
        candidates = [
            os.path.join(player_dir, *parts),
            os.path.join(player_dir, str(act), *parts),
        ]
        for candidate in candidates:
            if _is_inside(player_dir, candidate) and os.path.isfile(candidate):
                return os.path.realpath(candidate)
        return ""

    def _scan_chapter_images(
        self,
        owner_dir: str,
        chapters: Dict[int, str],
    ) -> Tuple[Dict[int, List[str]], Dict[int, List[Tuple[str, str]]]]:
        """扫描指定角色目录（0 或 1..N）下已存在章节的图片与 Markdown 相对引用。"""
        images_map: Dict[int, List[str]] = {}
        image_entries: Dict[int, List[Tuple[str, str]]] = {}
        for act in chapters.keys():
            direct_images = self._list_images(os.path.join(owner_dir, str(act)))
            images_map[act] = direct_images
            entries: List[Tuple[str, str]] = []
            seen_paths = set()
            for path in direct_images:
                real_path = os.path.realpath(path)
                seen_paths.add(real_path)
                entries.append((os.path.basename(path), real_path))
            for ref in _extract_image_refs(chapters[act]):
                path = self._resolve_image_ref(owner_dir, act, ref)
                if not path or path in seen_paths:
                    continue
                seen_paths.add(path)
                entries.append((ref, path))
            image_entries[act] = entries
        return images_map, image_entries

    def _load(self) -> None:
        if not self.root or not os.path.isdir(self.root):
            return
        host_dir = os.path.join(self.root, "0")
        self.host_chapters = self._list_md(host_dir)

        # 主持人内置 system.md: <root>/0/system.md (即 juben/0/system.md)
        self._host_system_md = self._read_text_if_exists(
            os.path.join(host_dir, "system.md")
        )
        # 主持人专属章节图片: 扫描 <root>/0/<act>/ 以及 0/<act>.md 引用的图片
        self.host_chapter_images, self.host_chapter_image_entries = (
            self._scan_chapter_images(host_dir, self.host_chapters)
        )

        # 玩家编号：扫描 1, 2, 3, ...
        for name in sorted(os.listdir(self.root)):
            full = os.path.join(self.root, name)
            if not os.path.isdir(full) or name == "0":
                continue
            if not name.isdigit():
                continue
            player_id = int(name)
            self.player_chapters[player_id] = self._list_md(full)
            # 玩家内置 system.md: <root>/<pid>/system.md (即 juben/<pid>/system.md)
            self._player_system_md[player_id] = self._read_text_if_exists(
                os.path.join(full, "system.md")
            )
            images_map, image_entries = self._scan_chapter_images(
                full, self.player_chapters.get(player_id, {})
            )
            self.player_chapter_images[player_id] = images_map
            self.player_chapter_image_entries[player_id] = image_entries

        self._cast_groups = self._read_cast_groups()

    def _read_cast_groups(self) -> List[Dict[str, Any]]:
        """读取可选的 <root>/cast.json：剧本声明的登场人物分组。

        格式::

            {"groups": [{"id": "case", "label": "2000 年旧案", "members": ["和歌香织", ...]}]}

        只读名单，不读任何关系描述——关系一律从玩家看得到的正文里抽。
        文件缺失或格式不对时返回空列表，不影响剧本加载。
        """
        path = os.path.join(self.root, "cast.json")
        if not os.path.isfile(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict):
            return []
        groups: List[Dict[str, Any]] = []
        for raw in data.get("groups") or []:
            if not isinstance(raw, dict):
                continue
            members = [
                str(name).strip()
                for name in (raw.get("members") or [])
                if isinstance(name, (str, int)) and str(name).strip()
            ]
            if not members:
                continue
            groups.append(
                {
                    "id": str(raw.get("id") or "cast"),
                    "label": str(raw.get("label") or "其他人物"),
                    "members": members,
                }
            )
        return groups

    # ==================== 查询 ====================

    @property
    def max_act(self) -> int:
        """主持人剧本最大章节号（剧本总章节数 - 1）。"""
        if not self.host_chapters:
            return -1
        return max(self.host_chapters.keys())

    @property
    def player_ids(self) -> List[int]:
        return sorted(self.player_chapters.keys())

    def host_text(self, act: int) -> str:
        return self.host_chapters.get(act, "")

    def player_text(self, player_id: int, act: int) -> str:
        return self.player_chapters.get(player_id, {}).get(act, "")

    def host_image_paths(self, act: int) -> List[str]:
        """返回主持人某章的图片绝对路径列表, 无图片返回 []。"""
        return [
            path
            for _name, path in self.host_chapter_image_entries.get(act, [])
        ]

    def host_image_entries(self, act: int) -> List[Tuple[str, str]]:
        """Return API-stable names and absolute paths for one host chapter."""
        return list(self.host_chapter_image_entries.get(act, []))

    def player_image_paths(self, player_id: int, act: int) -> List[str]:
        """返回玩家某章的图片绝对路径列表, 无图片返回 []。

        上层拿到路径后, 通过图片接口返回文件内容。
        这里不做编码工作, 保持 loader 职责单一。
        """
        return [
            path
            for _name, path in self.player_chapter_image_entries.get(
                player_id, {}
            ).get(act, [])
        ]

    def player_image_entries(
        self,
        player_id: int,
        act: int,
    ) -> List[Tuple[str, str]]:
        """Return API-stable names and absolute paths for one chapter."""
        return list(
            self.player_chapter_image_entries.get(player_id, {}).get(act, [])
        )

    def player_name_hint(self, player_id: int) -> str:
        """从玩家第 0 章剧本第一行解析一个简短名字用于展示。无则用 playerN。"""
        text = self.player_text(player_id, 0)
        if not text:
            return f"玩家{player_id}"
        first_line = text.splitlines()[0] if text.splitlines() else ""
        m = re.search(r"[「『](.+?)[」』]", first_line)
        if m:
            return m.group(1)
        return first_line.strip().lstrip("#").strip() or f"玩家{player_id}"

    def cast_groups(self) -> List[Dict[str, Any]]:
        """剧本声明的登场人物分组（``cast.json``），未声明时返回空列表。"""
        return [dict(group) for group in self._cast_groups]

    def joined_host_chapters(self, up_to_act: int) -> str:
        """拼接主持人第 0..up_to_act 章节内容，便于一次性塞进 system。"""
        parts: List[str] = []
        for act in sorted(self.host_chapters.keys()):
            if act > up_to_act:
                break
            parts.append(self.host_chapters[act])
        return "\n\n".join(parts)

    # ==================== 剧本内置 system.md ====================

    def host_system_prompt(self) -> str:
        """主持人剧本内置 system.md 内容(juben/0/system.md)。无则返回空串。"""
        return self._host_system_md or ""

    def player_system_prompt(self, player_id: int) -> str:
        """玩家 N 剧本内置 system.md 内容(juben/<pid>/system.md)。无则返回空串。"""
        return self._player_system_md.get(player_id, "") or ""

    def joined_player_chapters(self, player_id: int, up_to_act: int) -> str:
        """拼接玩家第 0..up_to_act 章节内容。"""
        chapters = self.player_chapters.get(player_id, {})
        parts: List[str] = []
        for act in sorted(chapters.keys()):
            if act > up_to_act:
                break
            parts.append(chapters[act])
        return "\n\n".join(parts)


def load_script(project_root: str, juben_dir: str = "") -> ScriptBundle:
    """从项目剧本库加载剧本包（优先 juben/<剧本名>/，兼容旧路径与别名）。若目录不存在则返回空包。"""
    try:
        _canonical, root = resolve_script_dir(project_root, juben_dir)
    except ValueError:
        root = os.path.join(project_root, juben_dir or SCRIPTS_DIR_NAME)
    return ScriptBundle(root)



