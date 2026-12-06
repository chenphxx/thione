"""文件夹面板: 一个文件夹里的待改名文件

面板头部左侧是文件夹路径, 右侧是文件数; 内容区是文件视图, 列表展示时每一行
画出 原名 -> 改后名. 文件较少时面板按行数收缩, 文件很多时在卡片内部滚动
"""

import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox

from ... import kit
from ...browser import FileGrid, file_type
from ...dpi import scale
from ...errors import open_path
from .constants import (
    LIST_MAX_HEIGHT,
    LIST_MIN_HEIGHT,
    SORT_BY_NAME,
    SORT_CREATED_ASC,
    SORT_CREATED_DESC,
    SORT_MODIFIED_ASC,
    SORT_MODIFIED_DESC,
)

#: 内容区上下各留出的空白, 与设计稿的 10 像素内边距一致
BODY_PAD_Y = scale(10)

#: 文件名里的连续数字, 用于自然排序
_NATURAL_PARTS = re.compile(r"(\d+)")

#: 数字补齐后的固定宽度, 让字符串比较得到数值顺序
NATURAL_NUMBER_WIDTH = 64


def _natural_name_key(name):
    """生成大小写不敏感且按数字数值比较的文件名排序键

    @param name: 文件名
    @return: 排序键
    """
    folded = name.casefold()
    normalized = _NATURAL_PARTS.sub(
        lambda match: match.group(1).rjust(NATURAL_NUMBER_WIDTH, "0"),
        folded)
    return normalized, folded


def sort_file_names(folder, names, mode):
    """按指定方式排列文件名

    时间排序使用文件系统时间戳, 创建时间优先取 st_birthtime,
    Windows 下回退到 st_ctime.
    时间相同时继续按自然文件名排序, 保证结果稳定

    @param folder: 文件所在文件夹
    @param names: 文件名序列
    @param mode: 排序方式
    @return: 排序后的文件名列表
    """
    if mode == SORT_BY_NAME:
        return sorted(names, key=_natural_name_key)

    timed = []
    for name in names:
        try:
            status = os.stat(os.path.join(folder, name))
            if mode in (SORT_CREATED_ASC, SORT_CREATED_DESC):
                timestamp = getattr(status, "st_birthtime",
                                    status.st_ctime)
            else:
                timestamp = status.st_mtime
        except OSError:
            timestamp = 0
        timed.append((name, timestamp))

    descending = mode in (SORT_MODIFIED_DESC, SORT_CREATED_DESC)
    if descending:
        timed.sort(key=lambda item: (-item[1], _natural_name_key(item[0])))
    else:
        timed.sort(key=lambda item: (item[1], _natural_name_key(item[0])))
    return [name for name, _timestamp in timed]


