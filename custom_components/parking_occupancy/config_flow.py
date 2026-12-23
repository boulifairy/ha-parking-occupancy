"""
配置流程（首次添加）和选项流程（之后调整）。

设计原则：**注册时尽量少问，日常操作尽量藏起来。**

注册（只问一件事）
    摄像头。名称可选，触发实体自动从摄像头的同设备实体里找
    （越界侦测 > 区域入侵 > 移动侦测）。

选项页（真正的操作入口）
    采样参数 / 裁剪区域 / 报警触发实体 / 采集空位底图 / 采集有车底图 /
    立即采样 / 清空底图

采集底图会覆盖旧底图，属于破坏性操作，所以：
    - 不放在设备卡片上（避免手滑）
    - 进配置页后还要再勾一次确认
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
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
    CONF_MIN_CORR,
    CONF_NAME,
    CONF_STABLE_FRAMES,
    CONF_STABLE_SECONDS,
    CONF_STATE_OFF,
    CONF_STATE_ON,
    CONF_TRIGGER,
    DEFAULT_BURST_INTERVAL,
    DEFAULT_BURST_SECONDS,
    DEFAULT_CROP_BOTTOM,
    DEFAULT_CROP_LEFT,
    DEFAULT_CROP_RIGHT,
    DEFAULT_CROP_TOP,
    DEFAULT_HEARTBEAT,
    DEFAULT_MARGIN,
    DEFAULT_MIN_CORR,
    DEFAULT_NAME,
    DEFAULT_STABLE_FRAMES,
    DEFAULT_STABLE_SECONDS,
    DEFAULT_STATE_OFF,
    DEFAULT_STATE_ON,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# 自动探测触发实体时，按这个顺序打分（分高的优先）
_TRIGGER_KEYWORDS = (
    ("line", 3),        # 越界侦测：车进出穿过画线，最灵敏也最贴切
    ("intrusion", 2),   # 区域入侵
    ("motion", 1),      # 移动侦测
)


def _num(minimum: float, maximum: float, step: float) -> selector.NumberSelector:
    """数字输入框简写。BOX 模式 = 直接填数字，不用拖滑块。"""
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _detect_trigger(hass, camera_entity: str) -> str:
    """
    从摄像头的同一个设备下面找最合适的报警实体。

    为什么这样找：ONVIF 接入的摄像头，越界/入侵/移动侦测都是同一台设备
    下的实体。按关键词打分挑一个，用户就不用自己去翻了。

    找不到就返回空字符串（只靠心跳采样，功能仍然可用）。
    """
    ent_reg = er.async_get(hass)
    cam_entry = ent_reg.async_get(camera_entity)
    if cam_entry is None or cam_entry.device_id is None:
        return ""

    candidates = [
        e.entity_id
        for e in er.async_entries_for_device(ent_reg, cam_entry.device_id)
        if e.domain == "binary_sensor" and not e.disabled_by
    ]
    if not candidates:
        return ""

    def score(entity_id: str) -> int:
        eid = entity_id.lower()
        return sum(points for kw, points in _TRIGGER_KEYWORDS if kw in eid)

    candidates.sort(key=score, reverse=True)
    return candidates[0] if score(candidates[0]) > 0 else ""


class ParkingOccupancyConfigFlow(ConfigFlow, domain=DOMAIN):
    """首次添加：只问摄像头。"""

    VERSION = 4

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            camera = user_input[CONF_CAMERA]
            name = user_input.get(CONF_NAME, DEFAULT_NAME)

            # 注意：unique_id 里带上了名称，而不是只用摄像头。
            # 因为同一个摄像头可能要检测多个区域（车位、北门……），
            # 只按摄像头去重会导致第二个加不进来。
            await self.async_set_unique_id(f"{camera}#{name}")
            self._abort_if_unique_id_configured()

            trigger = _detect_trigger(self.hass, camera)
            _LOGGER.info("自动探测到触发实体：%s", trigger or "（无）")

            return self.async_create_entry(
                title=user_input.get(CONF_NAME, DEFAULT_NAME),
                data={
                    CONF_NAME: user_input.get(CONF_NAME, DEFAULT_NAME),
                    CONF_CAMERA: camera,
                    # 探测结果先存进 data；之后可以在选项里改（选项优先）
                    CONF_TRIGGER: trigger,
                },
                options={
                    CONF_STATE_ON: user_input.get(CONF_STATE_ON, DEFAULT_STATE_ON),
                    CONF_STATE_OFF: user_input.get(CONF_STATE_OFF, DEFAULT_STATE_OFF),
                    CONF_HEARTBEAT: DEFAULT_HEARTBEAT,
                    CONF_BURST_SECONDS: DEFAULT_BURST_SECONDS,
                    CONF_BURST_INTERVAL: DEFAULT_BURST_INTERVAL,
                    CONF_STABLE_FRAMES: DEFAULT_STABLE_FRAMES,
                    CONF_STABLE_SECONDS: DEFAULT_STABLE_SECONDS,
                    CONF_MARGIN: DEFAULT_MARGIN,
                    CONF_MIN_CORR: DEFAULT_MIN_CORR,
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
                    vol.Optional(CONF_STATE_ON, default=DEFAULT_STATE_ON): selector.TextSelector(),
                    vol.Optional(CONF_STATE_OFF, default=DEFAULT_STATE_OFF): selector.TextSelector(),
                }
            ),
        )

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> "ParkingOccupancyOptionsFlow":
        return ParkingOccupancyOptionsFlow()


class ParkingOccupancyOptionsFlow(OptionsFlowWithReload):
    """
    选项流程：一个菜单，七件事。

    用 OptionsFlowWithReload：保存后 HA 自动重载集成，
    新参数立刻生效，不用重启 HA。
    """

    # ---------------- 菜单 ----------------

    async def async_step_init(self, user_input=None):
        """
        选项菜单。

        菜单文字是**按实例动态拼的**：
            车位检测 → 采集「没车」底图 / 采集「有车」底图
            车库北门 → 采集「关门」底图 / 采集「开门」底图

        因为 HA 的静态翻译里没法塞"每个实例不同的变量"，
        所以这里直接把菜单写成 {step_id: 显示文字} 的字典。
        """
        on_label, off_label = self._labels()
        zh = (self.hass.config.language or "en").lower().startswith("zh")

        if zh:
            menu = {
                "params": "采样参数",
                "labels": "状态文字",
                "crop": "裁剪区域",
                "trigger": "报警触发实体",
                "capture_empty": f"采集「{off_label}」底图",
                "capture_occupied": f"采集「{on_label}」底图",
                "upload_empty": f"上传「{off_label}」底图",
                "upload_occupied": f"上传「{on_label}」底图",
                "sample_now": "立即采样一次",
                "clear": "清空底图",
            }
        else:
            menu = {
                "params": "Sampling parameters",
                "labels": "State labels",
                "crop": "Crop region",
                "trigger": "Alarm trigger entity",
                "capture_empty": f"Capture '{off_label}' baseline",
                "capture_occupied": f"Capture '{on_label}' baseline",
                "upload_empty": f"Upload '{off_label}' baseline",
                "upload_occupied": f"Upload '{on_label}' baseline",
                "sample_now": "Sample once now",
                "clear": "Clear baselines",
            }

        return self.async_show_menu(step_id="init", menu_options=menu)

    def _labels(self) -> tuple[str, str]:
        """取本实例的两个状态文字。"""
        opts = self.config_entry.options
        return (
            opts.get(CONF_STATE_ON, DEFAULT_STATE_ON),
            opts.get(CONF_STATE_OFF, DEFAULT_STATE_OFF),
        )

    # ---------------- 采样参数 ----------------

    async def async_step_params(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})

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
                        CONF_STABLE_SECONDS,
                        default=opts.get(
                            CONF_STABLE_SECONDS, DEFAULT_STABLE_SECONDS
                        ),
                    ): _num(0, 600, 5),
                    vol.Required(
                        CONF_MARGIN,
                        default=opts.get(CONF_MARGIN, DEFAULT_MARGIN),
                    ): _num(0.0, 0.5, 0.01),
                    vol.Required(
                        CONF_MIN_CORR,
                        default=opts.get(CONF_MIN_CORR, DEFAULT_MIN_CORR),
                    ): _num(0.0, 1.0, 0.01),
                }
            ),
        )

    # ---------------- 状态文字 ----------------

    async def async_step_labels(self, user_input=None):
        """
        自定义传感器显示的文字。

        车位检测 → 有车 / 没车
        车库北门 → 开门 / 关门
        改完立即生效（重载会自动重建实体状态）。
        """
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})

        opts = self.config_entry.options
        return self.async_show_form(
            step_id="labels",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STATE_ON,
                        default=opts.get(CONF_STATE_ON, DEFAULT_STATE_ON),
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_STATE_OFF,
                        default=opts.get(CONF_STATE_OFF, DEFAULT_STATE_OFF),
                    ): selector.TextSelector(),
                }
            ),
        )

    # ---------------- 裁剪区域 ----------------

    async def async_step_crop(self, user_input=None):
        if user_input is not None:
            # 裁剪变了要重算底图特征，集成重载时会自动重新加载
            return self.async_create_entry(data={**self.config_entry.options, **user_input})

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

    # ---------------- 报警触发实体 ----------------

    async def async_step_trigger(self, user_input=None):
        if user_input is not None:
            # 允许清空（只靠心跳）
            value = user_input.get(CONF_TRIGGER) or ""
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_TRIGGER: value}
            )

        current = self.config_entry.options.get(
            CONF_TRIGGER, self.config_entry.data.get(CONF_TRIGGER, "")
        )
        schema = {}
        if current:
            schema[vol.Optional(CONF_TRIGGER, default=current)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor")
            )
        else:
            schema[vol.Optional(CONF_TRIGGER)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor")
            )

        return self.async_show_form(step_id="trigger", data_schema=vol.Schema(schema))

    # ---------------- 采集底图（带确认） ----------------

    async def async_step_capture_empty(self, user_input=None):
        return await self._async_capture_with_confirm("empty", user_input)

    async def async_step_capture_occupied(self, user_input=None):
        return await self._async_capture_with_confirm("occupied", user_input)

    async def _async_capture_with_confirm(self, kind: str, user_input):
        """
        采集底图要二次确认。

        因为采集会覆盖旧底图，误触代价不小，所以：
            进配置页 → 选菜单项 → 再勾一次确认 → 才真正执行
        """
        step_id = f"capture_{kind}"

        if user_input is not None:
            if not user_input.get("confirm"):
                # 没勾确认，直接回菜单，什么都不做
                return await self.async_step_init()

            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
            result = await coordinator.async_capture_baseline(kind)
            return self.async_show_form(
                step_id="result",
                data_schema=vol.Schema({}),
                description_placeholders={"result": result},
            )

        on_label, off_label = self._labels()
        label = off_label if kind == "empty" else on_label
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {vol.Required("confirm", default=False): selector.BooleanSelector()}
            ),
            description_placeholders={"label": label},
        )

    # ---------------- 上传底图 ----------------
    #
    # 和"现场采集"的区别：
    #   采集 = 现在抓一张，适合"此刻正好是想要的状态"
    #   上传 = 用手机/电脑里的图片，适合"想要的状态不常出现"（比如别人控制的卷帘门）
    #
    # 文件通过 HA 的文件选择器上传，落到 HA 的 config 目录，再复制进本实例的底图目录。

    async def async_step_upload_empty(self, user_input=None):
        return await self._async_upload("empty", user_input)

    async def async_step_upload_occupied(self, user_input=None):
        return await self._async_upload("occupied", user_input)

    async def _async_upload(self, kind: str, user_input):
        step_id = f"upload_{kind}"

        if user_input is not None:
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
            src = user_input.get("file", "")
            result = await coordinator.async_import_baseline(kind, src)
            return self.async_show_form(
                step_id="result",
                data_schema=vol.Schema({}),
                description_placeholders={"result": result},
            )

        label = (
            self.config_entry.options.get(CONF_STATE_OFF, DEFAULT_STATE_OFF)
            if kind == "empty"
            else self.config_entry.options.get(CONF_STATE_ON, DEFAULT_STATE_ON)
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required("file"): selector.FileSelector(
                        # accept 必须是逗号分隔的字符串（HA 的 FileSelectorConfig 就这么定义）
                        selector.FileSelectorConfig(
                            accept="image/jpeg,image/png,.jpg,.jpeg,.png"
                        )
                    ),
                }
            ),
            description_placeholders={"label": label},
        )

    # ---------------- 立即采样 ----------------

    async def async_step_sample_now(self, user_input=None):
        if user_input is not None:
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
            await coordinator.async_sample()
            c = coordinator
            if c.occupied is None:
                text = "采样完成：还分不清（去看实体属性里的 corr 数值）"
            else:
                # 用实例自己的状态文字，避免门也显示「有车」
                label = c.state_on_label if c.occupied else c.state_off_label
                text = (
                    f"采样完成：{label}"
                    f"（底图② {c.corr_occupied:.3f} / 底图① {c.corr_empty:.3f}）"
                )
            return self.async_show_form(
                step_id="result",
                data_schema=vol.Schema({}),
                description_placeholders={"result": text},
            )

        return self.async_show_form(
            step_id="sample_now",
            data_schema=vol.Schema({}),
        )

    # ---------------- 结果页 / 返回 ----------------

    async def async_step_result(self, user_input=None):
        """显示结果后点「完成」回菜单。"""
        return await self.async_step_init()

    # ---------------- 清空底图 ----------------

    async def async_step_clear(self, user_input=None):
        if user_input is not None:
            if not user_input.get("confirm"):
                return await self.async_step_init()
            coordinator = self.hass.data[DOMAIN][self.config_entry.entry_id]
            result = await coordinator.async_clear_baselines()
            return self.async_show_form(
                step_id="result",
                data_schema=vol.Schema({}),
                description_placeholders={"result": result},
            )

        return self.async_show_form(
            step_id="clear",
            data_schema=vol.Schema(
                {vol.Required("confirm", default=False): selector.BooleanSelector()}
            ),
        )
