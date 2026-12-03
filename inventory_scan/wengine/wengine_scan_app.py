from typing import TYPE_CHECKING, Optional

from cv2.typing import MatLike
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.context.zzz_context import ZContext

from ..drive_disk.drive_disk_scan_app import (
    DriveDiskScanApp,
)
from ..parser.wengine_parser import WengineParser
from ..plugin_workspace import STORAGE_SCREEN_NAME
from ..screenshot_cache import ScreenshotCache

if TYPE_CHECKING:
    from ..ocr_worker import OcrWorker


class WengineScanApp(DriveDiskScanApp):

    def __init__(self, ctx: ZContext, screenshot_cache: ScreenshotCache | None = None,
                 ocr_worker: Optional["OcrWorker"] = None):
        super().__init__(ctx, screenshot_cache=screenshot_cache, ocr_worker=ocr_worker)
        self.scan_tag = 'wengine_scan'
        self.cache_type = 'wengine'
        self.op_name = '音擎扫描'
        self.parser = WengineParser()

    def _should_stop_early(self) -> tuple[bool, str]:
        """不扫描 B 级音擎：连续检测到 3 个 B 级音擎即提前结束扫描。"""
        if self.ocr_worker is None:
            return False, ''
        wengines = self.ocr_worker.scanned_wengines
        if len(wengines) >= 3 and all(
            self.parser.is_b_rank(str(w.get('key', ''))) for w in wengines[-3:]
        ):
            return True, '连续检测到 B 级音擎'
        return False, ''

    def _save_screenshot(self, row: int, col: int, screenshot: MatLike):
        """保存截图到缓存并提交OCR任务"""
        if self.screenshot_cache is None:
            return

        try:
            storage_area = self.ctx.screen_loader.get_area(
                STORAGE_SCREEN_NAME, '驱动盘属性'
            )
            cropped = cv2_utils.crop_image_only(screenshot, storage_area.rect)

            # 按内容去重并落盘（WebP），同时提交给后台 OCR 线程并行解析
            index, dup = self.screenshot_cache.save_unique('wengine', cropped)
            self.screenshot_index = index + 1
            if dup:
                return
            if self.ocr_worker is not None:
                saved_path = self.screenshot_cache.get_saved_path('wengine', index)
                self.ocr_worker.submit('wengine', saved_path or cropped, self.parser)
        except Exception as e:  # noqa: BLE001
            log.error(f"保存截图失败({row+1},{col+1}): {e}")
