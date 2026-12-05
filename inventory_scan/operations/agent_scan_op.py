"""代理人攻略页扫描操作：免点击整页采样 + 主仓预备编队头像模板匹配。"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.geometry.point import Point
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext
from zzz_od.operation.zzz_operation import ZOperation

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


class AgentScanOp(ZOperation):
    """代理人攻略页整页扫描操作：免点击，拖拽翻页 + 主仓预备编队头像模板匹配。"""

    MAX_TOP_DRAGS: ClassVar[int] = 8
    MAX_SCROLL_ROUNDS: ClassVar[int] = 30

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
    ) -> None:
        ZOperation.__init__(self, ctx, op_name='角色扫描')
        self.screenshot_cache: ScreenshotCache | None = screenshot_cache
        self.ocr_worker: OcrWorker | None = ocr_worker
        self.parser: AgentParser = AgentParser()
        self._scroll_rounds: int = 0

    def _area_rect(self, area_name: str) -> Rect:
        return self.ctx.screen_loader.get_area(AGENT_GUIDE_SCREEN_NAME, area_name).rect

    def _grid_signature(self, screen: MatLike) -> MatLike | None:
        grid_rect = self._area_rect('攻略-网格区')
        patch = cv2_utils.crop_image_only(screen, grid_rect)
        if patch.size == 0:
            return None
        gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
        return cv2.resize(gray, (160, 120))

    def _has_top_marker(self, screen: MatLike) -> bool:
        results = self.ctx.ocr.crop_and_run_ocr(screen, self._area_rect('攻略-顶部标签区'))
        return any(('独家频段' in t) or ('已拥有' in t) for t in results)

    @operation_node(name='回到顶部', is_start_node=True)
    def scroll_to_top(self) -> OperationRoundResult:
        self._scroll_rounds = 0
        if self.ocr_worker is not None:
            self.ocr_worker.pause()
        try:
            grid_rect = self._area_rect('攻略-网格区')
            # x 偏左，避开列表右侧边缘的「跳转未拥有」浮动按钮
            drag_x = grid_rect.x1 + int(grid_rect.width * 0.35)
            drag_start = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.2))
            drag_end = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.85))

            prev_sig: MatLike | None = None
            for _ in range(self.MAX_TOP_DRAGS + 1):
                if is_stop_requested(self.ctx):
                    return self.round_fail('人工结束')
                screen = self.screenshot()
                if self._has_top_marker(screen):
                    return self.round_success('已在列表顶部')

                sig = self._grid_signature(screen)
                if (
                    prev_sig is not None
                    and sig is not None
                    and float(np.abs(prev_sig.astype(np.int16) - sig.astype(np.int16)).mean()) < 2.5
                ):
                    return self.round_success('已拉到顶部')
                prev_sig = sig

                self.ctx.controller.drag_to(
                    end=drag_end, start=drag_start, timing=GridScanOp.PAGE_DRAG_TIMING
                )
                if not sleep_interruptible(self.ctx, 0.3):
                    return self.round_fail('人工结束')

            return self.round_fail('无法定位代理人列表顶部')
        finally:
            if self.ocr_worker is not None:
                self.ocr_worker.resume()

    @node_from(from_name='回到顶部')
    @operation_node(name='整页扫描', node_max_retry_times=MAX_SCROLL_ROUNDS + 2)
    def scan_pages(self) -> OperationRoundResult:
        if is_stop_requested(self.ctx):
            return self.round_fail('人工结束')

        grid_rect = self._area_rect('攻略-网格区')
        grid_img = cv2_utils.crop_image_only(self.last_screenshot, grid_rect).copy()
        if self.ocr_worker is not None:
            self.ocr_worker.submit('agent_page', grid_img, self.parser)
            if self.ocr_worker.agent_reached_unowned:
                log.info('[角色扫描] 已到达未拥有区域，结束翻页')
                return self.round_success('扫描完成')

        if self._scroll_rounds >= self.MAX_SCROLL_ROUNDS:
            log.warning('[角色扫描] 翻页轮数达到上限，强制结束扫描')
            return self.round_success('扫描完成')

        before_sig = self._grid_signature(self.last_screenshot)
        self._scroll_rounds += 1
        drag_x = grid_rect.x1 + int(grid_rect.width * 0.35)
        drag_start = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.82))
        drag_end = Point(drag_x, grid_rect.y1 + int(grid_rect.height * 0.22))
        self.ctx.controller.drag_to(
            end=drag_end, start=drag_start, timing=GridScanOp.PAGE_DRAG_TIMING
        )
        if not sleep_interruptible(self.ctx, 0.25):
            return self.round_fail('人工结束')

        after_sig = self._grid_signature(self.screenshot())
        if (
            before_sig is not None
            and after_sig is not None
            and before_sig.shape == after_sig.shape
        ):
            diff = float(
                np.abs(before_sig.astype(np.int16) - after_sig.astype(np.int16)).mean()
            )
            if diff < GridScanOp.DRAG_MOVE_MIN_DIFF:
                log.info(f'[角色扫描] 拖拽后画面未移动(帧差 {diff:.2f})，已到达底部')
                return self.round_success('扫描完成')

        return self.round_retry(f'翻页第 {self._scroll_rounds} 次')
