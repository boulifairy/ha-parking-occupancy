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

from .const import (
    CONF_STABLE_SECONDS,
    CONF_STATE_OFF,
    CONF_STATE_ON,
    DEFAULT_STABLE_SECONDS,
    DEFAULT_STATE_OFF,
    DEFAULT_STATE_ON,
    DOMAIN,
)
from .coordinator import ParkingCoordinator

_LOGGER = logging.getLogger(__name__)

# 这个集成会创建哪些平台的实体
PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """
    配置条目版本升级。

    v1 → v2 的变化：
        实体平台从 binary_sensor 改为 sensor；采集按钮移除。
        配置项结构没变（data 还是 name/camera/trigger，options 还是那六个参数），
        所以这里只把版本号抬上去即可。

    没有这个函数，HA 会报
        "Migration handler not found for entry ..."
    并让条目卡在 migration_error 状态 —— 集成不会加载，实体全部消失。
    """
    if entry.version == 1:
        _LOGGER.info("配置条目 v1 → v2（实体平台改为 sensor，配置结构不变）")
        hass.config_entries.async_update_entry(entry, version=2)

    if entry.version == 2:
        # v3 新增状态文字。老条目不补默认值的话，传感器会显示空字符串。
        options = dict(entry.options)
        options.setdefault(CONF_STATE_ON, DEFAULT_STATE_ON)
        options.setdefault(CONF_STATE_OFF, DEFAULT_STATE_OFF)
        _LOGGER.info("配置条目 v2 → v3（补充状态文字默认值）")
        hass.config_entries.async_update_entry(entry, options=options, version=3)

    if entry.version == 3:
        # v4 新增「持续时长」（结论要持续多少秒才改状态）
        options = dict(entry.options)
        options.setdefault(CONF_STABLE_SECONDS, DEFAULT_STABLE_SECONDS)
        _LOGGER.info("配置条目 v3 → v4（补充持续时长默认值）")
        hass.config_entries.async_update_entry(entry, options=options, version=4)

    if entry.version <= 4:
        return True

    return False


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """配置条目加载时调用（首次添加、HA 启动、重载都会走这里）。"""
    hass.data.setdefault(DOMAIN, {})

    coordinator = ParkingCoordinator(hass, entry)
    await coordinator.async_setup()
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # 让各平台去创建实体
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # 注意：这里**不要**注册 add_update_listener。
    # 选项流程用的是 OptionsFlowWithReload，保存后它自己会重载条目；
    # 再挂一个监听器，HA 会直接抛
    #   ValueError: Config entry update listeners should not be used with OptionsFlowWithReload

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
