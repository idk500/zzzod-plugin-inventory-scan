"""插件路径与本地管线加载工具。

统一通过框架插件数据目录 ``plugin_data/<APP_ID>/`` 存放持久化数据、导出结果与诊断文件，
不向主仓 ``assets/``、``config/`` 或 ``.debug/`` 写入任何文件。
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import yaml
from one_dragon.base.cv_process.cv_pipeline import CvPipeline, CvPipelineContext
from one_dragon.utils import os_utils, yaml_utils
from one_dragon.utils.log_utils import log

from . import const

if TYPE_CHECKING:
    from one_dragon.base.operation.one_dragon_context import OneDragonContext

STORAGE_SCREEN_NAME = '仓库扫描器-驱动仓库'
AGENT_GUIDE_SCREEN_NAME = '仓库扫描器-代理人攻略'


def is_stop_requested(ctx: OneDragonContext) -> bool:
    """是否收到停止信号（如按下 F10）。"""
    return ctx.run_context.is_context_stop


def sleep_interruptible(
    ctx: OneDragonContext,
    seconds: float,
    step: float = 0.05,
) -> bool:
    """可响应停止信号的等待；中途收到停止信号返回 False，否则返回 True。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ctx.run_context.is_context_stop:
            return False
        time.sleep(min(step, max(0.0, end - time.monotonic())))
    return not ctx.run_context.is_context_stop


def plugin_root() -> Path:
    """返回插件包根目录。"""
    return Path(__file__).resolve().parent


def plugin_data_dir(ctx: OneDragonContext | None = None) -> Path:
    """返回插件数据目录 ``plugin_data/<APP_ID>/``（不存在时自动创建）。"""
    if ctx is not None:
        return ctx.get_plugin_data_dir(const.APP_ID)
    return Path(os_utils.get_path_under_work_dir('plugin_data', const.APP_ID))


def _ensure_subdir(name: str, ctx: OneDragonContext | None = None) -> Path:
    path = plugin_data_dir(ctx) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def exports_dir(ctx: OneDragonContext | None = None) -> Path:
    """扫描结果 JSON 导出目录。"""
    return _ensure_subdir('exports', ctx)


def screenshots_dir(ctx: OneDragonContext | None = None) -> Path:
    """扫描临时截图与诊断截图目录。"""
    return _ensure_subdir('screenshots', ctx)


def errors_dir(ctx: OneDragonContext | None = None) -> Path:
    """OCR 解析失败诊断目录。"""
    return _ensure_subdir('errors', ctx)


def icon_crops_dir(ctx: OneDragonContext | None = None) -> Path:
    """头像匹配调试裁剪输出目录。"""
    return _ensure_subdir('icon_crops', ctx)


def bundled_wiki_dir() -> Path:
    """插件包内自带的只读 wiki_data 目录。"""
    return plugin_root() / 'assets' / 'wiki_data'


def plugin_wiki_dir(ctx: OneDragonContext | None = None) -> Path:
    """返回插件私有的 wiki_data 目录，同步包内新增或更新的预置数据。"""
    dst = _ensure_subdir('wiki_data', ctx)
    src = bundled_wiki_dir()
    if src.is_dir():
        for src_file in src.rglob('*'):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(src)
            target = dst / rel
            if not target.exists() or src_file.stat().st_mtime > target.stat().st_mtime:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, target)
    return dst


def run_plugin_pipeline(
    ctx: OneDragonContext,
    pipeline_name: str,
    image: np.ndarray,
    debug_mode: bool = False,
) -> CvPipelineContext:
    """从插件包内直接加载并执行 CV 流水线，无需复制到主仓 assets。"""
    cv_service = ctx.cv_service
    file_path = plugin_root() / 'assets' / 'image_analysis_pipelines' / f'{pipeline_name}.yml'
    if not file_path.is_file():
        cv_ctx = CvPipelineContext(image, service=cv_service, debug_mode=debug_mode)
        cv_ctx.error_str = f'插件流水线 {pipeline_name} 不存在: {file_path}'
        return cv_ctx

    try:
        with file_path.open('r', encoding='utf-8') as f:
            pipeline_data = yaml_utils.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        log.error(f'加载插件流水线失败 ({pipeline_name}): {e}')
        cv_ctx = CvPipelineContext(image, service=cv_service, debug_mode=debug_mode)
        cv_ctx.error_str = f'插件流水线 {pipeline_name} 加载失败: {e}'
        return cv_ctx

    steps = []
    if isinstance(pipeline_data, list):
        for step_data in pipeline_data:
            if not isinstance(step_data, dict):
                continue
            step_name = step_data.get('step')
            step_class = cv_service.available_steps.get(step_name)
            if step_class is not None:
                step_instance = step_class()
                step_instance.update_from_dict(step_data)
                steps.append(step_instance)

    pipeline = CvPipeline()
    pipeline.steps = steps
    return pipeline.execute(image, service=cv_service, debug_mode=debug_mode)
