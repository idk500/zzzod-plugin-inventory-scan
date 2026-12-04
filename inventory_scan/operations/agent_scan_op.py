"""代理人攻略页扫描操作（复用 GridScanOp 状态机，整页点击 + 拖拽翻页 + 并行 OCR）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext

from ..parser.agent_parser import AgentParser
from ..screenshot_cache import ScreenshotCache
from ..workspace import (
    AGENT_GUIDE_SCREEN_NAME,
    is_stop_requested,
    sleep_interruptible,
)
from .grid_scan_op import GridScanOp

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class AgentScanOp(GridScanOp):
    """代理人攻略页扫描操作：复用 GridScanOp，支持 UP 行补漏与未获得区提前终止。"""

    GRID_COLS: int = 3
    LEVEL_DY: tuple[int, int] = (42, 92)
    LEVEL_DX: tuple[int, int] = (4, 82)
    MAX_TOP_DRAGS: int = 8
    MAX_CONSECUTIVE_UNOWNED: int = 9

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
    ) -> None:
        super().__init__(
            ctx=ctx,
            op_name='角色扫描',
            cache_type='agent',
            screenshot_cache=screenshot_cache,
            ocr_worker=ocr_worker,
            click_wait=0.18,
        )
        self.parser = AgentParser()
        self._has_up_row_on_first_page: bool = False

    def _area_rect(self, area_name: str) -> Rect:
        return self.ctx.screen_loader.get_area(AGENT_GUIDE_SCREEN_NAME, area_name).rect

    def _grid_region_rect(self) -> Rect:
        return self._area_rect('攻略-网格区')

    def _grid_columns(self) -> tuple[list[int], int]:
        grid_rect = self._grid_region_rect()
        col_width = grid_rect.width // self.GRID_COLS
        return [grid_rect.x1 + i * col_width for i in range(self.GRID_COLS)], col_width

    def _prepare_before_scan(self) -> str | None:
        """确保列表处于顶部（已在顶部直接返回，否则向下拖拽拉回顶部）。"""
        self._has_up_row_on_first_page = False
        if self.ocr_worker is not None:
            self.ocr_worker.pause()
        try:
            return self._drag_to_list_top()
        finally:
            if self.ocr_worker is not None:
                self.ocr_worker.resume()

    def _drag_to_list_top(self) -> str | None:
        ctrl = self.ctx.controller
        grid_rect = self._grid_region_rect()
        drag_x = grid_rect.center.x
        drag_start = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.2))
        drag_end = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.85))

        prev: MatLike | None = None
        for _ in range(self.MAX_TOP_DRAGS + 1):
            if is_stop_requested(self.ctx):
                return '人工结束'
            ok, screen = ctrl.screenshot()
            if not ok or screen is None:
                continue
            if self._has_top_marker(screen):
                centers = self._detect_row_centers(screen)
                if not centers:
                    return '无法定位代理人列表'
                self._has_up_row_on_first_page = (
                    self._has_up_block(screen) and len(centers) > 1
                )
                return None

            if prev is not None and self._grid_similar(prev, screen):
                break
            prev = screen

            ctrl.drag_to(end=drag_end, start=drag_start, timing=self.PAGE_DRAG_TIMING)
            if not sleep_interruptible(self.ctx, 0.35):
                return '人工结束'
        return '无法定位代理人列表'

    def _detect_grid_rows(self, screen: MatLike) -> list[list[Point]]:
        centers = self._detect_row_centers(screen)
        if not centers:
            return []
        col_lefts, col_width = self._grid_columns()
        return [
            [Point(left + col_width // 2, cy) for left in col_lefts]
            for cy in centers
        ]

    def _on_cell_captured(
        self, row_idx: int, col_idx: int, screen: MatLike
    ) -> None:
        if row_idx >= len(self.grid_rows) or not self.grid_rows[row_idx]:
            return
        row_y = int(self.grid_rows[row_idx][0].y)
        is_up_row = (
            self._scroll_rounds == 0
            and self._has_up_row_on_first_page
            and row_idx == 0
        )
        composite = self._compose_agent_crop(screen, col_idx, row_y)
        if self.screenshot_cache is not None:
            spill = self.ocr_worker is not None and self.ocr_worker.should_spill_to_disk
            _index, dup, payload = self.screenshot_cache.save_unique(
                self.cache_type, composite, spill_to_disk=spill
            )
            if dup:
                return
            if self.ocr_worker is not None:
                self.ocr_worker.submit(
                    'agent_guide',
                    payload,
                    self.parser,
                    meta={'is_up_row': is_up_row},
                )
        elif self.ocr_worker is not None:
            self.ocr_worker.submit(
                'agent_guide',
                composite,
                self.parser,
                meta={'is_up_row': is_up_row},
            )

    def _should_stop_early(self) -> tuple[bool, str]:
        if (
            self.ocr_worker is not None
            and self.ocr_worker.consecutive_unowned >= self.MAX_CONSECUTIVE_UNOWNED
        ):
            return True, '后台 OCR 连续检测到未获得角色'
        return False, ''

    def _compose_agent_crop(
        self, screen: MatLike, col_idx: int, row_y: int
    ) -> MatLike:
        """按 screen_info 区域尺寸把角色名、特训方案、2x 放大等级拼成紧凑三区图。"""
        name_rect = self._area_rect('攻略-角色名')
        owned_rect = self._area_rect('攻略-特训方案')
        name_crop = cv2_utils.crop_image_only(screen, name_rect)
        owned_crop = cv2_utils.crop_image_only(screen, owned_rect)

        col_lefts, _ = self._grid_columns()
        left = col_lefts[col_idx]
        h_img, w_img = screen.shape[0], screen.shape[1]
        lvl_rect = Rect(
            max(0, left + self.LEVEL_DX[0]),
            max(0, row_y + self.LEVEL_DY[0]),
            min(w_img, left + self.LEVEL_DX[1]),
            min(h_img, row_y + self.LEVEL_DY[1]),
        )
        lvl_crop = cv2_utils.crop_image_only(screen, lvl_rect)
        lvl_2x = (
            cv2.resize(
                lvl_crop,
                (lvl_crop.shape[1] * 2, lvl_crop.shape[0] * 2),
                interpolation=cv2.INTER_CUBIC,
            )
            if lvl_crop.size > 0
            else np.zeros((1, 1, 3), dtype=np.uint8)
        )

        name_h, owned_h, lvl_h = name_rect.height, owned_rect.height, lvl_2x.shape[0]
        canvas_w = max(name_rect.width, owned_rect.width, lvl_2x.shape[1])
        canvas = np.zeros((name_h + owned_h + lvl_h, canvas_w, 3), dtype=np.uint8)

        nh, nw = min(name_crop.shape[0], name_h), min(name_crop.shape[1], name_rect.width)
        canvas[0:nh, 0:nw] = name_crop[0:nh, 0:nw]

        oh, ow = min(owned_crop.shape[0], owned_h), min(owned_crop.shape[1], owned_rect.width)
        canvas[name_h:name_h + oh, 0:ow] = owned_crop[0:oh, 0:ow]

        y0 = name_h + owned_h
        canvas[y0:y0 + lvl_h, 0:lvl_2x.shape[1]] = lvl_2x
        return canvas

    def is_guide_page(self, screen: MatLike) -> bool:
        if screen is None:
            return False
        img = cv2_utils.crop_image_only(screen, self._area_rect('攻略-页签'))
        try:
            ocr_result = self.ctx.ocr.run_ocr(img)
        except Exception:  # noqa: BLE001
            return False
        return bool(ocr_result and any('角色攻略' in t for t in ocr_result))

    def _has_top_marker(self, screen: MatLike) -> bool:
        img = cv2_utils.crop_image_only(screen, self._area_rect('攻略-顶部标签区'))
        try:
            ocr_result = self.ctx.ocr.run_ocr(img)
        except Exception:  # noqa: BLE001
            return False
        return bool(ocr_result and any(('独家频段' in t) or ('已拥有' in t) for t in ocr_result))

    def _has_up_block(self, screen: MatLike) -> bool:
        img = cv2_utils.crop_image_only(screen, self._area_rect('攻略-独家频段标签'))
        try:
            ocr_result = self.ctx.ocr.run_ocr(img)
        except Exception:  # noqa: BLE001
            return False
        return bool(ocr_result and any('独家频段' in t for t in ocr_result))

    def _grid_similar(self, a: MatLike, b: MatLike) -> bool:
        sig_a = self._region_signature(a)
        sig_b = self._region_signature(b)
        if sig_a is None or sig_b is None or sig_a.shape != sig_b.shape:
            return False
        return bool(np.abs(sig_a.astype(np.int16) - sig_b.astype(np.int16)).mean() < 2.5)

    def _detect_row_centers(self, screen: MatLike) -> list[int]:
        try:
            grid_rect = self._grid_region_rect()
            region = cv2_utils.crop_image_only(screen, grid_rect)
            gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY).astype(np.float32)
            prof = gray.mean(axis=1)

            rows, start = [], None
            for i, v in enumerate(prof):
                if v >= 45:
                    if start is None:
                        start = i
                elif start is not None:
                    if i - start >= 100:
                        rows.append((start, i))
                    start = None
            if start is not None and len(prof) - start >= 100:
                rows.append((start, len(prof)))
            return [int((top + bottom) / 2) + grid_rect.y1 for top, bottom in rows]
        except Exception:  # noqa: BLE001
            log.warning('[角色扫描] 行位置检测失败', exc_info=True)
            return []
