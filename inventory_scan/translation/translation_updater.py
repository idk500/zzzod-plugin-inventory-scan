from __future__ import annotations

import json
import os
import urllib.request
from datetime import UTC, datetime
from typing import Any
from urllib.error import HTTPError, URLError

from one_dragon.utils.log_utils import log

from ..plugin_workspace import plugin_wiki_dir

MANIFEST_URL = 'https://static.nanoka.cc/manifest.json'
NANOKA_ZZZ_BASE = 'https://static.nanoka.cc/zzz'
USER_AGENT = 'Mozilla/5.0'
INDEX_LANG_KEY_MAP = {
    'zh': 'CHS',
    'en': 'EN',
    'ja': 'JA',
    'ko': 'KO',
}


def normalize_index_data(data: dict[str, Any]) -> dict[str, Any]:
    """将 nanoka.cc 索引的语言键规范为 CHS/EN/JA/KO，并剔除 desc/skin。"""
    if not isinstance(data, dict):
        return data
    normalized: dict[str, Any] = {}
    for item_id, entry in data.items():
        if not isinstance(entry, dict):
            normalized[item_id] = entry
            continue
        new_entry: dict[str, Any] = {}
        for k, v in entry.items():
            mapped_k = INDEX_LANG_KEY_MAP.get(k, k)
            if mapped_k in ('desc', 'skin'):
                continue
            new_entry[mapped_k] = v
        normalized[item_id] = new_entry
    return normalized


class TranslationUpdater:
    """翻译字典更新器（数据源：static.nanoka.cc）。"""

    _failed_this_run: bool = False

    def __init__(self) -> None:
        self.dict_path: str = str(plugin_wiki_dir() / 'zzz_translation.json')

    def update_if_needed(self) -> bool:
        """如果需要则更新（每周一次）。"""
        if os.environ.get('OD_OFFLINE', '').strip() == '1':
            return False
        if TranslationUpdater._failed_this_run:
            return False
        if not self._should_update():
            return False
        return self.update_all()

    def _should_update(self) -> bool:
        """检查是否需要更新（7 天内不重复拉取）。"""
        if not os.path.exists(self.dict_path):
            log.info(f'翻译字典文件不存在: {self.dict_path}')
            return True

        try:
            mtime = os.path.getmtime(self.dict_path)
            modified_date = datetime.fromtimestamp(mtime, tz=UTC)
            days_diff = (datetime.now(tz=UTC) - modified_date).days
            log.info(f'翻译字典最后修改: {modified_date:%Y-%m-%d}, 距今 {days_diff} 天')
            return days_diff >= 7
        except OSError as e:
            log.error(f'检查更新时间失败: {e}')
            return True

    def _fetch_latest_version(self, use_live: bool = False) -> str | None:
        manifest = self._download_json(MANIFEST_URL)
        if not isinstance(manifest, dict) or 'zzz' not in manifest:
            log.error('从 static.nanoka.cc 获取 manifest 失败')
            return None
        zzz_info = manifest['zzz']
        if not isinstance(zzz_info, dict):
            return None
        return zzz_info.get('live') if use_live else zzz_info.get('latest')

    def update_all(self, version: str | None = None, use_live: bool = False) -> bool:
        """从 static.nanoka.cc 拉取最新角色、音擎、驱动盘索引并保存。"""
        try:
            target_version = version or self._fetch_latest_version(use_live=use_live)
            if not target_version:
                TranslationUpdater._failed_this_run = True
                return False

            translation_dict: dict[str, Any] = {
                'last_updated': datetime.now(tz=UTC).strftime('%Y-%m-%d'),
                'version': target_version,
                'character': {},
                'weapon': {},
                'equipment': {},
            }

            for cat, label in (
                ('character', '角色'),
                ('weapon', '音擎'),
                ('equipment', '驱动盘'),
            ):
                url = f'{NANOKA_ZZZ_BASE}/{target_version}/{cat}.json'
                log.info(f'正在下载{label}数据: {url}')
                raw_data = self._download_json(url)
                if raw_data is None:
                    log.error(f'{label}数据下载失败，取消更新')
                    TranslationUpdater._failed_this_run = True
                    return False
                translation_dict[cat] = normalize_index_data(raw_data)
                log.info(f'{label}数据更新完成，共 {len(translation_dict[cat])} 条')

            self._save_dict(translation_dict)
            log.info(f'翻译字典已保存到: {self.dict_path} (version={target_version})')
            return True
        except Exception as e:  # noqa: BLE001
            log.error(f'更新翻译字典失败: {e}')
            TranslationUpdater._failed_this_run = True
            return False

    def _download_json(self, url: str) -> dict[str, Any] | None:
        """下载并解析 JSON 数据。"""
        try:
            req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.loads(response.read().decode('utf-8'))
        except HTTPError as e:
            log.error(f'下载失败 (HTTP {e.code}): {url}')
        except URLError as e:
            log.error(f'下载失败 (URL Error): {url} {e.reason}')
        except Exception as e:  # noqa: BLE001
            log.error(f'下载失败: {url} {e}')
        return None

    def _save_dict(self, translation_dict: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.dict_path), exist_ok=True)
        with open(self.dict_path, 'w', encoding='utf-8') as f:
            json.dump(translation_dict, f, ensure_ascii=False, indent=2)
            f.write('\n')
