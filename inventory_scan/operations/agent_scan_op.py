"""代理人攻略页扫描操作：整页点击落盘 JPG + 后台并行 OCR + 拖拽翻页。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.controller.drag_timing import DragTiming
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext
from zzz_od.operation.zzz_operation import ZOperation

from ..parser.agent_parser import AgentParser
from ..workspace import (
    AGENT_GUIDE_SCREEN_NAME,
    is_stop_requested,
    sleep_interruptible,
)

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker
    from ..screenshot_cache import ScreenshotCache

# 代理人攻略页网格参数（列数固定 3 列，坐标全部由 screen_info「攻略-网格区」派生）
GRID_COLS = 3
LEVEL_DY = (42, 92)
LEVEL_DX = (4, 82)

MAX_TOP_DRAGS = 8
MAX_PAGES = 30
MAX_CONSECUTIVE_UNOWNED = 9
DRAG_THRESHOLD_COMPENSATION = 10
PAGE_DRAG_TIMING = DragTiming(press_wait=0.08, move_duration=0.8, release_wait=0.25)


class AgentScanOp(ZOperation):

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
    ) -> None:
        ZOperation.__init__(
            self,
            ctx=ctx,
            op_name='角色扫描',
        )
        self.screenshot_cache: ScreenshotCache | None = screenshot_cache
        self.ocr_worker: OcrWorker | None = ocr_worker
        self.parser = AgentParser()

        self.click_wait: float = 0.18
        self.drag_settle: float = 0.35

    @operation_node(name='扫描代理人', is_start_node=True)
    def scan_agents(self) -> OperationRoundResult:
        ctrl = self.ctx.controller

        # 回顶探测需主线程 OCR，期间暂停后台 OcrWorker 避免并发调用
        if self.ocr_worker is not None:
            self.ocr_worker.pause()
        located = self._goto_list_top()
        if self.ocr_worker is not None:
            self.ocr_worker.resume()

        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')
        if located is None:
            return self.round_fail('无法定位代理人列表')
        _first_row_y, up_row_y = located

        clicked_cells = 0
        stop_by_unowned = False

        for page in range(MAX_PAGES):
            if is_stop_requested(self.ctx):
                return self.round_fail('人工结束')

            ok, screen = ctrl.screenshot()
            if not ok or screen is None:
                break

            centers = self._detect_row_centers(screen)
            if not centers:
                break

            # 第 1 页若有 UP 行则单独以 is_up_row=True 提交补漏；
            # 后续页因拖拽把上一页最后一行拖到第 1 行，跳过 centers[0] 避免重复点击
            if page == 0:
                if up_row_y is not None and len(centers) > 1:
                    clicked_cells += self._capture_row(centers[0], is_up_row=True)
                    if is_stop_requested(self.ctx):
                        return self.round_fail('人工结束')
                    scan_centers = centers[1:]
                else:
                    scan_centers = centers
            else:
                if len(centers) <= 1:
                    break
                scan_centers = centers[1:]

            for cy in scan_centers:
                if is_stop_requested(self.ctx):
                    return self.round_fail('人工结束')
                if self._reached_unowned_section():
                    stop_by_unowned = True
                    break
                clicked_cells += self._capture_row(cy, is_up_row=False)
                if is_stop_requested(self.ctx):
                    return self.round_fail('人工结束')
                if self._reached_unowned_section():
                    stop_by_unowned = True
                    break

            if stop_by_unowned:
                log.info('[角色扫描] 后台 OCR 连续检测到未获得角色，提前结束扫描')
                break

            if len(centers) < 2:
                break
            grid_rect = self._area_rect('攻略-网格区')
            drag_x = grid_rect.center.x
            drag_start = Point(drag_x, centers[-1])
            drag_end = Point(
                drag_x, max(grid_rect.y1, centers[0] - DRAG_THRESHOLD_COMPENSATION)
            )
            ok_before, before = ctrl.screenshot()
            ctrl.drag_to(end=drag_end, start=drag_start, timing=PAGE_DRAG_TIMING)
            if not sleep_interruptible(self.ctx, self.drag_settle):
                return self.round_fail('人工结束')

            ok_after, after = ctrl.screenshot()
            if (
                ok_before
                and ok_after
                and before is not None
                and after is not None
                and self._grid_similar(before, after)
            ):
                log.info('[角色扫描] 拖拽后网格未移动，已到达列表底部')
                break

        log.info(f'[角色扫描] 点击采样完成，共采集 {clicked_cells} 格')
        return self.round_success('扫描完成')

    def _reached_unowned_section(self) -> bool:
        return (
            self.ocr_worker is not None
            and self.ocr_worker.consecutive_unowned >= MAX_CONSECUTIVE_UNOWNED
        )

    def _grid_columns(self) -> tuple[list[int], int]:
        """按 screen_info「攻略-网格区」均分 3 列，返回 (各列左边界列表, 单列宽度)。"""
        grid_rect = self._area_rect('攻略-网格区')
        col_width = grid_rect.width // GRID_COLS
        return [grid_rect.x1 + i * col_width for i in range(GRID_COLS)], col_width

    def _capture_row(self, row_y: int, is_up_row: bool) -> int:
        ctrl = self.ctx.controller
        col_lefts, col_width = self._grid_columns()
        count = 0
        for col_idx, left in enumerate(col_lefts):
            if is_stop_requested(self.ctx) or self._reached_unowned_section():
                break
            ctrl.click(Point(left + col_width // 2, row_y))
            if not sleep_interruptible(self.ctx, self.click_wait):
                break

            ok, screen = ctrl.screenshot()
            if not ok or screen is None:
                continue

            composite = self._compose_agent_crop(screen, col_idx, row_y)
            if self.screenshot_cache is not None:
                spill = (
                    self.ocr_worker is not None and self.ocr_worker.should_spill_to_disk
                )
                _index, dup, payload = self.screenshot_cache.save_unique(
                    'agent', composite, spill_to_disk=spill
                )
                if dup:
                    continue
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
            count += 1
        return count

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
            max(0, left + LEVEL_DX[0]),
            max(0, row_y + LEVEL_DY[0]),
            min(w_img, left + LEVEL_DX[1]),
            min(h_img, row_y + LEVEL_DY[1]),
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

    def _goto_list_top(self) -> tuple[int, int | None] | None:
        """确保列表处于顶部（已在顶部直接返回，否则向下拖拽拉回顶部）。"""
        ctrl = self.ctx.controller
        grid_rect = self._area_rect('攻略-网格区')
        drag_x = grid_rect.center.x
        drag_start = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.2))
        drag_end = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.85))

        prev: MatLike | None = None
        for _ in range(MAX_TOP_DRAGS + 1):
            if is_stop_requested(self.ctx):
                return None
            ok, screen = ctrl.screenshot()
            if not ok or screen is None:
                continue
            if self._has_top_marker(screen):
                centers = self._detect_row_centers(screen)
                if not centers:
                    return None
                has_up = self._has_up_block(screen) and len(centers) > 1
                up_row_y = centers[0] if has_up else None
                owned_row_y = centers[1] if has_up else centers[0]
                return owned_row_y, up_row_y

            if prev is not None and self._grid_similar(prev, screen):
                break
            prev = screen

            ctrl.drag_to(end=drag_end, start=drag_start, timing=PAGE_DRAG_TIMING)
            if not sleep_interruptible(self.ctx, self.drag_settle):
                return None
        return None

    def _area_rect(self, area_name: str) -> Rect:
        return self.ctx.screen_loader.get_area(AGENT_GUIDE_SCREEN_NAME, area_name).rect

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
        try:
            grid_rect = self._area_rect('攻略-网格区')
            ca = cv2_utils.crop_image_only(a, grid_rect)
            cb = cv2_utils.crop_image_only(b, grid_rect)
            if ca.shape != cb.shape:
                return False
            diff = np.abs(ca.astype(np.int16) - cb.astype(np.int16)).mean()
            return bool(diff < 2.5)
        except Exception:  # noqa: BLE001
            return False

    def _detect_row_centers(self, screen: MatLike) -> list[int]:
        try:
            grid_rect = self._area_rect('攻略-网格区')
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
