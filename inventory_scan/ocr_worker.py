from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any

import cv2
from cv2.typing import MatLike
from one_dragon.utils.log_utils import log

from .workspace import AGENT_GUIDE_SCREEN_NAME, is_stop_requested

# 后台队列内存上限（64 MiB）：低于此值直接走内存免写盘，超出后自动溢写临时 JPG
MAX_MEMORY_QUEUE_BYTES = 64 * 1024 * 1024


def parse_agent_level_from_ocr(ocr_result: dict[str, Any] | None) -> int:
    """从放大后的卡片等级区 OCR 结果中提取 1~60 的角色等级，识别失败兜底 60。"""
    if not ocr_result:
        return 60
    texts = list(ocr_result.keys())
    # 1. 优先匹配带 Lv / 等级 前缀的文本，避免把 Lv 误读成 1 拼成 160
    for text in texts:
        cleaned = (
            text.replace('O', '0')
            .replace('o', '0')
            .replace('Q', '0')
            .replace('q', '0')
        )
        m = re.search(r'(?:Lv\.?|LV\.?|等级)\s*(\d{1,2})', cleaned)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 60:
                return val
    # 2. 兜底匹配 1~2 位数字（支持 1~9 级单数字，严格限制 1~60）
    for text in texts:
        cleaned = (
            text.replace('O', '0')
            .replace('o', '0')
            .replace('Q', '0')
            .replace('q', '0')
        )
        for m in re.finditer(r'\b(\d{1,2})\b', cleaned):
            val = int(m.group(1))
            if 1 <= val <= 60:
                return val
    return 60


