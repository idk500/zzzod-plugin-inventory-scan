from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, ClassVar

import cv2
from cv2.typing import MatLike
from one_dragon.base.geometry.rectangle import Rect
from one_dragon.utils import cal_utils, cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.operation.agent_template_matcher import match_team_agent_template

from .translation_service import TranslationService

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


def parse_agent_level_from_ocr(
    ocr_result: dict[str, Any] | None,
    default: int | None = 60,
) -> int | None:
    """从放大后的卡片等级区 OCR 结果中提取 1~60 的角色等级，识别失败返回 default。"""
    if not ocr_result:
        return default
    texts = list(ocr_result.keys())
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
    candidates: list[int] = []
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
                candidates.append(val)
    if candidates:
        # 优先取两位数/较大值，避免同框噪点（如 '2' 与 '20' 并存）抢先命中
        return max(candidates)
    return default


class AgentParser:
    """代理人解析器：负责名称映射，以及攻略页整页头像模板匹配与等级读取。"""

    # 主仓 agent_id 与 ZOD code 的少量命名差异显式映射（不走模糊匹配）
    AGENT_ID_TO_CODE: ClassVar[dict[str, str]] = {
        'orphie': 'Orphie & Magus',
        'starlight_billy_kid': 'Starlight - Billy',
    }

    def __init__(self) -> None:
        self._translation_service: TranslationService | None = None

    @property
    def translation_service(self) -> TranslationService:
        if self._translation_service is None:
            self._translation_service = TranslationService()
        return self._translation_service

    @staticmethod
    def _normalize_chs(name: str) -> str:
        return name.strip().replace('「', '').replace('」', '').replace('·', '').replace(' ', '')

    def match_agent(self, ocr_name: str, agent_id: str | None = None) -> str | None:
        """把角色中文名（及可选 agent_id）精确匹配成 ZOD 角色 code，未命中返回 None。"""
        if agent_id and agent_id in self.AGENT_ID_TO_CODE:
            return self.AGENT_ID_TO_CODE[agent_id]
        if ocr_name in self.translation_service.name_to_code_override:
            return self.translation_service.translate_character(ocr_name, 'EN')

        character_dict = (self.translation_service.translation_dict or {}).get(
            'character', {}
        )
        norm_name = self._normalize_chs(ocr_name)
        norm_id = agent_id.lower().replace('_', '') if agent_id else ''

        for char_data in character_dict.values():
            if not isinstance(char_data, dict):
                continue
            code = char_data.get('code')
            chs = self._normalize_chs(str(char_data.get('CHS', '')))
            if chs and chs == norm_name:
                return code
            if norm_id:
                code_norm = str(code or '').lower().replace(' ', '').replace('-', '')
                if norm_id == code_norm:
                    return code

        log.warning(f'未找到角色匹配: {ocr_name} (agent_id={agent_id})')
        return None

    def parse_guide_page(
        self,
        ctx: ZContext,
        grid_img: MatLike,
        seen_keys: set[str],
    ) -> tuple[list[tuple[str, int]], bool]:
        """解析攻略页左侧列表整页截图，返回 (新识别的 (key, level) 列表, 是否遇到未拥有区)。"""
        h_img, w_img = grid_img.shape[0], grid_img.shape[1]
        col_width = w_img // 3

        unowned_y: int | None = None
        owned_y: int | None = None
        has_up_section = False
        page_ocr = ctx.ocr.run_ocr(grid_img)
        if page_ocr:
            for text, match_list in page_ocr.items():
                if '未拥有' in text:
                    for match in match_list:
                        if unowned_y is None or match.y < unowned_y:
                            unowned_y = match.y
                elif '已拥有' in text:
                    for match in match_list:
                        if owned_y is None or match.y < owned_y:
                            owned_y = match.y
                elif '独家频段' in text:
                    has_up_section = True
        reached_unowned = unowned_y is not None

        match_bottom = unowned_y if unowned_y is not None else h_img
        if match_bottom <= 0:
            return [], reached_unowned

        mrs = match_team_agent_template(ctx, grid_img, Rect(0, 0, w_img, match_bottom))
        # 同一格可能命中多个皮肤模板，按置信度去重
        deduped = []
        for mr in sorted(mrs, key=lambda m: -m.confidence):
            if all(cal_utils.cal_overlap_percent(mr.rect, kept.rect) < 0.5 for kept in deduped):
                deduped.append(mr)
        deduped.sort(key=lambda m: (m.y // 150, m.x))

        results: list[tuple[str, int]] = []
        local_seen = set(seen_keys)
        for mr in deduped:
            agent_name = mr.data.agent_name
            key = self.match_agent(agent_name, agent_id=mr.data.agent_id)
            if key is None or key in local_seen:
                continue

            is_up_row = (
                has_up_section
                and owned_y is not None
                and mr.center.y < owned_y
            )
            # 列表 3 列宽固定，按列左边界 + 头像中心固定偏移裁等级框，避免特征匹配框高度波动裁偏
            col_idx = min(2, max(0, int(mr.center.x // col_width)))
            col_left = col_idx * col_width
            cy = int(mr.center.y)
            lvl_y1 = max(0, cy + 28)
            lvl_y2 = min(match_bottom, cy + 102)
            near_bottom_edge = (cy + 95) > match_bottom

            level: int | None = None
            if lvl_y2 > lvl_y1 + 10:
                lvl_rect = Rect(
                    max(0, col_left + 4),
                    lvl_y1,
                    min(w_img, col_left + 88),
                    lvl_y2,
                )
                lvl_crop = cv2_utils.crop_image_only(grid_img, lvl_rect)
                if lvl_crop.size > 0:
                    lvl_2x = cv2.resize(
                        lvl_crop, (0, 0), fx=2, fy=2, interpolation=cv2.INTER_CUBIC
                    )
                    level = parse_agent_level_from_ocr(
                        ctx.ocr.run_ocr(lvl_2x), default=None
                    )

            if level is None:
                if is_up_row or near_bottom_edge:
                    # UP 行无等级视为未抽到；底部边缘半截卡片留待下一页完整露出时再扫
                    continue
                level = 60
                log.warning(f'[角色识别] {agent_name} 等级 OCR 为空，已拥有区兜底 Lv60')

            local_seen.add(key)
            results.append((key, level))
            log.info(f'[角色识别] 解析成功: {agent_name} => {key} (Lv{level})')

        return results, reached_unowned
