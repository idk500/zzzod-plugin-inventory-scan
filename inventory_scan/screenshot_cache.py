from __future__ import annotations

import hashlib
import os
from pathlib import Path

import cv2
from cv2.typing import MatLike
from one_dragon.utils.log_utils import log


class ScreenshotCache:
    """截图去重与内存优先 / 磁盘溢出缓存。"""

    def __init__(self, save_dir: str | None = None) -> None:
        self.save_dir: str | None = save_dir
        self._indices: dict[str, int] = {
            'drive_disk': 0,
            'wengine': 0,
            'agent': 0,
        }
        self._seen_hash: dict[str, dict[str, int]] = {}
        self._new_counts: dict[str, int] = {}

    def save_unique(
        self,
        cache_type: str,
        screenshot: MatLike,
        spill_to_disk: bool = False,
    ) -> tuple[int, bool, MatLike | str]:
        """按内容 MD5 去重；默认保留在内存返回副本，内存超阈值时溢写 JPG 返回路径。"""
        if cache_type not in self._indices:
            raise ValueError(f'不支持的缓存类型: {cache_type}')

        digest = hashlib.md5(screenshot.tobytes()).hexdigest()
        seen = self._seen_hash.setdefault(cache_type, {})
        first_index = seen.get(digest)
        if first_index is not None:
            return first_index, True, ''

        index = self._indices[cache_type]
        self._indices[cache_type] = index + 1
        seen[digest] = index
        self._new_counts[cache_type] = self._new_counts.get(cache_type, 0) + 1

        if spill_to_disk and self.save_dir is not None:
            try:
                os.makedirs(self.save_dir, exist_ok=True)
                filepath = str(Path(self.save_dir) / f'{cache_type}-{index}.jpg')
                bgr = cv2.cvtColor(screenshot, cv2.COLOR_RGB2BGR)
                if cv2.imwrite(filepath, bgr, [cv2.IMWRITE_JPEG_QUALITY, 85]):
                    return index, False, filepath
            except Exception as e:  # noqa: BLE001
                log.warning(f'截图溢写磁盘失败，回退内存({cache_type}, index={index}): {e}')

        return index, False, screenshot.copy()

    def get_new_count(self, cache_type: str) -> int:
        return self._new_counts.get(cache_type, 0)

    def reset_all(self) -> None:
        for key in self._indices:
            self._indices[key] = 0
        self._seen_hash.clear()
        self._new_counts.clear()