class OcrWorker:
    """后台 OCR 工作线程，与扫描阶段并行处理落盘截图，并响应 F10 停止信号。"""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

        self.scanned_discs: list[dict] = []
        self.scanned_wengines: list[dict] = []
        self.scanned_agents: list[dict] = []

        self._seen_agent_keys: set[str] = set()
        self._up_agent_keys: list[str] = []
        self._agent_counter: int = 0
        self.consecutive_unowned: int = 0

        self._processed_count: int = 0
        self._error_count: int = 0
        self._queued_bytes: int = 0
        self._bytes_lock = threading.Lock()

    @property
    def should_spill_to_disk(self) -> bool:
        """队列中待处理图片内存占用达到上限时返回 True，触发磁盘溢写。"""
        with self._bytes_lock:
            return self._queued_bytes >= MAX_MEMORY_QUEUE_BYTES

    def start(self) -> None:
        """启动 OCR 工作线程。"""
        self._stop_event.clear()
        self._pause_event.clear()
        self._processed_count = 0
        self._error_count = 0
        with self._bytes_lock:
            self._queued_bytes = 0
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()
        log.debug('OCR工作线程已启动')

    def submit(
        self,
        task_type: str,
        screenshot_or_path: MatLike | str,
        parser: Any,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """提交 OCR 任务（内存图像优先，超阈值时由调用方溢写为磁盘路径）。"""
        nbytes = 0 if isinstance(screenshot_or_path, str) else int(screenshot_or_path.nbytes)
        if nbytes:
            with self._bytes_lock:
                self._queued_bytes += nbytes
        self._queue.put((task_type, screenshot_or_path, parser, meta or {}, nbytes))

    def wait_complete(self) -> bool:
        """可中断地等待队列处理完成；中途收到停止信号返回 False。"""
        self.resume()
        while self._queue.unfinished_tasks > 0:
            if self._stop_event.is_set() or is_stop_requested(self.ctx):
                return False
            if self._thread is not None and not self._thread.is_alive():
                break
            time.sleep(0.05)
        log.debug(
            f'OCR处理完成: 成功{self._processed_count}个, 失败{self._error_count}个'
        )
        return True

    def finalize_up_agents(self) -> None:
        """将 UP 行暂存但未在已拥有区出现的角色按 60 级补漏入库。"""
        added = 0
        for key in self._up_agent_keys:
            if key not in self._seen_agent_keys:
                self._append_agent(key, 60)
                added += 1
        if self._up_agent_keys:
            log.info(f'[OCR] UP 行角色补漏完成: 新增 {added} 个')

    def stop(self) -> None:
        """立即停止工作线程。"""
        self.resume()
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        log.debug('OCR工作线程已停止')

    def pause(self) -> None:
        """暂停处理新任务（队列保留），避免与主线程 OCR 并发调用。"""
        self._pause_event.set()

    def resume(self) -> None:
        """恢复处理任务。"""
        self._pause_event.clear()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def reset(self) -> None:
        """清空结果与未处理队列。"""
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break
        self.scanned_discs.clear()
        self.scanned_wengines.clear()
        self.scanned_agents.clear()
        self._seen_agent_keys.clear()
        self._up_agent_keys.clear()
        self._agent_counter = 0
        self.consecutive_unowned = 0
        self._processed_count = 0
        self._error_count = 0
        with self._bytes_lock:
            self._queued_bytes = 0

    def _append_agent(self, key: str, level: int) -> None:
        self._seen_agent_keys.add(key)
        self._agent_counter += 1
        level = max(1, min(level, 60))
        promotion = max(0, level // 10 - 1)
        self.scanned_agents.append(
            {
                'key': key,
                'level': level,
                'core': 0,
                'mindscape': 0,
                'dodge': 1,
                'basic': 1,
                'chain': 1,
                'special': 1,
                'assist': 1,
                'promotion': promotion,
                'potential': 0,
                'equippedDiscs': {},
                'equippedWengine': '',
                'id': f'zzz_agent_{self._agent_counter}',
            }
        )

    def _process_agent_guide(
        self, screenshot: MatLike, parser: Any, meta: dict[str, Any]
    ) -> None:
        """按 screen_info 区域高度切分角色攻略页三区拼接图并解析。"""
        name_rect = self.ctx.screen_loader.get_area(
            AGENT_GUIDE_SCREEN_NAME, '攻略-角色名'
        ).rect
        owned_rect = self.ctx.screen_loader.get_area(
            AGENT_GUIDE_SCREEN_NAME, '攻略-特训方案'
        ).rect
        y1 = name_rect.height
        y2 = y1 + owned_rect.height
        name_img = screenshot[0:y1, 0:name_rect.width]
        owned_img = screenshot[y1:y2, 0:owned_rect.width]
        level_img = screenshot[y2:, :]

        is_up_row = bool(meta.get('is_up_row', False))

        owned_ocr = self.ctx.ocr.run_ocr(owned_img)
        if not owned_ocr or not any('特训' in t for t in owned_ocr):
            if not is_up_row:
                self.consecutive_unowned += 1
            return

        if not is_up_row:
            self.consecutive_unowned = 0

        name_ocr = self.ctx.ocr.run_ocr(name_img)
        if not name_ocr:
            return
        candidates = [
            t for t in name_ocr if any('\u4e00' <= ch <= '\u9fff' for ch in t)
        ]
        if not candidates:
            return
        raw_name = max(candidates, key=len).strip()
        key = parser.match_agent(raw_name)
        if key is None:
            log.warning(f'[OCR] 角色名 {raw_name!r} 未能匹配角色表，跳过')
            return

        if is_up_row:
            if key not in self._up_agent_keys:
                self._up_agent_keys.append(key)
            return

        if key in self._seen_agent_keys:
            return

        level_ocr = self.ctx.ocr.run_ocr(level_img)
        level = parse_agent_level_from_ocr(level_ocr)
        self._append_agent(key, level)
        self._processed_count += 1
        log.info(f'[OCR] 角色解析成功: {raw_name} => {key} (Lv{level})')

    def _load_image(self, screenshot_or_path: MatLike | str) -> MatLike | None:
        if isinstance(screenshot_or_path, str):
            bgr = cv2.imread(screenshot_or_path, cv2.IMREAD_COLOR)
            if bgr is None:
                return None
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        return screenshot_or_path

    def _worker(self) -> None:
        """工作线程主循环。"""
        while not self._stop_event.is_set():
            if is_stop_requested(self.ctx):
                break
            try:
                if self._pause_event.is_set():
                    self._stop_event.wait(0.05)
                    continue

                task = self._queue.get(timeout=0.1)
                task_type, screenshot_or_path, parser, meta, nbytes = task

                try:
                    if is_stop_requested(self.ctx):
                        break
                    screenshot = self._load_image(screenshot_or_path)
                    if screenshot is None:
                        log.warning(f'OCR 读取截图失败 ({task_type}): {screenshot_or_path}')
                        self._error_count += 1
                        continue

                    if task_type == 'agent_guide':
                        self._process_agent_guide(screenshot, parser, meta)
                        continue

                    ocr_result = self.ctx.ocr.run_ocr(screenshot)
                    if not ocr_result:
                        log.warning(f'OCR结果为空 ({task_type})')
                        self._error_count += 1
                        continue

                    ocr_items = [
                        {
                            'text': text,
                            'confidence': getattr(match, 'confidence', 1.0),
                            'position': (
                                (match.x, match.y, match.x + match.w, match.y + match.h)
                                if hasattr(match, 'x')
                                else None
                            ),
                        }
                        for text, match_list in ocr_result.items()
                        for match in match_list
                    ]

                    data = parser.parse_ocr_result(ocr_items, screenshot)
                    if data:
                        if task_type == 'disc':
                            self.scanned_discs.append(data)
                            log.debug(
                                f"[OCR] 驱动盘解析成功: {data.get('setKey', 'unknown')}"
                            )
                        elif task_type == 'wengine':
                            self.scanned_wengines.append(data)
                            log.debug(
                                f"[OCR] 音擎解析成功: {data.get('key', 'unknown')}"
                            )
                        elif task_type == 'agent':
                            self.scanned_agents.append(data)
                            log.debug(
                                f"[OCR] 角色解析成功: {data.get('key', 'unknown')}"
                            )
                        self._processed_count += 1
                    else:
                        log.error(f'[OCR] 解析失败 ({task_type})')
                        self._error_count += 1
                except Exception as e:  # noqa: BLE001
                    log.error(f'[OCR] 处理任务失败 ({task_type}): {e}', exc_info=True)
                    self._error_count += 1
                finally:
                    if nbytes:
                        with self._bytes_lock:
                            self._queued_bytes = max(0, self._queued_bytes - nbytes)
                    self._queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:  # noqa: BLE001
                log.error(f'[OCR] 工作线程异常: {e}', exc_info=True)
