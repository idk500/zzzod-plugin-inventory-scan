"""从 static.nanoka.cc 拉取最新绝区零 Wiki 字典与代理人圆形头像并压缩为 WebP。

参考 D:\\Code\\zzz_optimizer\\scripts\\update_data.py 与 update_icons.py：
- 字典源：https://static.nanoka.cc/manifest.json -> zzz/{version}/{character,weapon,equipment}.json
- 语言键映射：zh->CHS, en->EN, ja->JA, ko->KO，剔除 desc / skin 字段减小体积
- 头像源：https://static.nanoka.cc/assets/zzz/IconRoleCircle*.{webp,png,jpg}
- 头像压缩：最长边 142px，WebP quality=85, method=6
"""

from __future__ import annotations

import argparse
import io
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError

from PIL import Image

MANIFEST_URL = 'https://static.nanoka.cc/manifest.json'
NANOKA_ZZZ_BASE = 'https://static.nanoka.cc/zzz'
ICON_BASE_URL = 'https://static.nanoka.cc/assets/zzz/'
USER_AGENT = 'Mozilla/5.0'

INDEX_LANG_KEY_MAP = {
    'zh': 'CHS',
    'en': 'EN',
    'ja': 'JA',
    'ko': 'KO',
}

PLUGIN_ROOT = Path(__file__).resolve().parents[1] / 'inventory_scan'
WIKI_DIR = PLUGIN_ROOT / 'assets' / 'wiki_data'
ICONS_DIR = WIKI_DIR / 'icons'
DICT_PATH = WIKI_DIR / 'zzz_translation.json'


def fetch_bytes(url: str, retries: int = 3, timeout: int = 20) -> bytes | None:
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except HTTPError as e:
            if e.code == 404:
                return None
            if attempt == retries:
                print(f'下载失败 (HTTP {e.code}): {url}')
        except URLError as e:
            if attempt == retries:
                print(f'下载失败 (URL Error): {url} {e.reason}')
        except Exception as e:  # noqa: BLE001
            if attempt == retries:
                print(f'下载失败: {url} {e}')
        if attempt < retries:
            time.sleep(0.5 * attempt)
    return None


def fetch_json(url: str) -> dict | None:
    raw = fetch_bytes(url)
    if raw is None:
        return None
    return json.loads(raw.decode('utf-8'))


def normalize_index_data(data: dict) -> dict:
    if not isinstance(data, dict):
        return data
    normalized = {}
    for item_id, entry in data.items():
        if not isinstance(entry, dict):
            normalized[item_id] = entry
            continue
        new_entry = {}
        for k, v in entry.items():
            mapped_k = INDEX_LANG_KEY_MAP.get(k, k)
            if mapped_k in ('desc', 'skin'):
                continue
            new_entry[mapped_k] = v
        normalized[item_id] = new_entry
    return normalized


def is_webp_bytes(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'


def compress_circle_icon_webp(raw_bytes: bytes, max_dim: int = 142, quality: int = 85) -> bytes:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        w, h = img.size
        if max(w, h) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, 'WEBP', quality=quality, method=6)
        compressed = buf.getvalue()
    if is_webp_bytes(raw_bytes) and max(w, h) <= max_dim and len(raw_bytes) <= len(compressed):
        return raw_bytes
    return compressed


def get_target_version(explicit_version: str | None = None, use_live: bool = False) -> str:
    if explicit_version:
        return explicit_version
    manifest = fetch_json(MANIFEST_URL)
    if not manifest or 'zzz' not in manifest:
        raise RuntimeError('无法从 static.nanoka.cc 获取 manifest')
    zzz_info = manifest['zzz']
    version = zzz_info['live'] if use_live else zzz_info['latest']
    print(f"ZZZ manifest: latest={zzz_info.get('latest')}, live={zzz_info.get('live')} -> 使用 {version}")
    return version


def collect_circle_stems(characters: dict) -> list[str]:
    stems: list[str] = []
    for char_info in characters.values():
        if not isinstance(char_info, dict):
            continue
        icon_code = char_info.get('icon')
        if not icon_code:
            continue
        stem = Path(str(icon_code)).stem
        if stem.startswith('IconRoleCircle'):
            stems.append(stem)
        elif stem.startswith('IconRole') and not stem.startswith('IconRoleCrop'):
            stems.append(stem.replace('IconRole', 'IconRoleCircle', 1))
    return list(dict.fromkeys(stems))


