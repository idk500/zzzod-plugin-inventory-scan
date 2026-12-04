from __future__ import annotations

from typing import TYPE_CHECKING

from cv2.typing import MatLike
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext

from ..parser.wengine_parser import WengineParser
from ..screenshot_cache import ScreenshotCache
from ..workspace import STORAGE_SCREEN_NAME
from .drive_disk_scan_op import DriveDiskScanOp

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class WengineScanOp(DriveDiskScanOp):
    """音擎仓库扫描操作（复用驱动盘网格拖拽逻辑，遇到连续 B 级音擎提前终止）。"""

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
    ) -> None:
        super().__init__(ctx, screenshot_cache=screenshot_cache, ocr_worker=ocr_worker)
        self.cache_type = 'wengine'
        self.op_name = '音擎扫描'
        self.parser = WengineParser()

    def _should_stop_early(self) -> tuple[bool, str]:
        if self.ocr_worker is None:
            return False, ''
        wengines = self.ocr_worker.scanned_wengines
        if len(wengines) >= 3 and all(
            self.parser.is_b_rank(str(w.get('key', ''))) for w in wengines[-3:]
        ):
            return True, '连续检测到 B 级音擎'
        return False, ''

    def _save_screenshot(self, row: int, col: int, screenshot: MatLike) -> None:
        if self.screenshot_cache is None:
            return
        try:
            area = self.ctx.screen_loader.get_area(STORAGE_SCREEN_NAME, '驱动盘属性')
            cropped = cv2_utils.crop_image_only(screenshot, area.rect)
            spill = self.ocr_worker is not None and self.ocr_worker.should_spill_to_disk
            _index, dup, payload = self.screenshot_cache.save_unique(
                'wengine', cropped, spill_to_disk=spill
            )
            if dup:
                return
            if self.ocr_worker is not None:
                self.ocr_worker.submit('wengine', payload, self.parser)
        except Exception as e:  # noqa: BLE001
            log.error(f'保存截图失败({row + 1},{col + 1}): {e}')
