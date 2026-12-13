"""
三个按钮实体。

为什么做成按钮而不是服务：
  按钮在设备卡片上直接可见，点一下就执行，不需要记服务名、
  不需要去开发者工具里调用。对日常使用（采底图、手动采样）来说最顺手。

按钮点完会在界面上闪一下"已按下"，持久通知/日志里也能看到结果。
"""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_NAME, DEFAULT_NAME, DOMAIN
from .coordinator import ParkingCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ParkingCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            CaptureBaselineButton(coordinator, entry, "empty"),
            CaptureBaselineButton(coordinator, entry, "occupied"),
            SampleNowButton(coordinator, entry),
        ]
    )


class _BaseButton(ButtonEntity):
    """按钮公共部分：设备归属、命名规则、拿协调器。"""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ParkingCoordinator, entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.data.get(CONF_NAME, DEFAULT_NAME),
            manufacturer="自定义集成",
            model="车位检测服务",
        )


class CaptureBaselineButton(_BaseButton):
    """
    采集底图按钮。

    分为「采集空位底图」和「采集有车底图」两个，点一下立刻抓当前画面存下来。
    采集时会做基本校验（画面是否全黑、分辨率是否过低、和另一张是否太像），
    结果写进 HA 日志，可在「设置 → 日志」里看到。
    """

    def __init__(
        self, coordinator: ParkingCoordinator, entry: ConfigEntry, kind: str
    ) -> None:
        super().__init__(coordinator, entry)
        self._kind = kind
        self._attr_unique_id = f"{entry.entry_id}_capture_{kind}"
        if kind == "empty":
            self._attr_name = "采集空位底图"
            self._attr_icon = "mdi:parking"
        else:
            self._attr_name = "采集有车底图"
            self._attr_icon = "mdi:car"

    async def async_press(self) -> None:
        """按下按钮：抓一张存为底图。"""
        result = await self._coordinator.async_capture_baseline(self._kind)
        _LOGGER.info("%s：%s", self._attr_name, result)
        # 底图变了，立刻重新判一次，界面马上反映新结果
        await self._coordinator.async_sample()
        await self.async_update_ha_state(force_refresh=True)


class SampleNowButton(_BaseButton):
    """
    立即采样按钮。

    作用：不想等心跳（默认 10 分钟）时，手动促发一次判定。
    比如刚把车停好，想马上看系统判成什么。
    """

    def __init__(self, coordinator: ParkingCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_sample_now"
        self._attr_name = "立即采样"
        self._attr_icon = "mdi:camera"

    async def async_press(self) -> None:
        await self._coordinator.async_sample()
        await self.async_update_ha_state(force_refresh=True)
