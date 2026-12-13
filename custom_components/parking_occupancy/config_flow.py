"""
配置流程（首次添加）和选项流程（之后调整）。

首次添加只问三件事：叫什么名字、抓哪个摄像头、听谁报警。
其余参数都有合理默认值，之后在「选项」里随时改。

选项页是一个菜单，进去后分为：
    采样参数    —— 心跳间隔、连抓时长、连抓频率、防抖帧数、判定阈值
    裁剪区域    —— 四个比例
    采集空位底图
    采集有车底图
    清空底图
每个子项进来都带着当前值，改完保存立即生效（会自动重载集成）。
"""

from __future__ import annotations

import logging
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigEntry, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_BURST_INTERVAL,
    CONF_BURST_SECONDS,
    CONF_CAMERA,
    CONF_CROP_BOTTOM,
    CONF_CROP_LEFT,
    CONF_CROP_RIGHT,
    CONF_CROP_TOP,
    CONF_HEARTBEAT,
    CONF_MARGIN,
    CONF_NAME,
    CONF_STABLE_FRAMES,
    CONF_TRIGGER,
    DEFAULT_BURST_INTERVAL,
    DEFAULT_BURST_SECONDS,
    DEFAULT_CROP_BOTTOM,
    DEFAULT_CROP_LEFT,
    DEFAULT_CROP_RIGHT,
    DEFAULT_CROP_TOP,
    DEFAULT_HEARTBEAT,
    DEFAULT_MARGIN,
    DEFAULT_NAME,
    DEFAULT_STABLE_FRAMES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _num(minimum: float, maximum: float, step: float) -> selector.NumberSelector:
    """数字输入框的简写。BOX 模式表示直接填数字，不给滑块。"""
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


class ParkingOccupancyConfigFlow(ConfigFlow, domain=DOMAIN):
    """首次添加时的向导。"""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            # 防止同一个摄像头重复添加
            await self.async_set_unique_id(user_input[CONF_CAMERA])
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title=user_input.get(CONF_NAME, DEFAULT_NAME),
                data={
                    CONF_NAME: user_input.get(CONF_NAME, DEFAULT_NAME),
                    CONF_CAMERA: user_input[CONF_CAMERA],
                    CONF_TRIGGER: user_input.get(CONF_TRIGGER, ""),
                },
                # 首次添加时把默认参数写进 options，
                # 这样后面在选项页里看到的就是实际生效的值
                options={
                    CONF_HEARTBEAT: DEFAULT_HEARTBEAT,
                    CONF_BURST_SECONDS: DEFAULT_BURST_SECONDS,
                    CONF_BURST_INTERVAL: DEFAULT_BURST_INTERVAL,
                    CONF_STABLE_FRAMES: DEFAULT_STABLE_FRAMES,
                    CONF_MARGIN: DEFAULT_MARGIN,
                    CONF_CROP_LEFT: DEFAULT_CROP_LEFT,
                    CONF_CROP_TOP: DEFAULT_CROP_TOP,
                    CONF_CROP_RIGHT: DEFAULT_CROP_RIGHT,
                    CONF_CROP_BOTTOM: DEFAULT_CROP_BOTTOM,
                },
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_NAME, default=DEFAULT_NAME): selector.TextSelector(),
                    vol.Required(CONF_CAMERA): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="camera")
                    ),
                    vol.Optional(CONF_TRIGGER): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="binary_sensor")
                    ),
                }
            ),
        )

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> "ParkingOccupancyOptionsFlow":
        return ParkingOccupancyOptionsFlow()


class ParkingOccupancyOptionsFlow(OptionsFlowWithReload):
    """
    选项流程：一个菜单，五件事。

    用 OptionsFlowWithReload，保存后 HA 会自动重载集成，
    新参数（尤其是心跳间隔）立刻生效，不用重启 HA。
    """

    # ---- 菜单 ----

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "params",
                "crop",
                "capture_empty",
                "capture_occupied",
                "clear",
            ],
        )

    # ---- 采样参数 ----

    async def async_step_params(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        return self.async_show_form(
            step_id="params",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HEARTBEAT,
                        default=opts.get(CONF_HEARTBEAT, DEFAULT_HEARTBEAT),
                    ): _num(30, 86400, 10),
                    vol.Required(
                        CONF_BURST_SECONDS,
                        default=opts.get(CONF_BURST_SECONDS, DEFAULT_BURST_SECONDS),
                    ): _num(10, 1800, 5),
                    vol.Required(
                        CONF_BURST_INTERVAL,
                        default=opts.get(CONF_BURST_INTERVAL, DEFAULT_BURST_INTERVAL),
                    ): _num(0.5, 60, 0.5),
                    vol.Required(
                        CONF_STABLE_FRAMES,
                        default=opts.get(CONF_STABLE_FRAMES, DEFAULT_STABLE_FRAMES),
                    ): _num(1, 20, 1),
                    vol.Required(
                        CONF_MARGIN,
                        default=opts.get(CONF_MARGIN, DEFAULT_MARGIN),
                    ): _num(0.0, 0.5, 0.01),
                }
            ),
        )

    # ---- 裁剪区域 ----

    async def async_step_crop(self, user_input=None):
        if user_input is not None:
            # 裁剪变了，底图特征要重算，这里直接触发一次采样即可
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        return self.async_show_form(
            step_id="crop",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CROP_LEFT, default=opts.get(CONF_CROP_LEFT, DEFAULT_CROP_LEFT)
                    ): _num(0.0, 1.0, 0.01),
                    vol.Required(
                        CONF_CROP_TOP, default=opts.get(CONF_CROP_TOP, DEFAULT_CROP_TOP)
                    ): _num(0.0, 1.0, 0.01),
                    vol.Required(
                        CONF_CROP_RIGHT, default=opts.get(CONF_CROP_RIGHT, DEFAULT_CROP_RIGHT)
                    ): _num(0.0, 1.0, 0.01),
                    vol.Required(
                        CONF_CROP_BOTTOM, default=opts.get(CONF_CROP_BOTTOM, DEFAULT_CROP_BOTTOM)
                    ): _num(0.0, 1.0, 0.01),
                }
            ),
        )

    # ---- 采集底图 ----

    async def async_step_capture_empty(self, user_input=None):
        return await self._async_capture("empty")

    async def async_step_capture_occupied(self, user_input=None):
        return await self._async_capture("occupied")

    async def _async_capture(self, kind: str):
        """
        采集并展示结果。

        注意：这里**不保存 options**，所以不会触发集成重载，
        采完底图后原样回到菜单即可。
        """
        coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
        result = await coordinator.async_capture_baseline(kind)
        return self.async_show_form(
            step_id="capture_done",
            data_schema=vol.Schema({}),
            description_placeholders={"result": result},
        )

    async def async_step_capture_done(self, user_input=None):
        """点「完成」回到菜单。"""
        return await self.async_step_init()

    # ---- 清空底图 ----

    async def async_step_clear(self, user_input=None):
        if user_input is not None:
            if not user_input.get("confirm"):
                # 没勾确认，直接回菜单
                return await self.async_step_init()

            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
            result = await coordinator.async_clear_baselines()
            return self.async_show_form(
                step_id="capture_done",
                data_schema=vol.Schema({}),
                description_placeholders={"result": result},
            )

        return self.async_show_form(
            step_id="clear",
            data_schema=vol.Schema(
                {
                    vol.Required("confirm", default=False): selector.BooleanSelector(),
                }
            ),
        )
