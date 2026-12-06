"""重复分组窗口: 逐组勾选保留图片, 支持删除与保存整理"""

import os
import queue
import shutil
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from ... import kit
from ...browser.constants import BATCH, CACHE_SIZE, POLL_MS, SCROLL_MS
from ...dpi import scale
from ...errors import open_path
from ...imaging import load_thumbnail, make_placeholder
from ...theme import PANEL_HEAD_HEIGHT, SIZE_LABEL, tint
from ...widgets import bind_mousewheel, unbind_mousewheel
from .constants import DUP_SUBFOLDER_NAME

#: 分组卡片之间的间距与组内图片格子的垂直留白
CARD_GAP = scale(16)
SLOT_GAP = scale(6)
SLOT_EXTRA = scale(68)


def _short_name(path, limit=16):
    """截断文件名, 超出部分用省略号代替"""
    name = os.path.basename(path)
    return name if len(name) <= limit else name[:limit - 1] + "..."


class DuplicateGroupWindow(tk.Toplevel):
    """按上一版分组卡片展示重复图片并异步加载缩略图"""

    def __init__(self, master, groups, all_files, theme):
        super().__init__(master)

        # 内容和尺寸准备完成后再显示, 避免先闪出默认窗口
        self.withdraw()
        self.title("重复图片分组")
        self.transient(master)
        width = min(scale(1400),
                    max(scale(800), self.winfo_screenwidth() - scale(80)))
        height = min(scale(1000),
                     max(scale(600), self.winfo_screenheight() - scale(120)))
        self.geometry(f"{width}x{height}")
        self.theme = theme
        self.theme.register(self)

        self.groups = [list(group) for group in groups]
        self.all_files = list(all_files)
        self.thumb_cache = {}
        self.thumb_pil_cache = {}
        self.selected = {}
        self.target_folder = ""
        self.dup_subfolder_name = DUP_SUBFOLDER_NAME
        self._layout_job = None
        self._visible_job = None
        self._last_canvas_w = scale(1000)
        self._thumb_widgets = {}
        self._thumb_requested = set()
        self._thumb_queue = queue.Queue()
        self._thumb_loading = False
        self._thumb_poll_job = None
        self._placeholder_cache = {}
        self._card_widgets = {}
        self._layout = []
        self._row_tops = []
        self._row_heights = []
        self._row_groups = []

        self._build_toolbar()
        self._build_canvas()
        self.bind("<Destroy>", self._on_destroy)
        self.populate_groups()
        self.theme.apply_theme(self)
        self.deiconify()
        self.lift()
        self.focus_set()

    # -------------------------- 界面构建 --------------------------
    def _build_toolbar(self):
        top = tk.Frame(self, bd=0, highlightthickness=0)
        tint(top, bg="canvas")
        top.configure(bg=self.theme.rgb("canvas"))
        top.pack(side="top", fill="x")
        top.pack_configure(padx=scale(20), pady=(scale(18), scale(12)))
        kit.text(top, self.theme, value="重复图片分组", size=15, bold=True,
                 surface="canvas").pack(side="left", padx=(0, scale(14)))

        self.btn_target = ttk.Button(top, text="选择目标文件夹",
                                     style="TButton",
                                     command=self.select_target_folder)
        self.btn_target.pack(side="left")
        self.lbl_target = kit.text(top, self.theme, value="未选择",
                                   size=SIZE_LABEL, token="muted",
                                   surface="canvas", anchor="w", wrap=320)
        self.lbl_target.pack(side="left", padx=(scale(8), 0))
        self.btn_save = ttk.Button(top, text="保存选中图片",
                                   style="Primary.TButton",
                                   command=self.save_selected)
        self.btn_save.pack(side="left", padx=(scale(16), 0))

        kit.hairline(top, self.theme, orient="vertical").pack(
            side="left", fill="y", padx=scale(14))

        ttk.Button(top, text="取消勾选", style="TButton",
                   command=self.deselect_all).pack(side="left",
                                                   padx=(0, scale(6)))
        ttk.Button(top, text="反选", style="TButton",
                   command=self.inverse_select).pack(side="left",
                                                    padx=(0, scale(6)))
        ttk.Button(top, text="批量勾选第一个", style="TButton",
                   command=self.default_select).pack(side="left",
                                                    padx=(0, scale(6)))
        ttk.Button(top, text="删除已勾选", style="Danger.TButton",
                   command=self.delete_checked).pack(side="left",
                                                    padx=(0, scale(6)))

    def _build_canvas(self):
        self.canvas_frame = tk.Frame(self, bd=0, highlightthickness=0)
        tint(self.canvas_frame, bg="canvas")
        self.canvas_frame.configure(bg=self.theme.rgb("canvas"))
        self.canvas_frame.pack(side="top", fill="both", expand=True)
        self.canvas = tk.Canvas(self.canvas_frame,
                                bg=self.theme.palette["canvas"],
                                highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar = ttk.Scrollbar(
            self.canvas_frame, orient="vertical", command=self.canvas.yview,
            style="Vertical.TScrollbar")
        self.scrollbar.pack(side="left", fill="y")
        self.canvas.configure(yscrollcommand=self._on_canvas_scroll)
        self.inner_frame = tk.Frame(self.canvas, bd=0, highlightthickness=0)
        tint(self.inner_frame, bg="canvas")
        self.inner_frame.configure(bg=self.theme.rgb("canvas"))
        self._inner_window_id = self.canvas.create_window(
            (0, 0), window=self.inner_frame, anchor="nw")
        self.inner_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all")))
        # 窗口尺寸变化 -> 内层宽度跟随 + 防抖重排
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        bind_mousewheel((self.inner_frame, self.canvas), self.canvas)

    # -------------------------- 响应式布局 --------------------------
    def _on_canvas_configure(self, event):
        self._last_canvas_w = event.width
        try:
            self.canvas.itemconfigure(self._inner_window_id, width=event.width)
        except tk.TclError:
            pass
        self._schedule_relayout()
        self._schedule_visible()

    def _on_canvas_scroll(self, first, last):
        self.scrollbar.set(first, last)
        self._schedule_visible()

    def _on_destroy(self, event):
        """窗口销毁时清掉定时器与全局滚轮绑定"""
        if event.widget is not self:
            return
        for name in ("_layout_job", "_visible_job", "_thumb_poll_job"):
            job = getattr(self, name)
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, name, None)
        unbind_mousewheel(self.canvas)

    def _schedule_relayout(self):
        if self._layout_job is not None:
            try:
                self.after_cancel(self._layout_job)
            except Exception:
                pass
        self._layout_job = self.after(120, self._relayout)

    def _schedule_visible(self):
        if self._visible_job is not None:
            try:
                self.after_cancel(self._visible_job)
            except tk.TclError:
                pass
        self._visible_job = self.after(SCROLL_MS,
                                       self._refresh_visible_cards)

    def populate_groups(self):
        """重建分组卡片 (重置勾选为每组第一个)"""
        self._relayout(preserve=False)

    def on_theme_changed(self):
        """刷新当前主题下的分组窗口与占位缩略图"""
        self.thumb_cache.clear()
        self._placeholder_cache.clear()
        self._relayout(preserve=True)

    def _relayout(self, preserve=True):
        """根据当前窗口宽度重算全部卡片的位置与可视区域"""
        self._layout_job = None
        for index in list(self._card_widgets):
            self._destroy_card(index)
        self._thumb_widgets = {}
        self._layout = []
        self._row_tops = []
        self._row_heights = []
        self._row_groups = []
        if not self.groups:
            self.inner_frame.configure(height=1)
            self.canvas.configure(
                scrollregion=(0, 0, self._last_canvas_w, 1))
            self.theme.apply_theme(self)
            return

        canvas_w = max(scale(400), self._last_canvas_w
                       or self.canvas.winfo_width() or scale(1000))
        cols = max(1, min(len(self.groups), canvas_w // scale(380)))
        cell_w = canvas_w / cols
        card_w = max(scale(200), cell_w - CARD_GAP)
        for index, group in enumerate(self.groups):
            current = self.selected.get(index)
            if (not preserve or index not in self.selected
                    or (current is not None and current not in group)):
                self.selected[index] = group[0] if group else None

            slots_per_row = max(1, min(
                len(group), max(1, int(card_w // scale(170)))))
            slot_w = card_w / slots_per_row
            thumb_side = max(scale(48), min(scale(240),
                                            int(slot_w - scale(30))))
            row_count = max(
                1, (len(group) + slots_per_row - 1) // slots_per_row)
            card_height = (
                PANEL_HEAD_HEIGHT + scale(20)
                + row_count * (thumb_side + SLOT_EXTRA + SLOT_GAP)
                + scale(2))
            row, col = divmod(index, cols)
            self._layout.append({
                "row": row,
                "col": col,
                "slots_per_row": slots_per_row,
                "thumb_side": thumb_side,
                "card_height": card_height,
            })

        rows = (len(self.groups) + cols - 1) // cols
        self._row_groups = [[] for _ in range(rows)]
        for index, item in enumerate(self._layout):
            self._row_groups[item["row"]].append(index)

        top = 0
        for row in range(rows):
            row_height = max(
                self._layout[index]["card_height"]
                for index in self._row_groups[row]
            ) + CARD_GAP
            self._row_tops.append(top)
            self._row_heights.append(row_height)
            top += row_height
        for index, item in enumerate(self._layout):
            item["cell_width"] = cell_w
            item["card_width"] = max(scale(200), cell_w - CARD_GAP)

        self.inner_frame.configure(height=max(top, 1))
        self.canvas.configure(scrollregion=(0, 0, canvas_w, max(top, 1)))
        self._sync_visible_cards()
        self.theme.apply_theme(self)
        self._schedule_visible()

    def _refresh_visible_cards(self):
        """滚动停止后同步当前行的卡片与缩略图任务"""
        self._visible_job = None
        self._sync_visible_cards()
        self._load_visible_thumbnails()

    def _visible_group_indexes(self):
        """返回当前视口及上下缓冲行内的分组下标"""
        if not self._row_tops:
            return []
        try:
            view_top = self.canvas.canvasy(0) - scale(240)
            view_bottom = (self.canvas.canvasy(0)
                           + max(self.canvas.winfo_height(), 1)
                           + scale(240))
        except tk.TclError:
            return []
        visible = []
        for row, top in enumerate(self._row_tops):
            bottom = top + self._row_heights[row]
            if bottom < view_top:
                continue
            if top > view_bottom:
                break
            visible.extend(self._row_groups[row])
        return visible

    def _sync_visible_cards(self):
        """只保留视口附近的分组卡片"""
        visible = set(self._visible_group_indexes())
        for index in list(self._card_widgets):
            if index not in visible:
                self._destroy_card(index)
        for index in visible:
            if index not in self._card_widgets:
                self._build_group_card(index)

    def _destroy_card(self, index):
        widget = self._card_widgets.pop(index, None)
        if widget is None:
            return
        for path in self.groups[index]:
            self._thumb_widgets.pop(path, None)
        widget.destroy()

    def _build_group_card(self, index):
        """建立一张分组卡片并放置到预先算好的位置"""
        item = self._layout[index]
        row = item["row"]
        col = item["col"]
        x = col * item["cell_width"] + CARD_GAP / 2
        y = self._row_tops[row] + CARD_GAP / 2
        width = item["card_width"]
        height = self._row_heights[row] - CARD_GAP

        frame = kit.Panel(self.inner_frame, self.theme,
                          title=f"组 {index + 1}", body_pad=(10, 10))
        frame.place(x=x, y=y, width=width, height=height)
        self._card_widgets[index] = frame

        slots_per_row = item["slots_per_row"]
        thumb_side = item["thumb_side"]
        for position, path in enumerate(self.groups[index]):
            slot_row, slot_col = divmod(position, slots_per_row)
            self._add_image_slot(
                frame.body, path, index, thumb_side, slot_row, slot_col,
                slots_per_row)
        bind_mousewheel(frame, self.canvas, recursive=True)
        self.theme.apply_theme(frame)

    def _add_image_slot(self, card, path, group_idx, thumb_side, row, col,
                        slots_per_row):
        slot = ttk.Frame(card)
        slot.configure(height=thumb_side + SLOT_EXTRA)
        slot.grid_propagate(False)
        slot.grid(row=row, column=col, sticky="nsew", padx=scale(3),
                  pady=scale(3))
        card.columnconfigure(col, weight=1)
        card.rowconfigure(row, weight=1)

        placeholder = self._placeholder_photo(thumb_side)
        check_var = tk.IntVar(
            value=1 if self.selected.get(group_idx) == path else 0)
        check = ttk.Checkbutton(slot, image=placeholder, variable=check_var,
                                text=_short_name(path), compound="top",
                                style="Panel.TRadiobutton")
        check.pack(side="top", fill="both", expand=True)
        check.var = check_var
        check.path = path
        check.group_idx = group_idx
        check.config(command=lambda item=check: self.on_check(item))
        check.bind("<Double-1>", lambda e, p=path: open_path(p, parent=self))
        check.bind("<Button-3>",
                   lambda e, p=path: open_path(p, parent=self, reveal=True))
        self._thumb_widgets[path] = (check, thumb_side)

        cached = self.thumb_pil_cache.get(path)
        if cached is not None:
            self._apply_thumbnail(path, cached)

        delete_button = ttk.Button(
            slot, text="删除", style="Danger.TButton",
            command=lambda p=path: self.delete_file(p))
        delete_button.pack(side="bottom", fill="x", pady=(scale(2), 0))

    # -------------------------- 缩略图异步加载 --------------------------
    def _placeholder_photo(self, side):
        """按当前卡片尺寸复用占位图"""
        photo = self._placeholder_cache.get(side)
        if photo is None:
            image = make_placeholder(
                (side, side), self.theme.palette["placeholder"])
            photo = ImageTk.PhotoImage(image)
            self._placeholder_cache[side] = photo
        return photo

    def _load_visible_thumbnails(self):
        """只把当前视口附近的缩略图排给后台线程"""
        self._visible_job = None
        if not self._thumb_widgets or self._thumb_loading:
            return
        try:
            if not self.canvas.winfo_ismapped():
                return
            top = self.canvas.winfo_rooty() - scale(240)
            bottom = top + self.canvas.winfo_height() + scale(480)
        except tk.TclError:
            return

        missing = []
        for path, (widget, _side) in self._thumb_widgets.items():
            if path in self.thumb_pil_cache or path in self._thumb_requested:
                continue
            try:
                widget_top = widget.winfo_rooty()
                widget_bottom = widget_top + max(widget.winfo_height(), 1)
            except tk.TclError:
                continue
            if widget_bottom >= top and widget_top <= bottom:
                missing.append(path)
        if not missing:
            return

        self._thumb_requested.update(missing)
        self._thumb_queue = queue.Queue()
        self._thumb_loading = True
        threading.Thread(target=self._thumbnail_worker, args=(missing,),
                         daemon=True).start()
        if self._thumb_poll_job is None:
            self._thumb_poll_job = self.after(POLL_MS, self._poll_thumbnails)

    def _thumbnail_worker(self, paths):
        for path in paths:
            image = load_thumbnail(path, CACHE_SIZE)
            self._thumb_queue.put((path, image))
        self._thumb_queue.put(None)

    def _poll_thumbnails(self):
        """分批把后台结果贴回卡片, 避免一次刷新卡住窗口"""
        self._thumb_poll_job = None
        finished = False
        for _ in range(BATCH):
            try:
                item = self._thumb_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                finished = True
                break
            path, image = item
            self.thumb_pil_cache[path] = image
            if image is not None:
                self._apply_thumbnail(path, image)
        if finished:
            self._thumb_loading = False
            self._thumb_requested.clear()
            self._schedule_visible()
            return
        if self._thumb_loading:
            self._thumb_poll_job = self.after(POLL_MS,
                                              self._poll_thumbnails)

    def _apply_thumbnail(self, path, image):
        entry = self._thumb_widgets.get(path)
        if entry is None:
            return
        widget, side = entry
        fitted = image.copy()
        fitted.thumbnail((side, side))
        photo = ImageTk.PhotoImage(fitted)
        self.thumb_cache[path] = photo
        widget.configure(image=photo)

    # -------------------------- 分组展示 --------------------------
    def select_target_folder(self):
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.target_folder = folder
            self.lbl_target.configure(text=folder)

    # -------------------------- 勾选操作 --------------------------
    def on_check(self, check):
        index = check.group_idx
        if check.var.get():
            self.selected[index] = check.path
        elif self.selected.get(index) == check.path:
            self.selected[index] = None

    def _all_checkbuttons(self):
        """递归收集所有图片勾选框"""
        pending = list(self.inner_frame.winfo_children())
        while pending:
            widget = pending.pop()
            if hasattr(widget, "var"):
                yield widget
            pending.extend(widget.winfo_children())

    def deselect_all(self):
        for widget in self._all_checkbuttons():
            widget.var.set(0)
        self.selected = {index: None for index in range(len(self.groups))}

    def inverse_select(self):
        for index, group in enumerate(self.groups):
            if not group:
                continue
            current = self.selected.get(index)
            self.selected[index] = (
                group[0] if current == group[-1] else group[-1])
        self._sync_visible_checks()

    def _sync_visible_checks(self):
        """把逻辑上的勾选状态同步到当前可见卡片"""
        for widget in self._all_checkbuttons():
            selected = self.selected.get(widget.group_idx)
            widget.var.set(1 if selected == widget.path else 0)

    def default_select(self):
        for index, group in enumerate(self.groups):
            if not group:
                continue
            self.selected[index] = group[0]
        self.populate_groups()

    # -------------------------- 删除 --------------------------
    def delete_checked(self):
        paths = []
        for index, group in enumerate(self.groups):
            path = self.selected.get(index)
            if path in group and path not in paths:
                paths.append(path)
        if not paths:
            messagebox.showinfo("提示", "没有已勾选的文件", parent=self)
            return
        if not messagebox.askyesno(
                "删除确认",
                f"确定要删除 {len(paths)} 个已勾选文件吗?",
                parent=self):
            return
        self._delete_files(paths)

    def delete_file(self, path):
        if messagebox.askyesno(
                "删除确认",
                f"确定要从磁盘删除 {os.path.basename(path)} 吗?",
                parent=self):
            self._delete_files([path])

    def _delete_files(self, paths):
        """批量删除文件并同步收缩分组"""
        deleted = set()
        errors = []
        for path in paths:
            try:
                os.remove(path)
                deleted.add(path)
            except Exception as error:
                errors.append(f"{path}\n{error}")
        if not deleted:
            if errors:
                messagebox.showerror("错误", "删除失败:\n" + "\n".join(errors),
                                     parent=self)
            return

        kept_paths = {
            path for path in self.selected.values()
            if path is not None and path not in deleted
        }
        self.groups = [
            [path for path in group if path not in deleted]
            for group in self.groups
        ]
        self.groups = [group for group in self.groups if len(group) > 1]
        self.all_files = [
            path for path in self.all_files if path not in deleted
        ]
        for path in deleted:
            self.thumb_cache.pop(path, None)
            self.thumb_pil_cache.pop(path, None)

        self.selected = {}
        for index, group in enumerate(self.groups):
            kept = next((path for path in group if path in kept_paths), None)
            self.selected[index] = kept or group[0]
        self.populate_groups()

        if errors:
            messagebox.showerror("错误", "部分文件删除失败:\n"
                                 + "\n".join(errors), parent=self)

    # -------------------------- 保存 --------------------------
    def save_selected(self):
        if not self.target_folder:
            messagebox.showwarning("警告", "请先选择目标文件夹", parent=self)
            return
        if not os.path.exists(self.target_folder):
            os.makedirs(self.target_folder)
        if os.listdir(self.target_folder):
            if not messagebox.askyesno(
                    "提示", "目标文件夹不为空, 是否清空?", parent=self):
                return
            for name in os.listdir(self.target_folder):
                path = os.path.join(self.target_folder, name)
                try:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                except Exception:
                    pass

        duplicate_folder = os.path.join(self.target_folder,
                                        self.dup_subfolder_name)
        if not os.path.exists(duplicate_folder):
            os.makedirs(duplicate_folder)

        grouped_paths = {path for group in self.groups for path in group}
        for path in self.all_files:
            if path not in grouped_paths:
                shutil.copy2(path, self.target_folder)
        for index, group in enumerate(self.groups):
            kept = self.selected.get(index)
            for path in group:
                destination = (self.target_folder if path == kept
                               else duplicate_folder)
                shutil.copy2(path, destination)
        messagebox.showinfo("完成", "已保存选中图片", parent=self)