def compress_local_icons() -> None:
    files = [p for p in ICONS_DIR.iterdir() if p.is_file()]
    before = sum(p.stat().st_size for p in files)
    updated = 0
    after = 0
    for path in files:
        if path.suffix.lower() not in ('.webp', '.png', '.jpg', '.jpeg', '.bmp'):
            after += path.stat().st_size
            continue
        raw = path.read_bytes()
        out = compress_circle_icon_webp(raw)
        target = ICONS_DIR / f'{path.stem}.webp'
        if path.suffix.lower() != '.webp' or out != raw:
            target.write_bytes(out)
            if path.suffix.lower() != '.webp' and path.exists():
                path.unlink()
            updated += 1
        after += len(out)
    print(
        f'本地图标压缩完成: {len(files)} 个文件 (更新 {updated} 个), '
        f'{before / 1024:.1f} KiB -> {after / 1024:.1f} KiB'
    )


def download_icon(stem: str, force: bool = False) -> tuple[str, str]:
    target = ICONS_DIR / f'{stem}.webp'
    if not force and target.is_file() and is_webp_bytes(target.read_bytes()[:12]):
        return stem, 'skipped'
    for ext in ('webp', 'png', 'jpg'):
        raw = fetch_bytes(f'{ICON_BASE_URL}{stem}.{ext}')
        if raw:
            target.write_bytes(compress_circle_icon_webp(raw))
            return stem, 'downloaded'
    return stem, 'failed'


def main() -> None:
    parser = argparse.ArgumentParser(description='更新插件 wiki_data 字典与压缩头像')
    parser.add_argument('--version', help='指定 nanoka.cc 版本号')
    parser.add_argument('--live', action='store_true', help='使用 live 版本而非 latest')
    parser.add_argument('--force-icons', action='store_true', help='强制重下已有头像')
    args = parser.parse_args()

    WIKI_DIR.mkdir(parents=True, exist_ok=True)
    ICONS_DIR.mkdir(parents=True, exist_ok=True)

    version = get_target_version(args.version, args.live)
    result: dict = {
        'last_updated': datetime.now(tz=UTC).strftime('%Y-%m-%d'),
        'version': version,
        'character': {},
        'weapon': {},
        'equipment': {},
    }
    for cat in ('character', 'weapon', 'equipment'):
        url = f'{NANOKA_ZZZ_BASE}/{version}/{cat}.json'
        print(f'下载 {url} ...')
        data = fetch_json(url)
        if data is None:
            raise RuntimeError(f'下载 {cat}.json 失败')
        result[cat] = normalize_index_data(data)
        print(f'  {cat}: {len(result[cat])} 条')

    old_size = DICT_PATH.stat().st_size if DICT_PATH.is_file() else 0
    DICT_PATH.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    new_size = DICT_PATH.stat().st_size
    print(f'字典已更新: {DICT_PATH} ({old_size / 1024:.1f} KiB -> {new_size / 1024:.1f} KiB)')

    compress_local_icons()

    stems = collect_circle_stems(result['character'])
    print(f'检查 {len(stems)} 个代理人圆形头像...')
    downloaded, skipped = 0, 0
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(download_icon, s, args.force_icons) for s in stems]
        for fut in as_completed(futures):
            stem, status = fut.result()
            if status == 'downloaded':
                downloaded += 1
            elif status == 'skipped':
                skipped += 1
            else:
                failed.append(stem)

    total_bytes = sum(p.stat().st_size for p in ICONS_DIR.iterdir() if p.is_file())
    print(
        f'头像更新完成: 新增/更新 {downloaded}, 跳过 {skipped}, 失败 {len(failed)} '
        f'(总计 {len(list(ICONS_DIR.iterdir()))} 个, {total_bytes / 1024:.1f} KiB)'
    )
    if failed:
        print(f'失败列表: {sorted(failed)}')


if __name__ == '__main__':
    main()
