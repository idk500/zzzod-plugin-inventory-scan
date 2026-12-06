from one_dragon.base.operation.application.application_config import ApplicationConfig

from . import const


class InventoryScanConfig(ApplicationConfig):

    def __init__(self, instance_idx: int, group_id: str) -> None:
        ApplicationConfig.__init__(
            self,
            app_id=const.APP_ID,
            instance_idx=instance_idx,
            group_id=group_id,
        )

    @property
    def scan_box(self) -> bool:
        return self.get('scan_box', False)

    @scan_box.setter
    def scan_box(self, new_value: bool) -> None:
        self.update('scan_box', new_value)

    @property
    def scan_drive_disk(self) -> bool:
        """是否扫描驱动盘"""
        return self.get('scan_drive_disk', True)

    @scan_drive_disk.setter
    def scan_drive_disk(self, new_value: bool) -> None:
        self.update('scan_drive_disk', new_value)

    @property
    def scan_wengine(self) -> bool:
        """是否扫描音擎"""
        return self.get('scan_wengine', True)

    @scan_wengine.setter
    def scan_wengine(self, new_value: bool) -> None:
        self.update('scan_wengine', new_value)

    @property
    def scan_agent(self) -> bool:
        """是否扫描代理人"""
        return self.get('scan_agent', True)

    @scan_agent.setter
    def scan_agent(self, new_value: bool) -> None:
        self.update('scan_agent', new_value)

    @property
    def only_max_level_drive_disk(self) -> bool:
        """是否仅扫描满级（15 级）驱动盘"""
        return self.get('only_max_level_drive_disk', False)

    @only_max_level_drive_disk.setter
    def only_max_level_drive_disk(self, new_value: bool) -> None:
        self.update('only_max_level_drive_disk', new_value)

    @property
    def auto_open_optimizer(self) -> bool:
        """导出成功后自动打开在线分析器网页，并弹出输出文件夹选中导出的 json"""
        return self.get('auto_open_optimizer', True)

    @auto_open_optimizer.setter
    def auto_open_optimizer(self, new_value: bool) -> None:
        self.update('auto_open_optimizer', new_value)
