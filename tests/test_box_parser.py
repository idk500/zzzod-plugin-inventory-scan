import json
import unittest
from pathlib import Path

import numpy as np

from inventory_scan.parser.box_parser import (
    BoxNames,
    parse_level,
    parse_refinement,
    parse_six_stage,
)


class BoxParserTest(unittest.TestCase):
    def test_level_excludes_unreadable_or_out_of_range(self):
        self.assertEqual(parse_level('等级O1 / 1O'), 1)
        self.assertEqual(parse_level('等级６０'), 60)
        for value in ('', '战备评估', '等级0', '等级61', '1/2/3'):
            with self.subTest(value=value):
                self.assertIsNone(parse_level(value))

    def test_mindscape_and_potential_keep_valid_zero(self):
        for value in range(7):
            self.assertEqual(parse_six_stage(f'{value}/6'), value)
            self.assertEqual(parse_six_stage(f'STR {value} / 6'), value)
        self.assertEqual(parse_six_stage('O／6'), 0)
        for value in ('', '6', '7/6', '0/5', '6/60'):
            self.assertIsNone(parse_six_stage(value))

    def test_refinement_requires_consecutive_visible_stars(self):
        screen = np.zeros((300, 900, 3), dtype=np.uint8)
        centers = (696, 728, 760, 792, 824)
        self.assertIsNone(parse_refinement(screen))
        for expected in range(1, 6):
            for index, center in enumerate(centers):
                screen[246:254, center - 4:center + 4] = 240 if index < expected else 110
            self.assertEqual(parse_refinement(screen), expected)
        screen[246:254, 724:732] = 110
        self.assertIsNone(parse_refinement(screen))

    def test_dictionary_resolves_full_names_and_keeps_unknown(self):
        table = Path(__file__).parents[1] / 'inventory_scan/assets/wiki_data/zzz_translation.json'
        names = BoxNames(json.loads(table.read_text(encoding='utf-8')))
        self.assertEqual(names.resolve('蕾米埃尔 · 丹', agent=True)['id'], 1581)
        self.assertEqual(names.resolve('星见雅', agent=True)['name'], '雅')
        self.assertEqual(names.resolve('零号·安比', agent=True)['id'], 1381)
        self.assertEqual(names.resolve('本 · 比格', agent=True)['id'], 1121)
        self.assertEqual(names.resolve('猫宫又奈', agent=True)['id'], 1021)
        self.assertEqual(names.resolve('蜃炎梦火', agent=False)['id'], 14160)
        self.assertEqual(names.resolve('吸泣摇篮', agent=False)['id'], 14121)
        self.assertEqual(names.resolve('「月相」· 望', agent=False)['rank'], 'B')
        self.assertEqual(names.resolve('新名字', agent=True), {'id': None, 'name': '新名字'})


if __name__ == '__main__':
    unittest.main()
