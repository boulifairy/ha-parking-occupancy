"""
车位状态传感器（唯一的对外实体）。

为什么是 sensor 而不是 binary_sensor
-----------------------------------
`binary_sensor` 的界面文案由 HA 按 device_class 写死，中文只能是
「已触发 / 未触发」，跟车位没关系，看着别扭。

`sensor` 的状态值是自定义文本，可以直接写「有车 / 没车」，
而"没数据"和"服务失联"这两种情况由 HA 原生机制表达：
    unknown      —— 还没采过样
    unavailable  —— 超过 max(心跳×3, 15分钟) 没成功采样

所以一个实体就覆盖了全部状态，不需要第二个实体。
"""

from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_NAME, DEFAULT_NAME, DOMAIN
from .coordinator import ParkingCoordinator

_LOGGER = logging.getLogger(__name__)

# 状态文字不再写死：每个实例可以在配置页自定义。
#   车位检测 → 有车 / 没车
#   车库北门 → 开门 / 关门
# 默认值在 const.py 里（DEFAULT_STATE_ON / DEFAULT_STATE_OFF）。


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ParkingCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ParkingStatusSensor(coordinator, entry)])


class ParkingStatusSensor(SensorEntity):
    """车位状态：有车 / 没车（无数据时由 HA 显示未知或不可用）。"""

    _attr_has_entity_name = True
    _attr_icon = "mdi:car"

    def __init__(self, coordinator: ParkingCoordinator, entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._entry = entry

        # unique_id 必须稳定，否则重启或改版后实体会变成新实体
        self._attr_unique_id = f"{entry.entry_id}_status"

        # 用设备名作为实体名，所以界面上直接显示「车位检测」
        self._attr_name = None

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.data.get(CONF_NAME, DEFAULT_NAME),
            manufacturer="自定义集成",
            model="车位检测",
        )

    async def async_added_to_hass(self) -> None:
        """注册刷新回调：协调器每采完一次就通知界面更新。"""
        self.async_on_remove(
            self._coordinator.async_add_listener(self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """
        是否可用。

        太久没成功采样（默认 30 分钟）就变成「不可用」，
        这样「车一直停着」和「服务挂了」就能区分开。
        """
        return self._coordinator.available

    @property
    def native_value(self) -> str | None:
        """
        状态值。

        返回 None 时 HA 显示「未知」——表示还没采到过有效结果。
        """
        if self._coordinator.occupied is None:
            return None
        # True = 命中第二张底图（车位有车 / 门是开着的）
        # False = 命中第一张底图（车位没车 / 门是关着的）
        if self._coordinator.occupied:
            return self._coordinator.state_on_label
        return self._coordinator.state_off_label

    @property
    def extra_state_attributes(self) -> dict:
        """
        判定依据，调参和排错时看这里。

        两个 corr 的差距越大判定越可靠：
            差距 > 0.3   → 很稳
            差距 < 0.05  → 画面可能有问题（模糊、被遮挡、底图采错）
        """
        c = self._coordinator
        return {
            "corr_occupied": c.corr_occupied,
            "corr_empty": c.corr_empty,
            "last_success": (
                c.last_success.isoformat() if c.last_success else None
            ),
            "last_error": c.last_error,
            "camera": c.camera_entity,
            "trigger": c.trigger_entity or None,
            "has_empty_baseline": c.has_baseline("empty"),
            "has_occupied_baseline": c.has_baseline("occupied"),
            "state_on_label": c.state_on_label,
            "state_off_label": c.state_off_label,
            "heartbeat_seconds": c.heartbeat,
            "burst_seconds": c.burst_seconds,
            "stable_frames": c.stable_frames,
            "margin": c.margin,
        }
