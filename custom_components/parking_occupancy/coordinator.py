"""
核心引擎：抓图、判定、调度、底图管理。

这里不涉及任何 UI，只做三件事：
  1. 按时抓图（心跳 + 报警后的高频连抓）
  2. 把画面和两张底图比对，得出「有车 / 没车 / 分不清」
  3. 把结果暴露给实体，并维持"健康度"（多久没成功采样了）

图像处理只用 Pillow，不依赖 numpy —— HA 自带 Pillow，不用额外装包，
所以集成启动更快、更不容易因为依赖缺失而失败。
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import shutil
from datetime import datetime, timedelta, timezone
from typing import Optional

from homeassistant.components.camera import async_get_image
from homeassistant.core import HomeAssistant, callback

# HA 2025.x 起，文件选择器返回的是一个 UUID，文件本身由 file_upload 组件
# 放在临时目录里。必须用它提供的上下文管理器才能拿到真实路径。
# 老版本没有这个模块，所以做一层兜底。
try:
    from homeassistant.components.file_upload import process_uploaded_file
except ImportError:  # pragma: no cover
    process_uploaded_file = None
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util
from PIL import Image

from .const import (
    BASELINE_EMPTY,
    BASELINE_OCCUPIED,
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
    CONF_STABLE_FRAMES,
    CONF_STABLE_SECONDS,
    CONF_STATE_OFF,
    CONF_STATE_ON,
    CONF_TRIGGER,
    DATA_SUBDIR,
    DEBUG_LAST,
    DEFAULT_BURST_INTERVAL,
    DEFAULT_BURST_SECONDS,
    DEFAULT_CROP_BOTTOM,
    DEFAULT_CROP_LEFT,
    DEFAULT_CROP_RIGHT,
    DEFAULT_CROP_TOP,
    DEFAULT_HEARTBEAT,
    DEFAULT_MARGIN,
    DEFAULT_MIN_CORR,
    DEFAULT_STABLE_FRAMES,
    DEFAULT_STABLE_SECONDS,
    DEFAULT_STATE_OFF,
    DEFAULT_STATE_ON,
    EVENT_STATE_CHANGED,
    FEATURE_SIZE,
    UNAVAILABLE_FACTOR,
    UNAVAILABLE_MIN_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


# ----------------------------------------------------------------------------
# 图像处理
# ----------------------------------------------------------------------------

def to_feature(jpeg: bytes, crop: tuple[float, float, float, float]) -> list[float]:
    """
    把一张 JPEG 变成比对用的特征向量。

    四步，每步都有理由：

    1. 裁剪：只保留车位区域。背景里通道上的车、灯光反射都会干扰判定。
    2. 转灰度：车库灯光有冷暖变化，但对"那里有没有一台车"毫无帮助。
    3. 缩小到 FEATURE_SIZE：快，而且平均掉地面反光的细节抖动。
    4. 逐图标准化（减均值、除标准差）：抵消整体明暗变化，
       比如车库灯开关、摄像头红外灯启停。这一步不做的话，
       同一画面在开灯/关灯时会判成两个状态。

    返回一维浮点列表，已标准化。
    """
    img = Image.open(io.BytesIO(jpeg)).convert("L")
    w, h = img.size
    box = (
        int(w * crop[0]),
        int(h * crop[1]),
        int(w * crop[2]),
        int(h * crop[3]),
    )
    img = img.crop(box).resize(FEATURE_SIZE, Image.BILINEAR)

    values = list(img.getdata())

    # 标准化：减均值、除标准差
    n = len(values)
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n
    std = math.sqrt(variance) if variance > 0 else 0.0
    if std > 1e-6:
        return [(v - mean) / std for v in values]
    return [0.0] * n


def correlation(a: list[float], b: list[float]) -> float:
    """
    两个已标准化向量的相关系数，-1 ~ 1，越接近 1 越像。

    为什么不用"逐像素差值"：差值对曝光和光照极敏感，
    同一个车位白天/夜里能差出几十个数；相关系数只看结构形状，稳得多。
    """
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return dot / (na * nb)


def classify(
    feature: list[float],
    empty: Optional[list[float]],
    occupied: Optional[list[float]],
    margin: float,
    min_corr: float = DEFAULT_MIN_CORR,
) -> tuple[Optional[bool], float, float]:
    """
    判定画面更像哪张底图。

    返回 (结论, 有车得分, 空位得分)：
        结论 True  = 有车
        结论 False = 没车
        结论 None  = 分不清（两张得分太接近）

    为什么"分不清"要单独返回：
    倒车过程中画面是连续的中间态，两张底图都不像。
    这时硬判一个值会导致状态疯狂跳变，宁可保持不动。
    """
    corr_empty = correlation(feature, empty) if empty else -1.0
    corr_occupied = correlation(feature, occupied) if occupied else -1.0

    if empty and occupied:
        # 两张底图都不像时（比如有人经过把门口灯照亮、大雾、镜头切红外），
        # 即使两个分数的差值够了，也不能硬判一个有结论——否则会误报开门。
        if max(corr_occupied, corr_empty) < min_corr:
            return None, corr_occupied, corr_empty
        if corr_occupied - corr_empty > margin:
            return True, corr_occupied, corr_empty
        if corr_empty - corr_occupied > margin:
            return False, corr_occupied, corr_empty
        return None, corr_occupied, corr_empty

    # 只有一张底图时退化成阈值判断（精度差，仅应急）
    if occupied:
        return (corr_occupied >= 0.75), corr_occupied, corr_empty
    if empty:
        return (corr_empty < 0.75), corr_occupied, corr_empty

    return None, corr_occupied, corr_empty


# ----------------------------------------------------------------------------
# 协调器
# ----------------------------------------------------------------------------

class ParkingCoordinator:
    """
    管理一次配置条目（一个车位）的全部运行时状态。

    生命周期：
        async_setup()    → 建目录、读底图、挂定时器和事件监听
        async_sample()   → 抓一张、判一次、必要时更新状态
        async_shutdown() → 摘掉所有监听
    """

    def __init__(self, hass: HomeAssistant, entry) -> None:
        self.hass = hass
        self.entry = entry

        # ---- 基础配置 ----
        self.camera_entity: str = entry.data[CONF_CAMERA]
        # 触发实体不在这里存，用下面的 trigger_entity 属性现取（选项优先），
        # 这样在配置页改了之后重载即刻生效。

        # ---- 运行时状态 ----
        self.occupied: Optional[bool] = None      # 当前认定：True 有车 / False 没车 / None 未知
        self.corr_occupied: float = 0.0
        self.corr_empty: float = 0.0
        self.last_success: Optional[datetime] = None   # 最后一次成功抓图时间
        self.last_error: Optional[str] = None

        # 防抖：连续 N 帧同一结论才真正改状态
        self._candidates: list[bool] = []
        # 当前候选结论是从什么时候开始的（用于「持续时长」防抖）
        self._candidate_since: Optional[datetime] = None

        # 高频连抓的截止时间与任务句柄
        self._burst_until: Optional[datetime] = None
        self._burst_task: Optional[asyncio.Task] = None

        # 各类监听的回调句柄，关闭时要摘掉
        self._unsubs: list = []

        # 底图特征缓存（读一次就够，改底图时会清空）
        self._empty_feature: Optional[list[float]] = None
        self._occupied_feature: Optional[list[float]] = None

        # 状态变化的订阅者（实体注册进来，用来刷新 UI）
        self._listeners: list = []

    # ------------------------------------------------------------------
    # 配置读取：优先 options（用户可改），没有就用默认值
    # ------------------------------------------------------------------

    def _opt(self, key: str, default):
        return self.entry.options.get(key, default)

    @property
    def trigger_entity(self) -> str:
        """
        报警触发实体（监听它变成 on 就进入高频采样）。

        取值优先级：
            ① 选项里设的（用户可以在配置页改）
            ② 首次添加时自动探测的结果（存在 data 里）
            ③ 空字符串 —— 只靠心跳采样，功能仍然可用
        """
        return self.entry.options.get(
            CONF_TRIGGER, self.entry.data.get(CONF_TRIGGER, "")
        ) or ""

    @property
    def heartbeat(self) -> int:
        return int(self._opt(CONF_HEARTBEAT, DEFAULT_HEARTBEAT))

    @property
    def burst_seconds(self) -> int:
        return int(self._opt(CONF_BURST_SECONDS, DEFAULT_BURST_SECONDS))

    @property
    def burst_interval(self) -> float:
        return float(self._opt(CONF_BURST_INTERVAL, DEFAULT_BURST_INTERVAL))

    @property
    def stable_frames(self) -> int:
        return int(self._opt(CONF_STABLE_FRAMES, DEFAULT_STABLE_FRAMES))

    @property
    def stable_seconds(self) -> float:
        """结论要持续多少秒才改状态（防瞬时亮光/车灯误判）。"""
        return float(self._opt(CONF_STABLE_SECONDS, DEFAULT_STABLE_SECONDS))

    @property
    def margin(self) -> float:
        return float(self._opt(CONF_MARGIN, DEFAULT_MARGIN))

    @property
    def min_corr(self) -> float:
        """最高相关性低于此值就判分不清，保持原状态（防灯光/人影误报）。"""
        return float(self._opt(CONF_MIN_CORR, DEFAULT_MIN_CORR))

    @property
    def state_on_label(self) -> str:
        """命中第二张底图时显示的文字（车位=有车，门=开门）。"""
        return self._opt(CONF_STATE_ON, DEFAULT_STATE_ON)

    @property
    def state_off_label(self) -> str:
        """命中第一张底图时显示的文字（车位=没车，门=关门）。"""
        return self._opt(CONF_STATE_OFF, DEFAULT_STATE_OFF)

    @property
    def crop(self) -> tuple[float, float, float, float]:
        return (
            float(self._opt(CONF_CROP_LEFT, DEFAULT_CROP_LEFT)),
            float(self._opt(CONF_CROP_TOP, DEFAULT_CROP_TOP)),
            float(self._opt(CONF_CROP_RIGHT, DEFAULT_CROP_RIGHT)),
            float(self._opt(CONF_CROP_BOTTOM, DEFAULT_CROP_BOTTOM)),
        )

    # ------------------------------------------------------------------
    # 文件路径
    # ------------------------------------------------------------------

    @property
    def data_dir(self) -> str:
        """
        本实例的底图目录。

        每个配置条目一个子目录（用 entry_id，纯 ASCII、稳定不变），
        这样一个摄像头可以添加多次（车位、北门……），底图互不覆盖。
        """
        return os.path.join(self.hass.config.path(DATA_SUBDIR), self.entry.entry_id)

    def _migrate_legacy_baselines(self) -> None:
        """
        把旧版本放在根目录的底图搬进本实例的子目录。

        v1.1 及以前只有一个实例，底图在 config/parking_occupancy/ 下；
        v1.2 起按实例分目录。第一次启动时把老文件挪进来，用户不用重采。
        只在子目录里还没有底图、且根目录存在老文件时才搬。
        """
        root = self.hass.config.path(DATA_SUBDIR)
        for kind, fname in (("empty", BASELINE_EMPTY), ("occupied", BASELINE_OCCUPIED)):
            legacy = os.path.join(root, fname)
            target = os.path.join(self.data_dir, fname)
            if os.path.exists(legacy) and not os.path.exists(target):
                try:
                    shutil.move(legacy, target)
                    _LOGGER.info("已把旧底图搬入实例目录：%s", target)
                except Exception as err:
                    _LOGGER.warning("迁移旧底图失败 %s：%s", legacy, err)

    def baseline_path(self, kind: str) -> str:
        name = BASELINE_EMPTY if kind == "empty" else BASELINE_OCCUPIED
        return os.path.join(self.data_dir, name)

    def has_baseline(self, kind: str) -> bool:
        return os.path.exists(self.baseline_path(kind))

    # ------------------------------------------------------------------
    # 可用性：摄像头失联、容器挂了、网络断了都会体现在这里
    # ------------------------------------------------------------------

    @property
    def available(self) -> bool:
        """
        实体是否可用。

        没采过样、或者太久没成功采样 → 不可用（界面上显示"不可用"）。
        这样"车一直停着"和"服务挂了"就能区分开：
            车一直停着 → 可用，状态不变
            服务挂了   → 不可用
        """
        if self.last_success is None:
            return False
        limit = max(self.heartbeat * UNAVAILABLE_FACTOR, UNAVAILABLE_MIN_SECONDS)
        age = (dt_util.utcnow() - self.last_success).total_seconds()
        return age <= limit

    # ------------------------------------------------------------------
    # 启动 / 关闭
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        """挂定时器、挂事件监听、加载底图。"""
        os.makedirs(self.data_dir, exist_ok=True)
        self._migrate_legacy_baselines()
        await self._load_baselines()

        # 心跳：不论有没有报警，都定期采一次，用来兜底和维持"可用"
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._handle_heartbeat,
                timedelta(seconds=self.heartbeat),
            )
        )

        # 报警监听：触发实体变成 on 时进入高频连抓
        if self.trigger_entity:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [self.trigger_entity], self._handle_trigger_event
                )
            )
        else:
            _LOGGER.warning("未设置触发实体，只能靠心跳采样")

        # 启动后立刻采一次，避免刚装好时实体一直不可用
        self.hass.async_create_task(self.async_sample())

    async def async_shutdown(self) -> None:
        """摘掉所有监听，取消进行中的连抓。"""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

        if self._burst_task and not self._burst_task.done():
            self._burst_task.cancel()
            self._burst_task = None

    # ------------------------------------------------------------------
    # 底图
    # ------------------------------------------------------------------

    async def _load_baselines(self) -> None:
        """读两张底图并算好特征。读一次缓存起来，改底图时再调。"""
        self._empty_feature = await self._load_one("empty")
        self._occupied_feature = await self._load_one("occupied")

    async def _load_one(self, kind: str) -> Optional[list[float]]:
        path = self.baseline_path(kind)
        if not os.path.exists(path):
            _LOGGER.info("底图不存在：%s（可在集成选项里采集）", path)
            return None
        crop = self.crop

        def _read() -> list[float]:
            with open(path, "rb") as f:
                return to_feature(f.read(), crop)

        try:
            return await self.hass.async_add_executor_job(_read)
        except Exception as err:  # 底图损坏也要能启动
            _LOGGER.error("读取底图失败 %s：%s", path, err)
            return None

    async def async_capture_baseline(self, kind: str) -> str:
        """
        立刻抓一张存为底图。

        返回一句给用户看的结果说明（会显示在选项页里）。

        采集时只做基本校验，不裁剪 —— 存原图，
        这样以后调整裁剪区域不用重新采集。
        """
        if kind not in ("empty", "occupied"):
            return f"未知类型 {kind}"

        try:
            jpeg = await self._grab()
        except Exception as err:
            return f"抓图失败：{err}"

        # 校验：别把废图存成底图
        try:
            img = Image.open(io.BytesIO(jpeg))
            width, height = img.size
            gray = img.convert("L")
            extrema = gray.getextrema()  # (最暗, 最亮)
        except Exception as err:
            return f"图片无法解析：{err}"

        if jpeg and len(jpeg) < 2000:
            return f"抓到的图太小（{len(jpeg)} 字节），可能是空画面"
        if width < 640 or height < 480:
            return f"分辨率太低（{width}×{height}）"
        if extrema[0] == extrema[1]:
            return "画面全黑或全白，检查摄像头是否被遮挡"

        # 与另一张底图比一下，太像说明采错了位置
        other = "occupied" if kind == "empty" else "empty"
        other_path = self.baseline_path(other)
        corr_other = None
        if os.path.exists(other_path):
            def _cmp() -> float:
                with open(other_path, "rb") as f:
                    return correlation(to_feature(f.read(), self.crop),
                                       to_feature(jpeg, self.crop))
            corr_other = await self.hass.async_add_executor_job(_cmp)

        # 落盘
        path = self.baseline_path(kind)
        os.makedirs(self.data_dir, exist_ok=True)

        def _write() -> None:
            with open(path, "wb") as f:
                f.write(jpeg)

        await self.hass.async_add_executor_job(_write)

        # 重新加载特征
        await self._load_baselines()

        # 文案用实例自己的状态文字，车位就说「没车/有车」，门就说「关门/开门」
        label = self.state_off_label if kind == "empty" else self.state_on_label
        msg = f"已保存「{label}」底图（{width}×{height}）"
        if corr_other is not None:
            msg += f"，与另一张的相关系数 {corr_other:.3f}"
            if corr_other > 0.9:
                msg += "（⚠️ 太相似，可能采错了位置或采重了）"
            elif corr_other < 0.2:
                msg += "（⚠️ 差别太大，检查是否拍到了完全不同的区域）"
            else:
                msg += "（正常范围 0.3~0.7）"
        return msg

    async def async_import_baseline(self, kind: str, src_path: str) -> str:
        """
        用上传的图片作为底图（而不是现场抓图）。

        为什么需要它：
            有些状态很难"正好碰上"——比如车库的门不是自己控制的，
            想等它开着的时候现场采集，可能等很久。
            手上有历史照片的话，直接上传更快。

        校验和现场采集一致：能解析、分辨率够、不是全黑全白。

        参数：
            kind      "empty"（底图①）或 "occupied"（底图②）
            src_path  HA 文件选择器给过来的绝对路径
        """
        if kind not in ("empty", "occupied"):
            return f"未知类型 {kind}"

        if not src_path:
            return "没有收到文件"

        # ---- 把文件选择器给的 UUID 换成真实文件内容 ----
        # 文件选择器的值是 UUID（不是路径）。真实文件由 file_upload 组件托管，
        # 用 process_uploaded_file 上下文管理器取，取完它就删掉临时目录。
        raw = None
        if process_uploaded_file is not None:
            def _read_uploaded() -> bytes:
                with process_uploaded_file(self.hass, src_path) as path:
                    return path.read_bytes()

            try:
                raw = await self.hass.async_add_executor_job(_read_uploaded)
            except Exception as err:
                # 不是 UUID 或者已经过期，退回"当成文件路径"的老办法试试
                _LOGGER.warning("按上传 ID 读取失败（%s），尝试当作路径处理", err)

        if raw is None:
            # 兼容：有些改版/旧版 HA 可能直接给路径
            candidates = []
            if os.path.isabs(src_path):
                candidates.append(src_path)
            else:
                candidates.append(self.hass.config.path(src_path))
                candidates.append(os.path.join(self.data_dir, src_path))
            resolved = next((c for c in candidates if os.path.exists(c)), None)
            if resolved is None:
                return f"找不到上传的文件：{src_path}（上传可能已过期，请重新选一次）"
            try:
                with open(resolved, "rb") as f:
                    raw = f.read()
            except OSError as err:
                return f"读取文件失败：{err}"

        # ---- 校验：读得出来、尺寸够、不是废图 ----
        try:
            img = Image.open(io.BytesIO(raw))
            width, height = img.size
            extrema = img.convert("L").getextrema()
        except Exception as err:
            return f"不是有效的图片：{err}"

        if width < 640 or height < 480:
            return f"分辨率太低（{width}×{height}），至少要 640×480"
        if extrema[0] == extrema[1]:
            return "图片全黑或全白，不能用"

        # ---- 与另一张底图比一下，太像说明选错了文件 ----
        other = "occupied" if kind == "empty" else "empty"
        other_path = self.baseline_path(other)
        corr_other = None
        if os.path.exists(other_path):
            def _cmp() -> float:
                with open(other_path, "rb") as f:
                    return correlation(to_feature(f.read(), self.crop),
                                       to_feature(raw, self.crop))
            corr_other = await self.hass.async_add_executor_job(_cmp)

        # ---- 落盘 ----
        os.makedirs(self.data_dir, exist_ok=True)
        dest = self.baseline_path(kind)

        def _write() -> None:
            with open(dest, "wb") as f:
                f.write(raw)

        await self.hass.async_add_executor_job(_write)
        await self._load_baselines()

        label = self.state_off_label if kind == "empty" else self.state_on_label
        msg = f"已用上传的图片设置「{label}」底图（{width}×{height}）"
        if corr_other is not None:
            msg += f"，与另一张相关系数 {corr_other:.3f}"
            if corr_other > 0.9:
                msg += "（⚠️ 太相似，可能选错文件了）"
        return msg

    async def async_clear_baselines(self) -> str:
        """删掉两张底图，回到未配置状态。"""
        removed = []
        for kind in ("empty", "occupied"):
            path = self.baseline_path(kind)
            if os.path.exists(path):
                os.remove(path)
                removed.append(path)
        self._empty_feature = None
        self._occupied_feature = None
        if not removed:
            return "没有底图可清除"
        return f"已清除 {len(removed)} 张底图"

    # ------------------------------------------------------------------
    # 抓图
    # ------------------------------------------------------------------

    async def _grab(self) -> bytes:
        """
        从 HA 的摄像头实体拿一张 JPEG。

        走 HA 内部接口，不需要令牌、不需要 HTTP 请求、
        也不用关心摄像头是 ONVIF 还是别的什么集成。
        """
        image = await async_get_image(self.hass, self.camera_entity)
        return image.content

    # ------------------------------------------------------------------
    # 采样
    # ------------------------------------------------------------------

    async def async_sample(self) -> None:
        """
        采一次样。这是整个程序的主循环体。

        任何失败都不往外抛 —— 一次抓不到只是这一轮没数据，
        下一轮还会来。抛出去会让 HA 记录一堆错误日志。
        """
        try:
            jpeg = await self._grab()
        except Exception as err:
            self.last_error = f"抓图失败：{err}"
            _LOGGER.warning("抓图失败：%s", err)
            self._notify()
            return

        self.last_success = dt_util.utcnow()
        self.last_error = None

        # 顺手存一张最近画面，排查"为什么判错"时直接看它
        await self._save_debug(jpeg)

        if self._empty_feature is None and self._occupied_feature is None:
            _LOGGER.warning("两张底图都没有，无法判定")
            self._notify()
            return

        crop = self.crop
        feature = await self.hass.async_add_executor_job(to_feature, jpeg, crop)

        verdict, corr_occ, corr_empty = classify(
            feature, self._empty_feature, self._occupied_feature,
            self.margin, self.min_corr,
        )
        self.corr_occupied = round(corr_occ, 4)
        self.corr_empty = round(corr_empty, 4)

        _LOGGER.debug(
            "采样：有车=%.4f 空位=%.4f → %s",
            corr_occ, corr_empty,
            "有车" if verdict else ("没车" if verdict is False else "分不清"),
        )

        if verdict is None:
            # 中间态（比如倒车途中），清空候选，等下一帧
            self._candidates.clear()
            self._candidate_since = None
            self._notify()
            return

        # 防抖：连续 N 帧同一结论、并且**持续够久**才真正改状态。
        #
        # 为什么除了帧数还要看时间：高频连抓是 1 秒一帧，3 帧只有 3 秒。
        # 车灯扫过、对向车灯、镜头自动切红外都会让画面短暂像另一张底图，
        # 3 秒就被误判（2026-12-15 北门就被车灯误报了一次「开门」）。
        #
        # 例外：当前还没有任何状态时（刚装好、刚加集成），第一帧直接生效，
        # 否则要等 stable_frames × 心跳才看到第一个结果，体验很差。
        now = datetime.now(timezone.utc)
        if self._candidates and self._candidates[-1] == verdict:
            self._candidates.append(verdict)
        else:
            # 结论变了，重新计时
            self._candidates = [verdict]
            self._candidate_since = now

        # 高置信度立即纠正：结论和当前状态相反、且最高相关性 ≥ 0.90 时，
        # 不需要等 3 帧 / 45 秒，直接改状态。
        # 为什么需要：心跳间隔 600 秒，误判后要靠 3 次心跳（约 30 分钟）才能纠正，
        # 期间状态一直停在错误值上（2026-12-26 北门 10:39 误判开门后卡住）。
        # 0.90 的画面和底图高度一致，瞬时灯光/人影很难达到，误判不会因此回摆。
        confident = max(corr_occ, corr_empty) >= 0.90
        need = 1 if (self.occupied is None or confident) else self.stable_frames
        elapsed = (
            (now - self._candidate_since).total_seconds()
            if self._candidate_since is not None
            else 0.0
        )
        need_seconds = 0.0 if (self.occupied is None or confident) else self.stable_seconds

        if (
            len(self._candidates) >= need
            and elapsed >= need_seconds
            and verdict != self.occupied
        ):
            self._apply(verdict)

        self._notify()

    def _apply(self, value: bool) -> None:
        """状态真的变了才走到这里。"""
        _LOGGER.info(
            "%s：%s（有车 %.4f / 空位 %.4f）",
            "车位占用" if value else "车位空闲",
            "有车 → 有车" if value else "没车",
            self.corr_occupied,
            self.corr_empty,
        )
        self.occupied = value
        self._candidates.clear()
        self._candidate_since = None

        # 发个事件，方便做自动化或调试（也可以直接监听实体）
        self.hass.bus.async_fire(
            EVENT_STATE_CHANGED,
            {
                "entity_id": self.camera_entity,
                "occupied": value,
                "corr_occupied": self.corr_occupied,
                "corr_empty": self.corr_empty,
            },
        )

    async def _save_debug(self, jpeg: bytes) -> None:
        path = os.path.join(self.data_dir, DEBUG_LAST)

        def _write() -> None:
            with open(path, "wb") as f:
                f.write(jpeg)

        try:
            await self.hass.async_add_executor_job(_write)
        except Exception as err:
            _LOGGER.debug("保存调试图失败：%s", err)

    # ------------------------------------------------------------------
    # 事件处理
    # ------------------------------------------------------------------

    @callback
    def _handle_heartbeat(self, _now) -> None:
        """定时器回调：平时的心跳采样。连抓期间跳过，别抢。"""
        if self._burst_until and dt_util.utcnow() < self._burst_until:
            return
        self.hass.async_create_task(self.async_sample())

    @callback
    def _handle_trigger_event(self, event) -> None:
        """
        触发实体变化：只有变成 on 才算"有事发生"。

        注意：摄像头的越界/区域入侵类实体，表示的是"检测到动静"，
        进出都会触发，不区分方向 —— 所以这里只负责"该多看几眼了"，
        真正的判定交给图像比对。
        """
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state != "on":
            return
        self.trigger_burst()

    @callback
    def trigger_burst(self) -> None:
        """
        进入高频连抓。

        车倒进车位通常要几十秒，这段时间要密集采样才能捕捉到
        "车停稳"的那一刻。已经在连抓中就顺延，避免刚结束又触发。
        """
        now = dt_util.utcnow()
        if self._burst_until and now < self._burst_until:
            self._burst_until = max(
                self._burst_until, now + timedelta(seconds=10)
            )
            _LOGGER.debug("连抓中，顺延 10 秒")
            return

        self._burst_until = now + timedelta(seconds=self.burst_seconds)
        _LOGGER.info(
            "检测到动静 → 进入高频采样 %s 秒（每 %.1f 秒一张）",
            self.burst_seconds,
            self.burst_interval,
        )

        if self._burst_task is None or self._burst_task.done():
            self._burst_task = self.hass.async_create_task(self._burst_loop())

    async def _burst_loop(self) -> None:
        """高频采样循环，直到 _burst_until 到点。"""
        try:
            while True:
                now = dt_util.utcnow()
                if not self._burst_until or now >= self._burst_until:
                    break
                await self.async_sample()
                await asyncio.sleep(self.burst_interval)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.exception("高频采样出错：%s", err)
        finally:
            self._burst_until = None

    # ------------------------------------------------------------------
    # 订阅（实体刷新 UI 用）
    # ------------------------------------------------------------------

    @callback
    def async_add_listener(self, update_callback) -> callable:
        """实体注册刷新回调，返回取消函数。"""
        self._listeners.append(update_callback)

        @callback
        def _remove() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return _remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()
