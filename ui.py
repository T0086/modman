# -*- coding: utf-8 -*-
"""ui.py —— modman 的界面（tkinter，无第三方依赖）

落点分工：
  上方  预设下拉 + 两个目录（后面跟文件夹小图标）+ 预览模式开关 + 刷新 + 设置
  左列  压缩包：状态、版本，双击预览；按钮 预览 / 安装 / 更新 / 检查更新 / 查 Nexus
  右列  游戏里实际装了什么：一行一个 mod 名，和左栏一一对应；卸载 / 全部撤回
  底下  日志：每一步干了什么、有没有跳过、为什么装不了
默认深色。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import modman as core

# 深色 / 浅色两套配色
DARK = {'bg': '#1b1d21', 'panel': '#23262b', 'fg': '#e3e5e8', 'sub': '#8b929c',
        'field': '#2a2e34', 'border': '#3a3f47', 'sel': '#2f6feb', 'sel_fg': '#ffffff',
        'listbg': '#17191c', 'code': '#16181b'}
LIGHT = {'bg': '#f2f3f5', 'panel': '#ffffff', 'fg': '#1f2328', 'sub': '#6a737d',
         'field': '#ffffff', 'border': '#d0d4da', 'sel': '#2f6feb', 'sel_fg': '#ffffff',
         'listbg': '#ffffff', 'code': '#f6f8fa'}


def human(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


class TreeList:
    """Treeview 包一层，保持 Listbox 的用法（delete/insert/size/curselection）。

    Treeview 有列宽、自动横向滚动，长名字不用再靠滚动条猜。
    """

    def __init__(self, master, palette):
        self.tv = ttk.Treeview(master, columns=('c',), show='tree', selectmode='extended')
        st = ttk.Style(master)
        st.configure('MT.Treeview', background=palette['listbg'], fieldbackground=palette['listbg'],
                     foreground=palette['fg'], bordercolor=palette['border'], rowheight=20)
        st.map('MT.Treeview', background=[('selected', palette['sel'])],
               foreground=[('selected', palette['sel_fg'])])
        self.tv.configure(style='MT.Treeview')

    def delete(self, first, last=None):
        items = self.tv.get_children()
        if first == 0 and last == 'end':
            if items:
                self.tv.delete(*items)
            return
        idx = int(first)
        if 0 <= idx < len(items):
            self.tv.delete(items[idx])

    def insert(self, index, text):
        self.tv.insert('', 'end', text=text)
        # 列宽跟着最长一行走，否则 Treeview 会把超出部分直接裁掉
        # 中文字宽按 16px 估：按 9px 估会低估一半，右边照样被裁
        w = len(text) * 20 + 80   # 只用于横向滚动范围
        try:
            m = int(self.tv.tk.call('font', 'measure', 'TkTextFont', text))
            w = max(w, m + 32)
        except Exception:
            pass
        if w > getattr(self, '_col_w', 0):
            self._col_w = w
            self.tv.column('#0', width=min(w, 4000))

    def size(self):
        return len(self.tv.get_children())

    def curselection(self):
        return tuple(self.tv.index(i) for i in self.tv.selection())

    def configure(self, **kw):
        if 'yscrollcommand' in kw:
            self.tv.configure(yscrollcommand=kw['yscrollcommand'])
        if 'xscrollcommand' in kw:
            self._xscroll = kw['xscrollcommand']
        if 'selectmode' in kw:
            self.tv.configure(selectmode=kw['selectmode'])

    config = configure

    def bind(self, seq, fn, add=None):
        return self.tv.bind(seq, fn, add) if add is not None else self.tv.bind(seq, fn)

    def __getattr__(self, name):
        return getattr(self.tv, name)


class ThinScrollbarH(tk.Canvas):
    """横向版本的自绘滚动条：10px 高，灰色圆头滑块，跟竖条同一套颜色。"""

    HEIGHT = 10

    def __init__(self, master, palette, command=None, **kw):
        kw.setdefault('height', self.HEIGHT)
        kw.setdefault('highlightthickness', 0)
        kw.setdefault('borderwidth', 0)
        kw.setdefault('bg', palette['listbg'])
        super().__init__(master, **kw)
        self.p = palette
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._drag = None
        self._hover = False
        self.bind('<Configure>', lambda e: self.redraw())
        self.bind('<Button-1>', self._press)
        self.bind('<B1-Motion>', self._motion)
        self.bind('<ButtonRelease-1>', lambda e: setattr(self, '_drag', None))
        self.bind('<Enter>', lambda e: self._set_hover(True))
        self.bind('<Leave>', lambda e: self._set_hover(False))

    def _set_hover(self, v):
        self._hover = v
        self.redraw()

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self.redraw()

    def _geom(self):
        w = max(self.winfo_width(), 1)
        left = int(self.first * w)
        right = int(self.last * w)
        if right - left < 2 * self.HEIGHT:
            right = left + 2 * self.HEIGHT
        return w, left, right

    def redraw(self):
        self.delete('all')
        w, left, right = self._geom()
        if self.last - self.first >= 0.999:
            return
        col = self.p['sel'] if self._hover else self.p['border']
        y0, y1 = 3, self.HEIGHT - 3
        r = (y1 - y0) // 2
        self.create_rectangle(left + r, y0, right - r, y1, fill=col, outline='')
        self.create_oval(left, y0, left + 2 * r, y1, fill=col, outline='')
        self.create_oval(right - 2 * r, y0, right, y1, fill=col, outline='')

    def _press(self, e):
        w, left, right = self._geom()
        if left <= e.x <= right:
            self._drag = ('grab', e.x - left)
        else:
            self._drag = ('jump', 0)
            self._jump(e.x)

    def _jump(self, x):
        if not self.command:
            return
        w = max(self.winfo_width(), 1)
        frac = min(max(x / w - (self.last - self.first) / 2, 0.0), 1.0)
        self.command('moveto', frac)

    def _motion(self, e):
        if not self._drag or not self.command:
            return
        kind, off = self._drag
        w = max(self.winfo_width(), 1)
        span = max(self.last - self.first, 0.01)
        if kind == 'grab':
            frac = (e.x - off) / w
        else:
            frac = e.x / w - span / 2
        self.command('moveto', min(max(frac, 0.0), 1.0 - span))


class ThinScrollbar(tk.Canvas):
    """10px 宽的自绘滚动条：只有一条圆角滑块，没有箭头和凹槽按钮。"""

    WIDTH = 10

    def __init__(self, master, palette, command=None, **kw):
        kw.setdefault('width', self.WIDTH)
        kw.setdefault('highlightthickness', 0)
        kw.setdefault('borderwidth', 0)
        kw.setdefault('bg', palette['listbg'])
        super().__init__(master, **kw)
        self.p = palette
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._drag = None
        self._hover = False
        self.bind('<Configure>', lambda e: self.redraw())
        self.bind('<Button-1>', self._press)
        self.bind('<B1-Motion>', self._motion)
        self.bind('<ButtonRelease-1>', lambda e: setattr(self, '_drag', None))
        self.bind('<Enter>', lambda e: self._set_hover(True))
        self.bind('<Leave>', lambda e: self._set_hover(False))

    def _set_hover(self, v):
        self._hover = v
        self.redraw()

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self.redraw()

    def _geom(self):
        h = max(self.winfo_height(), 1)
        span = max(self.last - self.first, 0.02)
        top = int(self.first * h)
        bot = max(top + 18, int((self.first + span) * h))
        return h, top, min(bot, h)

    def redraw(self):
        self.delete('all')
        h, top, bot = self._geom()
        if self.last - self.first >= 0.999:
            return                              # 全显示得下就不画滑块
        col = self.p['sel'] if self._hover else self.p['border']
        x0, x1 = 3, self.WIDTH - 3
        r = (x1 - x0) // 2
        self.create_rectangle(x0, top + r, x1, bot - r, fill=col, outline='')
        self.create_oval(x0, top, x1, top + 2 * r, fill=col, outline='')
        self.create_oval(x0, bot - 2 * r, x1, bot, fill=col, outline='')

    # 拖动：按下去先跳过去，再跟着走
    def _press(self, e):
        h, top, bot = self._geom()
        if top <= e.y <= bot:
            self._drag = ('grab', e.y - top)
        else:
            self._drag = ('jump', 0)
            self._jump(e.y)

    def _jump(self, y):
        if not self.command:
            return
        h = max(self.winfo_height(), 1)
        frac = min(max(y / h - (self.last - self.first) / 2, 0.0), 1.0)
        self.command('moveto', frac)

    def _motion(self, e):
        if not self._drag:
            return
        kind, off = self._drag
        if kind == 'jump':
            self._jump(e.y)
            return
        h = max(self.winfo_height(), 1)
        span = self.last - self.first
        frac = (e.y - off) / h
        frac = min(max(frac, 0.0), max(1.0 - span, 0.0))
        if self.command:
            self.command('moveto', frac)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.overrideredirect(True)          # 去掉系统标题栏，自己画（见 _build_header）
        self.title('modman')
        try:                                  # 任务栏/标题图标用自己画的
            ico = os.path.join(core.APP_DIR, 'modman.ico')
            if os.path.isfile(ico):
                self.iconbitmap(ico)
                self.iconbitmap(default=ico)
        except Exception:
            pass
        self.geometry('1160x720+120+90')
        self.minsize(940, 580)
        self.cfg = core.load_cfg()
        self.mods = []
        self.status = {}          # 文件名 → same/update/new/unknown
        self.index = {}           # 文件名 → 它会写的目标路径集合（右栏对应关系用）
        self.nexus = {}           # 文件名 → 查过的 Nexus 结果
        self.right_items = []
        self._scrollbars = []
        self.c = DARK if (self.cfg.get('theme') or 'dark') == 'dark' else LIGHT
        self._theme()
        self._build()
        self.after(120, self._dark_titlebar)
        self.after(80, self._show_in_taskbar)   # 自绘标题栏的窗要抖一下才回任务栏

    def _show_in_taskbar(self):
        """自绘标题栏(overrideredirect)的窗默认不进任务栏：手动换扩展样式。"""
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x20

            h = self.winfo_id()
            parent = u.GetParent(h)
            while parent:                    # 一路往上找到顶层窗口
                h = parent
                parent = u.GetParent(h)

            u.GetWindowLongPtrW.restype = ctypes.c_longlong
            ex = u.GetWindowLongPtrW(h, GWL_EXSTYLE)
            ex = (ex & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
            u.SetWindowLongPtrW(h, GWL_EXSTYLE, ctypes.c_longlong(ex))
            u.SetWindowPos(h, 0, 0, 0, 0, 0,
                           SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
        except Exception:
            pass

    # ---------- 主题 ----------
    def _dark_titlebar(self, win=None):
        """把 Windows 的标题栏切成深色（Win10 1809+ / Win11 都能用）。失败就算了，不影响用。"""
        win = win or self
        if not hasattr(win, 'winfo_id'):
            return
        try:
            import ctypes
            dark = ctypes.c_int(1 if (self.cfg.get('theme') or 'dark') == 'dark' else 0)
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
            for attr in (20, 19):        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE（新），19 = 老系统
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(dark), ctypes.sizeof(dark))
        except Exception:
            pass

    def _dlg(self, title, geometry=None):
        """新建一个已经套好主题的对话框。

        以前每个对话框都是裸 tk.Toplevel，只有 ttk 控件跟着主题变色，
        窗口底色还是系统的浅灰 → 深色模式下白底配深色控件，还会多出一块突兀的方块。
        """
        win = tk.Toplevel(self)
        win.title(title)
        if geometry:
            win.geometry(geometry)
        win.transient(self)
        win.configure(bg=self.c['bg'])
        self._dark_titlebar(win)
        return win

    def _theme(self):
        c = self.c
        self.configure(bg=c['bg'])
        st = ttk.Style(self)
        st.theme_use('clam')
        st.configure('.', background=c['bg'], foreground=c['fg'], fieldbackground=c['field'],
                     bordercolor=c['border'], lightcolor=c['border'], darkcolor=c['border'],
                     troughcolor=c['panel'], focuscolor=c['sel'])
        st.configure('TFrame', background=c['bg'])
        st.configure('Panel.TFrame', background=c['panel'])
        st.configure('TLabel', background=c['bg'], foreground=c['fg'])
        st.configure('Sub.TLabel', background=c['bg'], foreground=c['sub'])
        st.configure('TButton', background=c['panel'], foreground=c['fg'],
                     bordercolor=c['border'], padding=(7, 3))
        st.map('TButton', background=[('active', c['sel']), ('pressed', c['sel'])],
               foreground=[('active', c['sel_fg']), ('pressed', c['sel_fg'])])
        st.configure('TEntry', fieldbackground=c['field'], foreground=c['fg'],
                     insertcolor=c['fg'], bordercolor=c['border'])
        st.configure('TCheckbutton', background=c['bg'], foreground=c['fg'])
        st.map('TCheckbutton', background=[('active', c['bg'])],
               indicatorcolor=[('selected', c['sel']), ('!selected', c['field'])],
               indicatorbackground=[('selected', c['sel']), ('!selected', c['field'])])
        st.configure('TRadiobutton', background=c['bg'], foreground=c['fg'])
        # 方框/圆点的颜色要单独 map，不然 clam 主题下选中了也看不出来（深的底上画深点）
        st.map('TRadiobutton', background=[('active', c['bg'])],
               indicatorcolor=[('selected', c['sel']), ('!selected', c['field'])],
               indicatorbackground=[('selected', c['sel']), ('!selected', c['field'])])
        st.configure('TCombobox', fieldbackground=c['field'], background=c['panel'],
                     foreground=c['fg'], arrowcolor=c['fg'])
        st.configure('TLabelframe', background=c['bg'], foreground=c['fg'],
                     bordercolor=c['border'])
        st.configure('TLabelframe.Label', background=c['bg'], foreground=c['sub'])
        # 列表/文本框自己的滚动条用同一套色（tk 控件不吃 ttk 主题）
        for _sb in getattr(self, '_scrollbars', []):
            _sb.p = c
            _sb.configure(bg=c['listbg'])
            _sb.redraw()
        st.configure('TNotebook', background=c['bg'], bordercolor=c['border'])
        st.configure('TNotebook.Tab', background=c['panel'], foreground=c['sub'],
                     padding=(12, 4), bordercolor=c['border'])
        st.map('TNotebook.Tab',
               background=[('selected', c['bg']), ('active', c['sel'])],
               foreground=[('selected', c['fg']), ('active', c['sel_fg'])],
               expand=[('selected', (0, 0, 0, 0))])
        st.map('TCombobox',
               foreground=[('readonly', c['fg'])],
               fieldbackground=[('readonly', c['field'])],
               selectbackground=[('readonly', c['field'])],
               selectforeground=[('readonly', c['fg'])])

    def _listbox(self, parent, selectmode='browse'):
        c = self.c
        return tk.Listbox(parent, bg=c['listbg'], fg=c['fg'], selectbackground=c['sel'],
                          selectforeground=c['sel_fg'], highlightthickness=0, borderwidth=0,
                          activestyle='none', exportselection=False, selectmode=selectmode)

    # ---------- 布局 ----------
    def _build_header(self):
        """自绘标题条：品牌名 + 状态下拖动 + 最小化/最大化/关闭。"""
        c = self.c
        bar = tk.Frame(self, bg=c['panel'], height=38)
        bar.pack(fill='x', side='top')
        bar.pack_propagate(False)
        tk.Frame(bar, bg=c['border'], height=1).pack(side='bottom', fill='x')

        dot = tk.Label(bar, text='◆', bg=c['panel'], fg=c['sel'], font=('Segoe UI', 11))
        dot.pack(side='left', padx=(14, 6))
        tk.Label(bar, text='modman', bg=c['panel'], fg=c['fg'],
                 font=('Segoe UI', 11, 'bold')).pack(side='left')
        tk.Label(bar, text='装 mod、能撤回', bg=c['panel'], fg=c['sub'],
                 font=('Segoe UI', 9)).pack(side='left', padx=10)

        def close():
            self.destroy()

        def minz():
            self.overrideredirect(False)
            self.iconify()

        def maxz():
            if self.state() == 'zoomed':
                self.state('normal')
            else:
                self.state('zoomed')

        for txt, cmd, hover in (('✕', close, '#d64545'), ('□', maxz, None), ('—', minz, None)):
            b = tk.Label(bar, text=txt, bg=c['panel'], fg=c['fg'],
                         font=('Segoe UI', 11), width=4, cursor='hand2')
            b.pack(side='right', fill='y')
            b.bind('<Button-1>', lambda e, c_=cmd: c_())
            b.bind('<Enter>', lambda e, w=b, h=hover: w.configure(
                bg=(h or self.c['field']), fg=('#ffffff' if h else self.c['fg'])))
            b.bind('<Leave>', lambda e, w=b: w.configure(bg=self.c['panel'], fg=self.c['fg']))

        # 拖动
        state = {'x': 0, 'y': 0}

        def start(e):
            state['x'], state['y'] = e.x_root - self.winfo_x(), e.y_root - self.winfo_y()

        def move(e):
            if self.state() == 'zoomed':
                return
            self.geometry(f'+{e.x_root - state["x"]}+{e.y_root - state["y"]}')

        for w in (bar, dot):
            w.bind('<Button-1>', start)
            w.bind('<B1-Motion>', move)
        bar.bind('<Double-1>', lambda e: maxz())
        # 最小化后再点任务栏/托盘回来：iconify 后窗口不再无边框，这里兜一层
        self.bind('<Map>', lambda e: None)

    def _build(self):
        c = self.c
        self._build_header()
        self._build_grip()
        top = ttk.Frame(self, padding=(14, 12, 14, 6))
        top.pack(fill='x')

        # 预设一行
        prow = ttk.Frame(top)
        prow.grid(row=0, column=0, columnspan=3, sticky='ew')
        ttk.Label(prow, text='游戏', style='Sub.TLabel').pack(side='left')
        self.v_preset = tk.StringVar()
        self.cb_preset = ttk.Combobox(prow, textvariable=self.v_preset, state='readonly', width=28)
        self.cb_preset.pack(side='left', padx=8)
        self.cb_preset.bind('<<ComboboxSelected>>', lambda e: self.apply_preset())
        ttk.Button(prow, text='＋ 存为预设', command=self.save_preset_dialog).pack(side='left')
        ttk.Button(prow, text='－ 删除', command=self.drop_preset).pack(side='left', padx=6)
        self.v_hint = tk.StringVar(value='')
        ttk.Label(prow, textvariable=self.v_hint, style='Sub.TLabel').pack(side='left', padx=10)

        self.v_mods = tk.StringVar(value=self.cfg.get('mods', ''))
        self.v_game = tk.StringVar(value=self.cfg.get('game', ''))
        self._dir_row(top, 1, 'mod 压缩包目录', self.v_mods)
        self._dir_row(top, 2, '游戏根目录', self.v_game)

        bar = ttk.Frame(top)
        bar.grid(row=3, column=0, columnspan=3, sticky='w', pady=(8, 0))
        ttk.Button(bar, text='保存这两个目录', command=self.save_cfg).pack(side='left')
        self.v_dry = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='预览模式（只列出会改什么，不写入）',
                        variable=self.v_dry).pack(side='left', padx=14)
        ttk.Button(bar, text='刷新列表', command=self.refresh_all).pack(side='left')
        ttk.Button(bar, text='设置', command=self.open_settings).pack(side='left', padx=8)
        ttk.Button(bar, text='更新 modman', command=self.check_self_update).pack(side='left', padx=4)

        mid = ttk.Frame(self, padding=(14, 0, 14, 6))
        mid.pack(fill='both', expand=True)
        mid.columnconfigure(0, weight=1)
        mid.columnconfigure(1, weight=1)
        mid.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(mid, text='压缩包 0/0', padding=8)
        self.lf_left = left
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.lb_mods = self._listbox(left, selectmode='extended')
        self.lb_mods.grid(row=0, column=0, sticky='nsew')
        sb = ThinScrollbar(left, self.c, command=self.lb_mods.yview)
        self._scrollbars.append(sb)
        sb.grid(row=0, column=1, sticky='ns')
        self.lb_mods.configure(yscrollcommand=sb.set)
        sbh2 = ThinScrollbarH(left, self.c, command=self.lb_mods.xview)
        self._scrollbars.append(sbh2)
        sbh2.grid(row=2, column=0, columnspan=1, sticky='ew')
        self.lb_mods.configure(xscrollcommand=sbh2.set)
        self.lb_mods.bind('<Double-1>', lambda e: self.preview())
        btn = ttk.Frame(left)
        btn.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        for i in range(3):
            btn.columnconfigure(i, weight=1)

        def _put(row, col, text, cmd):
            b = ttk.Button(btn, text=text, command=cmd)
            b.grid(row=row, column=col, sticky='ew', padx=3, pady=2)
            return b

        _put(0, 0, '预览', self.preview)
        _put(0, 1, '安装', self.install)
        _put(0, 2, '更新', self.update_selected)
        _put(1, 0, '查更新', self.check_updates)
        _put(1, 1, '查 Nexus', self.check_nexus)
        _put(1, 2, '拆成单个', self.split_selected)
        _put(2, 0, '打开目录', self.open_archive_dir)

        right = ttk.LabelFrame(mid, text='已装 0/0', padding=8)
        self.lf_right = right
        right.grid(row=0, column=1, sticky='nsew')
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        nb = ttk.Notebook(right)
        nb.grid(row=0, column=0, columnspan=2, sticky='nsew')

        page_mine = ttk.Frame(nb)
        page_ws = ttk.Frame(nb)
        nb.add(page_mine, text='我的 mod')
        nb.add(page_ws, text='创意工坊')
        self.nb_right = nb

        def _make_list(page):
            page.rowconfigure(0, weight=1)
            page.rowconfigure(2, minsize=12)
            page.columnconfigure(0, weight=1)
            # 关键：Treeview 装进固定尺寸的外框，列宽再大也不会撑变形整个窗口
            wrap = ttk.Frame(page)
            wrap.grid(row=0, column=0, sticky='nsew')
            wrap.grid_propagate(False)
            wrap.rowconfigure(0, weight=1)
            wrap.columnconfigure(0, weight=1)

            lb = TreeList(wrap, self.c)
            lb.tv.grid(row=0, column=0, sticky='nsew')
            sbv = ThinScrollbar(wrap, self.c, command=lb.tv.yview)
            self._scrollbars.append(sbv)
            sbv.grid(row=0, column=1, sticky='ns')
            lb.tv.configure(yscrollcommand=sbv.set)
            lb.tv.column('#0', width=760, anchor='w', stretch=False)
            sbh = ThinScrollbarH(wrap, self.c, command=lb.tv.xview)
            self._scrollbars.append(sbh)
            sbh.grid(row=2, column=0, columnspan=2, sticky='ew')
            wrap.rowconfigure(2, minsize=12)
            lb.tv.configure(xscrollcommand=sbh.set)

            def _fit(_e=None):
                # 列宽 = max(容器宽, 最长一行)，超长的靠横向滚动看全
                need = 360
                for iid in lb.tv.get_children():
                    t = lb.tv.item(iid, 'text')
                    need = max(need, len(str(t)) * 20 + 80)
                lb.tv.column('#0', width=max(need, wrap.winfo_width()))

            wrap.bind('<Configure>', _fit)
            lb._fit = _fit
            return lb

        self.lb_done = _make_list(page_mine)
        self.lb_done.tv.bind('<Double-1>', lambda e: self.show_done_sources())
        self.lb_ws = _make_list(page_ws)

        btn2 = ttk.Frame(right)
        btn2.grid(row=1, column=0, columnspan=2, sticky='w', pady=(8, 0))
        ttk.Button(btn2, text='卸载', command=self.uninstall).pack(side='left')
        ttk.Button(btn2, text='撤回全部', command=self.uninstall_all).pack(side='left', padx=6)
        ttk.Button(btn2, text='导出整合包', command=self.export_bundle_dialog).pack(side='left', padx=6)
        ttk.Button(btn2, text='打包回左边', command=self.repack_selected).pack(side='left')
        ttk.Button(btn2, text='打开目录', command=self.open_installed_dir).pack(side='left')

        low = ttk.LabelFrame(self, text='日志', padding=6)
        low.pack(fill='both', expand=False, padx=14, pady=(0, 8))
        lrow = tk.Frame(low, bg=c['listbg'])
        lrow.pack(fill='both', expand=True)
        self.logbox = tk.Text(lrow, height=8, wrap='word', state='disabled',
                              bg=c['listbg'], fg=c['fg'], insertbackground=c['fg'],
                              borderwidth=0, highlightthickness=0)
        self.logbox.pack(side='left', fill='both', expand=True)
        logsb = ThinScrollbar(lrow, c, command=self.logbox.yview)
        self._scrollbars.append(logsb)
        logsb.pack(side='right', fill='y')
        self.logbox.configure(yscrollcommand=logsb.set)
        self.v_status = tk.StringVar(value='先把两个目录填上')
        ttk.Label(self, textvariable=self.v_status, style='Sub.TLabel',
                  padding=(14, 0, 14, 8)).pack(fill='x')

    def _make_folder_icon(self):
        """16x16 单色描边的文件夹（跟文字同色，不跳）。"""
        img = tk.PhotoImage(width=16, height=16)
        col = self.c['fg'] if (self.cfg.get('theme') or 'dark') == 'dark' else self.c['fg']
        # 上盖：一条短线 + 竖钩
        img.put(col, to=(2, 4, 6, 5))
        img.put(col, to=(2, 4, 3, 6))
        # 主体边框（只描边，不填色）
        img.put(col, to=(1, 6, 15, 7))       # 上边
        img.put(col, to=(1, 14, 15, 15))     # 下边
        img.put(col, to=(1, 6, 2, 15))       # 左边
        img.put(col, to=(14, 6, 15, 15))     # 右边
        return img

    def _build_grip(self):
        """右下角缩放把手（无边框窗口没有系统缩放边）。"""
        g = tk.Frame(self, bg=self.c['panel'], cursor='sizing')
        g.place(relx=1.0, rely=1.0, anchor='se', width=14, height=14)
        tk.Label(g, text='◢', bg=self.c['panel'], fg=self.c['sub'],
                 font=('Segoe UI', 8)).place(relx=1.0, rely=1.0, anchor='se')
        st = {'x': 0, 'y': 0, 'w': 0, 'h': 0}

        def press(e):
            st.update(x=e.x_root, y=e.y_root, w=self.winfo_width(), h=self.winfo_height())

        def drag(e):
            w = max(940, st['w'] + e.x_root - st['x'])
            h = max(580, st['h'] + e.y_root - st['y'])
            self.geometry(f'{w}x{h}')

        g.bind('<Button-1>', press)
        g.bind('<B1-Motion>', drag)

    def _dir_row(self, parent, row, label, var):
        ttk.Label(parent, text=label, width=18).grid(row=row, column=0, sticky='w', pady=2)
        e = ttk.Entry(parent, textvariable=var)
        e.grid(row=row, column=1, sticky='ew', padx=8, pady=2)
        parent.columnconfigure(1, weight=1)
        # 文件夹小图标（自己画的，不依赖 emoji 字体）
        if not hasattr(self, '_folder_img'):
            self._folder_img = self._make_folder_icon()
        b = ttk.Button(parent, image=self._folder_img, width=3,
                       command=lambda: self.pick_dir(var))
        b.grid(row=row, column=2, pady=2)

    # ---------- 动作 ----------
    def pick_dir(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or os.path.expanduser('~'))
        if d:
            var.set(os.path.normpath(d))
            self.save_cfg()
            if var is self.v_game:
                self.auto_domain()
            self.refresh_all()

    def auto_domain(self):
        """游戏目录填好后自动认域名；认不出就提示一次。"""
        game = self.v_game.get().strip()
        cfg = core.load_cfg()
        cur = (cfg.get('nexusGame') or '').strip()
        if not game or not os.path.isdir(game):
            return
        dom, label = core.detect_domain(game)
        if dom:
            if cur != dom:
                cfg['nexusGame'] = dom
                core.save_cfg(cfg)
                self.log(f'游戏域名自动识别：{dom}')
            self.v_hint.set(f'已识别：{label} → {dom}')
        else:
            self.v_hint.set('认不出这个游戏，游戏域名请在设置里填')
            self.log(f'认不出这个游戏（{label}），Nexus 域名要手工填：设置 → 游戏域名')

    def save_cfg(self):
        cfg = core.load_cfg()
        cfg['mods'] = self.v_mods.get().strip()
        cfg['game'] = self.v_game.get().strip()
        core.save_cfg(cfg)
        self.cfg = cfg
        self.log(f'目录已保存：mods = {cfg["mods"] or "（空）"}　game = {cfg["game"] or "（空）"}')
        self.auto_domain()
        self.set_status('目录已保存')

    # ---------- 预设 ----------
    def refresh_presets(self):
        presets = core.load_presets()
        names = [p['name'] for p in presets]
        game = (self.v_game.get() or self.cfg.get('game') or '').strip()
        cur = ''
        if game:
            ap = os.path.abspath(game).lower()
            for p in presets:
                if p.get('game') and os.path.abspath(p['game']).lower() == ap:
                    cur = p['name']
                    break
        self.cb_preset['values'] = names
        if cur:
            self.v_preset.set(cur)                     # 当前游戏就是预设 → 显示它的名字
        elif game:
            self.v_preset.set(f'（未存预设）{os.path.basename(game)}')   # 不是预设 → 显示游戏名
        else:
            self.v_preset.set('')

    def apply_preset(self):
        name = self.v_preset.get()
        for p in core.load_presets():
            if p['name'] == name:
                self.v_mods.set(p['mods'] or '')
                self.v_game.set(p['game'] or '')
                cfg = core.load_cfg()
                if p.get('domain'):
                    cfg['nexusGame'] = p['domain']
                cfg['mods'] = p['mods'] or ''
                cfg['game'] = p['game'] or ''
                core.save_cfg(cfg)
                self.log(f'切换到预设「{name}」')
                self.refresh_presets()
                self.v_preset.set(name)
                self.refresh_all()
                self.auto_domain()     # 换了游戏目录就得重认一次，不然「已识别」还挂着上一个游戏
                return

    def save_preset_dialog(self):
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('先填游戏目录', '游戏根目录还不对，先选一下再存预设。')
            return
        dom, _label = core.detect_domain(game)
        default = os.path.basename(game) or '新预设'
        name = simpledialog.askstring('存为预设', '给它起个名字：', initialvalue=default, parent=self)
        if not name:
            return
        core.save_preset({'name': name.strip(), 'game': game,
                          'mods': self.v_mods.get().strip(), 'domain': dom}, core.load_cfg())
        self.refresh_presets()
        self.v_preset.set(name.strip())
        self.refresh_all()
        self.log(f'预设已保存：{name.strip()}（含游戏目录、mod 目录、Nexus 域名）')

    def drop_preset(self):
        name = self.v_preset.get()
        if not name:
            return
        if not messagebox.askyesno('删除预设', f'删掉预设「{name}」？（只删这条记录，不动目录里的文件）'):
            return
        core.drop_preset(name, core.load_cfg())
        self.v_preset.set('')
        self.refresh_presets()
        self.log(f'预设已删除：{name}')

    # ---------- 列表 ----------
    def refresh_all(self):
        try:
            core.migrate_installed_splits()
        except Exception:
            pass
        # 左栏
        self.lb_mods.delete(0, 'end')
        self.mods = core.list_mods(self.v_mods.get().strip())
        for i, m in enumerate(self.mods, 1):
            tag = {'same': '已最新', 'update': '可更新', 'new': '未装',
                   'unknown': '看不清', None: '—'}.get(self.status.get(m['name']), '—')
            v = m.get('version') or ''
            vtxt = f' v{v}' if v else ''
            nx = self.nexus.get(m['name'])
            nxtxt = ('　⇧ Nexus ' + nx['remote']) if nx and nx.get('status') == 'newer' else ''
            mid_l = m.get('inner') or os.path.splitext(m['name'])[0]
            _srcs = m.get('sources') or []
            if len(_srcs) == 1:
                srctxt = f'　·　来自 {_srcs[0]["zip"]}'
            elif len(_srcs) > 1:
                srctxt = f'（{len(_srcs)} 个来源）'
            else:
                srctxt = ''
            self.lb_mods.insert('end', f'{i:>2d}. [{tag}] {mid_l}{srctxt}{vtxt}{nxtxt}　·　{human(m["size"])}')
        # 右栏
        self.lb_done.delete(0, 'end')
        self.inst = core.load_installed()
        game = self.v_game.get().strip()
        self.right_items = []
        if os.path.isdir(game):
            keep = set()
            for _k, rec in self.inst.items():
                for f in rec.get('files', []):
                    if f.lower().endswith('.pak'):
                        keep.add(os.path.basename(f).lower())
            scanned = core.scan_game(game, keep)
            taken = set()
            for _k, rec in self.inst.items():
                for f in rec.get('files', []):
                    taken.add(f.lower())
            used = set()
            for m in self.mods:
                rels = set(self.index.get(m['name']) or set())
                if not rels:
                    # self.index 只有点过「检查更新」才填；没填过右栏就永远是 0。
                    # 这里补算一次并缓存，不然 MHWS 这类从没检查过的游戏右栏一直空。
                    try:
                        ws, _sk, _n = core.plan(m['path'], game, inner=m.get('inner'))
                        rels = {w['rel'].lower() for w in ws}
                    except Exception as e:
                        self.log(f'[索引] plan 失败「{m["name"]}」：{type(e).__name__}: {e}')
                        rels = set()
                    if not rels:
                        # plan 只懂 STS2 的 mods/<id>/ 包；MHWS 这类包它算出来是空的。
                        # 退到原始文件名清单，右栏按名字对得上就算装了。
                        try:
                            rels = {n.lower().replace('\\', '/') for n in core.archive_names(m['path'])}
                        except Exception as e:
                            self.log(f'[索引] 列不出「{m["name"]}」：{type(e).__name__}: {e}')
                            rels = set()
                    self.index[m['name']] = rels
                # 安装记录里实际写过的文件也算它「提供」的（pak 编号会变，plan 对不上）
                ap = os.path.abspath(m['path']).lower()
                for _rk, _rec in self.inst.items():
                    if os.path.abspath(_rec.get('archive', '')).lower() == ap:
                        rels |= {f.lower() for f in _rec.get('files', [])}
                hit = []
                # 包里写的路径和游戏里的实际路径不一定一样（MHWS 是 autorun/x.lua
                # 对 reframework/autorun/x.lua），完整路径对不上时按文件名兜底
                rel_names = {os.path.basename(r).lower() for r in rels if r}
                for i, it in enumerate(scanned):
                    ip = it['path'].lower().replace('\\', '/')
                    if any(r == ip or r.startswith(ip + '/') for r in rels):
                        hit.append(i)
                        used.add(i)
                        continue
                    if it.get('kind') == 'script':
                        if os.path.basename(ip) in rel_names:
                            hit.append(i)
                            used.add(i)
                    elif rel_names:
                        # 目录型条目（如 _CatLib）：游戏里目录下的文件命中就算
                        sub = [s for s in scanned if s['path'].lower().replace('\\', '/').startswith(ip + '/')]
                        if any(os.path.basename(x['path']).lower() in rel_names for x in sub):
                            hit.append(i)
                            used.add(i)
                if hit:
                    tracked = any(it['path'].lower() in taken or
                                  any(t.startswith(it['path'].lower() + '/') for t in taken)
                                  for it in (scanned[i] for i in hit))
                    # 虚拟条目名形如「X（在 包.zip 里）」：splitext 会把「.zip 里）」当扩展名切掉，
                    # 于是每行都断在「包」后面。虚拟条目直接用原名。
                    base = m.get('inner') or os.path.splitext(m['name'])[0]
                    mid0 = m.get('inner') or os.path.splitext(base)[0]
                    rec0 = self.inst.get(mid0) or {}
                    cur_zip = os.path.basename(rec0.get('archive', ''))
                    srcs = m.get('sources') or []
                    srctxt = ('　·　来自 ' + cur_zip) if cur_zip else ''
                    if len(srcs) == 1:
                        srctxt = f'　·　来自 {srcs[0]["zip"]}'
                    elif len(srcs) > 1:
                        srctxt = f'（{len(srcs)} 个来源）'
                    else:
                        srctxt = ''
                    self.right_items.append({'name': base, 'tracked': tracked, 'kind': 'archive'})
                    no = self.mods.index(m) + 1
                    self.lb_done.insert('end', f'{no:>2d}. [{"可撤" if tracked else "手动"}] {base}{srctxt}')
            for i, it in enumerate(scanned):
                if i in used:
                    continue
                tracked = any(t == it['path'].lower() or t.startswith(it['path'].lower() + '/')
                              for t in taken)
                self.right_items.append({'name': it['name'], 'tracked': tracked,
                                         'kind': it['kind'], 'path': it['path']})
                self.lb_done.insert('end', f'  · [{"可撤" if tracked else "手动"}] {it["name"]}')
            # 创意工坊的 mod 不在 mods\ 里，单独列出来（只读展示，不参与卸载）
            # 创意工坊单独一页：只读展示，不参与卸载
            try:
                self.lb_ws.delete(0, 'end')
                for it in core.list_workshop(game):
                    self.right_items.append({'name': it['name'], 'tracked': False,
                                             'kind': 'workshop', 'path': it['path']})
                    self.lb_ws.insert('end', f'[工坊] {it["name"]}')
                self.nb_right.tab(1, text=f'创意工坊 {self.lb_ws.size()}')
            except Exception:
                pass

            # 右栏以「游戏 mods 目录里真实存在的文件夹」为准重列一遍：
            # 源目录里有、但没装的 mod 不应该出现在这里
            try:
                mods_root = os.path.join(game, 'mods')
                # 这段是 STS2 专用：以「游戏 mods 目录里真实存在的文件夹」为准。
                # MHWS 没有 mods 目录（mod 在 reframework/autorun、natives 里），
                # 不判 existence 就会把上面 scan_game 扫出来的结果整段清空，右栏永远是 0。
                if not os.path.isdir(mods_root):
                    raise LookupError('no mods dir')
                self.lb_done.delete(0, 'end')
                self.right_items = []
                src_map = core.mod_sources(self.v_mods.get().strip())
                dirs = sorted(d for d in os.listdir(mods_root)
                              if os.path.isdir(os.path.join(mods_root, d))) if os.path.isdir(mods_root) else []
                for d in dirs:
                    rec = self.inst.get(d) or {}
                    srcs = src_map.get(d.lower()) or []
                    if len(srcs) == 1:
                        tail = f'　·　来自 {srcs[0]["zip"]}'
                    elif len(srcs) > 1:
                        tail = f'（{len(srcs)} 个来源）'
                    else:
                        tail = ''
                    mark = '可撤' if rec else '手动'
                    self.lb_done.insert('end', f'  · [{mark}] {d}{tail}')
                    # 卸载/双击都按 right_items 的索引取项，这里必须同步重建，
                    # 否则按钮点了匹配到错的行，看起来像「没反应」
                    self.right_items.append({
                        'name': d,
                        'tracked': bool(rec),
                        'kind': 'archive',
                        'path': os.path.join(mods_root, d),
                    })
            except Exception:
                pass

            n_tracked = sum(1 for it in self.right_items if it['tracked'])
            matched = sum(1 for it in self.right_items if it.get('kind') == 'archive')
            self._set_counts(len(self.mods), matched)
            self.set_status(f'{len(self.mods)} 个包 / 游戏里 {len(self.right_items)} 项'
                            f'（可撤 {n_tracked}、手动 {len(self.right_items) - n_tracked}）')
        else:
            self._set_counts(len(self.mods), 0)
            self.set_status(f'{len(self.mods)} 个包 / 游戏目录还没填对')

    def _set_counts(self, total, installed):
        """两边标题里的 x/X：左=列出的包/总包，右=已装/总包。"""
        self.lf_left.configure(text=f'压缩包 {total}/{total}')
        self.lf_right.configure(text=f'已装 {installed}/{total}（卸载 = 删我加的、还原我覆盖的）')

    def _sel_mod(self):
        ms = self._sel_mods()
        return ms[0] if ms else None

    def _sel_mods(self):
        idx = self.lb_mods.curselection()
        if not idx:
            messagebox.showinfo('选一个', '先在左边选压缩包（按住 Ctrl 可以选多个）')
            return []
        return [self.mods[i] for i in idx if i < len(self.mods)]

    # ---------- 打开目录 / 自身更新 ----------
    def open_dir(self, path):
        if not path or not os.path.isdir(path):
            messagebox.showinfo('目录还没填对', f'这个目录不存在：{path or "（空）"}')
            return
        try:
            os.startfile(path)
            self.log(f'已打开：{path}')
        except Exception as e:
            messagebox.showerror('打不开', f'{type(e).__name__}: {e}')

    def repack_selected(self):
        """反向：把右栏选中的（游戏里装着的）打回左栏的压缩包目录。"""
        sel = self.lb_done.curselection()
        if not sel:
            messagebox.showinfo('选一个', '先在右边选要打包的（按住 Ctrl 可以选多个）')
            return
        game = self.v_game.get().strip()
        out = self.v_mods.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        if not os.path.isdir(out):
            messagebox.showerror('压缩包目录不对', f'这个目录不存在：{out}')
            return

        jobs = []
        for i in sel:
            if i >= len(self.right_items):
                continue
            it = self.right_items[i]
            name = it.get('name') or 'mod'
            files = None
            if it.get('kind') == 'archive':
                # 有安装记录的：用记录里的文件，名字还原成原包名
                for _k, rec in self.inst.items():
                    arc = rec.get('archive') or ''
                    if os.path.splitext(os.path.basename(arc))[0] == name:
                        files = list(rec.get('files') or [])
                        if os.path.basename(arc):
                            name = os.path.basename(arc)
                        break
            if not files:
                p = it.get('path')
                files = [p] if p else []
            if not files:
                continue
            if not name.lower().endswith('.zip'):
                name = (re.sub(r'[^\w.-]+', '_', name)[:80] or 'mod') + '.zip'
            dest = os.path.join(out, name)
            if os.path.exists(dest):
                dest = os.path.join(out, os.path.splitext(name)[0] + '-repack.zip')
            jobs.append((files, dest))

        if not jobs:
            messagebox.showinfo('没东西可打', '选中的这几项在游戏目录里找不到文件。')
            return
        if not messagebox.askyesno(
                '打包回左边',
                f'把选中的 {len(jobs)} 项打成 zip 放进：\n{out}\n\n'
                '（只读游戏目录，不动里面的文件；同名已存在会加 -repack）'):
            return

        def job():
            ok = 0
            for files, dest in jobs:
                try:
                    good, msg, _n = core.repack(game, files, dest)
                    self.log(('[打包] ' if good else '[打包失败] ') + msg)
                    ok += 1 if good else 0
                except Exception as e:
                    self.log(f'[打包出错] {os.path.basename(dest)}：{type(e).__name__}: {e}')
            self.set_status(f'打包完：{ok}/{len(jobs)}')
            self.after(0, self.refresh_all)

        self.run_bg(job)

    def open_archive_dir(self):
        self.open_dir(self.v_mods.get().strip())

    def open_installed_dir(self):
        """右栏对应「已装在哪」：游戏目录下的 mods，没有就开游戏根目录。"""
        game = self.v_game.get().strip()
        sub = os.path.join(game, 'mods') if game else ''
        self.open_dir(sub if sub and os.path.isdir(sub) else game)

    def check_self_update(self):
        self.log(f'检查 modman 更新（当前 v{core.__version__}）…')
        self.set_status('正在查 GitHub release…')

        def job():
            try:
                rel = core.github_latest_release()
            except Exception as e:
                self.log(f'[更新] 拉不到 release：{type(e).__name__}: {e}')
                self.set_status('检查更新失败，看日志')
                self.after(0, lambda: messagebox.showerror(
                    '检查更新失败', f'连不上 GitHub：{type(e).__name__}: {e}'))
                return
            latest = rel.get('tag') or ''
            newer = core.version_tuple(latest) > core.version_tuple(core.__version__)
            assets = [a for a in rel.get('assets', [])
                      if (a.get('name') or '').lower().endswith('.zip')]
            self.log(f'[更新] 最新 {latest or "（没 tag）"}，本机 v{core.__version__}，'
                     f'{len(assets)} 个 zip 资产')
            self.set_status(f'最新 {latest}，本机 v{core.__version__}')
            self.after(0, lambda: self._show_update_dialog(rel, latest, newer, assets))

        self.run_bg(job)

    def _show_update_dialog(self, rel, latest, newer, assets):
        win = self._dlg('检查更新', '640x420')
        ttk.Label(win, text=f'本机 v{core.__version__}　最新 {latest or "（未知）"}',
                  padding=(14, 12, 14, 4)).pack(anchor='w')
        if not newer:
            ttk.Label(win, text='已经是最新的了。').pack(anchor='w', padx=14, pady=6)
            ttk.Button(win, text='关闭', command=win.destroy).pack(side='bottom', pady=10)
            return
        ttk.Label(win, text='更新说明：').pack(anchor='w', padx=14)
        txt = tk.Text(win, height=12, wrap='word', bg=self.c['listbg'], fg=self.c['fg'],
                      borderwidth=0, highlightthickness=0)
        txt.pack(fill='both', expand=True, padx=14, pady=6)
        txt.insert('end', (rel.get('notes') or '（没有更新说明）').strip())
        txt.configure(state='disabled')
        if not assets:
            ttk.Label(win, text='这个 release 没有 zip 资产，只能去网页手动下：\n'
                                 + (rel.get('url') or '')).pack(anchor='w', padx=14)
            ttk.Button(win, text='关闭', command=win.destroy).pack(side='bottom', pady=10)
            return
        asset = assets[0]
        for a in assets:
            if 'win64' in (a.get('name') or '').lower():
                asset = a
                break
        size = asset.get('size') or 0
        ttk.Label(win, text=f'要下载：{asset["name"]}（{size/1024/1024:.1f} MB）',
                  style='Sub.TLabel').pack(anchor='w', padx=14)
        v_msg = tk.StringVar(value='')
        ttk.Label(win, textvariable=v_msg, style='Sub.TLabel').pack(anchor='w', padx=14)

        def go():
            go.btn.configure(state='disabled')
            v_msg.set('下载中…')
            dest = os.path.join(tempfile.gettempdir(), asset['name'])

            def job():
                try:
                    core.download_file(
                        asset['url'], dest,
                        on_progress=lambda got, total: self.after(
                            0, lambda: v_msg.set(
                                f'下载中 {got/1024/1024:.1f}'
                                + (f' / {total/1024/1024:.1f} MB' if total else ' MB'))))
                except Exception as e:
                    self.log(f'[更新] 下载失败：{type(e).__name__}: {e}')
                    self.after(0, lambda: v_msg.set(f'下载失败：{e}'))
                    self.after(0, lambda: go.btn.configure(state='normal'))
                    return
                self.log(f'[更新] 下载完成：{dest}')
                self.after(0, lambda: self._apply_update(dest, latest, v_msg))

            self.run_bg(job)

        go.btn = ttk.Button(win, text='下载并替换', command=go)
        go.btn.pack(side='bottom', pady=10)
        ttk.Button(win, text='取消', command=win.destroy).pack(side='bottom')

    def _apply_update(self, zip_path, tag, v_msg):
        """解压到临时目录，写一个「等本程序退出后替换再启动」的批处理。"""
        try:
            stage = tempfile.mkdtemp(prefix='modman-up-')
            with zipfile.ZipFile(zip_path) as z:
                z.extractall(stage)
            src = stage
            for _ in range(3):
                names = os.listdir(src)
                if any(n.lower().endswith('.exe') for n in names):
                    break
                subs = [n for n in names if os.path.isdir(os.path.join(src, n))]
                if len(subs) != 1:
                    break
                src = os.path.join(src, subs[0])

            app_dir = (os.path.dirname(os.path.abspath(sys.executable))
                       if getattr(sys, 'frozen', False)
                       else os.path.dirname(os.path.abspath(__file__)))
            exe = os.path.join(app_dir, 'modman.exe')
            if not os.path.isfile(exe):
                v_msg.set(f'解压好了：{src}　（不是 exe 版，自己拷过去）')
                self.log(f'[更新] 已解压到 {src}，本机不是 exe 版，没自动替换')
                self.open_dir(src)
                return

            bat = os.path.join(tempfile.gettempdir(), 'modman-selfupdate.bat')
            with open(bat, 'w', encoding='gbk', errors='replace') as f:
                f.write('@echo off\r\n')
                f.write('timeout /t 2 /nobreak >nul\r\n')
                f.write(f'robocopy "{src}" "{app_dir}" /E /NFL /NDL /NJH /NJS /NP >nul\r\n')
                f.write(f'start "" "{exe}"\r\n')
            self.log(f'[更新] 已解压 {tag} 到 {src}，准备替换并重启')
            subprocess.Popen(['cmd', '/c', bat], creationflags=0x00000008, close_fds=True)
            v_msg.set('正在退出并替换…')
            self.after(300, self.destroy)
        except Exception as e:
            self.log(f'[更新] 替换失败：{type(e).__name__}: {e}')
            v_msg.set(f'替换失败：{e}')

    # ---------- 预览 / 安装 ----------
    def preview(self):
        m = self._sel_mod()
        if not m:
            return
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        try:
            writes, skipped, note = core.plan(m['path'], game, inner=m.get('inner'))
        except Exception as e:
            messagebox.showerror('读不了这个包', f'{type(e).__name__}: {e}')
            return
        win = self._dlg(f'预览：{m["name"]}', '760x480')
        txt = tk.Text(win, wrap='none', bg=self.c['listbg'], fg=self.c['fg'],
                      borderwidth=0, highlightthickness=0)
        txt.pack(fill='both', expand=True)
        txt.insert('end', note + '\n\n')
        srcs = m.get('sources') or []
        if len(srcs) > 1:
            rec = core.load_installed().get(m.get('inner') or os.path.splitext(m['name'])[0]) or {}
            cur_zip = os.path.basename(rec.get('archive', ''))
            txt.insert('end', '来源（同一个 mod 出现在这些包里）：\n')
            for x in sorted(srcs, key=lambda y: -y['size']):
                mark = '  ← 已安装' if x['zip'] == cur_zip else ''
                txt.insert('end', f"  {x['zip']} 里：{human(x['size'])}（{x['files']} 个文件）{mark}\n")
            if cur_zip and cur_zip not in [x['zip'] for x in srcs]:
                txt.insert('end', f'  已安装的那份来自：{cur_zip}（不在当前来源列表里）\n')
            elif not cur_zip:
                txt.insert('end', '  （还没有安装记录，不知道哪份装过）\n')
            else:
                over = [x['zip'] for x in srcs if x['zip'] != cur_zip]
                txt.insert('end', f'  另外 {len(over)} 个来源里的版本没有安装过\n')
            txt.insert('end', '\n')
        for w in writes:
            mark = '覆盖' if w['action'] == 'overwrite' else '新增'
            txt.insert('end', f'[{mark}] {w["rel"]}\n')
        if skipped:
            txt.insert('end', '\n忽略（readme / 图片等）：\n')
            for s_ in skipped:
                txt.insert('end', f'  {s_}\n')
        txt.configure(state='disabled')

    def _pick_variant(self, vs):
        win = self._dlg('这个包里有好几套', '520x300')
        ttk.Label(win, text='选要装的那一套：', padding=(12, 10, 12, 4)).pack(anchor='w')
        var = tk.StringVar(value=vs[0]['name'])
        for v in vs:
            ttk.Radiobutton(win, text=f"{v['name']}　（{v['count']} 个文件）",
                            value=v['name'], variable=var).pack(anchor='w', padx=16, pady=2)
        out = {'name': None}

        def ok():
            out['name'] = var.get()
            win.destroy()

        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=12, pady=10)
        ttk.Button(bar, text='装这一套', command=ok).pack(side='right')
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right', padx=8)
        self.wait_window(win)
        return out['name']

    def install(self):
        picked = self._sel_mods()
        if not picked:
            return

        # 方案 B：同名 mod 已经装着时，先把两边来源/大小摆出来再问
        game0 = self.v_game.get().strip()
        inst0 = core.load_installed()
        for m in picked:
            mid = m.get('inner') or os.path.splitext(m['name'])[0]
            rec = inst0.get(mid)
            if not rec:
                continue
            cur = os.path.basename(rec.get('archive', '')) or '（未记录）'
            new_zip = next((x['zip'] for x in (m.get('sources') or []) if x['archive'] == m['path']),
                           os.path.basename(m['path']))
            if cur == new_zip:
                continue
            srcs = m.get('sources') or []
            mine = next((x for x in srcs if x['zip'] == new_zip), None)
            detail = ''
            if mine:
                detail = f"\n\n这次要装的：{mine['size']:,} 字节 / {mine['files']} 个文件"
            if not messagebox.askyesno('同名 mod 已经装着',
                                       f'「{mid}」现在装的是来自「{cur}」的版本。\n'
                                       f'这次要装的是「{new_zip}」里的版本{detail}\n\n'
                                       f'继续会覆盖游戏里的那一份，确定吗？'):
                return
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        if len(picked) > 1:
            return self.install_batch(picked, game)
        m = picked[0]
        variant = None
        try:
            vs = core.variants(m['path'])
        except Exception as e:
            messagebox.showerror('读不了这个包', f'{type(e).__name__}: {e}')
            return
        if vs:
            variant = self._pick_variant(vs)
            if not variant:
                return
        dry = self.v_dry.get()
        if not dry and not messagebox.askyesno(
                '确认安装', f'把「{m["name"]}」' + (f'（{variant}）' if variant else '')
                + f'装进：\n{game}\n\n覆盖前会自动备份，之后能撤回。继续？'):
            return
        self.run_bg(self._do_install, m, game, dry, variant)

    def install_batch(self, picked, game):
        """多个包排队装：先预检（要几个 pak 号、谁跟谁撞），再串行执行。"""
        archives = [m['path'] for m in picked]
        by_name = {m['name']: m for m in picked}
        # 一个包里可能带好几套（Perfect Guard / + / ++ 这种分支，或整合包里的多个 mod）。
        # 整包直接铺会互相覆盖，多选时也要一包选一套——2026-12-13 报的「多选装不完美」就是这个。
        variants = self._pick_batch_variants(picked)
        if variants is None:
            return
        try:
            pre = core.batch_plan(archives, game, variants)
        except Exception as e:
            messagebox.showerror('预检失败', f'{type(e).__name__}: {e}')
            return

        win = self._dlg('排队安装')
        win.grab_set()
        tk.Label(win, text=f'要装 {len(archives)} 个包，一个接一个（串行排队）',
                 bg=self.c['bg'], fg=self.c['fg']).pack(anchor='w', padx=12, pady=(12, 4))
        head = (f'现有 pak 补丁最高编号 {pre["paks_used"]}；这批还要 {pre["paks_needed"]} 个'
                f'（上限 {core.PAK_MAX}）')
        tk.Label(win, text=head, bg=self.c['bg'], fg=self.c['sub']).pack(anchor='w', padx=12)
        if not pre['fits']:
            tk.Label(win, text='编号不够，装到一半会停——先清掉旧补丁', bg=self.c['bg'],
                     fg='#e06060').pack(anchor='w', padx=12, pady=(4, 0))

        box = tk.Text(win, height=min(16, 4 + len(archives)), width=68, bg=self.c['listbg'],
                      fg=self.c['fg'], relief='flat', wrap='none')
        box.pack(fill='both', expand=True, padx=12, pady=8)
        for it in pre['items']:
            if not it['ok']:
                box.insert('end', f'X {it["name"]}\n    {it["reason"]}\n')
            else:
                vtxt = (f'　·　只装「{variants[it.get("archive") or ""]}」'
                        if variants.get(it.get('archive') or '') else '')
                box.insert('end', f'OK {it["name"]}  （{it["paks"]} 个 pak 编号）{vtxt}\n')
                for rel in it['writes'][:6]:
                    box.insert('end', f'    -> {rel}\n')
                if len(it['writes']) > 6:
                    box.insert('end', f'    ...另有 {len(it["writes"]) - 6} 个文件\n')
        if pre['conflicts']:
            box.insert('end', '\n这些文件会被多个包同时写，后装的盖掉前面的：\n')
            for rel, names in pre['conflicts'][:12]:
                box.insert('end', f'  {rel}\n    <- {", ".join(names)}\n')
        box.configure(state='disabled')

        ok_items = [it for it in pre['items'] if it['ok']]
        runnable = bool(ok_items) and pre['fits']
        choice = {'go': False, 'dry': False}
        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=12, pady=10)

        def go(dry=False):
            choice['go'] = True
            choice['dry'] = dry
            win.destroy()

        ttk.Button(bar, text='开始排队', command=go,
                   state=('normal' if runnable else 'disabled')).pack(side='right')
        ttk.Button(bar, text='只预览', command=lambda: go(True)).pack(side='right', padx=8)
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right')
        self.wait_window(win)
        if not choice['go'] or not runnable:
            return
        if choice['dry']:
            for it in ok_items:
                self.log(f'[预览] {it["name"]}：{it["note"]}')
            self.set_status('预览完成，没写任何文件')
            return
        self._batch_stop = False
        self.run_bg(self._do_install_many, [by_name[it['name']] for it in ok_items], game, variants)

    def _pick_batch_variants(self, picked):
        """多选安装前，把带分支的包摆出来，一包选一套。

        返回 {包路径: 分支名}；取消返回 None。没有分支的包不出现在窗口里。
        """
        found = []
        for m in picked:
            self.set_status(f'检查分支：{m["name"]}')
            self.update_idletasks()
            try:
                vs = core.variants(m['path'])
            except Exception as e:
                self.log(f'[分支] 读不了「{m["name"]}」：{type(e).__name__}: {e}')
                continue
            if vs:
                found.append((m, vs))
        self.set_status('')
        if not found:
            return {}
        win = self._dlg('这批包里有多个版本', '660x' + str(min(560, 190 + 56 * len(found))))
        win.grab_set()
        out = {'ok': False, 'val': {}}
        picks = []          # [(包路径, 分支列表, Combobox)]

        def ok():
            for path, vs, cb in picks:
                text = cb.get()
                name = next((v['name'] for v in vs if text.startswith(v['name'] + '（')), vs[0]['name'])
                out['val'][path] = name
            out['ok'] = True
            win.destroy()

        tk.Label(win, text=f'{len(found)} 个包带好几套，每包选一套再排队：',
                 bg=self.c['bg'], fg=self.c['fg']).pack(anchor='w', padx=14, pady=(12, 6))
        # 按钮条要先 pack：pack 先来先占位，滚动区如果先 expand 会把按钮挤没
        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=14, pady=10)
        ttk.Button(bar, text='继续排队', command=ok).pack(side='right')
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right', padx=8)

        wrap = tk.Frame(win, bg=self.c['bg'])
        wrap.pack(fill='both', expand=True, padx=14)
        canvas = tk.Canvas(wrap, bg=self.c['bg'], highlightthickness=0, bd=0)
        body = tk.Frame(canvas, bg=self.c['bg'])
        vsb = ttk.Scrollbar(wrap, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side='left', fill='both', expand=True)
        win_id = canvas.create_window((0, 0), window=body, anchor='nw')

        def _fit(_e=None):
            canvas.itemconfigure(win_id, width=max(1, canvas.winfo_width()))
            canvas.configure(scrollregion=canvas.bbox('all'))
            need = body.winfo_reqheight() > canvas.winfo_height() + 1
            if need and not vsb.winfo_ismapped():
                vsb.pack(side='right', fill='y')
            elif not need and vsb.winfo_ismapped():
                vsb.pack_forget()

        canvas.bind('<Configure>', _fit)
        body.bind('<Configure>', _fit)

        for m, vs in found:
            row = tk.Frame(body, bg=self.c['bg'])
            row.pack(fill='x', pady=3)
            txt = m['name'] if len(m['name']) <= 52 else m['name'][:49] + '…'
            tk.Label(row, text=txt, bg=self.c['bg'], fg=self.c['fg'],
                     anchor='w', justify='left').pack(side='left', fill='x', expand=True)
            texts = [f"{v['name']}（{v['count']} 个文件）" for v in vs]
            cb = ttk.Combobox(row, values=texts, state='readonly', width=32)
            cb.set(texts[0])
            cb.pack(side='right', padx=(10, 2))
            picks.append((m['path'], vs, cb))

        self.wait_window(win)
        return out['val'] if out['ok'] else None

    def _do_install_many(self, mods, game, variants=None):
        archives = [m['path'] for m in mods]
        self.log(f'=== 排队安装 {len(archives)} 个包 ===')

        def step(kind, i, total, name, res):
            if kind == 'start':
                self.log(f'[{i}/{total}] 正在装 {name} ...')
            elif kind == 'done':
                self.log(('[装好] ' if res['ok'] else '[失败] ') + f'{name}：{res["msg"]}')
            else:
                self.log(f'[出错] {name}：{res["msg"]}')

        try:
            out = core.install_many(archives, game, variants=variants, on_step=step,
                                    should_stop=lambda: getattr(self, '_batch_stop', False))
            self.log(f'=== 排队结束：成功 {out["ok"]}，失败 {out["failed"]}'
                     + ('，中途停了' if out['stopped'] else '') + ' ===')
            self.set_status(f'排队装完：成功 {out["ok"]} / 共 {len(archives)}')
        except Exception as e:
            self.log(f'[出错] 排队安装中断：{type(e).__name__}: {e}')
            self.set_status('排队安装中断，看日志')
        finally:
            self.after(0, self.refresh_all)

    def _do_install(self, m, game, dry, variant=None):
        try:
            if dry:
                writes, _sk, note = core.plan(m['path'], game, variant)
                self.log(f'[预览] {m["name"]}：{note}（没有写任何文件）')
                for w in writes:
                    self.log(f'   {"覆盖" if w["action"] == "overwrite" else "新增"} {w["rel"]}')
                self.set_status('预览完成，没写任何文件')
                return
            ok, msg, rec = core.install(m['path'], game, variant=variant, inner=m.get('inner'))
            self.log(('[装好] ' if ok else '[失败] ') + msg)
            for f in rec.get('files', [])[:60]:
                self.log(f'   → {f}')
            if len(rec.get('files', [])) > 60:
                self.log(f'   …另有 {len(rec["files"]) - 60} 个')
            self.set_status(msg)
        except Exception as e:
            self.log(f'[出错] {type(e).__name__}: {e}')
            self.set_status('安装失败，看日志')
        finally:
            self._touch_index(m, game)
            self.after(0, self.refresh_all)

    # ---------- 检查更新 / 变体 ----------
    def check_updates(self):
        game = self.v_game.get().strip()
        if not game:
            # 首次启动还没填目录：静静待着，不要弹窗打断
            self.set_status('先把两个目录填上')
            return
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        mods = list(self.mods)

        def job():
            self.log('开始检查更新（只看本地）…')
            for m in mods:
                try:
                    try:
                        ws, _sk, _n = core.plan(m['path'], game, inner=m.get('inner'))
                        self.index[m['name']] = {w['rel'].lower() for w in ws}
                    except Exception:
                        self.index[m['name']] = set()
                    d = core.diff_virtual(m['path'], game, m['inner']) if m.get('inner') else core.diff_archive(m['path'], game)
                    if d['status'] != 'same':
                        ap = os.path.abspath(m['path']).lower()
                        for _rk, _rec in self.inst.items():
                            if os.path.abspath(_rec.get('archive', '')).lower() != ap:
                                continue
                            fs = _rec.get('files', [])
                            if fs and all(os.path.exists(os.path.join(game, f.replace('/', os.sep)))
                                          for f in fs):
                                d['status'] = 'same'      # 装着、文件也在 → 已最新
                            break
                    self.status[m['name']] = d['status']
                    if d['status'] == 'update':
                        self.log(f'  可更新：{m["name"]}（差异 {len(d["changed"])}、缺 {len(d["missing"])}）')
                    elif d['status'] == 'new':
                        self.log(f'  未装：{m["name"]}')
                except Exception as e:
                    self.status[m['name']] = 'unknown'
                    self.log(f'  看不清：{m["name"]}（{type(e).__name__}: {e}）')
            up = sum(1 for v in self.status.values() if v == 'update')
            self.log(f'检查完：{up} 个可更新')
            self.set_status(f'{len(mods)} 个包，{up} 个可更新')
            self.after(0, self.refresh_all)

        self.run_bg(job)

    def update_selected(self):
        m = self._sel_mod()
        if not m:
            return
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        try:
            d = core.diff_virtual(m['path'], game, m['inner']) if m.get('inner') else core.diff_archive(m['path'], game)
        except Exception as e:
            messagebox.showerror('检查失败', f'{type(e).__name__}: {e}')
            return
        if d['status'] == 'same':
            messagebox.showinfo('已经是最新', f'「{m["name"]}」里的文件和游戏里完全一致，不用更新。')
            return
        variant = None
        vs = d.get('variants') or []
        if vs:
            variant = self._pick_variant([{'name': r['name'], 'count': r['total']} for r in vs])
            if not variant:
                return
        what = '没装过，要装吗' if d['status'] == 'new' else '有文件不一样，要更新吗'
        if not messagebox.askyesno('确认更新',
                                   f'「{m["name"]}」' + (f'（{variant}）' if variant else '')
                                   + f'{what}？\n\n覆盖前会备份，更新后能撤回。'):
            return
        self.run_bg(self._do_install, m, game, False, variant)

    # ---------- Nexus ----------
    def check_nexus(self):
        if not core.nexus_key():
            messagebox.showinfo(
                '没有 API key',
                '查 Nexus 需要你自己的 API key（免费）：\n'
                'https://www.nexusmods.com/settings/api-keys\n\n'
                '拿到后点「设置」粘进去保存就行。\n'
                '没有 key 时「检查更新」只看本地。')
            return
        mods = list(self.mods)

        def job():
            self.log('开始查 Nexus…')
            newer = same = bad = 0
            for m in mods:
                try:
                    r = core.nexus_latest(m['path'])
                except Exception as e:
                    self.log(f'  出错：{m["name"]}（{type(e).__name__}: {e}）')
                    bad += 1
                    continue
                self.nexus[m['name']] = r
                if r['status'] == 'newer':
                    newer += 1
                    why = f'（按{r["basis"]}比）' if r.get('basis') else ''
                    self.log(f'  有新版：{m["name"]}　本地 {r["local"] or "?"} → '
                             f'Nexus {r["remote"]}{why}　{r["url"]}')
                elif r['status'] == 'same':
                    same += 1
                else:
                    bad += 1
                    self.log(f'  {m["name"]}：{r["error"] or r["status"]}')
            self.log(f'查完：{newer} 个有新版、{same} 个已最新、{bad} 个查不了')
            self.set_status(f'Nexus：{newer} 个有新版')
            self.after(0, self.refresh_all)

        self.run_bg(job)

    # ---------- 卸载 ----------
    def uninstall(self):
        s = self.lb_done.curselection()
        if not s:
            messagebox.showinfo('选一个', '先在右边选一个已装的')
            return
        item = self.right_items[s[0]]
        if not item.get('tracked'):
            # 没有安装记录也能卸载：只是没法还原被覆盖的文件，直接删掉这个 mod 目录
            name = item.get('name', '')
            game_dir = self.v_game.get().strip()
            target = item.get('path') or os.path.join(game_dir, 'mods', name)
            target = os.path.abspath(target)
            mods_root = os.path.abspath(os.path.join(game_dir, 'mods'))
            if not target.lower().startswith(mods_root.lower() + os.sep):
                messagebox.showerror('路径不对', f'拒绝删除：{target}\n它不在游戏的 mods 目录里。')
                return
            if not messagebox.askyesno('没有安装记录',
                                       f'「{name}」不是这个工具装的，没有记录可以还原被覆盖的文件。\n\n'
                                       f'直接删掉这个文件夹？\n{target}\n\n（删了就没了，撤不回来）'):
                return
            try:
                import shutil
                if os.path.isdir(target):
                    shutil.rmtree(target)
                elif os.path.isfile(target):
                    os.remove(target)
                self.log(f'[删除] {target}')
                self.set_status(f'已删除 {name}')
            except Exception as e:
                messagebox.showerror('删除失败', f'{type(e).__name__}: {e}')
            self.refresh_all()
            return
        key = None
        for k, rec in self.inst.items():
            if rec.get('label') == item['name'] or k == item['name'] \
                    or os.path.splitext(os.path.basename(rec.get('archive', '')))[0] == item['name']:
                key = k
                break
        if not key:
            messagebox.showinfo('找不到记录', f'没找到「{item["name"]}」对应的安装记录。')
            return
        rec = self.inst[key]
        if not messagebox.askyesno('确认卸载', f'撤掉「{rec.get("label", key)}」？\n'
                                               f'会删掉它加的文件，并把覆盖过的还原回去。'):
            return
        self.run_bg(self._do_uninstall, key, self.v_game.get().strip())

    def _do_uninstall(self, key, game):
        try:
            ok, msg = core.uninstall(key, game)
            self.log(('[撤回] ' if ok else '[失败] ') + msg)
            self.set_status(msg)
        except Exception as e:
            self.log(f'[出错] {type(e).__name__}: {e}')
        finally:
            self.after(0, self.refresh_all)

    def uninstall_all(self):
        if not self.inst:
            return
        if not messagebox.askyesno('全部撤回', f'把已装的 {len(self.inst)} 个全部撤掉？'):
            return
        game = self.v_game.get().strip()

        def job():
            for key in list(self.inst.keys()):
                try:
                    ok, msg = core.uninstall(key, game)
                    self.log(('[撤回] ' if ok else '[失败] ') + msg)
                except Exception as e:
                    self.log(f'[出错] {key}: {e}')
            self.after(0, self.refresh_all)

        self.run_bg(job)


    def split_selected(self):
        """把选中的整合包拆成一个个 mod 的 zip，放到源目录下的「拆包」子目录。"""
        picked = self._sel_mods()
        if not picked:
            return
        out = os.path.join(self.v_mods.get().strip() or '.', '拆包')
        ok_n, failed = 0, []
        for m in picked:
            try:
                ok, msg, made = core.split_bundle(m['path'], out)
                self.log(f'[拆包] {m["name"]}：{msg}')
                if ok:
                    ok_n += len(made)
                else:
                    failed.append(m['name'])
            except Exception as e:
                self.log(f'[拆包] {m["name"]} 失败：{type(e).__name__}: {e}')
                failed.append(m['name'])
        self.refresh_all()
        messagebox.showinfo('拆包', f'拆出 {ok_n} 个 zip，放在：\n{out}' +
                            (f'\n失败：{", ".join(failed)}' if failed else ''))


    def show_done_sources(self):
        """双击右栏某条：列出它来自哪些包、各自多大，哪个是当前装的。"""
        try:
            sel = self.lb_done.curselection()
            if not sel:
                return
            item = self.lb_done.tv.get_children()[sel[0]]
            text = self.lb_done.tv.item(item, 'text')
            name = text.split('] ')[-1].split('（')[0].strip()
            srcs = core.mod_sources(self.v_mods.get().strip()).get(name.lower()) or []
            rec = core.load_installed().get(name) or {}
            cur_zip = os.path.basename(rec.get('archive', ''))
            if not srcs:
                messagebox.showinfo(f'{name} 的来源',
                                    f'游戏里装着「{name}」，但源目录里没有找到它的包。\n'
                                    f'可能是手动放进去的，或原始包已经删了。')
                return
            lines = [f'「{name}」出现在 {len(srcs)} 个包里：', '']
            for x in sorted(srcs, key=lambda y: -y['size']):
                mark = '  ← 当前装的' if x['zip'] == cur_zip else ''
                lines.append(f"  {x['zip']}：{human(x['size'])}（{x['files']} 个文件）{mark}")
            if cur_zip and cur_zip not in [x['zip'] for x in srcs]:
                lines.append(f'\n当前装的那份来自：{cur_zip}（不在源目录了）')
            elif not cur_zip:
                lines.append('\n没有安装记录，不知道装的是哪一份')
            messagebox.showinfo(f'{name} 的来源', '\n'.join(lines))
        except Exception as e:
            messagebox.showerror('看来源出错', f'{type(e).__name__}: {e}')

    # ---------- 导出整合包 ----------
    def _files_of_item(self, it):
        """一项右栏条目对应游戏里的哪些文件。"""
        game = self.v_game.get().strip()
        if it.get('kind') == 'archive':
            out = set()
            for m in self.mods:
                if (m['name'] if m.get('inner') else os.path.splitext(m['name'])[0]) == it['name']:
                    out |= {r for r in (self.index.get(m['name']) or set())}
                    ap = os.path.abspath(m['path']).lower()
                    for _k, rec in self.inst.items():
                        if os.path.abspath(rec.get('archive', '')).lower() == ap:
                            out |= {f.lower() for f in rec.get('files', [])}
            # 没有安装记录的（手动装的）在 index/inst 里都查不到，直接按目录扫实际文件，
            # 否则导出的整合包会只剩一个空清单（files: []）
            if not out:
                full = os.path.join(game, (it.get('path') or '').replace('/', os.sep))
                if os.path.isdir(full):
                    out |= {os.path.relpath(os.path.join(d, f), game).replace(os.sep, '/')
                            for d, _dn, fns in os.walk(full) for f in fns}
                elif os.path.isfile(full):
                    out.add(os.path.relpath(full, game).replace(os.sep, '/'))

            # 只保留游戏里真实存在的
            return sorted(r for r in out
                          if os.path.isfile(os.path.join(game, r.replace('/', os.sep))))
        path = it.get('path') or ''
        full = os.path.join(game, path.replace('/', os.sep))
        if os.path.isdir(full):
            return sorted(os.path.relpath(os.path.join(d, f), game).replace(os.sep, '/')
                          for d, _dn, fns in os.walk(full) for f in fns)
        return [path] if os.path.isfile(full) else []

    def export_bundle_dialog(self):
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        if not self.right_items:
            messagebox.showinfo('没东西可导', '右栏还是空的，先刷新列表。')
            return
        win = self._dlg('导出整合包', '640x460')
        ttk.Label(win, text='勾选要打进去的项（会保留游戏里的相对路径，导出的包能再装回来）：',
                  padding=(12, 10, 12, 4), wraplength=600).pack(anchor='w')
        lb = tk.Listbox(win, selectmode='extended', bg=self.c['listbg'], fg=self.c['fg'],
                        selectbackground=self.c['sel'], selectforeground=self.c['sel_fg'],
                        highlightthickness=0, borderwidth=0, exportselection=False)
        lb.pack(fill='both', expand=True, padx=12)
        for i, it in enumerate(self.right_items, 1):
            mark = '可撤' if it.get('tracked') else '手动'
            lb.insert('end', f'{i:>2d}. [{mark}] {it["name"]}')
        lb.selection_set(0, 'end')

        v_msg = tk.StringVar(value='')
        ttk.Label(win, textvariable=v_msg, style='Sub.TLabel',
                  padding=(12, 6, 12, 0), wraplength=600).pack(anchor='w')

        def do_export():
            sel = list(lb.curselection())
            if not sel:
                v_msg.set('一项都没选')
                return
            # 默认文件名带上游戏名，几个游戏的整合包才分得清
            game_name = os.path.basename(game.rstrip('\\/')) or '游戏'
            game_name = re.sub(r'[\\/:*?"<>|]+', '_', game_name).strip() or '游戏'
            dest = filedialog.asksaveasfilename(
                parent=win, title='保存整合包', defaultextension='.zip',
                initialfile=f'modman-{game_name}-整合包.zip', filetypes=[('Zip', '*.zip')])
            if not dest:
                return
            files, parts = [], []
            for i in sel:
                it = self.right_items[i]
                got = self._files_of_item(it)
                files += got
                parts.append({'name': it['name'], 'files': len(got)})
            files = sorted(set(files))
            v_msg.set(f'正在打包 {len(files)} 个文件…')
            win.update_idletasks()

            def job():
                try:
                    ok, msg, n, _miss = core.export_bundle(dest, files, game, parts)
                    self.log(('[导出] ' if ok else '[导出失败] ') + msg)
                    self.set_status(msg)
                except Exception as e:
                    self.log(f'[导出出错] {type(e).__name__}: {e}')
                    self.set_status('导出失败，看日志')
                self.after(0, lambda: v_msg.set('完成，看日志'))

            self.run_bg(job)

        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=12, pady=10)
        ttk.Button(bar, text='全选', command=lambda: lb.selection_set(0, 'end')).pack(side='left')
        ttk.Button(bar, text='清空', command=lambda: lb.selection_clear(0, 'end')).pack(side='left', padx=6)
        ttk.Button(bar, text='导出…', command=do_export).pack(side='right')
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right', padx=8)

    # ---------- 设置 ----------
    def open_settings(self):
        win = self._dlg('设置', '660x460')
        cfg = core.load_cfg()

        ttk.Label(win, text='游戏根目录（exe 同级那个文件夹，不是 mods 里面）',
                  padding=(14, 12, 14, 2)).pack(anchor='w')
        v_game = tk.StringVar(value=cfg.get('game', ''))
        grow = ttk.Frame(win)
        grow.pack(fill='x', padx=14)
        ttk.Entry(grow, textvariable=v_game).pack(side='left', fill='x', expand=True)

        def pick_game():
            d = filedialog.askdirectory(title='选游戏根目录（有 exe 的那层）',
                                        initialdir=v_game.get() or None)
            if d:
                v_game.set(os.path.normpath(d))

        ttk.Button(grow, text='浏览…', command=pick_game).pack(side='left', padx=8)

        ttk.Label(win, text='Nexus API key（查更新用，没填就只看本地）',
                  padding=(14, 12, 14, 2)).pack(anchor='w')
        v_key = tk.StringVar(value=cfg.get('nexusKey', ''))
        row = ttk.Frame(win)
        row.pack(fill='x', padx=14)
        ent = ttk.Entry(row, textvariable=v_key, show='•')
        ent.pack(side='left', fill='x', expand=True)
        show = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text='显示', variable=show,
                        command=lambda: ent.configure(show='' if show.get() else '•')
                        ).pack(side='left', padx=6)
        ttk.Label(win, text='获取地址：https://www.nexusmods.com/settings/api-keys',
                  padding=(14, 4, 14, 0)).pack(anchor='w')
        ttk.Label(win, text=f'（保存在 {os.path.join(core.APP_DIR, "config.json")}）',
                  style='Sub.TLabel', padding=(14, 0, 14, 8)).pack(anchor='w')

        ttk.Label(win, text='游戏域名（Nexus 网址里那一段）', padding=(14, 6, 14, 2)).pack(anchor='w')
        drow = ttk.Frame(win)
        drow.pack(fill='x', padx=14)
        v_dom = tk.StringVar(value=cfg.get('nexusGame', core.NEXUS_DOMAIN_DEFAULT))
        ttk.Entry(drow, textvariable=v_dom).pack(side='left', fill='x', expand=True)

        def detect():
            dom, label = core.detect_domain((v_game.get() or self.v_game.get()).strip())
            if dom:
                v_dom.set(dom)
                say(f'从游戏目录认出：{label} → {dom}')
            else:
                say(f'认不出：{label}；手工填 Nexus 网址里那一段。')

        ttk.Button(drow, text='从游戏目录识别', command=detect).pack(side='left', padx=8)

        v_pak = tk.BooleanVar(value=bool(cfg.get('hidePak')))
        ttk.Checkbutton(win, text='右栏不显示游戏本体的 pak 补丁（那 30 个不是 mod）',
                        variable=v_pak).pack(anchor='w', padx=14, pady=(12, 0))

        trow = ttk.Frame(win)
        trow.pack(anchor='w', padx=14, pady=(8, 0))
        ttk.Label(trow, text='主题：').pack(side='left')
        v_theme = tk.StringVar(value=cfg.get('theme') or 'dark')
        ttk.Radiobutton(trow, text='深色', value='dark', variable=v_theme).pack(side='left')
        ttk.Radiobutton(trow, text='浅色', value='light', variable=v_theme).pack(side='left', padx=8)

        v_msg = tk.StringVar(value='')
        ttk.Label(win, textvariable=v_msg, style='Sub.TLabel',
                  padding=(14, 10, 14, 0), wraplength=620).pack(anchor='w')

        def say(msg):
            v_msg.set(msg)

        def verify():
            ok, msg = core.nexus_validate(v_key.get().strip())
            say(('✓ ' if ok else '✗ ') + msg)

        def save():
            cfg2 = core.load_cfg()
            game = os.path.normpath(v_game.get().strip()) if v_game.get().strip() else ''
            if game and not os.path.isdir(game):
                messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
                return
            cfg2['game'] = game
            cfg2['nexusKey'] = v_key.get().strip()
            cfg2['nexusGame'] = v_dom.get().strip() or core.NEXUS_DOMAIN_DEFAULT
            cfg2['hidePak'] = bool(v_pak.get())
            cfg2['theme'] = v_theme.get()
            core.save_cfg(cfg2)
            self.v_game.set(game)
            self.c = DARK if cfg2['theme'] == 'dark' else LIGHT
            self.cfg = cfg2
            self._folder_img = self._make_folder_icon()
            self._theme()
            self._dark_titlebar()
            self.log('设置已保存（key 已' + ('填' if cfg2['nexusKey'] else '清空') + '，'
                     + ('隐藏' if cfg2['hidePak'] else '显示') + ' pak 行，主题 '
                     + ('深色' if cfg2['theme'] == 'dark' else '浅色') + '）')
            self.refresh_all()
            win.destroy()

        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=14, pady=10)
        ttk.Button(bar, text='验证 key', command=verify).pack(side='left')
        ttk.Button(bar, text='保存', command=save).pack(side='right')
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right', padx=8)

    # ---------- 小工具 ----------
    def run_bg(self, fn, *a):
        self.set_status('干活中…')
        threading.Thread(target=fn, args=a, daemon=True).start()

    def log(self, s):
        self.logbox.configure(state='normal')
        self.logbox.insert('end', s + '\n')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def set_status(self, s):
        self.after(0, lambda: self.v_status.set(s))


def main():
    app = App()
    app.refresh_presets()
    app.refresh_all()
    app.after(600, app.auto_domain)
    app.after(900, app.check_updates)
    app.mainloop()


if __name__ == '__main__':
    main()
