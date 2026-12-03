from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.controller.drag_timing import DragTiming
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext
from zzz_od.operation.zzz_operation import ZOperation

from ..parser.drive_disk_parser import DriveDiskParser
from ..plugin_workspace import (
    STORAGE_SCREEN_NAME,
    is_stop_requested,
    run_plugin_pipeline,
    sleep_interruptible,
)
from ..screenshot_cache import ScreenshotCache

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker

MAX_SCROLL_ROUNDS = 400
ROW_Y_TOLERANCE = 50
DRAG_MOVE_MIN_DIFF = 5.0
# Unity ScrollRect 启拖死区补偿（像素）：补偿起手空白但不过冲触发多跳一行
DRAG_THRESHOLD_COMPENSATION = 10
# 匀速慢拖 + 到达终点后停顿 0.25s 再松手，消除惯性滑行，避免跨过吸附阈值多跳一行
PAGE_DRAG_TIMING = DragTiming(press_wait=0.08, move_duration=0.8, release_wait=0.25)


class DriveDiskScanApp(ZOperation):
    """驱动盘/音擎仓库扫描操作：逐行扫描当前页，页尾从第 4 行拖到第 2 行翻页。"""

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
        only_max_level: bool = False,
    ) -> None:
        ZOperation.__init__(
            self,
            ctx=ctx,
            op_name='驱动盘自动扫描',
            node_max_retry_times=100000,
        )
        self.scan_tag: str = 'drive_disk_scan'
        self.cache_type: str = 'drive_disk'
        self.only_max_level: bool = only_max_level

        self.current_row_idx: int = 0
        self.current_col_idx: int = 0
        self.grid_rows: list[list[Point]] = []
        self.total_scanned: int = 0
        self._scroll_rounds: int = 0
        self._last_page_new_count: int = 0
        self._need_select_first: bool = False
        self._at_bottom: bool = False
        # 第 1 页顶部对齐时记录第 2 行的基准 y，后续翻页始终对齐此基准，避免误差累积
        self._target_row1_y: float | None = None

        self.screenshot_cache: ScreenshotCache | None = screenshot_cache
        self.ocr_worker: OcrWorker | None = ocr_worker
        self.screenshots_dir: str | None = None
        self.screenshot_index: int = 0
        self.parser = DriveDiskParser()

    def _save_screenshot(self, row: int, col: int, screenshot: MatLike) -> None:
        """裁剪右侧详情面板并去重落盘（WebP），同时提交给后台 OCR 线程并行解析。"""
        if self.screenshot_cache is None:
            return

        try:
            storage_area = self.ctx.screen_loader.get_area(
                STORAGE_SCREEN_NAME, '驱动盘属性'
            )
            cropped = cv2_utils.crop_image_only(screenshot, storage_area.rect)
            index, dup = self.screenshot_cache.save_unique('drive_disk', cropped)
            self.screenshot_index = index + 1
            if dup:
                return
            if self.ocr_worker is not None:
                saved_path = self.screenshot_cache.get_saved_path('drive_disk', index)
                self.ocr_worker.submit('disc', saved_path or cropped, self.parser)
        except Exception as e:  # noqa: BLE001
            log.error(f'保存截图失败({row + 1},{col + 1}): {e}')

    def _storage_signature(self, screen: MatLike) -> MatLike | None:
        """取仓库列表区域的灰度缩略图，用于判断拖拽翻页后画面是否发生位移。"""
        try:
            rect = self.ctx.screen_loader.get_area(
                STORAGE_SCREEN_NAME, '驱动盘仓库'
            ).rect
            patch = screen[rect.y1:rect.y2, rect.x1:rect.x2]
            if patch is None or patch.size == 0:
                return None
            gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
            return cv2.resize(gray, (160, 120))
        except Exception:  # noqa: BLE001
            return None

    def _detect_grid_rows(self, screen: MatLike) -> list[list[Point]]:
        """通过插件本地 CV 流水线识别当前可见方格并按行聚类排序。"""
        cv_ctx = run_plugin_pipeline(self.ctx, '驱动盘方格', screen)
        if cv_ctx.error_str is not None:
            log.warning(f'方格检测流水线报错: {cv_ctx.error_str}')
            return []
        if cv_ctx.contours is None or len(cv_ctx.contours) == 0:
            return []

        all_grids = [
            Point(x1 + (x2 - x1) / 2, y1 + (y2 - y1) / 2)
            for x1, y1, x2, y2 in cv_ctx.get_absolute_rects()
        ]
        return self._sort_grids(all_grids)

    @staticmethod
    def _sort_grids(all_disks: list[Point]) -> list[list[Point]]:
        """将所有方格按 y 分行、同行按 x 从左到右排序。"""
        if not all_disks:
            return []

        sorted_by_y = sorted(all_disks, key=lambda d: d.y)
        rows: list[list[Point]] = []
        current_row: list[Point] = [sorted_by_y[0]]

        for disk in sorted_by_y[1:]:
            if abs(disk.y - current_row[0].y) <= ROW_Y_TOLERANCE:
                current_row.append(disk)
            else:
                current_row.sort(key=lambda d: d.x)
                rows.append(current_row)
                current_row = [disk]

        if current_row:
            current_row.sort(key=lambda d: d.x)
            rows.append(current_row)

        return rows

    @operation_node(name='初始化对齐', is_start_node=True)
    def initialize_align(self) -> OperationRoundResult:
        """开始前点击 (1,1) 确保列表顶部对齐。"""
        self.current_row_idx = 0
        self.current_col_idx = 0
        self.total_scanned = 0
        self._scroll_rounds = 0
        self._last_page_new_count = 0
        self._need_select_first = False
        self._at_bottom = False
        self._target_row1_y = None

        self.ctx.controller.mouse_move(Point(0, 0))
        if not sleep_interruptible(self.ctx, 0.05):
            return self.round_fail('人工结束')

        screen = self.screenshot()
        self.grid_rows = self._detect_grid_rows(screen)
        if not self.grid_rows or len(self.grid_rows[0]) == 0:
            return self.round_success('网格为空')

        self.ctx.controller.click(self.grid_rows[0][0])
        if not sleep_interruptible(self.ctx, 0.1):
            return self.round_fail('人工结束')
        return self.round_success(f'已对齐到(1,1) 检测到{len(self.grid_rows)}行')

    @node_from(from_name='初始化对齐')
    @node_from(from_name='扫描当前行', status='换行')
    @node_from(from_name='扫描当前行', status='滚动')
    @operation_node(name='检测网格')
    def detect_grid(self) -> OperationRoundResult:
        """每次进入新行或拖拽翻页后重检当前可见网格坐标。"""
        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')

        self.ctx.controller.mouse_move(Point(0, 0))
        if not sleep_interruptible(self.ctx, 0.02):
            return self.round_fail('人工结束')

        screen = self.screenshot()
        self.grid_rows = self._detect_grid_rows(screen)
        if not self.grid_rows:
            return self.round_success('网格为空')

        # 拖拽翻页后先点目标起始行第 1 格（第 2 行，绝不碰第 1 行）再进入扫描
        if self._need_select_first and self.current_row_idx < len(self.grid_rows):
            self._need_select_first = False
            start_row = self.grid_rows[self.current_row_idx]
            if start_row:
                self.ctx.controller.click(start_row[0])
                if not sleep_interruptible(self.ctx, 0.15):
                    return self.round_fail('人工结束')
                self.screenshot()

        if self._target_row1_y is None and len(self.grid_rows) >= 2 and self.grid_rows[1]:
            self._target_row1_y = self.grid_rows[1][0].y

        return self.round_success(
            f'检测到{len(self.grid_rows)}行 第1行{len(self.grid_rows[0])}列'
        )

    def _should_stop_early(self) -> tuple[bool, str]:
        """是否满足业务提前终止条件（子类可覆盖）。"""
        if not self.only_max_level or self.cache_type != 'drive_disk':
            return False, ''
        if self.ocr_worker is None:
            return False, ''
        discs = self.ocr_worker.scanned_discs
        if len(discs) >= 3 and all(d.get('level', 0) < 15 for d in discs[-3:]):
            return True, '仅扫满级盘模式：连续检测到非满级驱动盘'
        return False, ''

    @node_from(from_name='检测网格')
    @operation_node(name='扫描当前行')
    def scan_current_row(self) -> OperationRoundResult:
        """逐格扫描当前行；整页扫完后从最后一个可点击格子拖到区域上边缘翻页。"""
        if not self.grid_rows:
            return self.round_success('扫描完成')

        if self.current_row_idx >= len(self.grid_rows):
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

            current_screenshot = self.last_screenshot.copy()
            self._save_screenshot(
                self.current_row_idx, self.current_col_idx, current_screenshot
            )
            self.total_scanned += 1

            next_col = self.current_col_idx + 1
            if next_col >= len(current_row):
                break

            target = current_row[next_col]
            log.debug(f'[点击] 同行，点击({self.current_row_idx},{next_col})')
            self.ctx.controller.click(target)
            self.current_col_idx = next_col
            if is_stop_requested(self.ctx):
                return self.round_fail('人工结束')
            self.screenshot()

        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')

        stop_early, stop_reason = self._should_stop_early()
        if stop_early:
            log.info(f'[{self.op_name}] {stop_reason}，提前结束扫描')
            return self.round_success('扫描完成')

        # 尚未到底时只扫前 3 行（0, 1, 2），不点击第 4 行避免触发游戏自动滚动；
        # 扫完第 3 行后把第 4 行拖到第 1 行中心位置，确保新第 1 行完全露出
        next_row = self.current_row_idx + 1
        should_continue_in_page = (
            next_row < len(self.grid_rows)
            and len(self.grid_rows[next_row]) > 0
            and (self._at_bottom or next_row < 3)
        )
        if should_continue_in_page:
            target = self.grid_rows[next_row][0]
            log.debug(f'[点击] 换行，点击({next_row},0)')
            self.ctx.controller.click(target)
            self.current_row_idx = next_row
            self.current_col_idx = 0
            if not sleep_interruptible(self.ctx, 0.15):
                return self.round_fail('人工结束')
            return self.round_success('换行')

        # 已到底且当前页剩余行全部扫完，直接结束
        if self._at_bottom or len(self.grid_rows) <= 3 or len(self.grid_rows[3]) == 0:
            log.info(f'[{self.op_name}] 扫描完成，共扫描 {self.total_scanned} 格')
            return self.round_success('扫描完成')

        # 整页零新增保护：防止到底后重复翻页
        if self.screenshot_cache is not None:
            new_count = self.screenshot_cache.get_new_count(self.cache_type)
            if self._scroll_rounds > 0 and new_count <= self._last_page_new_count:
                log.info(f'[{self.op_name}] 本页无新增条目，已到达底部（共 {new_count} 个）')
                return self.round_success('扫描完成')
            self._last_page_new_count = new_count

        self._scroll_rounds += 1
        if self._scroll_rounds > MAX_SCROLL_ROUNDS:
            log.warning(f'[{self.op_name}] 翻页轮数达到上限，强制结束扫描')
            return self.round_success('扫描完成')

        # 把第 4 行拖到第 1 页记录的第 2 行基准 y（向上微补 10px 抵消启拖空白，避免过冲多跳一行）
        row4_cell = self.grid_rows[3][-1]
        base_row1_y = (
            self._target_row1_y
            if self._target_row1_y is not None
            else self.grid_rows[1][0].y
        )
        drag_end = Point(row4_cell.x, base_row1_y - DRAG_THRESHOLD_COMPENSATION)

        # 拖拽前后都把鼠标移到 (0,0) 再截对比图，消除悬停高亮与底部回弹动画造成的假帧差
        self.ctx.controller.mouse_move(Point(0, 0))
        if not sleep_interruptible(self.ctx, 0.05):
            return self.round_fail('人工结束')
        before = self._storage_signature(self.screenshot())

        log.info(
            f'[{self.op_name}] 第 {self._scroll_rounds} 次拖拽翻页(第4行->第2行): '
            f'({row4_cell.x:.0f},{row4_cell.y:.0f}) -> ({drag_end.x:.0f},{drag_end.y:.0f})'
        )
        self.ctx.controller.drag_to(
            end=drag_end, start=row4_cell, timing=PAGE_DRAG_TIMING
        )
        self.ctx.controller.mouse_move(Point(0, 0))
        if not sleep_interruptible(self.ctx, 0.45):
            return self.round_fail('人工结束')

        after = self._storage_signature(self.screenshot())
        if before is not None and after is not None and before.shape == after.shape:
            diff = float(np.abs(before.astype(np.int16) - after.astype(np.int16)).mean())
            if diff < DRAG_MOVE_MIN_DIFF:
                log.info(f'[{self.op_name}] 拖拽后画面未移动(帧差 {diff:.2f})，已到底部，继续扫完最后一行')
                self._at_bottom = True
                target = self.grid_rows[3][0]
                self.ctx.controller.click(target)
                self.current_row_idx = 3
                self.current_col_idx = 0
                if not sleep_interruptible(self.ctx, 0.15):
                    return self.round_fail('人工结束')
                return self.round_success('换行')

        self.current_row_idx = 1
        self.current_col_idx = 0
        self._need_select_first = True
        return self.round_success('滚动')
