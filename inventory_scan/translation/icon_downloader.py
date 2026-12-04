from __future__ import annotations

import io
import json
import os
import time
import urllib.request
from pathlib import Path
from urllib.error import HTTPError, URLError

from one_dragon.utils.log_utils import log
from PIL import Image

from ..plugin_workspace import plugin_wiki_dir

ICON_BASE_URL = 'https://static.nanoka.cc/assets/zzz/'
USER_AGENT = 'Mozilla/5.0'


def _is_webp_bytes(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'


def _compress_circle_icon_webp(
    raw_bytes: bytes,
    max_dim: int = 142,
    quality: int = 85,
) -> bytes:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        w, h = img.size
        if max(w, h) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, 'WEBP', quality=quality, method=6)
        compressed = buf.getvalue()
    if _is_webp_bytes(raw_bytes) and max(w, h) <= max_dim and len(raw_bytes) <= len(compressed):
        return raw_bytes
    return compressed


class IconDownloader:
    """代理人圆形头像下载器（数据源：static.nanoka.cc，自动压缩为 WebP）。"""

    BASE_URL: str = ICON_BASE_URL
    _failed_this_run: bool = False

    def __init__(self) -> None:
        wiki_dir = plugin_wiki_dir()
        self.icons_dir: str = str(wiki_dir / 'icons')
        self.translation_path: str = str(wiki_dir / 'zzz_translation.json')

    def download_if_needed(self) -> bool:
        """若存在缺失的代理人圆形头像则从 static.nanoka.cc 补齐。"""
        if os.environ.get('OD_OFFLINE', '').strip() == '1':
            return False
        if IconDownloader._failed_this_run:
            return False
        return self.download_all()

    def download_all(self) -> bool:
        """按 zzz_translation.json 补齐缺失的 IconRoleCircle*.webp 头像。"""
        if not os.path.exists(self.translation_path):
            log.warning(f'翻译数据文件不存在: {self.translation_path}')
            return False

        os.makedirs(self.icons_dir, exist_ok=True)
        try:
            with open(self.translation_path, encoding='utf-8') as f:
                data = json.load(f)
            character_data = data.get('character', {})
            downloaded = 0
            for char_info in character_data.values():
                if not isinstance(char_info, dict):
                    continue
                icon_code = char_info.get('icon')
                if not icon_code:
                    continue
                stem = Path(str(icon_code)).stem
                if stem.startswith('IconRole') and not stem.startswith(('IconRoleCrop', 'IconRoleCircle')):
                    circle_stem = stem.replace('IconRole', 'IconRoleCircle', 1)
                elif stem.startswith('IconRoleCircle'):
                    circle_stem = stem
                else:
                    continue
                target = Path(self.icons_dir) / f'{circle_stem}.webp'
                if target.is_file() and _is_webp_bytes(target.read_bytes()[:12]):
                    continue
                if self._download_icon(circle_stem, target):
                    downloaded += 1
            if downloaded:
                log.info(f'已补齐 {downloaded} 个代理人圆形头像')
            return True
        except Exception as e:  # noqa: BLE001
            log.error(f'下载代理人头像失败: {e}')
            IconDownloader._failed_this_run = True
            return False

    def _download_icon(self, stem: str, target: Path) -> bool:
        for ext in ('webp', 'png', 'jpg'):
            url = f'{self.BASE_URL}{stem}.{ext}'
            raw = self._fetch_bytes(url)
            if raw:
                target.write_bytes(_compress_circle_icon_webp(raw))
                return True
        return False

    def _fetch_bytes(self, url: str) -> bytes | None:
        max_retries = 3
        for attempt in range(max_retries):
            try:
                req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
                with urllib.request.urlopen(req, timeout=20) as response:
                    return response.read()
            except HTTPError as e:
                if e.code == 404:
                    return None
                log.error(f'下载失败 (HTTP {e.code}): {url}')
                return None
            except (URLError, OSError) as e:
                if attempt < max_retries - 1:
                    time.sleep(0.5 * (attempt + 1))
                else:
                    log.error(f'下载失败: {url} {e}')
        return None
