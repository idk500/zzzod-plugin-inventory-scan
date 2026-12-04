from __future__ import annotations

from typing import TYPE_CHECKING

from zzz_od.context.zzz_context import ZContext

from ..parser.wengine_parser import WengineParser
from ..screenshot_cache import ScreenshotCache
from .drive_disk_scan_op import DriveDiskScanOp

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class WengineScanOp(DriveDiskScanOp):
    """音擎仓库扫描操作（完全复用驱动盘网格扫描与提交逻辑，遇到连续 B 级音擎提前终止）。"""

    def __init__(
        self,
        ctx: ZContext,
        screenshot_cache: ScreenshotCache | None = None,
        ocr_worker: OcrWorker | None = None,
    ) -> None:
        super().__init__(ctx, screenshot_cache=screenshot_cache, ocr_worker=ocr_worker)
        self.op_name = '音擎扫描'
        self.cache_type = 'wengine'
        self.task_type = 'wengine'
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
