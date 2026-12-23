"""
常量定义。

把所有"魔法数字"和键名集中在这里，改的时候只改这一处。
"""

# 集成域名，必须和文件夹名、manifest.json 里的 domain 完全一致
DOMAIN = "parking_occupancy"

# 底图存放的根目录（相对 HA 的 config 目录）
#   实际每个实例用自己的子目录：<根>/<entry_id>/
#   这样一个摄像头可以加多次（车位、北门……），底图互不干扰。
#   例：/config/parking_occupancy/01M9RDWQ0Y3B4GTJZSR3XJ83KF/empty.jpg
DATA_SUBDIR = "parking_occupancy"

# ---------------- 配置项键名 ----------------
# 这三项在「首次添加」时确定，之后要改只能删了重加（或以后做 reconfigure）
CONF_CAMERA = "camera_entity"          # 抓哪个摄像头的快照
CONF_TRIGGER = "trigger_entity"        # 监听哪个实体作为"可能变化了"的信号
CONF_NAME = "name"                     # 设备/实体显示名

# 状态文字。车位用「有车/没车」，门用「开门/关门」——同一个集成干两件事。
CONF_STATE_ON = "state_on_label"       # 命中第二张底图时显示的文字
CONF_STATE_OFF = "state_off_label"     # 命中第一张底图时显示的文字

# 以下这些在「选项」里随时可改
CONF_HEARTBEAT = "heartbeat_seconds"   # 平时多久采一次
CONF_BURST_SECONDS = "burst_seconds"   # 报警后连抓多久
CONF_BURST_INTERVAL = "burst_interval"  # 连抓间隔（秒）
CONF_STABLE_FRAMES = "stable_frames"    # 连续几帧一致才改状态

# 除了连续帧数，还要求结论**持续多少秒**才改状态。
# 为什么需要：高频连抓是 1 秒一帧，3 帧只有 3 秒——车灯扫过、
# 镜头自动切红外都会让画面短暂像另一张底图，就误判了。
CONF_STABLE_SECONDS = "stable_seconds"
CONF_MARGIN = "margin"                 # 两张底图得分差多少算"分不清"
CONF_MIN_CORR = "min_corr"             # 最高相关性低于此值也判"分不清"（防止两张底图都不像时强行二选一）

# 裁剪区域，四个都是画面比例 0~1
CONF_CROP_LEFT = "crop_left"
CONF_CROP_TOP = "crop_top"
CONF_CROP_RIGHT = "crop_right"
CONF_CROP_BOTTOM = "crop_bottom"

# ---------------- 默认值 ----------------
DEFAULT_NAME = "车位检测"
DEFAULT_STATE_ON = "有车"
DEFAULT_STATE_OFF = "没车"

DEFAULT_HEARTBEAT = 600        # 10 分钟
DEFAULT_BURST_SECONDS = 60     # 报警后连抓 1 分钟
DEFAULT_BURST_INTERVAL = 1     # 每秒 1 张
DEFAULT_STABLE_FRAMES = 3      # 连续 3 帧一致
DEFAULT_STABLE_SECONDS = 15    # 结论持续 15 秒以上才真的改状态
DEFAULT_MARGIN = 0.03          # 3% 差距
DEFAULT_MIN_CORR = 0.65         # 最高相关性至少 0.65 才敢下结论（灯光/人影误报保护）

# 裁剪默认值：实测这两张底图相关 0.51，差距足够
DEFAULT_CROP_LEFT = 0.20
DEFAULT_CROP_TOP = 0.35
DEFAULT_CROP_RIGHT = 0.85
DEFAULT_CROP_BOTTOM = 0.88

# 比对用的缩略图尺寸（宽, 高）
# 太小 → 丢细节；太大 → 慢且对噪声敏感。160×120 是实测可用的平衡点。
FEATURE_SIZE = (160, 120)

# 健康判定：超过「心跳间隔的这么多倍」没有成功采样，就把实体标为不可用
# 例如心跳 600 秒 × 3 = 1800 秒（30 分钟）
UNAVAILABLE_FACTOR = 3
UNAVAILABLE_MIN_SECONDS = 900   # 兜底下限 15 分钟，防止把心跳设得很小时过早判死

# 底图文件名
BASELINE_EMPTY = "empty.jpg"
BASELINE_OCCUPIED = "occupied.jpg"

# 调试用：最近一次抓到的原始画面
DEBUG_LAST = "last.jpg"

# 事件类型：采样结果变化时发这个事件，方便做自动化/调试
EVENT_STATE_CHANGED = f"{DOMAIN}_state_changed"
