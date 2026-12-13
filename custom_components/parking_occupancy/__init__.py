"""
集成入口。

职责很小：
  1. 配置条目加载时，建一个 ParkingCoordinator（负责抓图和判定）
  2. 把它挂到 hass.data 里，让各平台（传感器、按钮）能拿到
  3. 卸载时把这些清理干净

真正的逻辑都在 coordinator.py 里。
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import ParkingCoordinator

_LOGGER = logging.getLogger(__name__)

# 这个集成会创建哪些平台的实体
PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.BUTTON]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """配置条目加载时调用（首次添加、HA 启动、重载都会走这里）。"""
    hass.data.setdefault(DOMAIN, {})

    coordinator = ParkingCoordinator(hass, entry)
    await coordinator.async_setup()
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # 让各平台去创建实体
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # 选项改了（比如改了心跳间隔）要把定时器重建，所以监听一下
    entry.async_on_unload(entry.add_update_listener(_async_update_options))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载配置条目：停掉定时器、事件监听，摘掉实体。"""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    coordinator: ParkingCoordinator | None = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if coordinator is not None:
        await coordinator.async_shutdown()

    return unload_ok


async def _async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """选项变化后重载，让新参数立即生效。"""
    await hass.config_entries.async_reload(entry.entry_id)
