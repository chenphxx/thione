"""重复分组窗口: 逐组勾选保留图片, 支持删除与保存整理"""

import os
import shutil
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from PIL import ImageTk

from ... import kit
from ...dpi import scale
from ...errors import open_path
from ...imaging import load_thumbnail, make_placeholder
from ...theme import SIZE_LABEL, tint
from ...widgets import bind_mousewheel, unbind_mousewheel
from .constants import DUP_SUBFOLDER_NAME, THUMB_SIZE


def _short_name(path, limit=16):
    """截断文件名, 超出部分用省略号代替"""
    name = os.path.basename(path)
    return name if len(name) <= limit else name[:limit - 1] + "..."


class DuplicateGroupWindow(tk.Toplevel):
    def __init__(self, master, groups, all_files, theme):
        super().__init__(master)
        self.title("重复图片分组")
        width = min(scale(1400),
                    max(scale(800), self.winfo_screenwidth() - scale(80)))
        height = min(scale(1000),
                     max(scale(600), self.winfo_screenheight() - scale(120)))
        self.geometry(f"{width}x{height}")
        self.theme = theme
        self.theme.register(self)

        self.groups = groups
        self.all_files = all_files
        self.thumb_cache = {}
        self.thumb_pil_cache = {}
        self.selected = {}
        self.target_folder = ""
        self.dup_subfolder_name = DUP_SUBFOLDER_NAME
        self._layout_job = None
        self._last_canvas_w = scale(1000)

        self._build_toolbar()
        self._build_canvas()
        self.bind("<Destroy>", self._on_destroy)
        self.populate_groups()
        self.theme.apply_theme(self)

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
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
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

    def _on_destroy(self, event):
        """窗口销毁时清掉全局滚轮绑定"""
        if event.widget is self:
            unbind_mousewheel(self.canvas)

    def _schedule_relayout(self):
        if self._layout_job is not None:
            try:
                self.after_cancel(self._layout_job)
            except Exception:
                pass
        self._layout_job = self.after(120, self._relayout)

    def populate_groups(self):
        """重建分组卡片 (重置勾选为每组第一个)"""
        self._relayout(preserve=False)

    def on_theme_changed(self):
        """刷新当前主题下的分组窗口与占位缩略图"""
        self.thumb_cache.clear()
        self.thumb_pil_cache.clear()
        self._relayout(preserve=True)

    def _relayout(self, preserve=True):
        """根据当前窗口宽度重算列数与图片大小并重建卡片"""
        self._layout_job = None
        for w in self.inner_frame.winfo_children():
            w.destroy()
        if not self.groups:
            self.theme.apply_theme(self)
            return

        canvas_w = max(scale(400), self._last_canvas_w
                       or self.canvas.winfo_width() or scale(1000))
        cols = max(1, min(len(self.groups), canvas_w // scale(380)))
        card_w = (canvas_w - (cols + 1) * scale(16)) / cols

        for idx, group in enumerate(self.groups):
            row, col = divmod(idx, cols)
            if not preserve or idx not in self.selected:
                self.selected[idx] = group[0]

            frame = kit.Panel(self.inner_frame, self.theme,
                              title=f"组 {idx + 1}", body_pad=(10, 10))
            frame.grid(row=row, column=col, padx=scale(8), pady=scale(8),
                       sticky="nsew")
            self.inner_frame.columnconfigure(col, weight=1)
            self.inner_frame.rowconfigure(row, weight=1)

            # 组内图片分几行展示: 每行最多按卡片宽度 170px 一张
            slots_per_row = max(
                1, min(len(group), max(1, int(card_w // scale(170)))))
            slot_w = card_w / slots_per_row
            thumb_side = max(scale(48), min(scale(240),
                                            int(slot_w - scale(30))))
            for i, pi in enumerate(group):
                r, c = divmod(i, slots_per_row)
                self._add_image_slot(frame.body, pi, idx, thumb_side, r, c,
                                     slots_per_row)
            bind_mousewheel(frame, self.canvas, recursive=True)
        self.theme.apply_theme(self)

    def _add_image_slot(self, card, path, group_idx, thumb_side, row, col,
                        slots_per_row):
        slot = ttk.Frame(card)
        slot.grid(row=row, column=col, sticky="nsew", padx=scale(3),
                  pady=scale(3))
        card.columnconfigure(col, weight=1)
        card.rowconfigure(row, weight=1)

        img = self.thumb_pil_cache.get(path)
        if img is None:
            img = load_thumbnail(path, (512, 512))
            if img is None:
                img = make_placeholder(THUMB_SIZE,
                                       self.theme.palette["placeholder"])
            self.thumb_pil_cache[path] = img
        fit = img.copy()
        fit.thumbnail((thumb_side, thumb_side))
        tkimg = ImageTk.PhotoImage(fit)
        self.thumb_cache[path] = tkimg

        chk_var = tk.IntVar(
            value=1 if self.selected.get(group_idx) == path else 0)
        chk = ttk.Checkbutton(slot, image=tkimg, variable=chk_var,
                              text=_short_name(path), compound="top",
                              style="Panel.TRadiobutton")
        chk.pack(side="top", fill="both", expand=True)
        chk.var = chk_var
        chk.path = path
        chk.group_idx = group_idx
        chk.config(command=lambda c=chk: self.on_check(c))
        chk.bind("<Double-1>", lambda e, p=path: open_path(p, parent=self))
        chk.bind("<Button-3>",
                 lambda e, p=path: open_path(p, parent=self, reveal=True))

        btn_del = ttk.Button(slot, text="删除", style="Danger.TButton",
                             command=lambda p=path, cb=chk:
                             self.delete_file(p, cb))
        btn_del.pack(side="bottom", fill="x", pady=(scale(2), 0))

    # -------------------------- 分组展示 --------------------------
    def select_target_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.target_folder = folder
            self.lbl_target.config(text=folder)

    # -------------------------- 勾选操作 --------------------------
    def on_check(self, chk):
        idx = chk.group_idx
        if chk.var.get():
            self.selected[idx] = chk.path
        else:
            if self.selected.get(idx) == chk.path:
                self.selected[idx] = None

    def _all_checkbuttons(self):
        """递归收集所有图片勾选框"""
        pending = list(self.inner_frame.winfo_children())
        while pending:
            widget = pending.pop()
            if hasattr(widget, "var"):
                yield widget
            pending.extend(widget.winfo_children())

    def deselect_all(self):
        for w in self._all_checkbuttons():
            w.var.set(0)
        self.selected = {}

    def inverse_select(self):
        for w in self._all_checkbuttons():
            idx = w.group_idx
            if w.path in self.groups[idx]:
                w.var.set(0 if w.var.get() else 1)
                if w.var.get():
                    self.selected[idx] = w.path
                elif self.selected.get(idx) == w.path:
                    self.selected[idx] = None

    def default_select(self):
        for idx, group in enumerate(self.groups):
            if not group:
                continue
            self.selected[idx] = group[0]
        self.populate_groups()

    # -------------------------- 删除 --------------------------
    def delete_checked(self):
        to_delete = []
        for idx, group in enumerate(self.groups):
            sel_file = self.selected.get(idx)
            if sel_file:
                to_delete.append((sel_file, idx))
        if not to_delete:
            messagebox.showinfo("提示", "没有已勾选的文件")
            return
        if not messagebox.askyesno(
                "删除确认",
                f"确定要删除 {len(to_delete)} 个已勾选文件吗?"):
            return
        for path, idx in to_delete:
            try:
                os.remove(path)
            except Exception as e:
                messagebox.showerror("错误", f"删除失败: {path}\n{e}")
            for group in self.groups:
                if path in group:
                    group.remove(path)
            self.selected[idx] = None
            if path in self.thumb_cache:
                del self.thumb_cache[path]
            if path in self.thumb_pil_cache:
                del self.thumb_pil_cache[path]
        self.groups = [g for g in self.groups if len(g) > 1]
        self.populate_groups()

    def delete_file(self, path, checkbox):
        if messagebox.askyesno(
                "删除确认",
                f"确定要从磁盘删除 {os.path.basename(path)} 吗?"):
            try:
                os.remove(path)
                if path in self.thumb_cache:
                    del self.thumb_cache[path]
                if path in self.thumb_pil_cache:
                    del self.thumb_pil_cache[path]
                for group in self.groups:
                    if path in group:
                        group.remove(path)
                        break
                self.groups = [g for g in self.groups if len(g) > 1]
                self.populate_groups()
            except Exception as e:
                messagebox.showerror("错误", f"删除失败: {e}")

    # -------------------------- 打开文件 --------------------------
    # -------------------------- 保存 --------------------------
    def save_selected(self):
        if not self.target_folder:
            messagebox.showwarning("警告", "请先选择目标文件夹")
            return
        if not os.path.exists(self.target_folder):
            os.makedirs(self.target_folder)
        if os.listdir(self.target_folder):
            if not messagebox.askyesno(
                    "提示", "目标文件夹不为空, 是否清空?"):
                return
            for f in os.listdir(self.target_folder):
                fp = os.path.join(self.target_folder, f)
                try:
                    if os.path.isdir(fp):
                        shutil.rmtree(fp)
                    else:
                        os.remove(fp)
                except Exception:
                    pass

        dup_subfolder = os.path.join(self.target_folder,
                                     self.dup_subfolder_name)
        if not os.path.exists(dup_subfolder):
            os.makedirs(dup_subfolder)

        no_dup_files = [f for f in self.all_files
                        if all(f not in g for g in self.groups)]
        for f in no_dup_files:
            shutil.copy2(f, self.target_folder)
        for idx, group in enumerate(self.groups):
            sel_file = self.selected.get(idx)
            for f in group:
                if f == sel_file:
                    shutil.copy2(f, self.target_folder)
                else:
                    shutil.copy2(f, dup_subfolder)
        messagebox.showinfo("完成", "已保存选中图片")
