"""批量重命名的专属常量"""

from ...dpi import scale

PAGE_TITLE = "批量重命名"

# 顶栏里工具名下方的说明
SUBTITLE = "按前缀与起始序号批量改名, 可在原文件夹内直接改"

#: 文件网格的最小高度; 内容较少时卡片按实际行数收缩
LIST_MIN_HEIGHT = scale(180)

#: 单个文件夹文件很多时的最大展示高度, 超出部分在卡片内部滚动
LIST_MAX_HEIGHT = scale(460)
