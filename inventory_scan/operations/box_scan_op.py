"""只读遍历已拥有代理人的详情页。坐标基于一条龙的 1920×1080 截图。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np
from cv2.typing import MatLike
from one_dragon.base.geometry.point import Point
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils.log_utils import log
from zzz_od.operation.zzz_operation import ZOperation

from ..parser.box_parser import (
    BoxNames,
    name_key,
    parse_level,
    parse_refinement,
    parse_six_stage,
)
from ..parser.translation_service import TranslationService
from ..workspace import is_stop_requested, sleep_interruptible

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


class BoxScanOp(ZOperation):

    def __init__(self, ctx: ZContext) -> None:
        super().__init__(ctx, op_name='配队 Box 扫描')
        self.names = BoxNames(TranslationService().translation_dict or {})
        self.characters: list[dict] = []
        self.roster_complete = False

    def _text(self, screen: MatLike, rect: tuple[int, int, int, int], *, scale: int = 1) -> str:
        x1, y1, x2, y2 = rect
        crop = screen[y1:y2, x1:x2]
        if scale != 1:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        return self.ctx.ocr.run_ocr_single_line(crop).strip()

    def _click(self, x: int, y: int, settle: float = 0.45) -> bool:
        if is_stop_requested(self.ctx):
            return False
        if not self.ctx.controller.click(Point(x, y)):
            return False
        return sleep_interruptible(self.ctx, settle)

    def _wait_for(self, predicate) -> MatLike | None:
        for _ in range(6):
            if is_stop_requested(self.ctx):
                return None
            screen = self.screenshot()
            if predicate(screen):
                return screen
            if not sleep_interruptible(self.ctx, 0.15):
                break
        return None

    @staticmethod
    def _yellow(screen: MatLike, x: int, y: int) -> bool:
        r, g, b = np.median(screen[y - 4:y + 4, x - 4:x + 4], axis=(0, 1))
        return bool(r > 135 and g > 130 and b + 70 < min(r, g))

    @staticmethod
    def _owned_switch(screen: MatLike) -> bool:
        r, g, b = np.median(screen[230:245, 1718:1738], axis=(0, 1))
        return bool(g > 130 and g > b + 70 and g > r + 40)

    def _enter_owned_details(self, screen: MatLike) -> bool:
        if '代理人攻略' not in name_key(self._text(screen, (242, 27, 397, 73))):
            return False
        if '基础' not in name_key(self._text(screen, (1108, 790, 1196, 846))):
            return False
        if not self._click(1660, 51, 0.75):
            return False
        panel = self.screenshot()
        if '代理人筛选' not in name_key(self._text(panel, (1281, 30, 1520, 85))):
            return False
        if '重置' not in name_key(self._text(panel, (1520, 1002, 1625, 1058))):
            return False
        # 清除上次留下的阵营/特性等筛选，避免将子集误报为完整 Box。
        if not self._click(1582, 1028):
            return False
        if not self._owned_switch(self.screenshot()):
            if not self._click(1766, 239):
                return False
            screen = self.screenshot()
            prompt = name_key(self._text(screen, (756, 420, 1163, 490)))
            if '是否隐藏未拥有的代理人' in prompt and not self._click(1127, 696):
                return False
        if self._wait_for(self._owned_switch) is None:
            return False
        return self._click(1807, 51, 0.55) and self._click(1150, 817, 0.8)

    def _basic_page(self, screen: MatLike) -> bool:
        return self._yellow(screen, 1067, 990)

    def _equipment_page(self, screen: MatLike) -> bool:
        return self._yellow(screen, 1576, 991)

    def _agent_name(self, screen: MatLike) -> str:
        # 部分代理人另有称号，该布局会把名称和等级整体上移。
        regions = [(1038, 270, 1525, 337), (1038, 312, 1525, 378)]
        rect = max(regions, key=lambda r: int(np.count_nonzero(
            np.min(screen[r[1]:r[3], 1048:1168], axis=2) > 202
        )))
        return self._text(screen, rect)

    def _read_basic(self, screen: MatLike, text: str) -> dict:
        agent = self.names.resolve(text, agent=True)
        agent['level'] = parse_level(self._text(screen, (1060, 444, 1179, 537)))
        agent['mindscape'] = parse_six_stage(self._text(screen, (106, 990, 178, 1022), scale=3))
        agent['potential'] = None
        potential = self._text(screen, (243, 972, 363, 1018), scale=2)
        if name_key(potential).startswith('str'):
            agent['potential'] = parse_six_stage(potential)
        return agent

    def _read_engine(self) -> tuple[str, dict | None]:
        if not self._click(1655, 996):
            return 'unknown', None
        equipment = self._wait_for(self._equipment_page)
        if equipment is None:
            return 'unknown', None
        empty_slot = name_key(self._text(equipment, (1300, 519, 1496, 565), scale=2))
        if 'coreavailable' in empty_slot:
            return 'empty', None
        if not self._click(1398, 541, 0.58):
            return 'unknown', None

        for _ in range(5):
            screen = self.screenshot()
            action = name_key(self._text(screen, (1350, 985, 1554, 1058)))
            if '卸下' in action:
                text = self._text(screen, (614, 115, 982, 168))
                engine = self.names.resolve(text, agent=False)
                engine['name'] = engine['name'] or None
                engine['level'] = parse_level(self._text(screen, (690, 174, 853, 218)))
                engine['refinement'] = parse_refinement(screen)
                self._click(114, 52)
                return 'equipped', engine
            if not sleep_interruptible(self.ctx, 0.15):
                break
        return 'unknown', None

    def _advance(self, previous: str) -> tuple[MatLike, str] | None:
        for _ in range(2):
            if not self._click(1780, 52, 0.4):
                break
            for _ in range(5):
                screen = self._wait_for(self._basic_page)
                if screen is None:
                    return None
                text = self._agent_name(screen)
                if name_key(text) and name_key(text) != name_key(previous):
                    return screen, text
                if not sleep_interruptible(self.ctx, 0.15):
                    return None
        return None

    @operation_node(name='遍历代理人详情', is_start_node=True)
    def scan(self) -> OperationRoundResult:
        self.characters.clear()
        self.roster_complete = False
        if not self._enter_owned_details(self.last_screenshot):
            return self.round_fail('无法开启已拥有代理人筛选并进入详情')
        screen = self._wait_for(self._basic_page)
        if screen is None:
            return self.round_fail('无法识别代理人基础页')
        text = self._agent_name(screen)
        first = name_key(text)
        seen: set[int | str] = set()
        for _ in range(150):
            if is_stop_requested(self.ctx):
                return self.round_fail('人工结束')
            if not name_key(text):
                return self.round_fail('未识别到代理人名称')
            agent = self._read_basic(screen, text)
            identity = agent['id'] or name_key(text)
            if identity in seen:
                return self.round_fail(f'回到非首位代理人或名称重复: {text}')
            seen.add(identity)
            agent['wengineStatus'], agent['wengine'] = self._read_engine()
            self.characters.append(agent)
            log.info('[Box] %d %s Lv%s M%s STR%s %s %s', len(seen),
                     agent['name'], agent['level'], agent['mindscape'], agent['potential'],
                     agent['wengineStatus'], agent['wengine'])
            if (
                self._wait_for(self._equipment_page) is None
                or not self._click(1152, 996)
                or self._wait_for(self._basic_page) is None
            ):
                return self.round_fail('无法返回代理人基础页')
            following = self._advance(text)
            if following is None:
                return self.round_fail('无法确认下一位代理人')
            screen, text = following
            if name_key(text) == first:
                self.roster_complete = True
                return self.round_success('已遍历已拥有代理人')
        return self.round_fail('代理人列表遍历超过安全上限')
