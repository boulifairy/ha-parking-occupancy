"""
真正的占用传感器（binary_sensor）。

和之前那套「用 input_boolean 冒充传感器」相比，差别在于：
  - 只读：界面上点不了，不会被人误触
  - 有 device_class：显示「检测到 / 未检测到」，语义正确
  - 有 availability：服务挂了会显示「不可用」，不会拿旧值骗人
  - 有设备归属：挂在「车位检测」设备下面，和其他实体成组
"""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_CAMERA, CONF_NAME, DEFAULT_NAME, DOMAIN
from .coordinator import ParkingCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: ParkingCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ParkingOccupancySensor(coordinator, entry)])


class ParkingOccupancySensor(BinarySensorEntity):
    """车位占用传感器：on=有车，off=没车。"""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, coordinator: ParkingCoordinator, entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._entry = entry

        # unique_id 必须稳定，否则重启后实体身份会变
        self._attr_unique_id = f"{entry.entry_id}_occupancy"

        # 实体名。用了 has_entity_name，所以界面上显示为「设备名 实体名」的形式，
        # 这里留 None 表示"就用设备名"，显示成「车位检测」。
        self._attr_name = None

        # 让所有实体归到同一个设备卡片下
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.data.get(CONF_NAME, DEFAULT_NAME),
            manufacturer="自定义集成",
            model="车位检测服务",
            configuration_url=None,
        )

    async def async_added_to_hass(self) -> None:
        """实体加入 HA 时注册刷新回调。"""
        self.async_on_remove(
            self._coordinator.async_add_listener(self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        """协调器采完一次样就刷新界面。"""
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """
        是否可用。

        太久没成功采样（默认 30 分钟）就变不可用。
        这样能区分：
            车一直停着   → 可用，状态不变
            服务/摄像头挂了 → 不可用
        """
        return self._coordinator.available

    @property
    def is_on(self) -> bool | None:
        """True=有车，False=没车，None=还没采过样。"""
        return self._coordinator.occupied

    @property
    def extra_state_attributes(self) -> dict:
        """
        把判定依据暴露出来，方便调参和排查。

        盯着这两个数字就能判断阈值该往哪调：
          两者差距大（>0.3）→ 判定很可靠
          两者差距小（<0.1）→ 画面可能模糊、被遮挡，或底图不准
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
            "heartbeat_seconds": c.heartbeat,
            "burst_seconds": c.burst_seconds,
        }
