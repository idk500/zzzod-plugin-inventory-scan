"""仓库扫描器插件。

原作：kawayiYokami（2026-02，一条龙基座内置扫描器 13 笔提交，含配套分析器
github.com/kawayiYokami/zzz_optimizer）；本独立插件由 idk500 于 2026-10 从基座
迁移适配并维护。GPL-3.0，原作署名保留。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from one_dragon.base.operation.application import application_const
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication
from zzz_od.operation.back_to_normal_world import BackToNormalWorld

from . import const
from .config import InventoryScanConfig
from .ocr_worker import OcrWorker
from .operations.agent_scan_op import AgentScanOp
from .operations.box_scan_op import BoxScanOp
from .operations.drive_disk_scan_op import DriveDiskScanOp
from .operations.wengine_scan_op import WengineScanOp
from .screenshot_cache import ScreenshotCache
from .workspace import (
    AGENT_GUIDE_SCREEN_NAME,
    STORAGE_SCREEN_NAME,
    exports_dir,
    is_stop_requested,
    screenshots_dir,
)

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


class InventoryScanApp(ZApplication):

    STATUS_SKIP: ClassVar[str] = '跳过'
    OPTIMIZER_URL: ClassVar[str] = 'https://zzz.233618.xyz/'

    def __init__(
        self,
        ctx: ZContext,
        config: InventoryScanConfig | None = None,
    ) -> None:
        ZApplication.__init__(
            self,
            ctx=ctx,
            app_id=const.APP_ID,
            op_name=const.APP_NAME,
        )
        if config is None:
            config = self.ctx.run_context.get_config(
                app_id=const.APP_ID,
                instance_idx=self.ctx.current_instance_idx,
                group_id=application_const.DEFAULT_GROUP_ID,
            )
        self.config: InventoryScanConfig = config

        self.screenshots_dir: Path = screenshots_dir(self.ctx)
        self.screenshot_cache: ScreenshotCache = ScreenshotCache(
            save_dir=str(self.screenshots_dir)
        )
        self.ocr_worker: OcrWorker = OcrWorker(ctx)
        self._disc_game_total: int | None = None
        self.box_scanner: BoxScanOp | None = None

        self.drive_disk_scanner: DriveDiskScanOp = DriveDiskScanOp(
            ctx,
            screenshot_cache=self.screenshot_cache,
            ocr_worker=self.ocr_worker,
            only_max_level=self.config.only_max_level_drive_disk,
        )
        self.wengine_scanner: WengineScanOp = WengineScanOp(
            ctx,
            screenshot_cache=self.screenshot_cache,
            ocr_worker=self.ocr_worker,
        )
        self.agent_scanner: AgentScanOp = AgentScanOp(
            ctx,
            screenshot_cache=self.screenshot_cache,
            ocr_worker=self.ocr_worker,
        )

    def after_operation_done(self, result: OperationResult) -> None:
        """异常/人工停止时统一兜底导出已扫描的部分数据。"""
        try:
            if result is not None and result.success:
                return
            if self.config.scan_box:
                if self.box_scanner and self.box_scanner.characters:
                    self._export_box()
                return
            self.ocr_worker.stop()
            self._export_partial_on_abort()
        finally:
            super().after_operation_done(result)

    @operation_node(name='开始前返回', is_start_node=True)
    def back_at_first(self) -> OperationRoundResult:
        self.box_scanner = None
        op = BackToNormalWorld(self.ctx)
        return self.round_by_op_result(op.execute())

    @node_from(from_name='开始前返回')
    @operation_node(name='准备扫描')
    def prepare_scan(self) -> OperationRoundResult:
        if self.config.scan_box:
            return self.round_success()
        if self.screenshots_dir.exists():
            try:
                shutil.rmtree(self.screenshots_dir)
            except PermissionError as e:
                # 截图被看图器/同步软件占用时不中断本轮扫描
                log.warning(f'旧截图目录清理失败，复用现有目录: {e}')
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self.screenshot_cache.reset_all()
        self.ocr_worker.reset()
        self.ocr_worker.start()
        self._disc_game_total = None
        return self.round_success()

    # --- 驱动盘 ---

    @node_from(from_name='准备扫描')
    @operation_node(name='前往驱动仓库', node_max_retry_times=10)
    def goto_drive_disk_screen(self) -> OperationRoundResult:
        if self.config.scan_box or not self.config.scan_drive_disk:
            return self.round_success(self.STATUS_SKIP)
        return self.round_by_goto_screen(screen_name='仓库-驱动仓库')

    @node_from(from_name='前往驱动仓库')
    @operation_node(name='扫描驱动盘')
    def scan_drive_disks(self) -> OperationRoundResult:
        self._disc_game_total = self._read_disc_total()
        self.ocr_worker.resume()
        result = self.drive_disk_scanner.execute()
        # 暂停后台 OCR，避免后续导航阶段与主线程争抢 OCR
        self.ocr_worker.pause()
        return self.round_by_op_result(result)

    # --- 音擎 ---

    @node_from(from_name='前往驱动仓库', status=STATUS_SKIP)
    @node_from(from_name='扫描驱动盘')
    @operation_node(name='前往音擎仓库', node_max_retry_times=10)
    def goto_wengine_screen(self) -> OperationRoundResult:
        if self.config.scan_box or not self.config.scan_wengine:
            return self.round_success(self.STATUS_SKIP)
        # 仓库-驱动仓库在主仓未配置直达音擎页签的路由，直接点顶部页签切换
        if self.check_and_update_current_screen() == '仓库-驱动仓库':
            self.round_by_click_area('仓库-材料道具', 'TAB-音擎')
            return self.round_retry('点击音擎页签', wait=1)
        return self.round_by_goto_screen(screen_name='仓库-音擎仓库')

    @node_from(from_name='前往音擎仓库')
    @operation_node(name='扫描音擎')
    def scan_wengines(self) -> OperationRoundResult:
        self.ocr_worker.resume()
        result = self.wengine_scanner.execute()
        self.ocr_worker.pause()
        return self.round_by_op_result(result)

    # --- 代理人 ---

    @node_from(from_name='前往音擎仓库', status=STATUS_SKIP)
    @node_from(from_name='扫描音擎')
    @operation_node(name='前往菜单', node_max_retry_times=10)
    def goto_menu_for_agent(self) -> OperationRoundResult:
        if not (self.config.scan_box or self.config.scan_agent):
            return self.round_success(self.STATUS_SKIP)
        # 本流程固定从菜单进入仓库，点通用返回即可退回菜单
        if self.check_and_update_current_screen() in ('仓库-驱动仓库', '仓库-音擎仓库'):
            result = self.round_by_find_and_click_area(self.last_screenshot, '画面-通用', '返回')
            if result.is_success:
                return self.round_retry('返回菜单', wait=1)
            return self.round_retry(result.status, wait=1)
        return self.round_by_goto_screen(screen_name='菜单')

    @node_from(from_name='前往菜单')
    @operation_node(name='点击菜单代理人')
    def click_menu_agent(self) -> OperationRoundResult:
        area = self.ctx.screen_loader.get_area('菜单', '底部列表')
        return self.round_by_ocr_and_click(
            self.last_screenshot, '代理人', area=area, success_wait=1.5, retry_wait=1
        )

    @node_from(from_name='点击菜单代理人')
    @operation_node(name='进入代理人攻略页', node_max_retry_times=10)
    def enter_agent_guide(self) -> OperationRoundResult:
        if self.config.scan_box:
            return self.round_success()
        if self.round_by_find_area(
            self.last_screenshot, AGENT_GUIDE_SCREEN_NAME, '攻略-页签'
        ).is_success:
            return self.round_success('已在代理人攻略页')
        if self.round_by_find_and_click_area(
            self.last_screenshot, AGENT_GUIDE_SCREEN_NAME, '按钮-代理人攻略'
        ).is_success:
            return self.round_retry('点击代理人攻略', wait=1)
        if self.round_by_find_and_click_area(
            self.last_screenshot, AGENT_GUIDE_SCREEN_NAME, '按钮-代理人基础'
        ).is_success:
            return self.round_retry('点击代理人基础', wait=1)
        return self.round_retry('等待代理人界面加载', wait=1)

    @node_from(from_name='进入代理人攻略页')
    @operation_node(name='扫描角色')
    def scan_agents(self) -> OperationRoundResult:
        if self.config.scan_box:
            self.box_scanner = BoxScanOp(self.ctx)
            return self.round_by_op_result(self.box_scanner.execute())
        self.ocr_worker.resume()
        result = self.agent_scanner.execute()
        self.ocr_worker.pause()
        return self.round_by_op_result(result)

    # --- 汇总与导出 ---

    @node_from(from_name='前往菜单', status=STATUS_SKIP)
    @node_from(from_name='扫描角色')
    @operation_node(name='等待OCR完成')
    def wait_ocr_complete(self) -> OperationRoundResult:
        if self.config.scan_box:
            return self.round_success()
        log.info('等待后台 OCR 处理完成...')
        completed = self.ocr_worker.wait_complete()
        self.ocr_worker.stop()
        self.screenshot_cache.reset_all()
        if not completed or is_stop_requested(self.ctx):
            return self.round_fail('人工结束')
        return self.round_success('OCR处理完成')

    @node_from(from_name='等待OCR完成')
    @operation_node(name='导出完整数据')
    def export_all_data(self) -> OperationRoundResult:
        if self.config.scan_box:
            if self._export_box():
                return self.round_success('配队 Box 已导出')
            return self.round_fail('配队 Box 导出失败')
        try:
            deduped_discs = self._dedupe_discs(self.ocr_worker.scanned_discs)
            discs, wengines = self._filter_export_items(
                deduped_discs, self.ocr_worker.scanned_wengines
            )
            characters = self.ocr_worker.scanned_agents

            audit: dict[str, int | bool] | None = None
            if (
                self._disc_game_total is not None
                and not self.config.only_max_level_drive_disk
            ):
                delta = len(discs) - self._disc_game_total
                audit = {
                    'game_total': self._disc_game_total,
                    'exported': len(discs),
                    'delta': delta,
                }
                if delta != 0:
                    log.warning(
                        f'数量审计不一致: 游戏内 {self._disc_game_total} '
                        f'导出 {len(discs)} 差值 {delta}'
                    )
                else:
                    log.info(
                        f'数量审计一致: 游戏内 {self._disc_game_total} = 导出 {len(discs)}'
                    )

            export_path = exports_dir(self.ctx) / f'inventory_{int(time.time())}.json'
            self._write_zod_export(export_path, discs, wengines, characters, audit=audit)

            log.info(f'已导出完整数据到: {export_path}')
            log.info(
                f'驱动盘: {len(discs)}个, 音擎: {len(wengines)}个, 角色: {len(characters)}个'
            )
            log.info(
                f'下一步: 打开在线分析器（Zenless Optimizer）{self.OPTIMIZER_URL} '
                '→ 选择导入 → 选中刚弹出的 json 文件'
            )

            if self.config.auto_open_optimizer:
                self._open_export(export_path)

            return self.round_success('完整数据已导出，可导入在线优化器')
        except Exception as e:  # noqa: BLE001
            log.error(f'导出完整数据失败: {e}')
            return self.round_fail(f'导出失败: {e}')

    def _export_box(self) -> bool:
        scanner = self.box_scanner
        if scanner is None or not scanner.characters:
            return False
        now = datetime.now(timezone.utc)
        label = 'box' if scanner.roster_complete else 'box_partial'
        try:
            path = exports_dir(self.ctx) / f'{label}_{now:%Y%m%dT%H%M%S_%fZ}.json'
            temp = path.with_suffix('.tmp')
            payload = {
                'format': 'ZZZ-Box',
                'schemaVersion': 1,
                'scannedAt': now.isoformat(),
                'instanceIndex': self.ctx.current_instance_idx,
                'rosterComplete': scanner.roster_complete,
                'characters': scanner.characters,
            }
            temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            temp.replace(path)
        except OSError as exc:
            log.error('配队 Box 导出失败: %s', exc)
            return False
        log.info('已导出配队 Box（%d 位）: %s', len(scanner.characters), path)
        return True

    def _read_disc_total(self) -> int | None:
        """从顶部标题「驱动仓库 [ x / y ]」读取已拥有数量 x，读不到返回 None。"""
        try:
            title_area = self.ctx.screen_loader.get_area(STORAGE_SCREEN_NAME, '顶部标题')
            results = self.ctx.ocr.crop_and_run_ocr(self.last_screenshot, title_area.rect)
            texts = list(results.keys())
            log.info(f'驱动盘仓库页顶部 OCR: {texts}')
            hits: list[tuple[bool, int]] = []
            for text in texts:
                matched = re.search(r'(\d+)\s*/\s*(\d+)', text)
                if matched:
                    hits.append(('仓库' in text, int(matched.group(1))))
            anchored = [count for has_anchor, count in hits if has_anchor]
            if anchored:
                return anchored[0]
            return hits[0][1] if hits else None
        except Exception as e:  # noqa: BLE001
            log.error(f'驱动盘 OCR 仓库总数失败: {e}')
            return None

    @staticmethod
    def _dedupe_discs(raw_discs: list[dict]) -> list[dict]:
        """翻页重叠去重：套装+部位+等级+主词条+副词条集合相同视为重复。"""
        seen: set[tuple] = set()
        deduped: list[dict] = []
        for disc in raw_discs:
            fp = (
                disc.get('setKey'),
                disc.get('slotKey'),
                disc.get('level'),
                disc.get('mainStatKey'),
                tuple(
                    sorted(
                        (s.get('key'), s.get('upgrades', 1))
                        for s in disc.get('substats', [])
                    )
                ),
            )
            if fp in seen:
                continue
            seen.add(fp)
            deduped.append(disc)
        if len(deduped) != len(raw_discs):
            log.warning(
                f'导出去重: 原始 {len(raw_discs)} 条 → 去重后 {len(deduped)} 条 '
                f'(移除翻页重叠重复 {len(raw_discs) - len(deduped)} 条)'
            )
        return deduped

    def _filter_export_items(
        self, discs: list[dict], wengines: list[dict]
    ) -> tuple[list[dict], list[dict]]:
        filtered_wengines = [
            w
            for w in wengines
            if not self.wengine_scanner.parser.is_b_rank(str(w.get('key', '')))
        ]
        b_removed = len(wengines) - len(filtered_wengines)
        if b_removed > 0:
            log.info(f'导出过滤: 已排除 {b_removed} 个 B 级音擎')

        if self.config.only_max_level_drive_disk:
            filtered_discs = [d for d in discs if d.get('level', 0) >= 15]
            non_max = len(discs) - len(filtered_discs)
            if non_max > 0:
                log.info(f'导出过滤(仅满级盘): 已排除 {non_max} 个非 15 级驱动盘')
        else:
            filtered_discs = discs

        return filtered_discs, filtered_wengines

    @staticmethod
    def _write_zod_export(
        export_path: Path,
        discs: list[dict],
        wengines: list[dict],
        characters: list[dict],
        audit: dict[str, int | bool] | None = None,
    ) -> None:
        payload: dict = {
            'format': 'ZOD',
            'dbVersion': 2,
            'source': 'Zenless Optimizer',
            'version': 1,
            'discs': discs,
            'wengines': wengines,
            'characters': characters,
        }
        if audit is not None:
            payload['audit'] = audit
        export_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding='utf-8',
        )

    def _export_partial_on_abort(self) -> None:
        try:
            discs, wengines = self._filter_export_items(
                list(self.ocr_worker.scanned_discs or []),
                list(self.ocr_worker.scanned_wengines or []),
            )
            characters = list(self.ocr_worker.scanned_agents or [])
            if not (discs or wengines or characters):
                return
            export_path = exports_dir(self.ctx) / f'inventory_partial_{int(time.time())}.json'
            self._write_zod_export(
                export_path,
                discs,
                wengines,
                characters,
                audit={
                    'partial': True,
                    'exported': len(discs),
                    'exported_wengines': len(wengines),
                    'exported_characters': len(characters),
                },
            )
            log.info(
                f'中断导出: 驱动盘 {len(discs)} 音擎 {len(wengines)} 角色 {len(characters)}，'
                f'已存到 {export_path}'
            )
        except Exception as e:  # noqa: BLE001
            log.warning(f'中断导出失败(不影响主流程): {e}')

    def _open_export(self, export_path: Path) -> None:
        try:
            webbrowser.open(self.OPTIMIZER_URL)
        except Exception as e:  # noqa: BLE001
            log.warning(f'自动打开分析器网页失败: {e}')
        try:
            subprocess.Popen(['explorer', '/select,', str(export_path.resolve())])
        except Exception as e:  # noqa: BLE001
            log.warning(f'打开输出文件夹失败: {e}，文件在 {export_path}')
