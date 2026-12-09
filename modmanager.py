"""MOD マネージャー（入れた MOD の管理をまとめた画面）

一覧（検索・絞り込み・タグ・並べ替え）と、選んだ MOD の「概要・設定・ログ」、MOD 全体の設定（プロファイル・
通知・自動更新・書き出しと読み込み・作る人向け）をまとめている。中身の処理は earo.py にある。
"""

import os
import re
import tkinter as tk
import zipfile
from datetime import date
from tkinter import filedialog, messagebox, simpledialog, ttk

import core
import earo

FONT = "Yu Gothic UI"
BODY_FONT = "SunValleyBodyFont"
FILTERS = {"all": "すべて", "on": "動作中", "off": "オフ", "problem": "エラー・許可待ち", "snoozed": "今日はオフ"}
SORTS = {"order": "表示の順番", "name": "名前", "status": "状態", "cost": "重い順", "author": "作者"}


def jp(text):
    """日本語の前後の空白を消す（Tk は空白でしか折り返さないため。app.jp と同じ）"""
    return re.sub(r"(?<=[^\x00-\x7f]) | (?=[^\x00-\x7f])", "", str(text))


# ===== MOD を入れる（ドロップ・ファイル選択・書き出しの読み込み） =====
def install_paths(app, paths, parent):
    """ドロップ・ファイル選択された MOD を確認してから入れる"""
    loader = app.earo
    plans, errors = [], []
    for p in paths:
        try:
            plans.append(loader.inspect(p))
        except earo.InstallError as e:
            errors.append(f"・{os.path.basename(p.rstrip(chr(92) + '/'))}: {e}")
    if not plans:
        messagebox.showerror("MOD の追加", "追加できませんでした。\n\n" + "\n".join(errors), parent=parent)
        return []
    msg = "次の MOD を追加して、オンにしますか？\n\n"
    msg += "\n".join(f"・{pl.mod_id}" + ("（同じ名前の MOD を入れ替え。前の版は残します）" if pl.exists else "") for pl in plans)
    msg += "\n\nMOD はこのアプリと同じ権限で動くプログラムです。信頼できる人が作ったものだけ追加してください。"
    if errors:
        msg += "\n\n追加できないもの:\n" + "\n".join(errors)
    if not messagebox.askyesno("MOD の追加", msg, icon="warning", parent=parent):
        return []
    failed, done = [], []
    for pl in plans:
        try:
            done.append(loader.install(pl))
        except (OSError, zipfile.BadZipFile, earo.InstallError) as e:
            failed.append(f"・{pl.mod_id}: {e}")
    broken = [m for m in done if m.status in ("error", "permission")]
    if failed or broken:
        text = "\n".join(failed + [f"・{m.name}: {m.error or earo.STATUS_TEXT.get(m.status)}" for m in broken])
        messagebox.showwarning("MOD の追加", "うまく追加できなかった MOD があります。\n\n" + text, parent=parent)
    return done


def ask_permission(parent, mod, missing):
    """使う前の許可のダイアログ → 許可したら True"""
    lines = [f"・{earo.PERMISSION_TEXT.get(p, p)}" for p in missing]
    msg = f"MOD「{mod.name}」は、次のことをします。\n\n" + "\n".join(lines)
    if "danger" in missing:
        _, blocks = mod.scan()
        msg += "\n\n⚠ 強い権限の例:\n" + "\n".join(f"  {b[:70]}" for b in blocks[:3])
        msg += "\n\n強い権限を使う MOD は、PC を壊したり情報を盗んだりできます。中身を確認できない場合は許可しないでください。"
    msg += "\n\n許可して、この MOD をオンにしますか？（あとで MOD マネージャーで確認できます）"
    return messagebox.askyesno("MOD を使う前の確認", msg, icon="warning", parent=parent)


