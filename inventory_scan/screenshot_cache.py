import hashlib
import os
from pathlib import Path

import cv2
from cv2.typing import MatLike
from one_dragon.utils.log_utils import log


class ScreenshotCache:
    """截图缓存管理器，按类型去重并落盘到插件临时目录。"""

    def __init__(
        self,
        save_dir: str | None = None,
        debug_mode: bool = False,
        save_to_disk: bool = True,
    ) -> None:
        self.save_dir: str | None = save_dir
        self.debug_mode: bool = debug_mode
        self.save_to_disk: bool = save_to_disk or debug_mode

        self._drive_disk_cache: dict[int, MatLike] = {}
        self._wengine_cache: dict[int, MatLike] = {}
        self._agent_cache: dict[int, MatLike] = {}

        self._drive_disk_index: int = 0
        self._wengine_index: int = 0
        self._agent_index: int = 0

        self._cache_map: dict[str, dict[int, MatLike]] = {
            'drive_disk': self._drive_disk_cache,
            'wengine': self._wengine_cache,
            'agent': self._agent_cache,
        }
        self._prefix_map: dict[str, str] = {
            'drive_disk': 'drive_disk',
            'wengine': 'wengine',
            'agent': 'agent',
        }

        self._seen_hash: dict[str, dict[str, int]] = {}
        self._new_counts: dict[str, int] = {}
        self._saved_files: dict[str, list[str]] = {
            'drive_disk': [],
            'wengine': [],
            'agent': [],
        }

        if self.save_dir is not None:
            os.makedirs(self.save_dir, exist_ok=True)

    def save(self, cache_type: str, screenshot: MatLike) -> int:
        """保存截图到指定类型缓存，默认以无损 RGB PNG 落盘到临时目录。"""
        if cache_type not in self._cache_map:
            raise ValueError(f'不支持的缓存类型: {cache_type}')

        cache = self._cache_map[cache_type]

        if cache_type == 'drive_disk':
            index = self._drive_disk_index
            self._drive_disk_index += 1
        elif cache_type == 'wengine':
            index = self._wengine_index
            self._wengine_index += 1
        elif cache_type == 'agent':
            index = self._agent_index
            self._agent_index += 1
        else:
            raise ValueError(f'不支持的缓存类型: {cache_type}')

        if self.save_to_disk and self.save_dir is not None:
            try:
                os.makedirs(self.save_dir, exist_ok=True)
                prefix = self._prefix_map[cache_type]
                filepath = str(Path(self.save_dir) / f'{prefix}-{index}.webp')
                bgr = cv2.cvtColor(screenshot, cv2.COLOR_RGB2BGR)
                if cv2.imwrite(filepath, bgr, [cv2.IMWRITE_WEBP_QUALITY, 85]):
                    self._saved_files[cache_type].append(filepath)
                else:
                    log.error(f'写入截图文件失败({cache_type}, index={index}): {filepath}')
            except Exception as e:  # noqa: BLE001
                log.error(f'保存截图到文件失败({cache_type}, index={index}): {e}')
        else:
            cache[index] = screenshot.copy()
            if len(cache) > 200:
                for old_index in sorted(cache.keys())[:-200]:
                    cache.pop(old_index, None)

        return index

    def get(self, cache_type: str, index: int) -> MatLike | None:
        """从内存或临时目录读取指定索引的 RGB 截图。"""
        if cache_type not in self._cache_map:
            raise ValueError(f'不支持的缓存类型: {cache_type}')

        cache = self._cache_map[cache_type]
        if index in cache:
            return cache[index].copy()

        if self.save_dir is not None:
            prefix = self._prefix_map[cache_type]
            for ext in ('.webp', '.png', '.jpg'):
                filepath = Path(self.save_dir) / f'{prefix}-{index}{ext}'
                if filepath.is_file():
                    bgr = cv2.imread(str(filepath), cv2.IMREAD_COLOR)
                    if bgr is not None:
                        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        return None

    def get_saved_path(self, cache_type: str, index: int) -> str | None:
        """返回指定索引已落盘的文件路径，不存在返回 None。"""
        if self.save_dir is None or cache_type not in self._prefix_map:
            return None
        prefix = self._prefix_map[cache_type]
        filepath = Path(self.save_dir) / f'{prefix}-{index}.webp'
        return str(filepath) if filepath.is_file() else None

    def get_saved_files(self, cache_type: str) -> list[str]:
        """返回指定类型已落盘的截图文件路径列表（按扫描顺序）。"""
        if cache_type not in self._saved_files:
            raise ValueError(f'不支持的缓存类型: {cache_type}')
        return list(self._saved_files[cache_type])

    def load_rgb(self, filepath: str) -> MatLike | None:
        """读取落盘的截图文件并转为 RGB。"""
        bgr = cv2.imread(filepath, cv2.IMREAD_COLOR)
        if bgr is None:
            return None
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    def clear_cache(self, cache_type: str) -> None:
        if cache_type not in self._cache_map:
            raise ValueError(f'不支持的缓存类型: {cache_type}')
        self._cache_map[cache_type].clear()

    def reset_all(self) -> None:
        """清空所有内存缓存、索引与落盘记录。"""
        self._drive_disk_cache.clear()
        self._wengine_cache.clear()
        self._agent_cache.clear()

        self._drive_disk_index = 0
        self._wengine_index = 0
        self._agent_index = 0
        self._seen_hash.clear()
        self._new_counts.clear()
        for files in self._saved_files.values():
            files.clear()

        log.info('已清空所有缓存并重置索引')

    def __len__(self) -> int:
        return sum(len(v) for v in self._saved_files.values()) + (
            len(self._drive_disk_cache)
            + len(self._wengine_cache)
            + len(self._agent_cache)
        )

    def save_unique(self, cache_type: str, screenshot: MatLike) -> tuple[int, bool]:
        """按内容去重保存，相同画面只入库一次。"""
        if cache_type not in self._cache_map:
            raise ValueError(f'不支持的缓存类型: {cache_type}')

        digest = hashlib.md5(screenshot.tobytes()).hexdigest()
        seen = self._seen_hash.setdefault(cache_type, {})
        first_index = seen.get(digest)
        if first_index is not None:
            return first_index, True

        index = self.save(cache_type, screenshot)
        seen[digest] = index
        self._new_counts[cache_type] = self._new_counts.get(cache_type, 0) + 1
        return index, False

    def get_new_count(self, cache_type: str) -> int:
        """本轮累计的新增(非重复)入库数，reset_all 后归零。"""
        return self._new_counts.get(cache_type, 0)
