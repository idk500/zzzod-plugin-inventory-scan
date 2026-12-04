from __future__ import annotations

from typing import TYPE_CHECKING

from cv2.typing import MatLike
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext

from ..parser.drive_disk_parser import DriveDiskParser
from ..screenshot_cache import ScreenshotCache
from ..workspace import STORAGE_SCREEN_NAME, run_plugin_pipeline
from .grid_scan_op import GridScanOp

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class DriveDiskScanOp(GridScanOp):
    """驱动盘仓库扫描操作：第 1 页扫前 3 行，后续仅扫第 2、3 行并拖第 4 行到第 2 行翻页。"""

    ROW_Y_TOLERANCE: int = 50

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
        only_max_level: bool = False,
    ) -> None:
        super().__init__(
            ctx=ctx,
            op_name='驱动盘自动扫描',
            cache_type='drive_disk',
            screenshot_cache=screenshot_cache,
            ocr_worker=ocr_worker,
        )
        self.task_type: str = 'disc'
        self.only_max_level: bool = only_max_level
        self.parser = DriveDiskParser()

    def _grid_region_rect(self) -> Rect:
        return self.ctx.screen_loader.get_area(STORAGE_SCREEN_NAME, '驱动盘仓库').rect

    def _detect_grid_rows(self, screen: MatLike) -> list[list[Point]]:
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
        if not all_disks:
            return []

        sorted_by_y = sorted(all_disks, key=lambda d: d.y)
        rows: list[list[Point]] = []
        current_row: list[Point] = [sorted_by_y[0]]

        for disk in sorted_by_y[1:]:
            if abs(disk.y - current_row[0].y) <= DriveDiskScanOp.ROW_Y_TOLERANCE:
                current_row.append(disk)
            else:
                current_row.sort(key=lambda d: d.x)
                rows.append(current_row)
                current_row = [disk]

        if current_row:
            current_row.sort(key=lambda d: d.x)
            rows.append(current_row)

        return rows

    def _on_cell_captured(
        self, row_idx: int, col_idx: int, screen: MatLike
    ) -> None:
        if self.screenshot_cache is None:
            return
        try:
            area = self.ctx.screen_loader.get_area(STORAGE_SCREEN_NAME, '驱动盘属性')
            cropped = cv2_utils.crop_image_only(screen, area.rect)
            spill = self.ocr_worker is not None and self.ocr_worker.should_spill_to_disk
            _index, dup, payload = self.screenshot_cache.save_unique(
                self.cache_type, cropped, spill_to_disk=spill
            )
            if dup:
                return
            if self.ocr_worker is not None:
                self.ocr_worker.submit(self.task_type, payload, self.parser)
        except Exception as e:  # noqa: BLE001
            log.error(f'保存截图失败({row_idx + 1},{col_idx + 1}): {e}')

    def _should_stop_early(self) -> tuple[bool, str]:
        if not self.only_max_level or self.ocr_worker is None:
            return False, ''
        discs = self.ocr_worker.scanned_discs
        if len(discs) >= 3 and all(d.get('level', 0) < 15 for d in discs[-3:]):
            return True, '仅扫满级盘模式：连续检测到非满级驱动盘'
        return False, ''

    def _max_scan_row_exclusive(self) -> int:
        # 尚未到底时只扫前 3 行，不点击第 4 行避免触发游戏自动滚动
        return 3

    def _get_drag_points(self) -> tuple[Point, Point] | None:
        if len(self.grid_rows) <= 3 or not self.grid_rows[3]:
            return None
        row4_cell = self.grid_rows[3][-1]
        base_row1_y = (
            self._target_row1_y
            if self._target_row1_y is not None
            else self.grid_rows[1][0].y
        )
        return row4_cell, Point(row4_cell.x, base_row1_y - self.DRAG_DEADZONE_PX)

    def _on_drag_stalled(self) -> OperationRoundResult:
        # 已到底部：扫完尚未点击的第 4 行再结束
        self._at_bottom = True
        self.current_row_idx = 3
        self.current_col_idx = 0
        if not self._click_and_refresh(self.grid_rows[3][0], wait=0.1):
            return self.round_fail('人工结束')
        return self.round_success('换行')
