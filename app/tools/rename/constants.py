"""批量重命名的专属常量"""

from ...dpi import scale

PAGE_TITLE = "批量重命名"

# 顶栏里工具名下方的说明
SUBTITLE = "按前缀与起始序号批量改名, 可在原文件夹内直接改"

#: 文件排序方式
SORT_BY_NAME = "name"
SORT_MODIFIED_DESC = "modified_desc"
SORT_MODIFIED_ASC = "modified_asc"
SORT_CREATED_DESC = "created_desc"
SORT_CREATED_ASC = "created_asc"
DEFAULT_SORT = SORT_BY_NAME

SORT_OPTIONS = (
    (SORT_BY_NAME, "文件名"),
    (SORT_MODIFIED_DESC, "修改时间 最晚在前"),
    (SORT_MODIFIED_ASC, "修改时间 最早在前"),
    (SORT_CREATED_DESC, "创建时间 最晚在前"),
    (SORT_CREATED_ASC, "创建时间 最早在前"),
)
SORT_LABELS = dict(SORT_OPTIONS)
SORT_BY_LABEL = {label: key for key, label in SORT_OPTIONS}

#: 文件网格的最小高度; 内容较少时卡片按实际行数收缩
LIST_MIN_HEIGHT = scale(180)

#: 单个文件夹文件很多时的最大展示高度, 超出部分在卡片内部滚动
LIST_MAX_HEIGHT = scale(460)