class FolderCard(kit.Panel):
    """一个文件夹面板: 路径 文件数 与文件视图"""

    def __init__(self, parent, app):
        super().__init__(parent, app.theme, head=True,
                         body_pad=(14, BODY_PAD_Y))
        self.app = app
        self.folder_path = ""
        self.files = []
        self.filtered_files = []
        self.removed_files = set()
        self.sort_mode = app.sort_mode
        self._grid_size = (0, 0)
        self.pack(fill="x", pady=(0, scale(12)))

        self.body.pack_propagate(False)
        self.grid = FileGrid(self.body, app.theme, surface="panel",
                             tier=app.tier, view=app.view,
                             on_select=self._on_select,
                             on_activate=self.open_selected_file,
                             on_context=self._on_context_menu,
                             on_background_context=self._on_background_context_menu)
        self.grid.pack(fill="both", expand=True)
        self.grid.canvas.bind("<Configure>", self._on_grid_resize, add="+")
        self._fit_height()

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="打开文件", command=self.open_selected_file)
        self.menu.add_command(label="打开所在文件夹",
                              command=self.open_file_location)
        self.menu.add_separator()
        self.menu.add_command(label="仅移除该文件",
                              command=self.remove_selected_file)
        self.menu.add_command(label="移除此文件夹", command=self.remove_block)

        self.folder_menu = tk.Menu(self, tearoff=0)
        self.folder_menu.add_command(label="移除此文件夹",
                                     command=self.remove_block)

    # ---------------- 文件夹操作 ----------------
    def select_folder(self):
        """弹出目录选择框并读取其中的文件

        @return: 用户选定了文件夹时返回 True
        """
        folder = filedialog.askdirectory(parent=self.app.window)
        if not folder:
            return False
        self.folder_path = folder
        self.set_title(folder)
        self.load_files()
        return True

    def load_files(self):
        """重新读取文件夹下的文件 (不递归)"""
        self.files = []
        try:
            names = []
            for name in os.listdir(self.folder_path):
                if os.path.isfile(os.path.join(self.folder_path, name)):
                    names.append(name)
            self.files = sort_file_names(
                self.folder_path, names, self.sort_mode)
        except OSError as error:
            messagebox.showerror("错误", f"读取文件夹失败: {error}",
                                 parent=self.app.window)
            return
        self.removed_files.clear()
        self.apply_type_filter(self.app.selected_file_types())
        self.app.refresh_overall_counts()
        self.app.on_file_selected(None)

    def paths(self):
        """当前展示文件的完整路径

        @return: 路径列表
        """
        return [os.path.join(self.folder_path, name)
                for name in self.filtered_files]

    def file_types(self):
        """当前文件夹里可供筛选的文件类型

        @return: 扩展名集合
        """
        return {file_type(name) for name in self.files
                if name not in self.removed_files}

    def apply_type_filter(self, selected_types):
        """按页面多选的文件类型刷新当前文件列表

        @param selected_types: None 表示全部类型, 否则是扩展名集合
        """
        allowed = None if selected_types is None else set(selected_types)
        self.filtered_files = []
        for name in self.files:
            if name in self.removed_files:
                continue
            if allowed is not None and file_type(name) not in allowed:
                continue
            self.filtered_files.append(name)
        self.set_right(f"{len(self.filtered_files)} 个文件")
        self.grid.set_files(self.paths())
        self._fit_height()

    def set_sort_mode(self, mode):
        """切换文件排列方式并保留当前类型筛选"""
        self.sort_mode = mode
        self.files = sort_file_names(
            self.folder_path, self.files, self.sort_mode)
        self.apply_type_filter(self.app.selected_file_types())

    def set_tier(self, tier):
        """切换缩略图档位; 由页面统一驱动, 保证各面板一致

        @param tier: 档位
        """
        self.grid.set_tier(tier)
        self._fit_height()

    def set_view(self, view):
        """切换展示方式; 由页面统一驱动, 保证各面板一致

        @param view: 展示方式
        """
        self.grid.set_view(view)
        self.refresh_preview()
        self._fit_height()

    def refresh_preview(self):
        """刷新 原名 -> 改后名 那一列, 不改变文件行数"""
        self.grid.set_secondary_text(self.app.new_name_of)

    def refresh_visible_preview(self):
        """刷新当前可见行的文件列表"""
        self.grid.refresh_visible_rows()

    def remove_block(self):
        """从页面上移除这个文件夹"""
        self.destroy()
        self.app.remove_folder(self)

    def remove_selected_file(self):
        """从当前重命名列表中移除选中文件, 不删除磁盘上的文件"""
        path = self.get_selected_path()
        if not path or path not in self.paths():
            return
        name = os.path.basename(path)
        self.removed_files.add(name)
        self.filtered_files.remove(name)
        self.set_right(f"{len(self.filtered_files)} 个文件")
        self.grid.set_files(self.paths())
        self.app.on_file_removed()

    def fit_height(self):
        """让面板内容区高度重新贴合当前的文件行数

        切换列表与平铺后行高不同, 由页面统一调用
        """
        self._fit_height()

    def _on_grid_resize(self, event=None):
        if event is not None:
            size = (event.width, event.height)
            if size == self._grid_size:
                return
            self._grid_size = size
        self._fit_height()

    def _fit_height(self):
        """面板内容区高度贴合文件行数"""
        content_height = min(self.grid.content_height(), LIST_MAX_HEIGHT)
        self.body.configure(
            height=max(content_height, LIST_MIN_HEIGHT)
            + BODY_PAD_Y * 2)

    # ---------------- 选中与打开 ----------------
    def get_selected_path(self):
        """当前选中的文件路径

        @return: 路径或 None
        """
        return self.grid.selected_path()

    def _on_select(self, path):
        self.app.on_file_selected(path)

    def _on_context_menu(self, path, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _on_background_context_menu(self, event):
        """在文件网格空白区域右键时提供文件夹操作"""
        try:
            self.folder_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.folder_menu.grab_release()

    def open_selected_file(self, path=None):
        """用系统默认程序打开选中文件

        @param path: 文件路径, 省略时取选中项
        """
        path = path or self.get_selected_path()
        if path:
            open_path(path, parent=self.app.window)

    def open_file_location(self):
        """在资源管理器中定位选中文件"""
        path = self.get_selected_path()
        if path:
            open_path(path, parent=self.app.window, reveal=True)
