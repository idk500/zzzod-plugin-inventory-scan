"""仓库扫描器插件。

原作：kawayiYokami（2026-02，一条龙基座内置扫描器 13 笔提交，含配套分析器
github.com/kawayiYokami/zzz_optimizer）；本独立插件由 idk500 于 2026-10 从基座
迁移适配并维护。GPL-3.0，原作署名保留。
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
import webbrowser
from typing import TYPE_CHECKING

from one_dragon.base.operation.application import application_const
from one_dragon.base.operation.operation_base import OperationResult
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import cv2_utils
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication
from zzz_od.operation.back_to_normal_world import BackToNormalWorld

from . import const
from .agent.agent_scan_app import AgentScanApp
from .config import InventoryScanConfig
from .drive_disk.drive_disk_scan_app import DriveDiskScanApp
from .ocr_worker import OcrWorker
from .plugin_workspace import (
    AGENT_GUIDE_SCREEN_NAME,
    exports_dir,
    is_stop_requested,
    screenshots_dir,
    sleep_interruptible,
)
from .repo_total import ocr_repo_total
from .screenshot_cache import ScreenshotCache
from .warehouse_nav import click_warehouse_tab, goto_drive_warehouse, read_top_title
from .wengine.wengine_scan_app import WengineScanApp

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

class InventoryScanApp(ZApplication):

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
        self._scan_drive_disk: bool = self.config.scan_drive_disk
        self._scan_wengine: bool = self.config.scan_wengine
        self._scan_agent: bool = self.config.scan_agent

        self.screenshots_dir: str = str(screenshots_dir(self.ctx))
        self.screenshot_cache = ScreenshotCache(
            save_dir=self.screenshots_dir, save_to_disk=True
        )

        self.ocr_worker = OcrWorker(ctx)
        # 音擎 / 代理人导航的逃逸只做一次标记
        self._wengine_escaped: bool = False
        self._agent_escaped: bool = False
        # 扫描前 OCR 到的游戏内驱动盘总数(用于导出审计) None 表示没读到
        self._disc_game_total: int | None = None

        self.drive_disk_scanner = DriveDiskScanApp(
            ctx,
            screenshot_cache=self.screenshot_cache,
            ocr_worker=self.ocr_worker,
            only_max_level=self.config.only_max_level_drive_disk,
        )
        self.wengine_scanner = WengineScanApp(
            ctx, screenshot_cache=self.screenshot_cache, ocr_worker=self.ocr_worker
        )
        self.agent_scanner = AgentScanApp(
            ctx, screenshot_cache=self.screenshot_cache, ocr_worker=self.ocr_worker
        )

    def after_operation_done(self, result: OperationResult) -> None:
        """兜底导出：人工停止/超时/导航失败都可能绕过节点内的 partial 导出。"""
        try:
            if result is not None and result.success:
                return  # 完整导出节点已跑过
            self.ocr_worker.stop()
            self._export_partial_on_abort()
        finally:
            super().after_operation_done(result)

    @operation_node(name='开始前返回', is_start_node=True)
    def back_at_first(self) -> OperationRoundResult:
        """返回大世界"""
        op = BackToNormalWorld(self.ctx)
        return self.round_by_op_result(op.execute())

    @node_from(from_name='开始前返回')
    @operation_node(name='准备截图文件夹')
    def prepare_screenshots_dir(self) -> OperationRoundResult:
        """准备临时截图文件夹（先全量扫描落盘，扫描结束后再统一 OCR）"""
        if os.path.exists(self.screenshots_dir):
            try:
                shutil.rmtree(self.screenshots_dir)
            except PermissionError as e:
                # 上轮截图被看图器/杀软/OneDrive 占用时清不掉:降级为复用旧目录,不中断本轮扫描
                log.warning(f'旧截图目录清理失败,本轮复用现有目录: {e}')
        os.makedirs(self.screenshots_dir, exist_ok=True)
        self.screenshot_cache.reset_all()
        self.ocr_worker.reset()
        self.ocr_worker.start()
        self.drive_disk_scanner.screenshots_dir = self.screenshots_dir
        self.wengine_scanner.screenshots_dir = self.screenshots_dir
        self._warn_window_aspect()
        return self.round_success('截图文件夹已准备，OCR工作线程已启动')

    def _warn_window_aspect(self) -> None:
        """预警：非 16:9 窗口下游戏会重排仓库布局，固定 rect 全部漂移。"""
        try:
            import ctypes
            import ctypes.wintypes

            import win32gui

            hwnd = None

            def _cb(h, _):
                nonlocal hwnd
                if win32gui.GetWindowText(h) == '绝区零' and win32gui.IsWindowVisible(h):
                    hwnd = h

            win32gui.EnumWindows(_cb, None)
            if hwnd is None:
                return
            rc = ctypes.wintypes.RECT()
            ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rc))
            w, h = rc.right, rc.bottom
            if w <= 0 or h <= 0:
                return
            ratio = w / h
            if abs(ratio - 16 / 9) > 0.04:
                log.warning(
                    f'游戏窗口 {w}x{h}（宽高比 {ratio:.3f}）偏离 16:9，'
                    f'游戏会重排仓库页布局导致自动导航不稳定；'
                    f'建议把游戏窗口分辨率调为 1280x720 或 1920x1080')
        except Exception as e:  # noqa: BLE001
            log.debug(f'窗口宽高比检测跳过: {e}')

    @node_from(from_name='准备截图文件夹')
    @operation_node(name='导航到驱动盘界面', node_max_retry_times=10)
    def goto_drive_disk_screen(self) -> OperationRoundResult:
        """导航到驱动盘界面"""
        if not self._scan_drive_disk:
            return self.round_success('跳过驱动盘')
        return goto_drive_warehouse(self, self.round_by_goto_screen)

    @node_from(from_name='导航到驱动盘界面')
    @operation_node(name='扫描驱动盘')
    def scan_drive_disks(self) -> OperationRoundResult:
        """扫描驱动盘"""
        if not self._scan_drive_disk:
            log.debug("已跳过驱动盘扫描")
            return self.round_success('驱动盘已跳过')
        log.debug("开始扫描驱动盘...")
        self._disc_game_total = self._ocr_disc_total()
        result = self.drive_disk_scanner.execute()
        if result.success:
            log.debug("驱动盘扫描完成")
            return self.round_success('驱动盘扫描完成')
        else:
            log.error(f"驱动盘扫描失败: {result.status}")
            self._export_partial_on_abort()
            return self.round_fail(
                f'驱动盘扫描失败: {result.status}'
                f'（已扫到的部分数据若非空会导出为 partial 文件，见日志）')

    def _filter_export_items(
        self, discs: list[dict], wengines: list[dict]
    ) -> tuple[list[dict], list[dict]]:
        """按配置过滤导出条目：始终过滤 B 级音擎；开启仅扫满级盘时只保留 15 级驱动盘。"""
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

    def _export_partial_on_abort(self) -> None:
        """扫描中断/失败时把已扫到的数据导出为 partial 文件，不白扫"""
        try:
            discs, wengines = self._filter_export_items(
                list(self.ocr_worker.scanned_discs or []),
                list(self.ocr_worker.scanned_wengines or []),
            )
            characters = list(self.ocr_worker.scanned_agents or [])
            if not (discs or wengines or characters):
                log.info('中断导出: 尚未扫到任何数据，无部分数据可存')
                return
            export_path = exports_dir(self.ctx) / f'inventory_partial_{int(time.time())}.json'
            export_data = {
                'format': 'ZOD',
                'dbVersion': 2,
                'source': 'Zenless Optimizer',
                'version': 1,
                'discs': discs,
                'wengines': wengines,
                'characters': characters,
                'audit': {
                    'partial': True,
                    'exported': len(discs),
                    'exported_wengines': len(wengines),
                    'exported_characters': len(characters),
                },
            }
            export_path.write_text(
                json.dumps(export_data, indent=2, ensure_ascii=False),
                encoding='utf-8',
            )
            log.info(f'中断导出: 驱动盘 {len(discs)} 音擎 {len(wengines)} 角色 {len(characters)}，'
                     f'已存到 {export_path}（部分数据，可导入分析器但可能不全）')
        except Exception as e:  # noqa: BLE001
            log.warning(f'中断导出失败(不影响主流程): {e}')

    def _ocr_disc_total(self) -> int | None:
        """OCR 驱动盘仓库页标题「驱动仓库 [ x / y ]」取 x 读不到返回 None"""
        return ocr_repo_total(self, label='驱动盘')

    @node_from(from_name='扫描驱动盘')
    @operation_node(name='导航到音擎界面', node_max_retry_times=5)
    def goto_wengine_screen(self) -> OperationRoundResult:
        """导航到音擎界面"""
        self.ocr_worker.pause()
        if not self._scan_wengine:
            self.ocr_worker.resume()
            return self.round_success('跳过音擎')

        title = read_top_title(self)
        if '音擎仓库' in title:
            self.ocr_worker.resume()
            return self.round_success('已在音擎仓库')
        if '驱动仓库' in title:
            if click_warehouse_tab(self, 'tab_wengine.png', '音擎仓库', label='音擎'):
                self.ocr_worker.resume()
                return self.round_success('已切换到音擎仓库')
            # 点页签失败 → 走原逃逸路径兜底
            log.warning('音擎页签模板切换失败，回退返回大世界路由')

        # 逃逸只做一次: goto 中间态会重入本节点 每轮逃逸会把上轮打开的菜单关掉形成死循环
        if not self._wengine_escaped:
            op = BackToNormalWorld(self.ctx)
            back_result = self.round_by_op_result(op.execute())
            if not back_result.is_success:
                self.ocr_worker.resume()
                return back_result
            self._wengine_escaped = True
        result = self.round_by_goto_screen(screen=self.screenshot(), screen_name='仓库-音擎仓库')
        if result.is_success or result.is_fail:
            self.ocr_worker.resume()
        return result

    @node_from(from_name='导航到音擎界面')
    @operation_node(name='扫描音擎')
    def scan_wengines(self) -> OperationRoundResult:
        """扫描音擎"""
        if not self._scan_wengine:
            log.debug("已跳过音擎扫描")
            return self.round_success('音擎已跳过')
        log.debug("开始扫描音擎...")
        result = self.wengine_scanner.execute()
        if result.success:
            log.debug("音擎扫描完成")
            return self.round_success('音擎扫描完成')
        else:
            log.error(f"音擎扫描失败: {result.status}")
            self._export_partial_on_abort()
            return self.round_fail(f'音擎扫描失败: {result.status}'
                                   f'（已扫到的部分数据会导出为 partial 文件，见日志）')

    @node_from(from_name='扫描音擎')
    @operation_node(name='导航到代理人界面', node_max_retry_times=30)
    def goto_agent_screen(self) -> OperationRoundResult:
        """导航到代理人攻略页。

        游戏路径：大世界 → 菜单 → 底部「代理人」→ 详情页左上角「代理人攻略」。
        仅依赖主程序已有的「菜单」画面与底部列表区域，不修改主仓 screen_info。
        """
        self.ocr_worker.pause()
        if not self._scan_agent:
            self.ocr_worker.resume()
            return self.round_success('跳过角色')

        screen = self.screenshot()
        # 已经在攻略页就不要动鼠标——此时左上角那块坐标已经不是入口按钮了
        if screen is not None and self.agent_scanner.is_guide_page(screen):
            self.ocr_worker.resume()
            return self.round_success('已在代理人攻略页')

        # 已在代理人详情页：直接点左上角「代理人攻略」
        if screen is not None and self._has_guide_entry(screen):
            guide_area = self.ctx.screen_loader.get_area(
                AGENT_GUIDE_SCREEN_NAME, '按钮-代理人攻略'
            )
            self.ctx.controller.click(guide_area.center)
            if not sleep_interruptible(self.ctx, 1.0):
                return self.round_fail('人工结束')

            screen = self.screenshot()
            if screen is not None and self.agent_scanner.is_guide_page(screen):
                self.ocr_worker.resume()
                return self.round_success('已进入代理人攻略页')

            return self.round_retry('点击代理人攻略后仍未进入攻略页', wait=0.5)

        # 若停留在代理人列表页（底部出现「基础」），点击进入详情页
        if screen is not None and self._has_basic_entry(screen):
            basic_area = self.ctx.screen_loader.get_area(
                AGENT_GUIDE_SCREEN_NAME, '按钮-代理人基础'
            )
            self.ctx.controller.click(basic_area.center)
            return self.round_retry('点击代理人基础入口', wait=1.0)

        # 音擎/驱动盘仓库画面属于 drive_disc_dismantle 作用域，当前应用下 round_by_goto_screen
        # 无法直接识别，先执行一次 BackToNormalWorld 回到大世界再进菜单
        if not self._agent_escaped:
            op = BackToNormalWorld(self.ctx)
            back_result = self.round_by_op_result(op.execute())
            if not back_result.is_success:
                self.ocr_worker.resume()
                return back_result
            self._agent_escaped = True
            screen = self.screenshot()

        # 通过主程序标准「菜单」画面进入底部「代理人」
        nav_result = self.round_by_goto_screen(screen=screen, screen_name='菜单')
        if nav_result.is_fail:
            self.ocr_worker.resume()
            return nav_result
        if not nav_result.is_success:
            return nav_result

        screen = self.screenshot()
        bottom_area = self.ctx.screen_loader.get_area('菜单', '底部列表')
        click_result = self.round_by_ocr_and_click(screen, '代理人', area=bottom_area)
        if click_result.is_success:
            return self.round_retry('已点击菜单底部代理人', wait=1.5)
        return self.round_retry('菜单底部未找到代理人入口', wait=1.0)

    def _has_guide_entry(self, screen) -> bool:
        """代理人详情页左上角是否有「代理人攻略」入口按钮。"""
        try:
            area = self.ctx.screen_loader.get_area(
                AGENT_GUIDE_SCREEN_NAME, '按钮-代理人攻略'
            )
            img = cv2_utils.crop_image_only(screen, area.rect)
            ocr_result = self.ctx.ocr.run_ocr(img)
        except Exception:  # noqa: BLE001
            return False
        if not ocr_result:
            return False
        return any('代理人攻略' in t for t in ocr_result)

    def _has_basic_entry(self, screen) -> bool:
        """代理人列表页底部是否有「基础」入口按钮。"""
        try:
            area = self.ctx.screen_loader.get_area(
                AGENT_GUIDE_SCREEN_NAME, '按钮-代理人基础'
            )
            img = cv2_utils.crop_image_only(screen, area.rect)
            ocr_result = self.ctx.ocr.run_ocr(img)
        except Exception:  # noqa: BLE001
            return False
        if not ocr_result:
            return False
        return any('基础' in t for t in ocr_result)

    @node_from(from_name='导航到代理人界面')
    @operation_node(name='扫描角色')
    def scan_agents(self) -> OperationRoundResult:
        """扫描角色（期间暂停后台 OCR，避免与角色扫描内联 OCR 并发）"""
        if not self._scan_agent:
            log.debug("已跳过角色扫描")
            return self.round_success('角色已跳过')
        self.ocr_worker.pause()
        log.debug("开始扫描角色...")
        result = self.agent_scanner.execute()
        self.ocr_worker.resume()
        if result.success:
            log.debug("角色扫描完成")
            return self.round_success('角色扫描完成')
        else:
            log.error(f"角色扫描失败: {result.status}")
            # 不让角色环节的失败把已经扫好的驱动盘/音擎一起废掉
            self._export_partial_on_abort()
            return self.round_fail(f'角色扫描失败: {result.status}'
                                   f'（已扫到的部分数据会导出为 partial 文件，见日志）')

    @node_from(from_name='扫描角色')
    @operation_node(name='等待OCR完成')
    def wait_ocr_complete(self) -> OperationRoundResult:
        """等待后台 OCR 线程处理完剩余截图（随时响应 F10 停止）"""
        log.info('等待后台 OCR 处理完成...')
        completed = self.ocr_worker.wait_complete()
        self.ocr_worker.stop()
        self.screenshot_cache.reset_all()
        if not completed or is_stop_requested(self.ctx):
            return self.round_fail('人工结束')
        log.debug('OCR处理完成，已清空内存缓存')
        return self.round_success('OCR处理完成')

    @node_from(from_name='等待OCR完成')
    @operation_node(name='导出完整数据')
    def export_all_data(self) -> OperationRoundResult:
        """导出所有扫描数据到一个JSON文件"""
        try:
            export_path = exports_dir(self.ctx) / f'inventory_{int(time.time())}.json'

            export_data = {
                'format': 'ZOD',
                'dbVersion': 2,
                'source': 'Zenless Optimizer',
                'version': 1,
                'discs': self.ocr_worker.scanned_discs,
                'wengines': self.ocr_worker.scanned_wengines,
                'characters': self.ocr_worker.scanned_agents,
            }

            # 翻页重叠去重: 同指纹(套装+部位+等级+主词条+副词条key与档数)视为重复条目
            raw_discs = export_data['discs']
            seen_fps: set = set()
            deduped: list = []
            for disc in raw_discs:
                fp = (disc.get('setKey'), disc.get('slotKey'), disc.get('level'),
                      disc.get('mainStatKey'),
                      tuple(sorted((s.get('key'), s.get('upgrades', 1))
                                   for s in disc.get('substats', []))))
                if fp in seen_fps:
                    continue
                seen_fps.add(fp)
                deduped.append(disc)
            if len(deduped) != len(raw_discs):
                log.warning(f'导出去重: 原始 {len(raw_discs)} 条 → 去重后 {len(deduped)} 条 '
                            f'(移除翻页重叠重复 {len(raw_discs) - len(deduped)} 条)')
            export_data['discs'], export_data['wengines'] = self._filter_export_items(
                deduped, export_data['wengines']
            )

            # 数量审计：游戏内总数 vs 导出条数（仅扫满级盘模式下跳过全量总数比对）
            if (
                self._disc_game_total is not None
                and not self.config.only_max_level_drive_disk
            ):
                exported = len(export_data['discs'])
                delta = exported - self._disc_game_total
                export_data['audit'] = {
                    'game_total': self._disc_game_total,
                    'exported': exported,
                    'delta': delta,
                }
                if delta != 0:
                    log.warning(f'数量审计不一致: 游戏内 {self._disc_game_total} 导出 {exported} 差值 {delta}')
                else:
                    log.info(f'数量审计一致: 游戏内 {self._disc_game_total} = 导出 {exported}')

            export_path.write_text(
                json.dumps(export_data, indent=2, ensure_ascii=False),
                encoding='utf-8',
            )

            log.info(f'已导出完整数据到: {export_path}')
            log.info(f'驱动盘: {len(export_data["discs"])}个, 音擎: {len(export_data["wengines"])}个, 角色: {len(export_data["characters"])}个')
            log.info('下一步: 打开在线分析器（Zenless Optimizer）https://zzz.233618.xyz/ → 选择导入 → 选中刚弹出的 json 文件')
            log.info('分析器源码与反馈: https://github.com/kawayiYokami/zzz_optimizer')

            if self.config.auto_open_optimizer:
                self._open_export(str(export_path))
            else:
                log.info('已按配置跳过打开输出文件夹')

            return self.round_success('完整数据已导出，可导入在线优化器')

        except Exception as e:  # noqa: BLE001
            log.error(f'导出完整数据失败: {e}')
            return self.round_fail(f'导出失败: {e}')

    def _open_export(self, export_path: str) -> None:
        """导出成功后自动打开在线分析器网页 + 在资源管理器中选中 json，用户把文件拖进网页即可"""
        try:
            if webbrowser.open('https://zzz.233618.xyz/'):
                log.info('已自动打开在线分析器网页')
        except Exception as e:  # noqa: BLE001
            log.warning(f'自动打开分析器网页失败(不影响导出): {e}')
        try:
            if sys.platform == 'win32':
                subprocess.Popen(['explorer', '/select,', os.path.normpath(export_path)])
                log.info('已打开输出文件夹并选中导出文件')
            else:
                opener = 'open' if platform.system() == 'Darwin' else 'xdg-open'
                subprocess.Popen([opener, os.path.dirname(export_path)])
                log.info(f'已打开输出文件夹: {os.path.dirname(export_path)}')
        except Exception as e:  # noqa: BLE001
            log.warning(f'打开输出文件夹失败(不影响导出): {e}，文件在 {export_path}')
