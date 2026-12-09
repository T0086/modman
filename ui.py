# -*- coding: utf-8 -*-
"""ui.py —— modman 的界面（tkinter，无第三方依赖）

四块，各管一件事，不互相抢：
  上面两条   —— 两个目录（mod 压缩包 / 游戏根）+ 保存
  左列       —— 压缩包列表 + 干跑 / 安装（安装会先备份、能撤）
  右列       —— 已装列表 + 卸载 / 全部撤回
  底下       —— 日志：每一步干了什么、装到哪、有没有跳过
"""
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import modman as core


def human(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('modman —— 装 mod、能撤回')
        self.geometry('1020x680')
        self.minsize(880, 560)
        self.cfg = core.load_cfg()
        self.mods = []
        self.status = {}          # 文件名 → same/update/new/unknown
        self.index = {}           # 文件名 → 它会写的目标路径集合（右栏对应关系用）
        self.nexus = {}           # 文件名 → {'status','remote'}（查过 Nexus 才有）
        self._build()

    # ---------- 布局 ----------
    def _build(self):
        top = ttk.Frame(self, padding=(12, 10, 12, 6))
        top.pack(fill='x')
        self.v_mods = tk.StringVar(value=self.cfg.get('mods', ''))
        self.v_game = tk.StringVar(value=self.cfg.get('game', ''))
        self._dir_row(top, 0, 'mod 压缩包目录', self.v_mods)
        self._dir_row(top, 1, '游戏根目录', self.v_game)
        bar = ttk.Frame(top)
        bar.grid(row=2, column=0, columnspan=3, sticky='w', pady=(6, 0))
        ttk.Button(bar, text='保存这两个目录', command=self.save_cfg).pack(side='left')
        self.v_dry = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='只干跑，不真写', variable=self.v_dry).pack(side='left', padx=12)
        ttk.Button(bar, text='刷新列表', command=self.refresh_all).pack(side='left')
        ttk.Button(bar, text='设置', command=self.open_settings).pack(side='left', padx=8)

        mid = ttk.Frame(self, padding=(12, 0, 12, 6))
        mid.pack(fill='both', expand=True)
        mid.columnconfigure(0, weight=3)
        mid.columnconfigure(1, weight=2)
        mid.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(mid, text='压缩包（.zip / .7z）', padding=8)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.lb_mods = tk.Listbox(left, activestyle='none', exportselection=False)
        self.lb_mods.grid(row=0, column=0, sticky='nsew')
        sb = ttk.Scrollbar(left, command=self.lb_mods.yview)
        sb.grid(row=0, column=1, sticky='ns')
        self.lb_mods.configure(yscrollcommand=sb.set)
        self.lb_mods.bind('<Double-1>', lambda e: self.preview())
        btn = ttk.Frame(left)
        btn.grid(row=1, column=0, columnspan=2, sticky='w', pady=(8, 0))
        ttk.Button(btn, text='干跑（看会写什么）', command=self.preview).pack(side='left')
        ttk.Button(btn, text='安装', command=self.install).pack(side='left', padx=8)
        ttk.Button(btn, text='更新', command=self.update_selected).pack(side='left')
        ttk.Button(btn, text='检查更新', command=self.check_updates).pack(side='left', padx=8)
        ttk.Button(btn, text='查 Nexus', command=self.check_nexus).pack(side='left')

        right = ttk.LabelFrame(mid, text='已装（卸载 = 删我加的、还原我覆盖的）', padding=8)
        right.grid(row=0, column=1, sticky='nsew')
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        self.lb_done = tk.Listbox(right, activestyle='none', exportselection=False)
        self.lb_done.grid(row=0, column=0, sticky='nsew')
        sb2 = ttk.Scrollbar(right, command=self.lb_done.yview)
        sb2.grid(row=0, column=1, sticky='ns')
        self.lb_done.configure(yscrollcommand=sb2.set)
        btn2 = ttk.Frame(right)
        btn2.grid(row=1, column=0, columnspan=2, sticky='w', pady=(8, 0))
        ttk.Button(btn2, text='卸载选中', command=self.uninstall).pack(side='left')
        ttk.Button(btn2, text='全部撤回', command=self.uninstall_all).pack(side='left', padx=8)

        low = ttk.LabelFrame(self, text='日志', padding=6)
        low.pack(fill='both', expand=False, padx=12, pady=(0, 10))
        self.logbox = tk.Text(low, height=9, wrap='word', state='disabled')
        self.logbox.pack(fill='both', expand=True)
        self.v_status = tk.StringVar(value='先把两个目录填上')
        ttk.Label(self, textvariable=self.v_status, anchor='w', padding=(12, 0, 12, 8)).pack(fill='x')

    def _dir_row(self, parent, row, label, var):
        ttk.Label(parent, text=label, width=14).grid(row=row, column=0, sticky='w', pady=2)
        e = ttk.Entry(parent, textvariable=var)
        e.grid(row=row, column=1, sticky='ew', padx=8, pady=2)
        parent.columnconfigure(1, weight=1)
        ttk.Button(parent, text='选…', width=4,
                   command=lambda: self.pick_dir(var)).grid(row=row, column=2, pady=2)

    # ---------- 动作 ----------
    def pick_dir(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or os.path.expanduser('~'))
        if d:
            var.set(os.path.normpath(d))
            self.save_cfg()
            self.refresh_all()

    def save_cfg(self):
        self.cfg['mods'] = self.v_mods.get().strip()
        self.cfg['game'] = self.v_game.get().strip()
        core.save_cfg(self.cfg)
        self.log(f'记住了两个目录：\n  mods = {self.cfg["mods"]}\n  game = {self.cfg["game"]}')
        self.set_status('目录已保存')

    def refresh_all(self):
        # 左栏：下载目录里的压缩包（带状态前缀，状态靠 diff_archive 现算）
        self.lb_mods.delete(0, 'end')
        self.mods = core.list_mods(self.v_mods.get().strip())
        game_now = self.v_game.get().strip()
        for m in self.mods:
            st = self.status.get(m['name'])
            tag = {'same': '已最新', 'update': '可更新', 'new': '未装',
                   'unknown': '看不清', None: '—'}.get(st, '—')
            v = m.get('version') or ''
            vtxt = f' v{v}' if v else ''
            nx = self.nexus.get(m['name'])
            nxtxt = ''
            if nx:
                nxtxt = ' ⇧Nexus ' + nx['remote'] if nx['status'] == 'newer' else ''
            self.lb_mods.insert('end', f'[{tag}] {m["name"]}{vtxt}{nxtxt}   ·  {human(m["size"])}')
        # 右栏：和左栏同一粒度——一行一个 mod 名，不写具体文件
        self.lb_done.delete(0, 'end')
        self.inst = core.load_installed()
        game = self.v_game.get().strip()
        self.right_items = []
        if os.path.isdir(game):
            scanned = core.scan_game(game)
            taken = set()
            for _k, rec in self.inst.items():
                for f in rec.get('files', []):
                    taken.add(f.lower())
            used = set()
            for m in self.mods:
                name = m['name']
                rels = getattr(self, 'index', {}).get(name) or set()
                hit = []
                for i, it in enumerate(scanned):
                    ip = it['path'].lower().replace('\\', '/')
                    if any(r == ip or r.startswith(ip + '/') for r in rels):
                        hit.append(i)
                        used.add(i)
                if hit:
                    tracked = any(it['path'].lower() in taken or
                                  any(t.startswith(it['path'].lower() + '/') for t in taken)
                                  for it in (scanned[i] for i in hit))
                    base = os.path.splitext(name)[0]
                    self.right_items.append({'name': base, 'tracked': tracked, 'kind': 'archive'})
                    self.lb_done.insert('end', f'[{"可撤" if tracked else "手动"}] {base}')
            for i, it in enumerate(scanned):
                if i in used:
                    continue
                tracked = any(t == it['path'].lower() or t.startswith(it['path'].lower() + '/')
                              for t in taken)
                self.right_items.append({'name': it['name'], 'tracked': tracked,
                                         'kind': it['kind'], 'path': it['path']})
                self.lb_done.insert('end', f'[{"可撤" if tracked else "手动"}] {it["name"]}')
            n_tracked = sum(1 for it in self.right_items if it['tracked'])
            self.set_status(f'{len(self.mods)} 个包 / 游戏里 {len(self.right_items)} 项'
                            f'（可撤 {n_tracked}、手动 {len(self.right_items) - n_tracked}）')
        else:
            self.set_status(f'{len(self.mods)} 个包 / 游戏目录还没填对')

    def _sources(self, path):
        """右栏这一项是左边的哪个包装的：按「目标路径前缀」反查。"""
        p = path.lower().replace('\\', '/')
        hits = []
        for name, rels in getattr(self, 'index', {}).items():
            if any(r == p or r.startswith(p + '/') for r in rels):
                hits.append(name)
        if not hits:
            return ''
        if len(hits) > 2:
            return f'{hits[0]} 等 {len(hits)} 个包'
        return ' + '.join(hits)

    def _sel_mod(self):
        s = self.lb_mods.curselection()
        if not s:
            messagebox.showinfo('选一个', '先在左边选一个压缩包')
            return None
        return self.mods[s[0]]

    def preview(self):
        m = self._sel_mod()
        if not m:
            return
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        try:
            writes, skipped, note = core.plan(m['path'], game)
        except Exception as e:
            messagebox.showerror('读不了这个包', f'{type(e).__name__}: {e}')
            return
        win = tk.Toplevel(self)
        win.title(f'干跑：{m["name"]}')
        win.geometry('720x460')
        txt = tk.Text(win, wrap='none')
        txt.pack(fill='both', expand=True)
        txt.insert('end', note + '\n\n')
        for w in writes:
            mark = '覆盖' if w['action'] == 'overwrite' else '新增'
            txt.insert('end', f'[{mark}] {w["rel"]}\n')
        if skipped:
            txt.insert('end', '\n忽略（readme / 图片等）：\n')
            for s in skipped:
                txt.insert('end', f'  {s}\n')
        txt.configure(state='disabled')

    def check_updates(self):
        """把所有包和游戏目录比一遍：全一致=已最新，有差异=可更新，全缺=未装。"""
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
        mods = list(self.mods)

        def job():
            self.log('开始检查更新…')
            for m in mods:
                try:
                    try:
                        ws, _sk, _n = core.plan(m['path'], game)
                        self.index[m['name']] = {w['rel'].lower() for w in ws}
                    except Exception:
                        self.index[m['name']] = set()
                    d = core.diff_archive(m['path'], game)
                    self.status[m['name']] = d['status']
                    if d['status'] == 'update':
                        self.log(f'  可更新：{m["name"]}（差异 {len(d["changed"])} 个、缺 {len(d["missing"])} 个）')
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

    def check_nexus(self):
        """上 Nexus 查最新版本（需要 API key）。没有 key 就明说，不假装。"""
        key = core.nexus_key()
        if not key:
            messagebox.showinfo(
                '没有 API key',
                '查 Nexus 需要你自己的 API key（免费）：\n\n'
                '打开这个地址拿 key（免费）：\n'
                'https://www.nexusmods.com/settings/api-keys\n\n'
                '拿到后点主界面的「设置」，粘进去保存就行——不用自己找文件。\n\n'
                '（也可以存成程序目录下的 nexus.key 文件，打包后就是 exe 旁边的那个目录：\n'
                f'{core.APP_DIR}）\n\n'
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
                    self.log(f'  有新版：{m["name"]}　本地 {r["local"]} → Nexus {r["remote"]}　{r["url"]}')
                elif r['status'] == 'same':
                    same += 1
                else:
                    bad += 1
                    self.log(f'  {m["name"]}：{r["error"] or r["status"]}')
            self.log(f'查完：{newer} 个有新版、{same} 个已最新、{bad} 个查不了')
            self.set_status(f'Nexus：{newer} 个有新版')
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
            d = core.diff_archive(m['path'], game)
        except Exception as e:
            messagebox.showerror('检查失败', f'{type(e).__name__}: {e}')
            return
        if d['status'] == 'same':
            messagebox.showinfo('已经是最新', f'「{m["name"]}」里的文件和游戏里完全一致，不用更新。')
            return
        variant = None
        vs = d.get('variants') or []
        if vs:
            # 已经有一套和游戏一致，就不必再问；否则让人选
            if d['status'] == 'same':
                messagebox.showinfo('已经是最新',
                                    f'「{m["name"]}」里有一套和游戏里完全一致：\n'
                                    f'{d.get("variant", "")}\n\n要换另一套的话，用「安装」选。')
                return
            variant = self._pick_variant([{'name': r['name'], 'count': r['total']} for r in vs])
            if not variant:
                return
        what = '没装过，要装吗' if d['status'] == 'new' else '有文件不一样，要更新吗'
        if not messagebox.askyesno('确认更新',
                                   f'「{m["name"]}」' + (f'（{variant}）' if variant else '') + f'{what}？\n\n'
                                   f'覆盖前会备份，更新后能撤回。'):
            return
        self.run_bg(self._do_install, m, game, False, variant)

    def open_settings(self):
        """设置：Nexus API key、游戏域名、要不要显示 pak 行。"""
        win = tk.Toplevel(self)
        win.title('设置')
        win.geometry('640x330')
        win.transient(self)
        cfg = core.load_cfg()
        ttk.Label(win, text='Nexus API key（查更新用，没填就只看本地）',
                  padding=(14, 12, 14, 2)).pack(anchor='w')
        v_key = tk.StringVar(value=cfg.get('nexusKey', ''))
        row = ttk.Frame(win)
        row.pack(fill='x', padx=14)
        ent = ttk.Entry(row, textvariable=v_key, show='•')
        ent.pack(side='left', fill='x', expand=True)
        show = tk.BooleanVar(value=False)

        def toggle():
            ent.configure(show='' if show.get() else '•')

        ttk.Checkbutton(row, text='显示', variable=show, command=toggle).pack(side='left', padx=6)
        ttk.Label(win, text='获取地址：https://www.nexusmods.com/settings/api-keys',
                  padding=(14, 4, 14, 0)).pack(anchor='w')
        ttk.Label(win, text=f'（key 存在 {os.path.join(core.APP_DIR, "config.json")}）',
                  foreground='#666', padding=(14, 0, 14, 8)).pack(anchor='w')

        ttk.Label(win, text='游戏域名（Nexus 网址里那一段）', padding=(14, 6, 14, 2)).pack(anchor='w')
        v_dom = tk.StringVar(value=cfg.get('nexusGame', core.NEXUS_DOMAIN_DEFAULT))
        ttk.Entry(win, textvariable=v_dom).pack(fill='x', padx=14)

        v_pak = tk.BooleanVar(value=bool(cfg.get('hidePak')))
        ttk.Checkbutton(win, text='右栏不显示游戏本体的 pak 补丁（那 30 个不是 mod）',
                        variable=v_pak).pack(anchor='w', padx=14, pady=(12, 0))

        log = tk.Text(win, height=3, wrap='word', state='disabled')
        log.pack(fill='x', padx=14, pady=(8, 0))

        def say(msg):
            log.configure(state='normal')
            log.insert('end', msg + '\n')
            log.see('end')
            log.configure(state='disabled')

        def verify():
            ok, msg = core.nexus_validate(v_key.get().strip())
            say(('✓ ' if ok else '✗ ') + msg)

        def save():
            cfg2 = core.load_cfg()
            cfg2['nexusKey'] = v_key.get().strip()
            cfg2['nexusGame'] = v_dom.get().strip() or core.NEXUS_DOMAIN_DEFAULT
            cfg2['hidePak'] = bool(v_pak.get())
            core.save_cfg(cfg2)
            self.log('设置已保存（key 已' + ('填' if cfg2['nexusKey'] else '清空') + '，'
                     + ('隐藏' if cfg2['hidePak'] else '显示') + ' pak 行）')
            self.refresh_all()
            win.destroy()

        bar = ttk.Frame(win)
        bar.pack(side='bottom', fill='x', padx=14, pady=10)
        ttk.Button(bar, text='验证 key', command=verify).pack(side='left')
        ttk.Button(bar, text='保存', command=save).pack(side='right')
        ttk.Button(bar, text='取消', command=win.destroy).pack(side='right', padx=8)

    def _pick_variant(self, vs):
        """包里有好几套时，弹窗让人选。返回选中的名字；取消返回 None。"""
        win = tk.Toplevel(self)
        win.title('这个包里有好几套')
        win.geometry('520x300')
        win.transient(self)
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
        m = self._sel_mod()
        if not m:
            return
        game = self.v_game.get().strip()
        if not os.path.isdir(game):
            messagebox.showerror('游戏目录不对', f'这个目录不存在：{game}')
            return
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

    def _do_install(self, m, game, dry, variant=None):
        try:
            if dry:
                writes, skipped, note = core.plan(m['path'], game, variant)
                self.log(f'[干跑] {m["name"]}：{note}')
                for w in writes:
                    self.log(f'   {"覆盖" if w["action"] == "overwrite" else "新增"} {w["rel"]}')
                self.set_status('干跑完成，没写任何文件')
                return
            ok, msg, rec = core.install(m['path'], game, variant=variant)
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
            self.after(0, self.refresh_all)

    def uninstall(self):
        s = self.lb_done.curselection()
        if not s:
            messagebox.showinfo('选一个', '先在右边选一个已装的')
            return
        item = self.right_items[s[0]]
        if not item.get('tracked'):
            messagebox.showinfo('撤不了这一项',
                                f'「{item["name"]}」不是这个工具装的（没有安装记录），'
                                f'所以不知道该还原成什么。\n\n它多半是手动或别的管理器装的；'
                                f'要撤得手动删，或者先用这个工具重装一次接管它。')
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
        if not messagebox.askyesno('确认卸载', f'撤掉「{rec.get("label", key)}」？\n会删掉它加的文件，并把覆盖过的还原回去。'):
            return
        game = self.v_game.get().strip()
        self.run_bg(self._do_uninstall, key, game)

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
    app.refresh_all()
    # 起来就自己查一遍状态（放后台线程，别卡住窗口）
    app.after(800, app.check_updates)
    app.mainloop()


if __name__ == '__main__':
    main()
