"""从代理人详情页读取配队所需字段。"""

from __future__ import annotations

import re
import unicodedata
from typing import ClassVar

import cv2
import numpy as np
from cv2.typing import MatLike


def name_key(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def parse_level(text: str) -> int | None:
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).upper()
    match = re.fullmatch(r'(?:等级|級|级|LV\.?)?([0-9O]{1,2})(?:/[0-9O]{1,2})?', text)
    if match:
        level = int(match[1].replace('O', '0'))
        if 1 <= level <= 60:
            return level
    return None


def parse_six_stage(text: str) -> int | None:
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).upper()
    # 影画与潜能徽章均明确显示分母 /6。
    match = re.fullmatch(r'(?:STR)?([0-6O])/6', text)
    return int(match[1].replace('O', '0')) if match else None


def parse_refinement(screen: MatLike) -> int | None:
    """以五颗星的中心亮度区分白色（点亮）和灰色（未点亮）。"""
    gray = cv2.cvtColor(screen, cv2.COLOR_RGB2GRAY)
    values = [float(np.median(gray[246:254, x - 4:x + 4])) for x in (696, 728, 760, 792, 824)]
    if any(value < 45 or 145 < value < 190 for value in values):
        return None
    active = [value >= 190 for value in values]
    count = sum(active)
    return count if count > 0 and active == [True] * count + [False] * (5 - count) else None


class BoxNames:
    """匹配已知角色与音擎名，同时保留字典未收录的 OCR 文本。"""

    AGENT_ALIASES: ClassVar = {
        '星见雅': '雅',
        '简杜': '简',
        '月城柳': '柳',
        '狛野真斗': '真斗',
        '本比格': '本',
        '猫宫又奈': '猫又',
    }
    ENGINE_ALIASES: ClassVar = {'吸泣摇篮': '啜泣摇篮'}
    ROLES: ClassVar = {1: '强攻', 2: '击破', 3: '异常', 4: '支援', 5: '防护', 6: '命破', 7: '锋御'}
    RANKS: ClassVar = {2: 'B', 3: 'A', 4: 'S'}

    def __init__(self, dictionary: dict) -> None:
        self.agents = self._index(dictionary.get('character', {}))
        self.engines = self._index(dictionary.get('weapon', {}))

    @staticmethod
    def _index(entries: dict) -> dict:
        return {
            name_key(row['CHS']): (int(key), row)
            for key, row in entries.items()
            if key.isdecimal() and isinstance(row.get('CHS'), str)
        }

    def resolve(self, text: str, *, agent: bool) -> dict:
        key = name_key(text)
        index = self.agents if agent else self.engines
        aliases = self.AGENT_ALIASES if agent else self.ENGINE_ALIASES
        key = aliases.get(key, key)
        found = index.get(key)
        if found is None and agent:
            matches = [entry for item, entry in index.items() if len(item) >= 2 and item in key]
            if matches:
                longest = max(len(name_key(entry[1]['CHS'])) for entry in matches)
                winners = [entry for entry in matches if len(name_key(entry[1]['CHS'])) == longest]
                if len(winners) == 1:
                    found = winners[0]
        if found is None:
            return {'id': None, 'name': text}
        number, row = found
        result = {'id': number, 'name': row['CHS'], 'rank': self.RANKS.get(row.get('rank'))}
        if agent:
            result.update(key=row.get('code'), role=self.ROLES.get(row.get('type')))
        return result
