from __future__ import annotations

from one_dragon.utils.log_utils import log

from .translation_service import TranslationService


class AgentParser:
    """代理人名称匹配器（将攻略页 OCR 中文名映射到角色 code）。"""

    def __init__(self) -> None:
        self._translation_service: TranslationService | None = None

    @property
    def translation_service(self) -> TranslationService:
        if self._translation_service is None:
            self._translation_service = TranslationService()
        return self._translation_service

    def match_agent(self, ocr_name: str) -> str | None:
        """把 OCR 得到的角色中文名匹配成角色 code，未命中返回 None。"""
        translated = self.translation_service.translate_character(ocr_name, 'EN')
        if ocr_name in self.translation_service.name_to_code_override:
            return translated

        character_dict = (self.translation_service.translation_dict or {}).get(
            'character', {}
        )
        for char_data in character_dict.values():
            if not isinstance(char_data, dict):
                continue
            code = char_data.get('code')
            en_name = char_data.get('EN')
            if translated in (code, en_name):
                return code

        log.warning(f'未找到角色匹配: {ocr_name}')
        return None
