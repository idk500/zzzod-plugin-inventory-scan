"""仓库页面导航与顶部标题 OCR。"""

from __future__ import annotations

import re
from pathlib import Path

import cv2
from one_dragon.base.geometry.point import Point
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log

from ..workspace import (
    STORAGE_SCREEN_NAME,
    plugin_root,
    sleep_interruptible,
)


def read_top_title(operation) -> str:
    """宽区 OCR 仓库顶部标题条，容忍非 16:9 窗口的布局漂移。"""
    screen = operation.screenshot()
    title_area = operation.ctx.screen_loader.get_area(
        STORAGE_SCREEN_NAME, '顶部标题'
    )
    results = operation.ctx.ocr.crop_and_run_ocr(screen, title_area.rect)
    return ' '.join(results.keys())


def ocr_repo_total(operation, label: str | None = None) -> int | None:
    """从顶部标题「驱动仓库 [ x / y ]」读取已拥有数量 x，读不到返回 None。"""
    prefix = label if label is not None else getattr(operation, 'op_name', '仓库')
    try:
        screen = operation.screenshot()
        title_area = operation.ctx.screen_loader.get_area(
            STORAGE_SCREEN_NAME, '顶部标题'
        )
        results = operation.ctx.ocr.crop_and_run_ocr(screen, title_area.rect)
        texts = list(results.keys())
        log.info(f'{prefix}仓库页顶部 OCR: {texts}')

        hits: list[tuple[bool, int]] = []
        for text in texts:
            matched = re.search(r'(\d+)\s*/\s*(\d+)', text)
            if matched:
                hits.append(('仓库' in text, int(matched.group(1))))

        anchored = [item for item in hits if item[0]]
        if anchored:
            return anchored[0][1]
        if hits:
            return hits[0][1]
        return None
    except Exception as e:  # noqa: BLE001
        log.error(f'{prefix} OCR 仓库总数失败: {e}')
        return None


def _load_tab_template(tab_asset_name: str):
    tpl_path: Path = plugin_root() / 'assets' / 'ui' / tab_asset_name
    if not tpl_path.is_file():
        return None
    tpl = cv2.imread(str(tpl_path), cv2.IMREAD_COLOR)
    if tpl is None:
        return None
    return cv2.cvtColor(tpl, cv2.COLOR_BGR2RGB)


def click_warehouse_tab(
    operation,
    tab_asset_name: str,
    target_keyword: str,
    label: str = '仓库',
) -> bool:
    """通过页签图标模板匹配在驱动/音擎仓库间切换，并用标题复核。"""
    template = _load_tab_template(tab_asset_name)
    if template is None:
        log.warning(f'{label} 页签模板缺失: {tab_asset_name}')
        return False

    screen = operation.screenshot()
    tab_rect = operation.ctx.screen_loader.get_area(
        STORAGE_SCREEN_NAME, '页签搜索区'
    ).rect
    x1, y1 = int(tab_rect.x1), int(tab_rect.y1)
    x2, y2 = int(tab_rect.x2), int(tab_rect.y2)
    region = screen[y1:y2, x1:x2]
    match_list = cv2_utils.match_template(
        source=region, template=template, threshold=0.7, ignore_inf=True
    )
    best = match_list.max
    if best is None:
        log.warning(f'{label} 页签模板未命中')
        return False

    design_x, design_y = x1 + best.center.x, y1 + best.center.y
    operation.ctx.controller.click(Point(design_x, design_y))
    if not sleep_interruptible(operation.ctx, 1.5):
        return False

    title = read_top_title(operation)
    ok = target_keyword in title
    log.info(f'{label} 页签切换后标题: {title!r} 命中={ok}')
    return ok


def goto_drive_warehouse(operation, base_goto):
    """导航到驱动仓库；基座单步跳转中间态（RETRY/WAIT）直接透传给节点。"""
    title = read_top_title(operation)
    if '驱动仓库' in title:
        return operation.round_success('已到达驱动仓库')

    if '音擎仓库' in title:
        if click_warehouse_tab(operation, 'tab_drive.png', '驱动仓库', label='驱动盘'):
            return operation.round_success('已到达驱动仓库')
        return operation.round_retry('音擎仓库页点驱动盘页签失败', wait=1.0)

    result = base_goto(screen_name='仓库-音擎仓库')
    if not result.is_success:
        return result

    title = read_top_title(operation)
    if '驱动仓库' in title:
        return operation.round_success('已到达驱动仓库')
    if '音擎仓库' in title:
        if click_warehouse_tab(operation, 'tab_drive.png', '驱动仓库', label='驱动盘'):
            return operation.round_success('已到达驱动仓库')
        return operation.round_retry('音擎仓库页点驱动盘页签失败', wait=1.0)
    return operation.round_retry(f'打开仓库后标题未识别: {title!r}', wait=1.0)
