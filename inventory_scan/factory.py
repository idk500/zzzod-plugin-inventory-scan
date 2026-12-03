from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from one_dragon.base.operation.application_base import Application

from . import const
from .app import InventoryScanApp
from .config import InventoryScanConfig

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


class InventoryScanAppFactory(ApplicationFactory):

    def __init__(self, ctx: ZContext) -> None:
        ApplicationFactory.__init__(self, const)
        self.ctx: ZContext = ctx

    def create_application(self, instance_idx: int, group_id: str) -> Application:
        config = self.get_config(instance_idx, group_id)
        return InventoryScanApp(self.ctx, config=config)

    def create_config(
        self, instance_idx: int, group_id: str
    ) -> ApplicationConfig:
        return InventoryScanConfig(
            instance_idx=instance_idx,
            group_id=group_id,
        )
