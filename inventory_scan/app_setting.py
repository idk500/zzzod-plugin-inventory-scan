from one_dragon_qt.services.app_setting.app_setting_provider import (
    AppSettingProvider,
    SettingType,
)

from .const import APP_ID


class InventoryScanAppSetting(AppSettingProvider):
    """仓库扫描器应用设置入口。"""

    app_id: str = APP_ID
    setting_type: SettingType = SettingType.FLYOUT

    @staticmethod
    def get_setting_cls() -> type:
        from .gui.setting_flyout import InventoryScanSettingFlyout

        return InventoryScanSettingFlyout
