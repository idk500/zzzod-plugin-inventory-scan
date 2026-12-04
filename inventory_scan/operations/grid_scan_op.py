"""通用网格扫描基类：同页逐行点击 + 拖拽翻页 + 帧差判底 + F10 立即中断。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.controller.drag_timing import DragTiming
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext
from zzz_od.operation.zzz_operation import ZOperation

from ..screenshot_cache import ScreenshotCache
from ..workspace import is_stop_requested, sleep_interruptible

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class GridScanOp(ZOperation):
    """网格仓库/列表通用扫描状态机（驱动盘、音擎、代理人共用）。"""

    # 驱动盘仓库上限 3000 盘 ÷ 每页推进 18 盘 ≈ 167 页，取 200 防死循环
    MAX_SCROLL_ROUNDS: int = 200
    # 正常翻页灰度均差 20~45，到底不动 < 2
    DRAG_MOVE_MIN_DIFF: float = 5.0
    # 抵消 Unity ScrollRect 启拖死区
    DRAG_DEADZONE_PX: int = 10
    # 到达终点后停顿再松手，消除列表惯性滑行
    PAGE_DRAG_TIMING: DragTiming = DragTiming(
        press_wait=0.08, move_duration=0.8, release_wait=0.1,
    )

    def __init__(
        self,
        ctx: ZContext,
        op_name: str,
        cache_type: str,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
        click_wait: float = 0.0,
    ) -> None:
        ZOperation.__init__(
            self,
            ctx=ctx,
            op_name=op_name,
            node_max_retry_times=100000,
        )
        self.cache_type: str = cache_type
        self.screenshot_cache: ScreenshotCache | None = screenshot_cache
        self.ocr_worker: OcrWorker | None = ocr_worker
        self.click_wait: float = click_wait

        self.current_row_idx: int = 0
        self.current_col_idx: int = 0
        self.grid_rows: list[list[Point]] = []
        self.total_scanned: int = 0
        self._scroll_rounds: int = 0
        self._last_page_new_count: int = 0
        self._need_select_first: bool = False
        self._at_bottom: bool = False
        self._target_row1_y: float | None = None

    # ---- 子类覆写点 ----

    def _grid_region_rect(self) -> Rect:
        raise NotImplementedError

    def _detect_grid_rows(self, screen: MatLike) -> list[list[Point]]:
        raise NotImplementedError

    def _on_cell_captured(
        self, row_idx: int, col_idx: int, screen: MatLike
    ) -> None:
        raise NotImplementedError

    def _should_stop_early(self) -> tuple[bool, str]:
        return False, ''

    def _prepare_before_scan(self) -> str | None:
        """扫描开始前准备（如回顶）；返回 None 表示成功，否则返回失败原因。"""
        return None

    def _max_scan_row_exclusive(self) -> int:
        """未到底时本页最多扫到第几行（不含）；默认全页。"""
        return len(self.grid_rows)

    def _get_drag_points(self) -> tuple[Point, Point] | None:
        """返回 (拖拽起点, 拖拽终点)；返回 None 表示无需翻页直接结束。"""
        if len(self.grid_rows) < 2:
            return None
        grid_rect = self._grid_region_rect()
        drag_x = grid_rect.center.x
        start = Point(drag_x, self.grid_rows[-1][0].y)
        end_y = max(
            float(grid_rect.y1),
            self.grid_rows[0][0].y - self.DRAG_DEADZONE_PX,
        )
        return start, Point(drag_x, end_y)

    def _next_page_start_row(self) -> int:
        """拖拽翻页后从第几行开始扫（默认跳过重叠的第 1 行）。"""
        return 1

    def _on_drag_stalled(self) -> OperationRoundResult:
        """拖拽后画面未移动（已到底部）的处理，默认直接结束。"""
        log.info(f'[{self.op_name}] 拖拽后画面未移动，已到达底部')
        return self.round_success('扫描完成')

    # ---- 公共辅助 ----

    def _region_signature(self, screen: MatLike) -> MatLike | None:
        try:
            rect = self._grid_region_rect()
            patch = screen[rect.y1:rect.y2, rect.x1:rect.x2]
            if patch is None or patch.size == 0:
                return None
            gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
            return cv2.resize(gray, (160, 120))
        except Exception:  # noqa: BLE001
            return None

    def _click_and_refresh(self, target: Point, wait: float = 0.0) -> bool:
        self.ctx.controller.click(target)
        if wait > 0 and not sleep_interruptible(self.ctx, wait):
            return False
        if is_stop_requested(self.ctx):
            return False
        self.screenshot()
        return True

    # ---- 统一状态机 ----

    @operation_node(name='初始化对齐', is_start_node=True)
    def initialize_align(self) -> OperationRoundResult:
        self.current_row_idx = 0
        self.current_col_idx = 0
        self.total_scanned = 0
        self._scroll_rounds = 0
        self._last_page_new_count = 0
        self._need_select_first = False
        self._at_bottom = False
        self._target_row1_y = None

        err = self._prepare_before_scan()
        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')
        if err is not None:
            return self.round_fail(err)

        screen = self.screenshot()
        self.grid_rows = self._detect_grid_rows(screen)
        if not self.grid_rows or self.current_row_idx >= len(self.grid_rows):
            return self.round_success('网格为空')

        first_row = self.grid_rows[self.current_row_idx]
        if not first_row:
            return self.round_success('网格为空')

        self.ctx.controller.click(first_row[0])
        if not sleep_interruptible(self.ctx, max(0.1, self.click_wait)):
            return self.round_fail('人工结束')
        return self.round_success(f'已对齐 检测到{len(self.grid_rows)}行')

    @node_from(from_name='初始化对齐')
    @node_from(from_name='扫描当前行', status='滚动')
    @operation_node(name='检测网格')
    def detect_grid(self) -> OperationRoundResult:
        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')

        screen = self.last_screenshot if self._need_select_first else self.screenshot()
        self.grid_rows = self._detect_grid_rows(screen)
        if not self.grid_rows:
            return self.round_success('网格为空')

        if self._need_select_first and self.current_row_idx < len(self.grid_rows):
            self._need_select_first = False
            start_row = self.grid_rows[self.current_row_idx]
            if start_row and not self._click_and_refresh(
                start_row[0], wait=max(0.15, self.click_wait)
            ):
                return self.round_fail('人工结束')

        if self._target_row1_y is None and len(self.grid_rows) >= 2 and self.grid_rows[1]:
            self._target_row1_y = self.grid_rows[1][0].y

        return self.round_success(
            f'检测到{len(self.grid_rows)}行 第1行{len(self.grid_rows[0])}列'
        )

    @node_from(from_name='检测网格')
    @node_from(from_name='扫描当前行', status='换行')
    @operation_node(name='扫描当前行')
    def scan_current_row(self) -> OperationRoundResult:
        if not self.grid_rows or self.current_row_idx >= len(self.grid_rows):
            log.info(f'[{self.op_name}] 扫描完成，共扫描 {self.total_scanned} 格')
            return self.round_success('扫描完成')

        current_row = self.grid_rows[self.current_row_idx]
        if self.current_col_idx >= len(current_row):
            log.info(f'[{self.op_name}] 扫描完成，共扫描 {self.total_scanned} 格')
            return self.round_success('扫描完成')

        while self.current_col_idx < len(current_row):
            if is_stop_requested(self.ctx):
                return self.round_fail('人工结束')
            stop_early, stop_reason = self._should_stop_early()
            if stop_early:
                log.info(f'[{self.op_name}] {stop_reason}，提前结束扫描')
                return self.round_success('扫描完成')

            self._on_cell_captured(
                self.current_row_idx, self.current_col_idx, self.last_screenshot.copy()
            )
            self.total_scanned += 1

            next_col = self.current_col_idx + 1
            if next_col >= len(current_row):
                break

            self.current_col_idx = next_col
            if not self._click_and_refresh(current_row[next_col], wait=self.click_wait):
                return self.round_fail('人工结束')

        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')

        stop_early, stop_reason = self._should_stop_early()
        if stop_early:
            log.info(f'[{self.op_name}] {stop_reason}，提前结束扫描')
            return self.round_success('扫描完成')

        # 同页换行：直接点下一行第 1 格继续，不回 detect_grid、不挪鼠标到左上角
        next_row = self.current_row_idx + 1
        max_row = len(self.grid_rows) if self._at_bottom else self._max_scan_row_exclusive()
        if (
            next_row < min(len(self.grid_rows), max_row)
            and len(self.grid_rows[next_row]) > 0
        ):
            self.current_row_idx = next_row
            self.current_col_idx = 0
            if not self._click_and_refresh(
                self.grid_rows[next_row][0], wait=max(0.1, self.click_wait)
            ):
                return self.round_fail('人工结束')
            return self.round_success('换行')

        if self._at_bottom:
            log.info(f'[{self.op_name}] 扫描完成，共扫描 {self.total_scanned} 格')
            return self.round_success('扫描完成')

        drag_pts = self._get_drag_points()
        if drag_pts is None:
            log.info(f'[{self.op_name}] 扫描完成，共扫描 {self.total_scanned} 格')
            return self.round_success('扫描完成')

        if self.screenshot_cache is not None:
            new_count = self.screenshot_cache.get_new_count(self.cache_type)
            if self._scroll_rounds > 0 and new_count <= self._last_page_new_count:
                log.info(f'[{self.op_name}] 本页无新增条目，已到达底部（共 {new_count} 个）')
                return self.round_success('扫描完成')
            self._last_page_new_count = new_count

        self._scroll_rounds += 1
        if self._scroll_rounds > self.MAX_SCROLL_ROUNDS:
            log.warning(f'[{self.op_name}] 翻页轮数达到上限，强制结束扫描')
            return self.round_success('扫描完成')

        drag_start, drag_end = drag_pts
        before = self._region_signature(self.last_screenshot)

        log.info(
            f'[{self.op_name}] 第 {self._scroll_rounds} 次拖拽翻页: '
            f'({drag_start.x:.0f},{drag_start.y:.0f}) -> ({drag_end.x:.0f},{drag_end.y:.0f})'
        )
        self.ctx.controller.drag_to(
            end=drag_end, start=drag_start, timing=self.PAGE_DRAG_TIMING
        )
        if not sleep_interruptible(self.ctx, 0.2):
            return self.round_fail('人工结束')

        after = self._region_signature(self.screenshot())
        if before is not None and after is not None and before.shape == after.shape:
            diff = float(np.abs(before.astype(np.int16) - after.astype(np.int16)).mean())
            if diff < self.DRAG_MOVE_MIN_DIFF:
                log.info(f'[{self.op_name}] 拖拽后画面未移动(帧差 {diff:.2f})')
                return self._on_drag_stalled()

        self.current_row_idx = self._next_page_start_row()
        self.current_col_idx = 0
        self._need_select_first = True
        return self.round_success('滚动')
