from __future__ import annotations

from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.app_setting.app_setting_flyout import AppSettingFlyout
from one_dragon_qt.widgets.setting_card.switch_setting_card import SwitchSettingCard
from PySide6.QtWidgets import QVBoxLayout

from .. import const


class InventoryScanSettingFlyout(AppSettingFlyout):
    """仓库扫描器悬浮设置卡片。"""

    def _setup_ui(self, layout: QVBoxLayout) -> None:
        self.scan_box_opt = SwitchSettingCard(
            icon='',
            title='只导出配队 Box',
            content='逐个读取已拥有代理人的等级、影画、潜能和已装备音擎，导出本地 JSON',
            margins=self.card_margins,
        )
        layout.addWidget(self.scan_box_opt)

        self.scan_drive_disk_opt = SwitchSettingCard(
            icon='',
            title='扫描驱动盘',
            margins=self.card_margins,
        )
        layout.addWidget(self.scan_drive_disk_opt)

        self.only_max_level_drive_disk_opt = SwitchSettingCard(
            icon='',
            title='仅扫描满级驱动盘',
            content='只保留 15 级驱动盘，遇到非满级盘后自动提前结束',
            margins=self.card_margins,
        )
        layout.addWidget(self.only_max_level_drive_disk_opt)

        self.scan_wengine_opt = SwitchSettingCard(
            icon='',
            title='扫描音擎',
            margins=self.card_margins,
        )
        layout.addWidget(self.scan_wengine_opt)

        self.scan_agent_opt = SwitchSettingCard(
            icon='',
            title='扫描代理人',
            margins=self.card_margins,
        )
        layout.addWidget(self.scan_agent_opt)

        self.auto_open_optimizer_opt = SwitchSettingCard(
            icon='',
            title='导出后自动打开分析器',
            content='打开在线分析器网页并选中导出的 JSON 文件',
            margins=self.card_margins,
        )
        layout.addWidget(self.auto_open_optimizer_opt)

    def init_config(self) -> None:
        config = self.ctx.run_context.get_config(
            app_id=const.APP_ID,
            instance_idx=self.ctx.current_instance_idx,
            group_id=self.group_id,
        )
        self.scan_box_opt.init_with_adapter(get_prop_adapter(config, 'scan_box'))
        self.scan_drive_disk_opt.init_with_adapter(
            get_prop_adapter(config, 'scan_drive_disk')
        )
        self.only_max_level_drive_disk_opt.init_with_adapter(
            get_prop_adapter(config, 'only_max_level_drive_disk')
        )
        self.scan_wengine_opt.init_with_adapter(
            get_prop_adapter(config, 'scan_wengine')
        )
        self.scan_agent_opt.init_with_adapter(
            get_prop_adapter(config, 'scan_agent')
        )
        self.auto_open_optimizer_opt.init_with_adapter(
            get_prop_adapter(config, 'auto_open_optimizer')
        )