# ===== 画面 =====
class ManagerWindow(tk.Toplevel):
    def __init__(self, app, decorate=None):
        super().__init__(app.root)
        self.app = app
        self.loader = app.earo
        self.selected_id = None
        self._log_key = None
        s = app.root.winfo_fpixels("1i") / 96
        self.px = lambda n: int(n * s)
        self.title("MOD マネージャー - WorkMonitor")
        self.iconphoto(False, app.icon_photo)
        self.geometry(f"{self.px(1060)}x{self.px(700)}")
        self.minsize(self.px(860), self.px(560))
        self.protocol("WM_DELETE_WINDOW", self.close)

        outer = ttk.Frame(self, padding=14)
        outer.pack(fill="both", expand=True)
        self._build_top(outer)
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True, pady=(10, 0))
        self._build_list(body)
        self._build_detail(body)

        self.bind("<Escape>", lambda e: self.close())
        if decorate:
            decorate(self)
        self.loader.on_change = self.refresh
        self.refresh()

    def close(self):
        if self.loader.on_change == self.refresh:
            self.loader.on_change = None
        self.app.manager = None
        self.destroy()

    # ---- 上（プロファイル・全体） ----
    def _build_top(self, parent):
        top = ttk.Frame(parent)
        top.pack(fill="x")
        ttk.Label(top, text="🧩 MOD マネージャー", font=(FONT, 15, "bold")).pack(side="left")
        ttk.Label(top, text=f"  {earo.LOADER_NAME} {earo.LOADER_VERSION}", foreground=self.app.sub_color).pack(side="left")
        ttk.Button(top, text="📁 フォルダ", command=self._open_dir).pack(side="right")
        ttk.Button(top, text="ファイルから追加…", command=self._pick).pack(side="right", padx=6)
        ttk.Button(top, text="🧩 MOD ストア", style="Accent.TButton", command=self.app.open_store).pack(side="right")

        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(10, 0))
        self.v_on = tk.BooleanVar(value=self.loader.settings.get("enabled", True))
        ttk.Checkbutton(row, text="MOD を読み込む", variable=self.v_on, style="Switch.TCheckbutton",
                        command=lambda: self.loader.set_enabled(self.v_on.get()),
                        state="disabled" if self.loader.safe_mode else "normal").pack(side="left")
        if self.loader.safe_mode:
            ttk.Label(row, text="  セーフモード（MOD を読み込んでいません）", foreground="#d9534f").pack(side="left")
        ttk.Label(row, text="プロファイル").pack(side="left", padx=(24, 6))
        self.v_profile = tk.StringVar()
        self.c_profile = ttk.Combobox(row, textvariable=self.v_profile, state="readonly", width=16, font=BODY_FONT)
        self.c_profile.pack(side="left")
        self.c_profile.bind("<<ComboboxSelected>>", lambda e: self._apply_profile())
        ttk.Button(row, text="いまの状態を保存", command=self._save_profile).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="新しく作る…", command=self._new_profile).pack(side="left", padx=6)
        ttk.Button(row, text="削除", command=self._delete_profile).pack(side="left")
        self.l_summary = ttk.Label(row, text="", foreground=self.app.sub_color)
        self.l_summary.pack(side="right")

    # ---- 左（一覧） ----
    def _build_list(self, parent):
        left = ttk.Frame(parent, width=self.px(430))
        left.pack(side="left", fill="both")
        left.pack_propagate(False)
        self.v_q = tk.StringVar()
        e = ttk.Entry(left, textvariable=self.v_q, font=BODY_FONT)
        e.pack(fill="x")
        self.v_q.trace_add("write", lambda *a: self.refresh())
        ttk.Label(left, text="🔍 名前・作者・説明・タグで探す", foreground=self.app.sub_color).pack(anchor="w", pady=(2, 6))
        f = ttk.Frame(left)
        f.pack(fill="x")
        self.v_filter = tk.StringVar(value=FILTERS["all"])
        self.v_tag = tk.StringVar(value="（タグ）")
        self.v_sort = tk.StringVar(value=SORTS["order"])
        for var, values, w in ((self.v_filter, list(FILTERS.values()), 13), (self.v_tag, ["（タグ）"], 10),
                               (self.v_sort, list(SORTS.values()), 10)):
            c = ttk.Combobox(f, textvariable=var, values=values, state="readonly", width=w, font=BODY_FONT)
            c.pack(side="left", padx=(0, 6))
            c.bind("<<ComboboxSelected>>", lambda ev: self.refresh())
            if var is self.v_tag:
                self.c_tag = c
        tf = ttk.Frame(left)
        tf.pack(fill="both", expand=True, pady=(8, 0))
        cols = ("name", "status", "cost")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for c, text, w in zip(cols, ("MOD", "状態", "重さ"), (210, 120, 70)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=self.px(w), anchor="w" if c != "cost" else "e")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._select())
        self.tree.tag_configure("bad", foreground="#d9534f")
        self.tree.tag_configure("dim", foreground=self.app.sub_color)
        ttk.Label(left, text="重さ = 直近 1 分間に MOD の処理にかかった時間", foreground=self.app.sub_color,
                  font=BODY_FONT).pack(anchor="w", pady=(4, 0))

    # ---- 右（選んだ MOD・全体の設定） ----
    def _build_detail(self, parent):
        self.nb = ttk.Notebook(parent)
        self.nb.pack(side="left", fill="both", expand=True, padx=(14, 0))
        self.t_info = ttk.Frame(self.nb, padding=14)
        self.t_settings = ttk.Frame(self.nb, padding=14)
        self.t_log = ttk.Frame(self.nb, padding=10)
        self.t_global = ttk.Frame(self.nb, padding=14)
        self.nb.add(self.t_info, text="概要")
        self.nb.add(self.t_settings, text="設定")
        self.nb.add(self.t_log, text="ログ")
        self.nb.add(self.t_global, text="MOD 全体の設定")
        self.log_text = tk.Text(self.t_log, wrap="char", relief="flat", font=BODY_FONT,
                                bg="#2b2b2b" if self.app.dark else "#ffffff", fg="#d6d9df" if self.app.dark else "#30343c",
                                padx=6, pady=4)
        self.log_text.pack(fill="both", expand=True)
        self._build_global()

    def _clear(self, frame):
        for w in frame.winfo_children():
            w.destroy()

    # ---- 一覧の表示 ----
    def visible(self):
        q = [w for w in self.v_q.get().lower().split() if w]
        want = next(k for k, v in FILTERS.items() if v == self.v_filter.get())
        tag = self.v_tag.get()
        result = []
        for mod in self.loader.mods.values():
            tags = self.loader.tags_of(mod)
            text = f"{mod.name} {mod.id} {mod.info.get('author', '')} {mod.info.get('description', '')} {' '.join(tags)}".lower()
            if not all(w in text for w in q):
                continue
            if tag not in ("（タグ）", "") and tag not in tags:
                continue
            st = mod.status
            if want == "on" and st != "on" or want == "off" and st not in ("off", "waiting") \
                    or want == "problem" and st not in ("error", "stopped", "permission") or want == "snoozed" and st != "snoozed":
                continue
            result.append(mod)
        sort = next(k for k, v in SORTS.items() if v == self.v_sort.get())
        if sort == "order":
            result = self.loader.ordered(result)
        elif sort == "name":
            result.sort(key=lambda m: m.name.lower())
        elif sort == "status":
            rank = {"error": 0, "stopped": 0, "permission": 1, "on": 2, "snoozed": 3, "waiting": 4, "off": 5}
            result.sort(key=lambda m: (rank.get(m.status, 9), m.name.lower()))
        elif sort == "cost":
            result.sort(key=lambda m: -m.cost_ms())
        else:
            result.sort(key=lambda m: (m.info.get("author", ""), m.name.lower()))
        return result

    def refresh(self):
        if not self.winfo_exists():
            return
        mods = self.visible()
        tree = self.tree
        keep = set(m.id for m in mods)
        for iid in set(tree.get_children()) - keep:
            tree.delete(iid)
        for i, mod in enumerate(mods):
            cost = mod.cost_ms() if mod.loaded else None
            values = (mod.name, earo.STATUS_TEXT.get(mod.status, mod.status), "" if cost is None else f"{cost} ms")
            tag = ("bad",) if mod.status in ("error", "stopped", "permission") else ("dim",) if mod.status != "on" else ()
            if tree.exists(mod.id):
                tree.item(mod.id, values=values, tags=tag)
                tree.move(mod.id, "", i)
            else:
                tree.insert("", i, iid=mod.id, values=values, tags=tag)
        # タグとプロファイルの選択肢
        tags = sorted({t for m in self.loader.mods.values() for t in self.loader.tags_of(m)})
        self.c_tag.configure(values=["（タグ）"] + tags)
        profiles = sorted(self.loader.profiles())
        self.c_profile.configure(values=profiles)
        self.v_profile.set(self.loader.settings.get("profile", "") if self.loader.settings.get("profile") in profiles else "")
        total = len(self.loader.mods)
        on = sum(1 for m in self.loader.mods.values() if m.status == "on")
        self.l_summary.configure(text=f"{total} 個のうち {on} 個が動作中")
        if self.selected_id and tree.exists(self.selected_id) and tree.selection() != (self.selected_id,):
            tree.selection_set(self.selected_id)
        self._show()

    def _select(self):
        sel = self.tree.selection()
        new = sel[0] if sel else None
        if new != self.selected_id:
            self.selected_id = new
            self._shown_key = None
            self._show()

    def select(self, mod_id):
        self.selected_id = mod_id
        self._shown_key = None
        if self.tree.exists(mod_id):
            self.tree.selection_set(mod_id)
            self.tree.see(mod_id)
        self._show()

    # ---- 選んだ MOD ----
    def _show(self):
        mod = self.loader.mods.get(self.selected_id)
        key = None if not mod else (mod.id, mod.status, mod.error, mod.loaded and len(mod.api._actions),
                                    mod.loaded and len(mod.api._settings), tuple(self.loader.tags_of(mod)),
                                    self.loader.is_active(mod.id), bool(self.loader._get("mute", {}).get(mod.id)),
                                    len(self.loader.backups(mod.id)) if mod else 0, mod.info.get("version"))
        if key != getattr(self, "_shown_key", None):
            self._shown_key = key
            self._render_info(mod)
            self._render_settings(mod)
        self._render_log(mod)

    def _render_info(self, mod):
        f = self.t_info
        self._clear(f)
        L = self.loader
        if not mod:
            ttk.Label(f, text="左の一覧から MOD を選んでください。\nMOD がなければ「🧩 MOD ストア」から入れられます。",
                      foreground=self.app.sub_color, justify="left").pack(anchor="w")
            return
        wrap = self.px(520)
        head = ttk.Frame(f)
        head.pack(fill="x")
        ttk.Label(head, text=mod.name, font=(FONT, 14, "bold")).pack(side="left")
        ttk.Label(head, text=f"  v{mod.info.get('version') or '?'} ・ {mod.info.get('author') or '作者不明'} ・ {mod.id}",
                  foreground=self.app.sub_color).pack(side="left", pady=(4, 0))
        color = "#d9534f" if mod.status in ("error", "stopped", "permission") else "#22a06b" if mod.status == "on" else self.app.sub_color
        ttk.Label(f, text=earo.STATUS_TEXT.get(mod.status, mod.status) + (f"　{mod.error}" if mod.error and mod.status != "on" else ""),
                  foreground=color, wraplength=wrap, justify="left").pack(anchor="w", pady=(4, 0))
        ttk.Label(f, text=jp(mod.info.get("description") or "（説明はありません）"), wraplength=wrap, justify="left") \
            .pack(anchor="w", pady=(8, 0))
        reqs = mod.info.get("requires", [])
        if reqs:
            names = [L.mods[r].name if r in L.mods else f"{r}（入っていません）" for r in reqs]
            ttk.Label(f, text="必要な MOD: " + "、".join(names), foreground=self.app.sub_color).pack(anchor="w", pady=(4, 0))
        deps = [m.name for m in L.mods.values() if mod.id in m.info.get("requires", [])]
        if deps:
            ttk.Label(f, text="この MOD を使う MOD: " + "、".join(deps), foreground=self.app.sub_color).pack(anchor="w")

        # 操作
        b = ttk.Frame(f)
        b.pack(fill="x", pady=(12, 0))
        active = L.is_active(mod.id)
        ttk.Button(b, text="オフにする" if active else "オンにする", style="TButton" if active else "Accent.TButton",
                   command=lambda: L.set_active(mod, not active)).pack(side="left")
        snoozed = mod.status == "snoozed"
        ttk.Button(b, text="今日だけオフを取り消す" if snoozed else "💤 今日だけオフ",
                   command=lambda: L.snooze(mod, not snoozed), state="normal" if active else "disabled").pack(side="left", padx=6)
        ttk.Button(b, text="再読み込み", command=lambda: L.reload(mod)).pack(side="left")
        ttk.Button(b, text="削除…", command=lambda: self._remove(mod)).pack(side="right")
        b2 = ttk.Frame(f)
        b2.pack(fill="x", pady=(6, 0))
        ttk.Label(b2, text="表示の順番").pack(side="left")
        ttk.Button(b2, text="↑ 上へ", width=6, command=lambda: L.move(mod, -1)).pack(side="left", padx=(6, 0))
        ttk.Button(b2, text="↓ 下へ", width=6, command=lambda: L.move(mod, 1)).pack(side="left", padx=4)
        v_mute = tk.BooleanVar(value=bool(L._get("mute", {}).get(mod.id)))
        ttk.Checkbutton(b2, text="この MOD の通知を出さない", variable=v_mute,
                        command=lambda: L.set_mute(mod, v_mute.get())).pack(side="right")

        # 表示する場所（枠ごと）
        keys = L.panel_keys(mod)
        if keys:
            p = ttk.Frame(f)
            p.pack(fill="x", pady=(6, 0))
            ttk.Label(p, text="枠を出す場所").pack(side="left")
            for i, key in enumerate(keys):
                title = mod.api._panels[i][0] or mod.name
                v = tk.StringVar(value=earo.PLACES[L.place_of(key)])
                c = ttk.Combobox(p, textvariable=v, values=list(earo.PLACES.values()), state="readonly", width=10,
                                 font=BODY_FONT)
                if len(keys) > 1:
                    ttk.Label(p, text=f" {title[:10]}:").pack(side="left")
                c.pack(side="left", padx=(6, 0))
                c.bind("<<ComboboxSelected>>", lambda e, k=key, var=v: L.set_place(
                    k, next(x for x, y in earo.PLACES.items() if y == var.get())))

        # この MOD が行うこと（使う前の許可）
        perms, blocks = L.permissions(mod)
        granted = set(L._get("granted", {}).get(mod.id, []))
        box = ttk.LabelFrame(f, text="この MOD が行うこと", padding=10)
        box.pack(fill="x", pady=(12, 0))
        if not perms:
            ttk.Label(box, text="通信・ファイル操作なし", foreground="#22a06b").pack(anchor="w")
        for perm in perms:
            text = earo.PERMISSION_TEXT.get(perm, perm)
            mark = ("✓ 許可済み" if perm in granted else "🔒 未許可") if perm in earo.SENSITIVE else ""
            fg = "#d9534f" if perm == "danger" else "#e2a03f" if perm in earo.SENSITIVE else ""
            ttk.Label(box, text=f"・{text}  {mark}", foreground=fg, wraplength=wrap, justify="left").pack(anchor="w")
        if mod.status == "permission":
            ttk.Button(box, text="確認して許可する…", style="Accent.TButton",
                       command=lambda: L.set_active(mod, True)).pack(anchor="w", pady=(6, 0))

        # タグ・前の版・自動更新
        t = ttk.Frame(f)
        t.pack(fill="x", pady=(12, 0))
        ttk.Label(t, text="タグ").pack(side="left")
        v_tags = tk.StringVar(value="、".join(L._get("tags", {}).get(mod.id, [])))
        ttk.Entry(t, textvariable=v_tags, width=22, font=BODY_FONT).pack(side="left", padx=6)
        ttk.Button(t, text="保存", command=lambda: L.set_tags(mod, re.split(r"[、,，\s]+", v_tags.get()))).pack(side="left")
        if mod.info.get("tags"):
            ttk.Label(t, text="  MOD のタグ: " + "、".join(mod.info["tags"]), foreground=self.app.sub_color).pack(side="left")
        backups = L.backups(mod.id)
        rec = L._get("store", {}).get(mod.id)
        if backups or rec:
            r = ttk.Frame(f)
            r.pack(fill="x", pady=(8, 0))
            if backups:
                ttk.Label(r, text="前の版").pack(side="left")
                choices = [f"v{x['version']}（{x['time']}）" for x in backups]
                v_b = tk.StringVar(value=choices[0])
                ttk.Combobox(r, textvariable=v_b, values=choices, state="readonly", width=24, font=BODY_FONT) \
                    .pack(side="left", padx=6)
                ttk.Button(r, text="この版に戻す…", command=lambda: self._rollback(mod, backups[choices.index(v_b.get())])) \
                    .pack(side="left")
            if rec:
                v_pin = tk.BooleanVar(value=bool(rec.get("pinned")))

                def pin():
                    rec["pinned"] = v_pin.get()
                    core.save_config(self.app.config)
                ttk.Checkbutton(r, text="📌 自動更新しない", variable=v_pin, command=pin).pack(side="right")

        # MOD のボタン
        if mod.loaded and mod.api._actions:
            a = ttk.LabelFrame(f, text="MOD の操作", padding=10)
            a.pack(fill="x", pady=(12, 0))
            for text_, func in mod.api._actions:
                ttk.Button(a, text=text_, command=lambda m=mod, fn=func: self.loader._call(m, fn)) \
                    .pack(side="left", padx=(0, 6))
        if blocks:
            ttk.Label(f, text=jp("⚠ 公開の自動審査では不合格になる書き方があります: " + blocks[0][:80]), foreground="#d9534f",
                      wraplength=wrap, justify="left").pack(anchor="w", pady=(10, 0))

    def _render_settings(self, mod):
        f = self.t_settings
        self._clear(f)
        if not mod:
            return
        if not mod.loaded:
            ttk.Label(f, text="MOD をオンにすると、設定が出ます。", foreground=self.app.sub_color).pack(anchor="w")
            return
        specs = mod.api._settings
        if not specs:
            ttk.Label(f, text=jp("この MOD には設定がありません。\n（MOD を作る人は api.setting で設定を登録すると、ここに入力欄が並びます）"),
                      foreground=self.app.sub_color, justify="left").pack(anchor="w")
            return
        vars_ = {}
        grid = ttk.Frame(f)
        grid.pack(fill="x")
        for row, (key, spec) in enumerate(specs.items()):
            value = mod.api.get_setting(key)
            ttk.Label(grid, text=spec["label"]).grid(row=row * 2, column=0, sticky="w", pady=(6, 0))
            kind = spec["kind"]
            if kind == "bool":
                v = tk.BooleanVar(value=bool(value))
                w = ttk.Checkbutton(grid, variable=v, style="Switch.TCheckbutton")
            elif kind == "choice":
                v = tk.StringVar(value=str(value))
                w = ttk.Combobox(grid, textvariable=v, values=[str(c) for c in spec["choices"]], state="readonly",
                                 width=20, font=BODY_FONT)
            elif kind in ("int", "float"):
                v = tk.StringVar(value=str(value))
                lo = spec["min"] if spec["min"] is not None else -10 ** 9
                hi = spec["max"] if spec["max"] is not None else 10 ** 9
                w = ttk.Spinbox(grid, textvariable=v, from_=lo, to=hi, increment=1 if kind == "int" else 0.5, width=12,
                                font=BODY_FONT)
            else:
                v = tk.StringVar(value=str(value))
                w = ttk.Entry(grid, textvariable=v, width=30, font=BODY_FONT)
            w.grid(row=row * 2, column=1, sticky="w", padx=(12, 0), pady=(6, 0))
            if spec["note"]:
                ttk.Label(grid, text=jp(spec["note"]), foreground=self.app.sub_color, wraplength=self.px(420),
                          justify="left").grid(row=row * 2 + 1, column=1, sticky="w", padx=(12, 0))
            vars_[key] = v
        msg = ttk.Label(f, text="")

        def save():
            values = {}
            for key, spec in specs.items():
                raw = vars_[key].get()
                try:
                    if spec["kind"] == "int":
                        raw = int(float(raw))
                    elif spec["kind"] == "float":
                        raw = float(raw)
                    elif spec["kind"] == "choice":
                        raw = next((c for c in spec["choices"] if str(c) == raw), spec["default"])
                    elif spec["kind"] == "str":
                        raw = str(raw)
                except ValueError:
                    msg.configure(text=f"「{spec['label']}」は数字で入力してください。", foreground="#d9534f")
                    return
                if spec["kind"] in ("int", "float"):
                    if spec["min"] is not None and raw < spec["min"] or spec["max"] is not None and raw > spec["max"]:
                        msg.configure(text=f"「{spec['label']}」は {spec['min']}〜{spec['max']} にしてください。",
                                      foreground="#d9534f")
                        return
                values[key] = raw
            changed = mod.api._set_settings(values)
            msg.configure(text=f"保存しました（{len(changed)} 個変更）", foreground="#22a06b")

        def reset():
            for key, spec in specs.items():
                v = vars_[key]
                v.set(spec["default"] if spec["kind"] == "bool" else str(spec["default"]))

        b = ttk.Frame(f)
        b.pack(fill="x", pady=(14, 0))
        ttk.Button(b, text="保存", style="Accent.TButton", command=save).pack(side="left")
        ttk.Button(b, text="初期値に戻す", command=reset).pack(side="left", padx=8)
        msg.pack(anchor="w", pady=(8, 0))

    def _render_log(self, mod):
        lines = list(mod.logs) if mod else []
        key = (mod.id if mod else None, len(lines), lines[-1] if lines else "")
        if key == self._log_key:
            return
        self._log_key = key
        t = self.log_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("end", "\n".join(lines[-300:]))
        t.see("end")
        t.configure(state="disabled")

    # ---- MOD 全体の設定 ----
    def _build_global(self):
        f = self.t_global
        L = self.loader
        sub = self.app.sub_color

        # 通知
        n = ttk.LabelFrame(f, text="MOD の通知", padding=10)
        n.pack(fill="x")
        q = L._get("quiet", {"on": False, "start": "22:00", "end": "07:00"})
        self.v_quiet = tk.BooleanVar(value=q.get("on", False))
        self.v_qs = tk.StringVar(value=q.get("start", "22:00"))
        self.v_qe = tk.StringVar(value=q.get("end", "07:00"))
        r = ttk.Frame(n)
        r.pack(fill="x")
        ttk.Checkbutton(r, text="おやすみ時間は MOD の通知を出さない", variable=self.v_quiet,
                        style="Switch.TCheckbutton", command=self._save_quiet).pack(side="left")
        ttk.Entry(r, textvariable=self.v_qs, width=6, font=BODY_FONT).pack(side="left", padx=(12, 4))
        ttk.Label(r, text="〜").pack(side="left")
        ttk.Entry(r, textvariable=self.v_qe, width=6, font=BODY_FONT).pack(side="left", padx=4)
        ttk.Button(r, text="保存", command=self._save_quiet).pack(side="left")
        ttk.Label(n, text=jp("同時にたくさんの MOD が通知したときは、1 つの通知にまとめます。止めた通知は下の履歴で見られます。"),
                  foreground=sub, wraplength=self.px(520), justify="left").pack(anchor="w", pady=(6, 0))
        ttk.Button(n, text="通知の履歴を見る", command=self._history).pack(anchor="w", pady=(6, 0))

        # 自動更新
        u = ttk.LabelFrame(f, text="MOD ストアから入れた MOD の更新", padding=10)
        u.pack(fill="x", pady=(12, 0))
        self.v_auto = tk.BooleanVar(value=L.settings.get("auto_update", False))
        ttk.Checkbutton(u, text="新しいバージョンを確かめる（1日1回）", variable=self.v_auto, style="Switch.TCheckbutton",
                        command=self._save_auto).pack(anchor="w")
        self.v_mode = tk.StringVar(value=L.settings.get("auto_update_mode", "auto"))
        r = ttk.Frame(u)
        r.pack(fill="x", padx=(48, 0))
        ttk.Radiobutton(r, text="自動で入れる", value="auto", variable=self.v_mode, command=self._save_auto).pack(side="left")
        ttk.Radiobutton(r, text="知らせるだけ（差分を見てから入れる）", value="ask", variable=self.v_mode,
                        command=self._save_auto).pack(side="left", padx=12)
        ttk.Label(u, text=jp("入れ替える前の版は 3 つまで残るので、調子が悪くなったら「概要」の「前の版」から戻せます。"),
                  foreground=sub, wraplength=self.px(520), justify="left").pack(anchor="w", pady=(6, 0))

        # 書き出し・読み込み
        x = ttk.LabelFrame(f, text="書き出しと読み込み（PC を移すとき）", padding=10)
        x.pack(fill="x", pady=(12, 0))
        ttk.Label(x, text=jp("入れた MOD・MOD のデータ・MOD の設定（オン・オフ、プロファイル、表示の順番など）を 1 つの zip にします。"),
                  foreground=sub, wraplength=self.px(520), justify="left").pack(anchor="w")
        r = ttk.Frame(x)
        r.pack(fill="x", pady=(6, 0))
        ttk.Button(r, text="書き出す…", command=self._export).pack(side="left")
        ttk.Button(r, text="読み込む…", command=self._import).pack(side="left", padx=8)

        # 作る人向け
        d = ttk.LabelFrame(f, text="MOD を作る人向け", padding=10)
        d.pack(fill="x", pady=(12, 0))
        self.v_dev = tk.BooleanVar(value=L.settings.get("dev_reload", False))
        ttk.Checkbutton(d, text="MOD のファイルを保存したら、自動で読み込み直す", variable=self.v_dev,
                        style="Switch.TCheckbutton", command=self._save_dev).pack(anchor="w")
        r = ttk.Frame(d)
        r.pack(fill="x", pady=(6, 0))
        ttk.Button(r, text="作り方（modreadme.txt）", command=self._readme).pack(side="left")
        ttk.Button(r, text="すべて再読み込み", command=L.reload_all).pack(side="left", padx=8)

    def _save_quiet(self):
        ok = all(re.fullmatch(r"\d{1,2}:\d{2}", v.get().strip()) for v in (self.v_qs, self.v_qe))
        if not ok:
            messagebox.showerror("おやすみ時間", "時刻は「22:00」のように入力してください。", parent=self)
            return
        self.loader.settings["quiet"] = {"on": self.v_quiet.get(), "start": self.v_qs.get().strip().zfill(5),
                                         "end": self.v_qe.get().strip().zfill(5)}
        core.save_config(self.app.config)

    def _save_auto(self):
        self.loader.settings["auto_update"] = self.v_auto.get()
        self.loader.settings["auto_update_mode"] = self.v_mode.get()
        core.save_config(self.app.config)
        if self.v_auto.get():
            self.app.update_mods()

    def _save_dev(self):
        self.loader.settings["dev_reload"] = self.v_dev.get()
        for mod in self.loader.mods.values():
            mod.mtime = mod.signature()
        core.save_config(self.app.config)

    def _history(self):
        w = tk.Toplevel(self)
        w.title("MOD の通知の履歴")
        w.transient(self)
        cols = ("time", "mod", "text", "how")
        tree = ttk.Treeview(w, columns=cols, show="headings", height=18)
        for c, t, width in zip(cols, ("時刻", "MOD", "内容", "どうしたか"), (90, 140, 380, 110)):
            tree.heading(c, text=t)
            tree.column(c, width=self.px(width), anchor="w")
        for when, mod, title, text, how in reversed(self.loader.history):
            tree.insert("", "end", values=(when, mod, text.replace("\n", " "), how))
        tree.pack(fill="both", expand=True, padx=10, pady=10)
        if not self.loader.history:
            ttk.Label(w, text="まだ通知はありません（アプリを起動してからの分だけ残ります）").pack(pady=(0, 10))

    # ---- 操作 ----
    def _remove(self, mod):
        if not messagebox.askyesno("MOD の削除", f"「{mod.name}」を削除しますか？\n"
                                   "MOD のファイルを消します。消した版は「前の版」に残るので、あとで戻すこともできます"
                                   "（MOD が保存したデータも残ります）。", icon="warning", parent=self):
            return
        try:
            self.loader.remove(mod)
        except OSError as e:
            messagebox.showerror("MOD の削除", f"削除できませんでした。\n{e}", parent=self)

    def _rollback(self, mod, backup):
        if not messagebox.askyesno("前の版に戻す", f"「{mod.name}」を v{backup['version']}（{backup['time']}）に戻しますか？\n"
                                   "いまの版は「前の版」に残ります。ストアから入れた MOD は「自動更新しない」になります。",
                                   parent=self):
            return
        try:
            restored = self.loader.rollback(mod, backup)
            messagebox.showinfo("前の版に戻す", f"v{restored.info.get('version') or backup['version']} に戻しました。", parent=self)
        except (OSError, earo.InstallError) as e:
            messagebox.showerror("前の版に戻す", f"戻せませんでした。\n{e}", parent=self)

    def _pick(self):
        paths = filedialog.askopenfilenames(parent=self, title="追加する MOD を選んでください",
                                            filetypes=[("MOD（.py / .zip）", "*.py *.zip"), ("すべてのファイル", "*.*")])
        if paths:
            done = install_paths(self.app, list(paths), self)
            if done:
                self.select(done[-1].id)

    def _open_dir(self):
        os.makedirs(earo.MODS_DIR, exist_ok=True)
        os.startfile(earo.MODS_DIR)

    def _readme(self):
        path = os.path.join(earo.MODS_DIR, earo.README_NAME)
        try:
            if not os.path.isfile(path):
                self.loader.prepare()
            os.startfile(path)
        except OSError as e:
            messagebox.showerror("MOD の作り方", f"開けませんでした。\n{e}", parent=self)

    def _export(self):
        path = filedialog.asksaveasfilename(parent=self, title="MOD を書き出す", defaultextension=".zip",
                                            initialfile=f"WorkMonitor-MOD-{date.today():%Y%m%d}.zip",
                                            filetypes=[("zip", "*.zip")])
        if not path:
            return
        try:
            n = self.loader.export_zip(path)
            messagebox.showinfo("MOD を書き出す", f"{n} 個の MOD と設定を書き出しました。\n{path}", parent=self)
        except OSError as e:
            messagebox.showerror("MOD を書き出す", f"書き出せませんでした。\n{e}", parent=self)

    def _import(self):
        path = filedialog.askopenfilename(parent=self, title="書き出した MOD の zip を選んでください",
                                          filetypes=[("zip", "*.zip")])
        if not path:
            return
        try:
            ids, meta = self.loader.inspect_export(path)
        except (earo.InstallError, ValueError) as e:
            messagebox.showerror("MOD を読み込む", str(e), parent=self)
            return
        same = [i for i in ids if i in self.loader.mods]
        msg = (f"{len(ids)} 個の MOD と、MOD の設定を読み込みますか？"
               f"（{meta.get('exported', '')[:10]} に書き出したもの）\n\n" + "、".join(ids[:20]) + ("…" if len(ids) > 20 else ""))
        if same:
            msg += f"\n\n同じ名前の MOD が {len(same)} 個あります。入れ替えます（いまの版は「前の版」に残します）。"
        msg += "\n\nMOD はプログラムです。自分で書き出したものなど、信頼できるものだけ読み込んでください。"
        if not messagebox.askyesno("MOD を読み込む", msg, icon="warning", parent=self):
            return
        try:
            done = self.loader.import_zip(path)
            messagebox.showinfo("MOD を読み込む", f"{len(done)} 個の MOD を読み込みました。", parent=self)
        except (OSError, earo.InstallError, zipfile.BadZipFile) as e:
            messagebox.showerror("MOD を読み込む", f"読み込めませんでした。\n{e}", parent=self)

    # ---- プロファイル ----
    def _apply_profile(self):
        name = self.v_profile.get()
        if name:
            self.loader.apply_profile(name)

    def _save_profile(self):
        name = self.v_profile.get() or self.loader.settings.get("profile", "")
        if not name:
            return self._new_profile()
        self.loader.save_profile(name)
        messagebox.showinfo("プロファイル", f"いまのオン・オフを「{name}」に保存しました。", parent=self)

    def _new_profile(self):
        name = simpledialog.askstring("プロファイル", "名前（例: 作業用・休日用）", parent=self)
        if name and name.strip():
            self.loader.save_profile(name)
            self.refresh()

    def _delete_profile(self):
        name = self.v_profile.get()
        if name and messagebox.askyesno("プロファイル", f"「{name}」を削除しますか？（MOD は消えません）", parent=self):
            self.loader.delete_profile(name)
