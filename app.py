"""作業監視ツール（GUI 版）

ウィンドウを閉じてもタスクトレイに常駐して記録を続ける。
設定（放置判定・アプリ別ルール・オーバーレイ・Discord）はアプリ内の設定画面から変更できる。
"""

import copy
import ctypes
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
import winreg
import zipfile
from datetime import date
from tkinter import messagebox, ttk

import sv_ttk
from PIL import ImageTk

import app_icon
import cloud
import core
import dnd
import earo
import modmanager
import modstore
import updater
from dashboard import build_dashboard
from overlay import Overlay

try:
    import pystray
except ImportError:
    pystray = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
PROTOCOL_KEY = r"Software\Classes\workmonitor"   # 導入リンク workmonitor://install/<名前>
# 2 つ目に起動された WorkMonitor（リンクを開いたとき）が、動いている方へ依頼を渡すファイル
OPEN_REQUEST_PATH = os.path.join(core.DATA_DIR, "open_request.json")
DISCORD_PORTAL_URL = "https://discord.com/developers/applications"
FONT = "Yu Gothic UI"
EXCLUDED_COLOR = "#e2a03f"
UPDATE_INTERVAL_MS = 24 * 60 * 60 * 1000  # アップデート確認の間隔（1日）
SYNC_INTERVAL_MS = 5 * 60 * 1000           # クラウド同期の間隔（5分）
THEMES = {"system": "Windows に合わせる", "light": "ライト", "dark": "ダーク"}
MODS_TAB = 5                               # 設定画面の Mods タブの位置
BODY_FONT = "SunValleyBodyFont"  # sv_ttk の本文フォント（入力欄もこれに揃える）


# ===== Windows 連携 =====
def launch_command():
    """自動起動に登録するコマンド（exe 版 / Python 版の両対応）"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}" --minimized'


def register_protocol():
    """workmonitor:// のリンクを開いたら、この WorkMonitor が起動するように登録する（このユーザーだけ）"""
    exe = launch_command().replace(" --minimized", "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:WorkMonitor")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROTOCOL_KEY + r"\shell\open\command") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, f'{exe} --open "%1"')


def set_autostart(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, core.APP_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, core.APP_NAME)
            except FileNotFoundError:
                pass


def acquire_single_instance():
    """二重起動を防ぐ。すでに起動していれば None を返す"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = k32.CreateMutexW(None, False, f"{core.APP_NAME}_SingleInstance")
    ERROR_ALREADY_EXISTS = 183
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def windows_uses_dark_mode():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def dark_title_bar(window, dark):
    """タイトルバーもテーマに合わせる（Windows 11）"""
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except (AttributeError, OSError):
        pass


def jp(text):
    """日本語の前後の空白を消す（Tk は空白でしか折り返さず、変な位置で改行されるため）"""
    return re.sub(r"(?<=[^\x00-\x7f]) | (?=[^\x00-\x7f])", "", text)


def fmt_hms(sec):
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def fmt_hm(sec):
    sec = int(sec)
    return f"{sec // 3600}時間{sec % 3600 // 60:02d}分"


def fmt_goal(minutes):
    h, m = divmod(int(minutes), 60)
    return (f"{h}時間" if h else "") + (f"{m}分" if m or not h else "")


# ===== 削除の確認 =====
class DangerConfirm(tk.Toplevel):
    """決まった文を入力 → 同意にチェック → 5秒待つ → ボタンを3回押す、で初めて実行する確認画面

    途中で入力やチェックを変えたら最初からやり直し。on_done には、キャンセルなら None、
    実行なら options の選択結果（dict）を渡す。
    """
    WAIT_SEC = 5
    PRESSES = 3

    def __init__(self, parent, app, title, desc, phrase, action, options=(), on_done=None):
        super().__init__(parent)
        self.app, self.phrase, self.action, self.on_done = app, phrase, action, on_done
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        self.iconphoto(False, app.icon_photo)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        f = ttk.Frame(self, padding=20)
        f.pack(fill="both", expand=True)
        wrap = int(app.wrap * 0.8)
        ttk.Label(f, text=title, font=(FONT, 13, "bold"), foreground="#d9534f").pack(anchor="w")
        ttk.Label(f, text=jp(desc), foreground=app.sub_color, wraplength=wrap, justify="left").pack(anchor="w", pady=(6, 10))

        self.options = {}
        for key, label, default, enabled in options:
            var = tk.BooleanVar(value=default and enabled)
            ttk.Checkbutton(f, text=label, variable=var, command=self._update,
                            state="normal" if enabled else "disabled").pack(anchor="w", pady=2)
            self.options[key] = var

        ttk.Label(f, text=f"確認のため「{phrase}」と入力してください").pack(anchor="w", pady=(12, 4))
        self.v_text = tk.StringVar()
        entry = ttk.Entry(f, font=BODY_FONT, textvariable=self.v_text, width=40)
        entry.pack(fill="x")
        # 貼り付けではなく、自分で打ってもらう
        for seq in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>", "<Button-2>", "<Button-3>"):
            entry.bind(seq, lambda e: "break")
        self.v_text.trace_add("write", lambda *a: self._update())
        self.v_agree = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="内容を理解し、削除に同意します", variable=self.v_agree, command=self._update) \
            .pack(anchor="w", pady=(10, 0))

        b = ttk.Frame(f)
        b.pack(fill="x", pady=(16, 0))
        self.b_ok = ttk.Button(b, command=self._press)
        self.b_ok.pack(side="right")
        ttk.Button(b, text="キャンセル", command=self._cancel).pack(side="right", padx=8)

        self.ready = False
        self.left = 0
        self.presses = self.PRESSES
        self._after = None
        self._render()
        dark_title_bar(self, app.dark)
        self.bind("<Escape>", lambda e: self._cancel())
        self.grab_set()
        entry.focus_set()

    def _conditions_met(self):
        any_option = not self.options or any(v.get() for v in self.options.values())
        return self.v_text.get() == self.phrase and self.v_agree.get() and any_option

    def _update(self):
        ok = self._conditions_met()
        if ok and not self.ready:          # 条件がそろった時点から5秒数える
            self.ready, self.presses, self.left = True, self.PRESSES, self.WAIT_SEC
            self._after = self.after(1000, self._tick)
        elif not ok and self.ready:        # 崩れたら最初から
            self.ready, self.presses, self.left = False, self.PRESSES, 0
            if self._after:
                self.after_cancel(self._after)
                self._after = None
        self._render()

    def _tick(self):
        self.left -= 1
        self._after = self.after(1000, self._tick) if self.left > 0 else None
        self._render()

    def _render(self):
        if not self.ready:
            self.b_ok.configure(text="入力と同意をしてください", state="disabled")
        elif self.left > 0:
            self.b_ok.configure(text=f"あと {self.left} 秒お待ちください", state="disabled")
        else:
            self.b_ok.configure(text=f"{self.action}（あと {self.presses} 回押す）", state="normal")

    def _press(self):
        if not self.ready or self.left > 0:
            return
        self.presses -= 1
        if self.presses > 0:
            self._render()
            return
        result = {k: v.get() for k, v in self.options.items()}
        self.destroy()
        if self.on_done:
            self.on_done(result)

    def _cancel(self):
        if self._after:
            self.after_cancel(self._after)
        self.destroy()
        if self.on_done:
            self.on_done(None)


# ===== 設定画面 =====
class SettingsDialog(tk.Toplevel):
    def __init__(self, app, tab=0):
        super().__init__(app.root)
        self.app = app
        self.cfg = copy.deepcopy(app.config)   # 保存するまでは本体の設定を変えない
        self.title("設定 - WorkMonitor")
        self.resizable(False, False)
        self.transient(app.root)
        self.iconphoto(False, app.icon_photo)
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill="both", expand=True)
        self._tab_general()
        self._tab_apps()
        self._tab_overlay()
        self._tab_discord()
        self._tab_account()
        self._tab_mods()
        self.nb.select(tab)

        b = ttk.Frame(outer)
        b.pack(fill="x", pady=(14, 0))
        ttk.Button(b, text="キャンセル", command=self.cancel).pack(side="right")
        ttk.Button(b, text="保存", style="Accent.TButton", command=self.save).pack(side="right", padx=8)

        dark_title_bar(self, app.dark)
        dnd.enable(self, self.install_mods)
        self.bind("<Escape>", lambda e: self.cancel())
        self.grab_set()
        self.focus_set()

    def _page(self, title, desc):
        f = ttk.Frame(self.nb, padding=18)
        self.nb.add(f, text=title)
        ttk.Label(f, text=jp(desc), foreground=self.app.sub_color, wraplength=self.app.wrap, justify="left") \
            .pack(anchor="w", pady=(0, 12))
        return f

    def _row(self, parent, label, widget_factory, note=None):
        r = ttk.Frame(parent)
        r.pack(fill="x", pady=5)
        ttk.Label(r, text=label).pack(side="left")
        w = widget_factory(r)
        w.pack(side="right")
        if note:
            ttk.Label(parent, text=jp(note), foreground=self.app.sub_color, wraplength=self.app.wrap, justify="left") \
                .pack(anchor="w", pady=(0, 4))
        return w

    def _switch(self, parent, text, var, command=None, note=None):
        ttk.Checkbutton(parent, text=text, variable=var, style="Switch.TCheckbutton", command=command) \
            .pack(anchor="w", pady=5)
        if note:
            ttk.Label(parent, text=jp(note), foreground=self.app.sub_color, wraplength=self.app.wrap, justify="left") \
                .pack(anchor="w", padx=(48, 0), pady=(0, 4))

    # ---- 一般 ----
    def _tab_general(self):
        f = self._page("一般", "目標・記録のしかた・起動の設定です。")
        self.v_goal = tk.StringVar(value=f"{self.cfg['daily_goal_min'] / 60:g}")
        self._row(f, "1日の目標（時間）",
                  lambda p: ttk.Spinbox(p, font=BODY_FONT, from_=0, to=16, increment=0.5, width=8, textvariable=self.v_goal),
                  note="達成すると通知でお知らせし、連続で達成した日数も数えます。0 にすると目標なし。")
        self.v_idle = tk.StringVar(value=str(self.cfg["idle_threshold_sec"]))
        self._row(f, "無操作で「休憩中」にするまでの秒数",
                  lambda p: ttk.Spinbox(p, font=BODY_FONT, from_=10, to=3600, increment=10, width=8, textvariable=self.v_idle),
                  note="キーボードやマウスをこの秒数さわらないと、作業時間を止めます。読み物が多いなら長めに。")
        ttk.Separator(f).pack(fill="x", pady=10)
        self.v_autostart = tk.BooleanVar(value=self.cfg["autostart"])
        self._switch(f, "Windows の起動時に自動で起動する", self.v_autostart)
        self.v_top = tk.BooleanVar(value=self.cfg["always_on_top"])
        self._switch(f, "メイン画面を常に一番上に表示する", self.v_top)
        self.v_theme = tk.StringVar(value=THEMES.get(self.cfg["theme"], THEMES["system"]))
        self._row(f, "テーマ", lambda p: ttk.Combobox(p, font=BODY_FONT, textvariable=self.v_theme,
                                                     values=list(THEMES.values()), width=18, state="readonly"))
        self.v_update = tk.BooleanVar(value=self.cfg["update_check"])
        self._switch(f, "新しいバージョンが出たら知らせる", self.v_update,
                     note="1日に1回、GitHub の公開ページに最新版の番号を問い合わせます（記録は送りません）。")
        ttk.Separator(f).pack(fill="x", pady=10)
        r = ttk.Frame(f)
        r.pack(fill="x")
        ttk.Button(r, text="記録フォルダを開く", command=self.open_data_dir).pack(side="left")
        ttk.Button(r, text="今すぐアップデートを確認", command=lambda: self.app.check_update(manual=True)) \
            .pack(side="left", padx=8)
        ttk.Label(r, text=f"バージョン {core.APP_VERSION}", foreground=self.app.sub_color).pack(side="right")
        ttk.Separator(f).pack(fill="x", pady=10)
        d = ttk.Frame(f)
        d.pack(fill="x")
        ttk.Label(d, text="作業の記録を削除します（この PC・クラウドを選べます。設定とアカウントは残ります）",
                  foreground=self.app.sub_color).pack(side="left")
        ttk.Button(d, text="記録をすべて削除…", command=self._delete_data).pack(side="right")

    def open_data_dir(self):
        os.makedirs(core.DATA_DIR, exist_ok=True)
        os.startfile(core.DATA_DIR)

    # ---- アプリ別 ----
    def _tab_apps(self):
        f = self._page("アプリ別", "アプリごとに、作業に数えるか・カテゴリ・Discord に出す文言を決められます。"
                                  "一覧から選んで、下で変更してください。")
        # 作業時間に含めるアプリの決め方
        mode = ttk.Frame(f)
        mode.pack(fill="x", pady=(0, 8))
        ttk.Label(mode, text="作業時間に含めるアプリ:").pack(side="left")
        self.v_mode = tk.StringVar(value=self.cfg.get("count_mode", "all"))
        ttk.Radiobutton(mode, text="選んだアプリだけ", value="selected", variable=self.v_mode,
                        command=self._mode_changed).pack(side="left", padx=(12, 0))
        ttk.Radiobutton(mode, text="「数えない」にしたアプリ以外すべて", value="all", variable=self.v_mode,
                        command=self._mode_changed).pack(side="left", padx=(12, 0))
        self.l_mode = ttk.Label(f, text="", wraplength=self.app.wrap, justify="left")
        self.l_mode.pack(anchor="w", pady=(0, 8))
        cols = ("name", "category", "count", "discord")
        tf = ttk.Frame(f)
        tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", height=7, selectmode="browse")
        for c, text, w in zip(cols, ("アプリ", "カテゴリ", "作業に数える", "Discord の表示"), (170, 120, 90, 160)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, anchor="center" if c == "count" else "w")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._load_selected())

        # 編集欄
        ed = ttk.LabelFrame(f, text="選んだアプリの設定", padding=12)
        ed.pack(fill="x", pady=(12, 0))
        self.v_name = tk.StringVar()
        self.v_cat = tk.StringVar()
        self.v_count = tk.BooleanVar()
        self.v_dtext = tk.StringVar()
        self.l_exe = ttk.Label(ed, text="（一覧から選んでください）", foreground=self.app.sub_color)
        self.l_exe.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))
        ttk.Label(ed, text="表示名").grid(row=1, column=0, sticky="w")
        self.e_name = ttk.Entry(ed, font=BODY_FONT, textvariable=self.v_name, width=20)
        self.e_name.grid(row=1, column=1, sticky="w", padx=(8, 16), pady=3)
        ttk.Label(ed, text="カテゴリ").grid(row=1, column=2, sticky="w")
        self.c_cat = ttk.Combobox(ed, font=BODY_FONT, textvariable=self.v_cat, width=16, values=core.all_categories(self.cfg))
        self.c_cat.grid(row=1, column=3, sticky="w", padx=(8, 0), pady=3)
        ttk.Label(ed, text="Discord の表示").grid(row=2, column=0, sticky="w")
        self.e_dtext = ttk.Entry(ed, font=BODY_FONT, textvariable=self.v_dtext, width=20)
        self.e_dtext.grid(row=2, column=1, sticky="w", padx=(8, 16), pady=3)
        self.sw_count = ttk.Checkbutton(ed, text="作業に数える", variable=self.v_count, style="Switch.TCheckbutton")
        self.sw_count.grid(row=2, column=2, columnspan=2, sticky="w")
        ttk.Label(ed, text="Discord の表示が空欄なら「作業中」と出ます（例: プログラミング中、お絵かき中）",
                  foreground=self.app.sub_color).grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.b_reset = ttk.Button(ed, text="初期値に戻す", command=self._reset_selected)
        self.b_reset.grid(row=4, column=0, columnspan=4, sticky="w", pady=(8, 0))

        add = ttk.Frame(f)
        add.pack(fill="x", pady=(10, 0))
        ttk.Label(add, text="一覧にないアプリを追加（exe 名）").pack(side="left")
        self.v_add = tk.StringVar()
        ttk.Button(add, text="追加", command=self._add_app).pack(side="right")
        ttk.Entry(add, font=BODY_FONT, textvariable=self.v_add, width=20).pack(side="right", padx=8)

        self._loading = False
        self._selected = None
        for v in (self.v_name, self.v_cat, self.v_count, self.v_dtext):
            v.trace_add("write", lambda *a: self._store_selected())
        self._set_editor_state(False)
        self._fill_tree()
        self._update_mode_hint()

    def _mode_changed(self):
        self.cfg["count_mode"] = self.v_mode.get()
        selected = self._selected
        self._fill_tree(select=selected)
        if selected:
            self._load_selected()
        self._update_mode_hint()

    def _update_mode_hint(self):
        if self.cfg.get("count_mode") == "selected":
            n = len(self.cfg.get("included_apps", []))
            text = (f"いま {n} 個のアプリを数えています。一覧で選んで「作業に数える」をオンにしたアプリだけが作業時間になります。"
                    if n else "まだ数えるアプリがありません。一覧から作業に使うアプリを選んで「作業に数える」をオンにしてください。")
            color = self.app.sub_color if n else "#d9534f"
        else:
            text = "ゲームや動画サイトなど、数えたくないアプリは「作業に数える」をオフにしてください。"
            color = self.app.sub_color
        self.l_mode.configure(text=jp(text), foreground=color)

    def _fill_tree(self, select=None):
        self.tree.delete(*self.tree.get_children())
        apps = core.recent_apps() | {k for k in self.cfg["app_rules"]}
        # 大文字小文字違いの重複をまとめる
        uniq = {}
        for a in apps:
            uniq.setdefault(a.lower(), a)
        rows = sorted(uniq.values(), key=lambda a: (not core.app_info(self.cfg, a)["count"],
                                                   core.app_info(self.cfg, a)["name"].lower()))
        for a in rows:
            self.tree.insert("", "end", iid=a.lower(), values=self._row_values(a))
        if select and self.tree.exists(select.lower()):
            self.tree.selection_set(select.lower())
            self.tree.see(select.lower())

    def _row_values(self, app):
        i = core.app_info(self.cfg, app)
        return (i["name"], i["category"], "✓ 数える" if i["count"] else "✗ 数えない", i["discord"] or "（作業中）")

    def _set_editor_state(self, enabled):
        state = "normal" if enabled else "disabled"
        for w in (self.e_name, self.e_dtext, self.sw_count, self.b_reset):
            w.configure(state=state)
        self.c_cat.configure(state=state)

    def _load_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        key = sel[0]
        info = core.app_info(self.cfg, key)
        self._loading = True
        self._selected = key
        self.v_name.set(info["name"])
        self.v_cat.set(info["category"])
        self.v_count.set(info["count"])
        self.v_dtext.set(info["discord"])
        self._loading = False
        self.l_exe.configure(text=f"対象: {key}")
        self._set_editor_state(True)

    def _store_selected(self):
        if self._loading or not self._selected:
            return
        key = self._selected
        rule = {
            "name": self.v_name.get().strip() or core.app_info({}, key)["name"],
            "category": self.v_cat.get().strip() or core.UNCATEGORIZED,
            "discord": self.v_dtext.get().strip(),
        }
        if self.cfg.get("count_mode") == "selected":
            # 「選んだアプリだけ」のときは、数えるアプリの一覧を変える（もう一方の方式の設定は残す）
            included = set(self.cfg.get("included_apps", []))
            (included.add if self.v_count.get() else included.discard)(key)
            self.cfg["included_apps"] = sorted(included)
            prev = self.cfg["app_rules"].get(key, {})
            if "count" in prev:
                rule["count"] = prev["count"]
            self._update_mode_hint()
        else:
            rule["count"] = bool(self.v_count.get())
        self.cfg["app_rules"][key] = rule
        self.tree.item(key, values=self._row_values(key))
        self.c_cat.configure(values=core.all_categories(self.cfg))

    def _reset_selected(self):
        if self._selected:
            self.cfg["app_rules"].pop(self._selected, None)
            self.tree.item(self._selected, values=self._row_values(self._selected))
            self._load_selected()
            self.cfg["app_rules"].pop(self._selected, None)  # 読み込みで書き戻された分も消す

    def _add_app(self):
        name = self.v_add.get().strip()
        if not name:
            return
        if not name.lower().endswith(".exe"):
            name += ".exe"
        key = name.lower()
        self.cfg["app_rules"].setdefault(key, {k: v for k, v in core.app_info(self.cfg, key).items()})
        if self.cfg.get("count_mode") == "selected":
            # わざわざ追加するのは数えたいアプリなので、そのまま数える側に入れる
            self.cfg["included_apps"] = sorted(set(self.cfg.get("included_apps", [])) | {key})
            self._update_mode_hint()
        self.v_add.set("")
        self._fill_tree(select=key)

    # ---- オーバーレイ ----
    def _tab_overlay(self):
        f = self._page("オーバーレイ", "画面の端に小さなタイマーを常に表示します。ゲームや全画面の作業中でも時間が見えます。"
                                     "ドラッグで移動、右クリックでメニュー、ダブルクリックでメイン画面を開きます。")
        o = self.cfg["overlay"]
        self.v_ov_on = tk.BooleanVar(value=o["enabled"])
        self.v_ov_alpha = tk.DoubleVar(value=round(o["opacity"] * 100))
        self.v_ov_size = tk.StringVar(value=o["size"])
        self.v_ov_app = tk.BooleanVar(value=o["show_app"])
        self.v_ov_through = tk.BooleanVar(value=o["click_through"])

        self._switch(f, "オーバーレイを表示する", self.v_ov_on, self._preview_overlay)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=8)
        ttk.Label(r, text="透明度").pack(side="left")
        self.l_alpha = ttk.Label(r, width=5)
        self.l_alpha.pack(side="right")
        ttk.Scale(r, from_=30, to=100, variable=self.v_ov_alpha, length=260,
                  command=lambda v: self._preview_overlay()).pack(side="right", padx=8)
        self._row(f, "大きさ", lambda p: self._size_box(p))
        self._switch(f, "アプリ名とカテゴリも表示する", self.v_ov_app, self._preview_overlay)
        self._switch(f, "クリックを透過する（後ろのウィンドウを操作できる）", self.v_ov_through, self._preview_overlay,
                     note="オンの間はオーバーレイをドラッグできません。動かすときは一度オフにしてください。")
        ttk.Button(f, text="位置を初期化（右上へ）", command=self._reset_overlay_pos).pack(anchor="w", pady=(8, 0))
        self._preview_overlay()

    def _size_box(self, parent):
        c = ttk.Combobox(parent, font=BODY_FONT, textvariable=self.v_ov_size, values=list(("小", "中", "大")), width=6, state="readonly")
        c.bind("<<ComboboxSelected>>", lambda e: self._preview_overlay())
        return c

    def _overlay_cfg(self):
        o = dict(self.cfg["overlay"])
        o.update({
            "enabled": self.v_ov_on.get(),
            "opacity": round(self.v_ov_alpha.get()) / 100,
            "size": self.v_ov_size.get(),
            "show_app": self.v_ov_app.get(),
            "click_through": self.v_ov_through.get(),
        })
        return o

    def _preview_overlay(self):
        """変更をその場でオーバーレイに反映（キャンセルで元に戻す）"""
        self.l_alpha.configure(text=f"{round(self.v_ov_alpha.get())}%")
        o = self._overlay_cfg()
        # 位置は本体側（ドラッグで動いた最新値）を使う
        o["x"], o["y"] = self.app.config["overlay"]["x"], self.app.config["overlay"]["y"]
        self.app.overlay.apply(o)

    def _reset_overlay_pos(self):
        self.app.config["overlay"]["x"] = self.app.config["overlay"]["y"] = None
        self._preview_overlay()

    # ---- Discord ----
    def _tab_discord(self):
        f = self._page("Discord", "Discord のプロフィールに「作業中 1:23:45 経過」のように表示します。"
                                 "PC 版の Discord アプリを起動しておく必要があります。")
        self.v_discord = tk.BooleanVar(value=self.cfg["discord_enabled"])
        self.v_client = tk.StringVar(value=self.cfg["discord_client_id"])
        self.v_show_app = tk.BooleanVar(value=self.cfg["discord_show_app"])
        self._switch(f, "Discord に作業時間を表示する", self.v_discord)
        self._row(f, "Application ID", lambda p: ttk.Entry(p, font=BODY_FONT, width=26, textvariable=self.v_client))
        steps = ("空欄なら組み込みの ID を使います。" if core.DEFAULT_DISCORD_CLIENT_ID else
                 "取得方法: ポータルで「New Application」を作成 → 表示される Application ID をコピーして貼り付け。"
                 "アプリに付けた名前が「〇〇をプレイ中」として表示されます。")
        ttk.Label(f, text=jp(steps), foreground=self.app.sub_color, wraplength=self.app.wrap, justify="left").pack(anchor="w")
        ttk.Button(f, text="Discord Developer Portal を開く",
                   command=lambda: webbrowser.open(DISCORD_PORTAL_URL)).pack(anchor="w", pady=(6, 10))
        self._switch(f, "Discord の表示にアプリ名を入れる（例:「作業中: VS Code」）", self.v_show_app,
                     note="アプリ別設定で Discord の表示を決めたアプリは、そちらが優先されます。フレンドに見える点に注意。")
        ttk.Separator(f).pack(fill="x", pady=10)
        self.l_dstatus = ttk.Label(f, text="")
        self.l_dstatus.pack(anchor="w")
        self._refresh_discord_status()

    def _refresh_discord_status(self):
        if self.winfo_exists():
            self.l_dstatus.configure(text=f"いまの状態: {self.app.monitor.discord_status}")
            self.after(1000, self._refresh_discord_status)

    # ---- アカウント ----
    def _tab_account(self):
        f = self._page("アカウント", "ログインすると記録がクラウドに同期され、ウェブサイトからも見られます（別の PC からも）。"
                                   "送るのは日ごと・アプリごとの合計時間と目標だけで、ウィンドウのタイトルは送りません。"
                                   "送る前にこの PC 上で暗号化（AES-256-GCM）するので、サーバーには暗号文しか残りません。"
                                   "鍵はパスワードから作るため、パスワードを再設定するとクラウドの記録は作り直しになります"
                                   "（この PC の記録から最大120日分を送り直します）。")
        self.v_sync = tk.BooleanVar(value=self.cfg["cloud_sync"])
        self.v_email = tk.StringVar(value=self.app.cloud.email)
        self.v_password = tk.StringVar()
        self.v_agree = tk.BooleanVar(value=False)
        self.acc = ttk.Frame(f)
        self.acc.pack(fill="both", expand=True)
        self.l_acc_msg = ttk.Label(f, text="", wraplength=self.app.wrap, justify="left")
        self.l_acc_msg.pack(anchor="w", pady=(10, 0))
        self._render_account()

    def _render_account(self):
        for w in self.acc.winfo_children():
            w.destroy()
        c = self.app.cloud
        if c.logged_in:
            ttk.Label(self.acc, text=f"ログイン中: {c.email}", font=(FONT, 11, "bold")).pack(anchor="w")
            self.l_last_sync = ttk.Label(self.acc, text=self.app.sync_text(), foreground=self.app.sub_color)
            self.l_last_sync.pack(anchor="w", pady=(4, 8))
            self._switch(self.acc, "記録をクラウドに同期する（5分ごと）", self.v_sync)
            b = ttk.Frame(self.acc)
            b.pack(fill="x", pady=(10, 0))
            self.b_sync = ttk.Button(b, text="今すぐ同期", style="Accent.TButton", command=self._sync_now)
            self.b_sync.pack(side="left")
            ttk.Button(b, text="ウェブサイトで見る", command=lambda: webbrowser.open(core.WEBSITE_URL + "app.html")) \
                .pack(side="left", padx=8)
            ttk.Button(b, text="ログアウト", command=self._sign_out).pack(side="right")
            ttk.Separator(self.acc).pack(fill="x", pady=12)
            d = ttk.Frame(self.acc)
            d.pack(fill="x")
            self._link(d, "利用規約", core.TERMS_URL).pack(side="left")
            ttk.Label(d, text=" ・ ").pack(side="left")
            self._link(d, "プライバシーポリシー", core.PRIVACY_URL).pack(side="left")
            self.b_delete = ttk.Button(d, text="アカウントを削除…", command=self._delete_account)
            self.b_delete.pack(side="right")
            ttk.Button(d, text="記録をすべて削除…", command=self._delete_data).pack(side="right", padx=8)
        else:
            self._row(self.acc, "メールアドレス", lambda p: ttk.Entry(p, font=BODY_FONT, width=30, textvariable=self.v_email))
            if c.notice:
                ttk.Label(self.acc, text=jp(c.notice), foreground=EXCLUDED_COLOR, wraplength=self.app.wrap) \
                    .pack(anchor="w", pady=(0, 6))
            self._row(self.acc, f"パスワード（登録は{cloud.MIN_PASSWORD_LENGTH}文字以上）",
                      lambda p: ttk.Entry(p, font=BODY_FONT, width=30, textvariable=self.v_password, show="●"))
            # 利用規約・プライバシーポリシーへの同意（登録時は必須。ログイン時も未同意の版があれば必要）
            agree = ttk.Frame(self.acc)
            agree.pack(fill="x", pady=(8, 0))
            ttk.Checkbutton(agree, variable=self.v_agree).pack(side="left")
            self._link(agree, "利用規約", core.TERMS_URL).pack(side="left")
            ttk.Label(agree, text="と").pack(side="left")
            self._link(agree, "プライバシーポリシー", core.PRIVACY_URL).pack(side="left")
            ttk.Label(agree, text="に同意する").pack(side="left")
            b = ttk.Frame(self.acc)
            b.pack(fill="x", pady=(10, 0))
            self.b_login = ttk.Button(b, text="ログイン", style="Accent.TButton", command=self._sign_in)
            self.b_login.pack(side="left")
            self.b_signup = ttk.Button(b, text="新しく登録", command=self._sign_up)
            self.b_signup.pack(side="left", padx=8)
            link = ttk.Label(b, text="パスワードを忘れた場合", foreground="#4f6bed", cursor="hand2")
            link.pack(side="right")
            link.bind("<Button-1>", lambda e: webbrowser.open(core.WEBSITE_URL + "app.html#forgot"))

    def _link(self, parent, text, url):
        link = ttk.Label(parent, text=text, foreground="#4f6bed", cursor="hand2")
        link.bind("<Button-1>", lambda e: webbrowser.open(url))
        return link

    # ---- 記録の削除 ----
    def _delete_data(self):
        logged_in = self.app.cloud.logged_in
        DangerConfirm(
            self, self.app, "記録をすべて削除",
            "選んだ場所の作業記録をすべて削除します。元に戻せません。設定・アカウント・暗号鍵は残ります。"
            "クラウドの記録だけを消す場合、そのままだと次の同期で PC の記録がまた送られるため、クラウド同期をオフにします。",
            "delete workmonitor alldata", "記録を削除",
            options=[
                ("local", "この PC の記録（logs フォルダ）", True, True),
                ("cloud", "クラウドに同期した記録と設定" + ("" if logged_in else "（ログインしていません）"),
                 logged_in, logged_in),
            ],
            on_done=self._do_delete_data)

    def _do_delete_data(self, choice):
        if not choice:
            return
        done_msgs = []
        if choice.get("local"):
            try:
                n = core.delete_local_logs()
            except OSError as e:
                messagebox.showerror("記録の削除", f"この PC の記録を削除できませんでした。\n{e}", parent=self)
                return
            self.app.monitor.reset_today()   # 記録中の分も捨てる
            self.app.after_data_deleted()
            done_msgs.append(f"この PC の記録を削除しました（{n} 日分）。")
        if not choice.get("cloud"):
            messagebox.showinfo("記録の削除", "\n".join(done_msgs), parent=self)
            return
        if not choice.get("local"):
            # PC の記録が残っているので、同期したままだとまた送られる → 同期をオフにする
            self.app.config["cloud_sync"] = False
            core.save_config(self.app.config)
            self.cfg["cloud_sync"] = False
            self.v_sync.set(False)
            done_msgs.append("クラウド同期をオフにしました（オンにすると、PC の記録がまた送られます）。")

        def done(n, err):
            if err:
                messagebox.showerror("記録の削除", f"クラウドの記録を削除できませんでした。\n{err}",
                                     parent=self if self.winfo_exists() else self.app.root)
                return
            messagebox.showinfo("記録の削除", "\n".join([f"クラウドの記録を削除しました（{n} 日分）。"] + done_msgs),
                                parent=self if self.winfo_exists() else self.app.root)
            if self.winfo_exists():
                self._render_account()
        self.app.run_cloud(self.app.cloud.delete_all_data, done)

    def _delete_account(self):
        DangerConfirm(
            self, self.app, "アカウントを削除",
            "アカウントを削除します。クラウドに同期した記録・暗号鍵・同意の記録がすべて削除され、元に戻せません。"
            "この PC の記録は残ります。",
            "delete workmonitor account", "アカウントを削除",
            on_done=lambda choice: choice is not None and self._do_delete_account())

    def _do_delete_account(self):
        self._busy(True, self.b_delete)
        self._acc_message("削除しています…")

        def done(_r, err):
            if not self.winfo_exists():
                return
            if err:
                self._busy(False, self.b_delete)
                self._acc_message(err, error=True)
                return
            self._render_account()
            self._acc_message("アカウントを削除しました。ご利用ありがとうございました。この PC の記録はそのまま使えます。")
        self.app.run_cloud(self.app.cloud.delete_account, done)

    def _acc_message(self, text, error=False):
        self.l_acc_msg.configure(text=jp(text), foreground="#d9534f" if error else self.app.sub_color)

    def _busy(self, busy, *buttons):
        for btn in buttons:
            if btn.winfo_exists():
                btn.configure(state="disabled" if busy else "normal")

    def _credentials(self):
        email, pw = self.v_email.get().strip(), self.v_password.get()
        if "@" not in email or not pw:
            self._acc_message("メールアドレスとパスワードを入力してください。", error=True)
            return None
        return email, pw

    def _sign_in(self):
        cred = self._credentials()
        if not cred:
            return
        self._busy(True, self.b_login, self.b_signup)
        self._acc_message("ログインしています…")

        def done(_r, err):
            if not self.winfo_exists():
                return
            self._busy(False, self.b_login, self.b_signup)
            if err:
                self._acc_message(err, error=True)
                return
            self.v_password.set("")
            self._render_account()
            if (self.app.cloud.session or {}).get("vault_reset"):
                self._acc_message("パスワードが変わっていたため暗号鍵を作り直しました。この PC の記録（最大120日分）を暗号化して送り直しています…")
            else:
                self._acc_message("ログインしました。これまでの記録（最大120日分）を暗号化して同期しています…")
            self.app.sync_now(full=True, done=self._sync_done)
        agreed = self.v_agree.get()
        self.app.run_cloud(lambda: self.app.cloud.sign_in(*cred, agreed=agreed), done)

    def _sign_up(self):
        cred = self._credentials()
        if not cred:
            return
        if len(cred[1]) < cloud.MIN_PASSWORD_LENGTH:
            self._acc_message(f"パスワードは{cloud.MIN_PASSWORD_LENGTH}文字以上にしてください（記録の暗号化の鍵にも使います）。",
                              error=True)
            return
        if not self.v_agree.get():
            self._acc_message("登録するには、利用規約とプライバシーポリシーへの同意が必要です。", error=True)
            return
        self._busy(True, self.b_login, self.b_signup)
        self._acc_message("登録しています…")

        def done(logged_in, err):
            if not self.winfo_exists():
                return
            self._busy(False, self.b_login, self.b_signup)
            if err:
                self._acc_message(err, error=True)
            elif logged_in:
                self.v_password.set("")
                self._render_account()
                self._acc_message("登録してログインしました。記録を同期しています…")
                self.app.sync_now(full=True, done=self._sync_done)
            else:
                self._acc_message(f"{cred[0]} に確認メールを送りました。メールのリンクを開いてから、ここでログインしてください。")
        self.app.run_cloud(lambda: self.app.cloud.sign_up(*cred), done)

    def _sync_now(self):
        self._busy(True, self.b_sync)
        self._acc_message("同期しています…")
        self.app.sync_now(full=True, done=self._sync_done)

    def _sync_done(self, _r, err):
        self.app.sync_error = err
        if not self.winfo_exists():
            return
        if hasattr(self, "b_sync"):
            self._busy(False, self.b_sync)
        if err:
            self._acc_message(err, error=True)
            if not self.app.cloud.logged_in:
                self._render_account()
        else:
            self._acc_message("同期しました。ウェブサイトにログインすると見られます。")
            if hasattr(self, "l_last_sync") and self.l_last_sync.winfo_exists():
                self.l_last_sync.configure(text=self.app.sync_text())

    def _sign_out(self):
        if not messagebox.askyesno("ログアウト", "ログアウトしますか？\nこの PC の記録は消えません。", parent=self):
            return

        def done(_r, _err):
            if self.winfo_exists():
                self._render_account()
                self._acc_message("ログアウトしました。")
        self.app.run_cloud(self.app.cloud.sign_out, done)

    # ---- Mods（Earo） ----
    def _tab_mods(self):
        loader = self.app.earo
        f = self._page("Mods", f"{earo.LOADER_NAME}（MOD ローダー）で、Python で書いた MOD を読み込んで機能を足せます。"
                               "入れた MOD のオン・オフ・設定・表示する場所・プロファイルなどは「MOD マネージャー」で、"
                               "公開中の MOD を入れるのは「MOD ストア」でできます。"
                               ".py ファイル・フォルダ・.zip をメイン画面にドラッグ＆ドロップしても追加できます。")
        ttk.Label(f, text=jp("⚠ MOD はこのアプリと同じ権限で動くプログラムです。信頼できる人が作ったものだけ入れてください。"
                             "通信やファイルの書き込みをする MOD は、初めてオンにするときに確認します。"),
                  foreground=EXCLUDED_COLOR, wraplength=self.app.wrap, justify="left").pack(anchor="w", pady=(0, 8))
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.v_mods_on = tk.BooleanVar(value=loader.settings.get("enabled", True))
        ttk.Checkbutton(top, text="MOD を読み込む", variable=self.v_mods_on, style="Switch.TCheckbutton",
                        command=lambda: (loader.set_enabled(self.v_mods_on.get()), self._mods_summary()),
                        state="disabled" if loader.safe_mode else "normal").pack(side="left")
        ttk.Label(top, text=f"{earo.LOADER_NAME} {earo.LOADER_VERSION}", foreground=self.app.sub_color).pack(side="right")
        if loader.safe_mode:
            ttk.Label(f, text="セーフモードで起動しているため、MOD を読み込んでいません。",
                      foreground="#d9534f").pack(anchor="w", pady=(4, 0))
        self.l_mods = ttk.Label(f, text="", wraplength=self.app.wrap, justify="left")
        self.l_mods.pack(anchor="w", pady=(10, 0))

        b = ttk.Frame(f)
        b.pack(fill="x", pady=(14, 0))
        ttk.Button(b, text="🧩 MOD マネージャー", style="Accent.TButton", command=self.app.open_manager).pack(side="left")
        ttk.Button(b, text="MOD ストア", command=self.app.open_store).pack(side="left", padx=8)
        ttk.Button(b, text="ファイルから追加…", command=self._pick_mods).pack(side="left")
        ttk.Button(b, text="作り方", command=self._open_mod_readme).pack(side="left", padx=8)

        what = ("MOD マネージャーでできること:\n"
                "・検索・絞り込み・タグ・並べ替え、オン・オフ、今日だけオフ、再読み込み、削除\n"
                "・MOD の設定、この MOD が行うこと（許可）、重さ、ログ\n"
                "・メイン画面の枠の順番と、出す場所（メイン画面・別の小窓・表示しない）\n"
                "・プロファイル（オン・オフの組み合わせを保存して切り替え）\n"
                "・前の版に戻す、通知のおやすみ時間・ミュート、自動更新、書き出しと読み込み")
        ttk.Label(f, text=what, foreground=self.app.sub_color, justify="left").pack(anchor="w", pady=(16, 0))
        self._mods_summary()

    def _mods_summary(self):
        if not getattr(self, "l_mods", None) or not self.l_mods.winfo_exists():
            return
        mods = self.app.earo.mods.values()
        on = sum(1 for m in mods if m.status == "on")
        bad = sum(1 for m in mods if m.status in ("error", "stopped", "permission"))
        text = f"{len(mods)} 個の MOD を入れていて、{on} 個が動作中です。"
        if bad:
            text += f"\n⚠ {bad} 個の MOD がエラーか許可待ちです（MOD マネージャーで確認できます）。"
        self.l_mods.configure(text=text, foreground="#d9534f" if bad else "")

    def _pick_mods(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(parent=self, title="追加する MOD を選んでください",
                                            filetypes=[("MOD（.py / .zip）", "*.py *.zip"), ("すべてのファイル", "*.*")])
        if paths:
            self.install_mods(list(paths))

    def _open_mod_readme(self):
        path = os.path.join(earo.MODS_DIR, earo.README_NAME)
        try:
            if not os.path.isfile(path):
                self.app.earo.prepare()
            os.startfile(path)
        except OSError as e:
            messagebox.showerror("MOD の作り方", f"開けませんでした。\n{e}", parent=self)

    def install_mods(self, paths):
        """ファイル選択された MOD を確認してから追加する"""
        modmanager.install_paths(self.app, paths, self)
        self._mods_summary()

    # ---- 保存 / キャンセル ----
    def save(self):
        try:
            idle = int(self.v_idle.get())
            if not 10 <= idle <= 3600:
                raise ValueError
        except ValueError:
            self.nb.select(0)
            messagebox.showerror("設定", "休憩中にするまでの秒数は 10〜3600 の数字で入力してください。", parent=self)
            return
        try:
            goal_min = round(float(self.v_goal.get()) * 60)
            if not 0 <= goal_min <= 24 * 60:
                raise ValueError
        except ValueError:
            self.nb.select(0)
            messagebox.showerror("設定", "1日の目標は 0〜24 の数字（時間）で入力してください。", parent=self)
            return
        client = self.v_client.get().strip()
        if client and not client.isdigit():
            self.nb.select(3)
            messagebox.showerror("設定", "Application ID は数字だけで入力してください。", parent=self)
            return

        cfg = self.cfg
        cfg.update({
            "idle_threshold_sec": idle,
            "daily_goal_min": goal_min,
            "update_check": self.v_update.get(),
            "autostart": self.v_autostart.get(),
            "always_on_top": self.v_top.get(),
            "theme": next(k for k, v in THEMES.items() if v == self.v_theme.get()),
            "count_mode": self.v_mode.get(),
            "cloud_sync": self.v_sync.get(),
            "discord_enabled": self.v_discord.get(),
            "discord_client_id": client,
            "discord_show_app": self.v_show_app.get(),
        })
        overlay = self._overlay_cfg()
        overlay["x"], overlay["y"] = self.app.config["overlay"]["x"], self.app.config["overlay"]["y"]
        cfg["overlay"] = overlay
        cfg["mods"] = copy.deepcopy(self.app.config["mods"])   # MOD のオン・オフはその場で保存済み
        cfg["collapsed"] = copy.deepcopy(self.app.config.get("collapsed", {}))   # ▽ で畳んだ見出しも同じ
        try:
            set_autostart(cfg["autostart"])
        except OSError as e:
            messagebox.showerror("設定", f"自動起動の設定に失敗しました。\n{e}", parent=self)
            return
        self.destroy()
        self.app.apply_config(cfg)
        # アプリ別ルールや目標が変わると過去の集計も変わるので送り直す
        if cfg["cloud_sync"]:
            self.app.sync_now(full=True)

    def cancel(self):
        self.app.overlay.apply(self.app.config["overlay"])  # プレビューを元に戻す
        self.destroy()


# ===== メイン画面 =====
class App:
    def __init__(self, start_minimized=False, open_url=None):
        self.config = core.load_config()
        self.monitor = core.Monitor(self.config)
        self.events = queue.Queue()  # タスクトレイ（別スレッド）からの操作
        self.settings = None
        self.manager = None           # MOD マネージャー
        self.store = None             # MOD ストア
        self.panel_windows = {}       # 別の小窓に出した MOD の枠: キー → Toplevel
        self.tray = None
        self.tray_state = None
        self.tray_notified = False
        self.update_info = None       # (バージョン, URL)
        self.cloud = cloud.Cloud()
        self.cloud_lock = threading.Lock()  # 通信は1つずつ
        self.sync_error = None
        self.today = date.today()
        self.streak_base = core.goal_streak_before(self.config, self.today)

        self.root = tk.Tk()
        self.root.title("WorkMonitor")
        self.root.resizable(False, False)
        self._apply_theme()
        self.wrap = int(560 * self.root.winfo_fpixels("1i") / 96)  # 説明文の折り返し幅

        self.icon_photo = ImageTk.PhotoImage(app_icon.make_image(64))
        self.root.iconphoto(True, self.icon_photo)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.earo = earo.Earo(self)   # MOD は画面ができてから読み込む
        self._build()
        self.root.bind_all("<MouseWheel>", self._mod_wheel, add="+")
        dark_title_bar(self.root, self.dark)

        self.overlay = Overlay(self.root, self._overlay_moved, self.show,
                               lambda: self.open_settings(tab=2), lambda: self.set_overlay(False))
        self._apply_window_options()

        # exe を移動しても自動起動が切れないよう、起動のたびに登録し直す
        if self.config["autostart"]:
            try:
                set_autostart(True)
            except OSError:
                pass

        self.monitor.discord_filter = self.earo.discord_filter
        self.monitor.start()
        # MOD: 使う前の許可の確認は、いま前にある画面の上に出す
        self.earo.ask_permission = lambda mod, missing: modmanager.ask_permission(self._dialog_parent(), mod, missing)
        fails, loading = earo.Earo.boot_begin()
        if fails >= 2 and not self.earo.safe_mode:
            self._boot_guard(loading)
        self.earo.load_all()
        self.root.after(30000, earo.Earo.boot_ok)   # 30 秒動いたら、起動は成功
        dnd.enable(self.root, self._on_drop)
        if open_url:
            self.root.after(1500, lambda: self.handle_open_url(open_url))
        self._start_tray()
        if start_minimized and self.tray:
            self.root.withdraw()
        self.tick()
        # 通知はタスクトレイの準備ができてから
        self.root.after(5000, self._check_weekly)
        self.root.after(8000, self._scheduled_update_check)
        self.root.after(10000, lambda: self._scheduled_sync(days=7))  # 起動時はオフラインだった分も送る
        self.root.after(30000, self._scheduled_mod_update)

    # ---- テーマ ----
    def _theme_is_dark(self):
        theme = self.config.get("theme", "system")
        return windows_uses_dark_mode() if theme == "system" else theme == "dark"

    def _apply_theme(self):
        self.dark = self._theme_is_dark()
        sv_ttk.set_theme("dark" if self.dark else "light")
        self._setup_fonts()
        self.sub_color = "#9aa1ad" if self.dark else "#6b7280"
        self.bg = ttk.Style().lookup("TFrame", "background") or ("#1c1c1c" if self.dark else "#fafafa")

    def _rebuild(self):
        """テーマが変わったら画面を作り直す（色を直接指定している部品があるため）"""
        self._apply_theme()
        self.f_update.destroy()
        self.f_main.destroy()
        self._build()
        self._cats_key = None
        if self.update_info:
            self._on_update_result(self.update_info, False)
        dark_title_bar(self.root, self.dark)

    def _toggle_theme(self):
        self.config["theme"] = "light" if self.dark else "dark"
        self.apply_config(self.config)

    def _setup_fonts(self):
        # sv_ttk のフォントを日本語が読みやすいものに
        for name in tkfont.names(self.root):
            if name.startswith("SunValley") or name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
                tkfont.nametofont(name, self.root).configure(family=FONT)

    def _build(self):
        # アップデートのお知らせ（見つかったときだけ表示）
        self.f_update = ttk.Frame(self.root, padding=(22, 10, 22, 0))
        self.l_update = ttk.Label(self.f_update, text="", foreground="#4f6bed")
        self.l_update.pack(side="left")
        ttk.Button(self.f_update, text="ダウンロード", style="Accent.TButton",
                   command=lambda: webbrowser.open(self.update_info[1])).pack(side="right")

        f = ttk.Frame(self.root, padding=(22, 16, 22, 18))
        f.pack(fill="both", expand=True)
        self.f_main = f

        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="今日の作業時間", foreground=self.sub_color).pack(side="left")
        self.v_top = tk.BooleanVar(value=self.config["always_on_top"])
        ttk.Checkbutton(top, text="最前面", variable=self.v_top, style="Switch.TCheckbutton",
                        command=self._toggle_top).pack(side="right")
        ttk.Button(top, text="☀ ライト" if self.dark else "🌙 ダーク", command=self._toggle_theme) \
            .pack(side="right", padx=(0, 10))

        self.l_time = ttk.Label(f, text="0:00:00", font=("Segoe UI", 38, "bold"))
        self.l_time.pack(anchor="w", pady=(2, 0))

        # 状態表示（色つきの丸 + 文字）
        st = ttk.Frame(f)
        st.pack(fill="x")
        self.c_dot = tk.Canvas(st, width=14, height=14, highlightthickness=0, bg=self.bg)
        self.c_dot.pack(side="left", padx=(2, 8))
        self.l_state = ttk.Label(st, text="", font=(FONT, 11, "bold"))
        self.l_state.pack(side="left")
        self.l_state_sub = ttk.Label(f, text="", foreground=self.sub_color)
        self.l_state_sub.pack(anchor="w", pady=(2, 0))

        # 今日の目標
        self.f_goal = ttk.Frame(f)
        self.f_goal.pack(fill="x", pady=(12, 0))
        gh = ttk.Frame(self.f_goal)
        gh.pack(fill="x")
        self.l_goal = ttk.Label(gh, text="")
        self.l_goal.pack(side="left")
        self.l_streak = ttk.Label(gh, text="", foreground=EXCLUDED_COLOR)
        self.l_streak.pack(side="right")
        self.pb_goal = ttk.Progressbar(self.f_goal, maximum=100)
        self.pb_goal.pack(fill="x", pady=(6, 0))

        self._folds = {}   # 畳める見出し: キー → (見出しの文字, 中身, 見出しの frame, 表示する名前)

        # 今日のアプリ別（▽ で畳める）
        ttk.Separator(f).pack(fill="x", pady=12)
        apps = ttk.Frame(f)
        apps.pack(fill="x")
        body = ttk.Frame(apps)
        self.c_cats = tk.Canvas(body, width=340, height=10, highlightthickness=0, bg=self.bg)
        self.c_cats.pack(fill="x")
        self._cats_key = None
        # 幅が決まったら描き直す
        self.c_cats.bind("<Configure>", lambda e: setattr(self, "_cats_key", None))
        self.fold(apps, "apps", "今日のアプリ別", body)
        self._mods_anchor = apps   # MOD の見出しはこの下に出す

        # MOD が足す枠（MOD ごとに ▽ で畳める。高くなりすぎたらこの中だけスクロール）
        self._build_mod_section(f)

        ttk.Separator(f).pack(fill="x", pady=12)
        # 1段目: 記録を見る（この PC / ウェブ）、2段目: 表示と設定
        b = ttk.Frame(f)
        b.pack(fill="x")
        b.columnconfigure((0, 1), weight=1, uniform="btn")
        ttk.Button(b, text="📊 ダッシュボード", style="Accent.TButton", command=self.open_dashboard) \
            .grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=(0, 6))
        ttk.Button(b, text="🌐 ウェブで見る", style="Accent.TButton", command=self.open_web) \
            .grid(row=0, column=1, sticky="ew", padx=(3, 0), pady=(0, 6))
        self.v_overlay = tk.BooleanVar(value=self.config["overlay"]["enabled"])
        ttk.Checkbutton(b, text="🪟 オーバーレイ", variable=self.v_overlay, style="Toggle.TButton",
                        command=lambda: self.set_overlay(self.v_overlay.get())) \
            .grid(row=1, column=0, sticky="ew", padx=(0, 3))
        ttk.Button(b, text="⚙ 設定", command=self.open_settings).grid(row=1, column=1, sticky="ew", padx=(3, 0))

        # 連携の状態（押すと設定のそのタブが開く）
        self.l_discord = ttk.Label(f, text="", foreground=self.sub_color, font=BODY_FONT, cursor="hand2")
        self.l_discord.pack(anchor="w", pady=(12, 0))
        self.l_discord.bind("<Button-1>", lambda e: self.open_settings(tab=3))
        self.l_cloud = ttk.Label(f, text="", foreground=self.sub_color, font=BODY_FONT, cursor="hand2")
        self.l_cloud.pack(anchor="w", pady=(2, 0))
        self.l_cloud.bind("<Button-1>", lambda e: self.open_settings(tab=4))
        self.earo.render_panels()

    # ---- 畳める見出し（▽ / ▷） ----
    def is_folded(self, key):
        return bool(self.config.setdefault("collapsed", {}).get(key))

    def fold(self, parent, key, text, body, right=None, menu=None):
        """parent に「▽ 見出し」を置き、押すと body を畳んだり開いたりする。
        right は見出しの右に置く部品を作る関数、menu は見出しを右クリックしたときに呼ぶ関数"""
        head = ttk.Frame(parent)
        head.pack(fill="x")
        lbl = ttk.Label(head, foreground=self.sub_color, cursor="hand2")
        lbl.pack(side="left")
        lbl.bind("<Button-1>", lambda e: self.toggle_fold(key))
        if menu:
            for w in (head, lbl):
                w.bind("<Button-3>", menu)
        if right:
            right(head)
        self._folds[key] = (lbl, body, head, text)
        self._apply_fold(key)
        return head

    def set_fold_text(self, key, text):
        if key in self._folds:
            lbl, body, head, _ = self._folds[key]
            self._folds[key] = (lbl, body, head, text)
            self._apply_fold(key)

    def _apply_fold(self, key):
        lbl, body, head, text = self._folds[key]
        if not lbl.winfo_exists():
            self._folds.pop(key, None)
            return
        closed = self.is_folded(key)
        lbl.configure(text=f"{'▷' if closed else '▽'}  {text}")
        if closed:
            body.pack_forget()
        elif not body.winfo_manager():
            body.pack(fill="x", after=head, pady=(6, 0))

    def toggle_fold(self, key, closed=None):
        collapsed = self.config.setdefault("collapsed", {})
        closed = not self.is_folded(key) if closed is None else closed
        if closed:
            collapsed[key] = True
        else:
            collapsed.pop(key, None)
        core.save_config(self.config)
        if key in self._folds:
            self._apply_fold(key)

    def fold_all_mods(self, closed):
        for key in [k for k in self._folds if k.startswith("mod:")]:
            self.toggle_fold(key, closed)

    # ---- MOD の枠 ----
    def _build_mod_section(self, parent):
        self.f_mod_section = ttk.Frame(parent)
        self.f_mod_section.pack(fill="x")
        ttk.Separator(self.f_mod_section).pack(fill="x", pady=12)
        area = ttk.Frame(self.f_mod_section)
        self.mod_canvas = tk.Canvas(area, highlightthickness=0, bg=self.bg, height=1, width=1)
        self.mod_scroll = ttk.Scrollbar(area, orient="vertical", command=self.mod_canvas.yview)
        self.mod_canvas.configure(yscrollcommand=self.mod_scroll.set)
        self.mod_canvas.pack(side="left", fill="x", expand=True)
        self.f_mods = ttk.Frame(self.mod_canvas)
        win = self.mod_canvas.create_window(0, 0, window=self.f_mods, anchor="nw")
        self.f_mods.bind("<Configure>", lambda e: self._sync_mod_area())
        self.mod_canvas.bind("<Configure>", lambda e: self.mod_canvas.itemconfigure(win, width=e.width))

        def links(head):
            for text, closed in (("すべて畳む", True), ("すべて開く", False)):
                lk = ttk.Label(head, text=text, foreground="#4f6bed", cursor="hand2", font=BODY_FONT)
                lk.pack(side="right", padx=(10, 0))
                lk.bind("<Button-1>", lambda e, c=closed: self.fold_all_mods(c))
        self.fold(self.f_mod_section, "mods", "MOD", area, right=links)
        self.f_mod_section.pack_forget()   # MOD の枠ができたら出す（mods_rendered）

    def _sync_mod_area(self):
        """MOD の枠が高すぎるときは、画面の高さの 4 割までにしてスクロールにする"""
        h = self.f_mods.winfo_reqheight()
        limit = int(self.root.winfo_screenheight() * 0.4)
        self.mod_canvas.configure(height=max(1, min(h, limit)), width=max(1, self.f_mods.winfo_reqwidth()),
                                  scrollregion=(0, 0, 0, h))
        if h > limit:
            if not self.mod_scroll.winfo_manager():
                self.mod_scroll.pack(side="right", fill="y", padx=(4, 0))
        elif self.mod_scroll.winfo_manager():
            self.mod_scroll.pack_forget()
            self.mod_canvas.yview_moveto(0)

    def _mod_wheel(self, e):
        """MOD の枠の上でホイールを回したら、その中をスクロールする"""
        try:
            if self.mod_scroll.winfo_manager() and str(e.widget).startswith(str(self.mod_canvas)):
                self.mod_canvas.yview_scroll(int(-e.delta / 120) * 3, "units")
        except (tk.TclError, AttributeError):
            pass

    def panel_menu(self, e, mod, key):
        """MOD の枠の見出しを右クリックしたときのメニュー"""
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="開く" if self.is_folded(key) else "畳む", command=lambda: self.toggle_fold(key))
        m.add_command(label="↑ 上へ", command=lambda: self.earo.move(mod, -1))
        m.add_command(label="↓ 下へ", command=lambda: self.earo.move(mod, 1))
        m.add_separator()
        m.add_command(label="別の小窓で表示", command=lambda: self.earo.set_place(key, "window"))
        m.add_command(label="表示しない（MOD マネージャーで戻せます）", command=lambda: self.earo.set_place(key, "hidden"))
        m.add_command(label="💤 今日だけオフ", command=lambda: self.earo.snooze(mod, True))
        m.add_separator()
        m.add_command(label=f"MOD マネージャーで「{mod.name[:16]}」を開く", command=lambda: self.open_manager(mod.id))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def panel_window(self, key, title, mod):
        """MOD の枠を出す「別の小窓」→ 中身を入れる frame。閉じるとメイン画面に戻す"""
        win = self.panel_windows.get(key)
        if win is None or not win.winfo_exists():
            win = tk.Toplevel(self.root)
            win.title(f"{title} - WorkMonitor")
            win.iconphoto(False, self.icon_photo)
            geo = self.earo._get("windows", {}).get(key)
            if geo:
                win.geometry(geo)
            win.protocol("WM_DELETE_WINDOW", lambda: self.earo.set_place(key, "main"))
            win.attributes("-topmost", self.config.get("always_on_top", False))
            dark_title_bar(win, self.dark)
            self.panel_windows[key] = win
        for w in win.winfo_children():
            w.destroy()
        body = ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)
        return body

    def close_panel_windows(self, keep):
        closed = False
        for key, win in list(self.panel_windows.items()):
            if key in keep:
                continue
            if win.winfo_exists():
                self.earo._get("windows", {})[key] = win.geometry()   # 次に出すときも同じ場所に
                win.destroy()
                closed = True
            self.panel_windows.pop(key, None)
        if closed:
            core.save_config(self.config)

    def mods_rendered(self, count):
        """Earo が MOD の枠を作り直したあとに呼ぶ。枠がなければ MOD の見出しごと隠す"""
        if not getattr(self, "f_mod_section", None) or not self.f_mod_section.winfo_exists():
            return
        self.set_fold_text("mods", f"🧩 MOD（{count}）")
        if count and not self.f_mod_section.winfo_manager():
            self.f_mod_section.pack(fill="x", after=self._mods_anchor)
        elif not count and self.f_mod_section.winfo_manager():
            self.f_mod_section.pack_forget()
        self._sync_mod_area()

    # ---- 状態の描画 ----
    def _state_view(self):
        """(色, 見出し, 補足, オーバーレイの2行目)"""
        m = self.monitor
        info = core.app_info(self.config, m.app) if m.app else None
        if m.state == "working":
            app_sec = m.today_by_name().get(info["name"], 0)
            return (app_icon.GREEN, "作業中", f"{info['name']}（{info['category']}）・今日 {fmt_hm(app_sec)}",
                    f"{info['name']} · 今日 {fmt_hm(app_sec)}")
        if m.state == "excluded":
            if self.config.get("count_mode") == "selected" and not self.config.get("included_apps"):
                sub = "数えるアプリが未設定です（設定 → アプリ別 で選んでください）"
            else:
                sub = f"{info['name']} は作業時間に入りません"
            return (EXCLUDED_COLOR, "数えないアプリを使用中", sub, f"{info['name']}（対象外）")
        return (app_icon.GRAY, "休憩中", "キーボードやマウスを操作すると再開します", "休憩中")

    def _draw_categories(self):
        """今日のアプリ別の時間（上位5つ）"""
        cats = sorted(self.monitor.today_by_name().items(), key=lambda x: -x[1])
        key = tuple((c, int(s // 60)) for c, s in cats)
        if key == self._cats_key:
            return
        self._cats_key = key
        c = self.c_cats
        c.delete("all")
        dpi = self.root.winfo_fpixels("1i") / 96
        row = int(22 * dpi)
        if not cats:
            c.configure(height=row)
            c.create_text(0, row // 2, text="まだ記録がありません", anchor="w", fill=self.sub_color, font=BODY_FONT)
            return
        # 長いアプリ名は省略して、時間の列がつぶれないようにする
        cats = [(n if len(n) <= 16 else n[:15] + "…", s) for n, s in cats[:5]]
        width = int(c.winfo_width()) if c.winfo_width() > 10 else int(340 * dpi)
        # 列の幅は実際の文字幅から決める
        body = tkfont.nametofont(BODY_FONT, self.root)
        label_w = int(14 * dpi) + max(body.measure(cat) for cat, _ in cats) + int(12 * dpi)
        time_w = body.measure("00時間00分") + int(12 * dpi)
        bar_w = max(int(40 * dpi), width - label_w - time_w)
        top = cats[0][1] or 1
        fg = "#e8eaf0" if self.dark else "#1d2330"
        track = "#2c3039" if self.dark else "#e9ebef"
        c.configure(height=row * len(cats))
        for i, (cat, sec) in enumerate(cats):
            y = i * row + row // 2
            color = core.CATEGORY_PALETTE[i % len(core.CATEGORY_PALETTE)]   # 多い順に色を割り当てる
            c.create_oval(0, y - 4 * dpi, 8 * dpi, y + 4 * dpi, fill=color, outline="")
            c.create_text(14 * dpi, y, text=cat, anchor="w", fill=fg, font=BODY_FONT)
            x0 = label_w
            c.create_rectangle(x0, y - 3 * dpi, x0 + bar_w, y + 3 * dpi, fill=track, outline="")
            c.create_rectangle(x0, y - 3 * dpi, x0 + max(2, bar_w * sec / top), y + 3 * dpi, fill=color, outline="")
            c.create_text(width, y, text=fmt_hm(sec), anchor="e", fill=fg, font=BODY_FONT)

    # ---- タスクトレイ ----
    def _start_tray(self):
        if pystray is None:
            return
        put = self.events.put
        menu = pystray.Menu(
            pystray.MenuItem("開く", lambda: put("show"), default=True),
            pystray.MenuItem("ダッシュボード", lambda: put("dashboard")),
            pystray.MenuItem("ウェブで見る", lambda: put("web")),
            pystray.MenuItem("オーバーレイ", lambda: put("overlay"),
                             checked=lambda item: self.config["overlay"]["enabled"]),
            pystray.MenuItem("設定", lambda: put("settings")),
            pystray.MenuItem("Mods", lambda: put("mods")),
            pystray.MenuItem("アップデートを確認", lambda: put(("check_update",))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("終了", lambda: put("quit")),
        )
        self.tray = pystray.Icon(core.APP_NAME, app_icon.make_image(64, app_icon.GRAY), "WorkMonitor", menu)
        self.tray.run_detached()

    def _update_tray(self, color, text):
        if not self.tray:
            return
        if color != self.tray_state:
            self.tray.icon = app_icon.make_image(64, color)
            self.tray_state = color
        if self.tray.title != text:
            self.tray.title = text

    # ---- 定期更新 ----
    def tick(self):
        dnd.poll()
        self._check_open_requests()
        while not self.events.empty():
            ev = self.events.get()
            if callable(ev):   # 別スレッドの処理が終わったあとの続き
                ev()
            elif isinstance(ev, tuple) and ev[0] == "update":
                self._on_update_result(ev[1], ev[2])
            elif isinstance(ev, tuple) and ev[0] == "check_update":
                self.show()
                self.check_update(manual=True)
            elif ev == "show":
                self.show()
            elif ev == "dashboard":
                self.open_dashboard()
            elif ev == "web":
                self.open_web()
            elif ev == "overlay":
                self.set_overlay(not self.config["overlay"]["enabled"])
            elif ev == "settings":
                self.open_settings()
            elif ev == "mods":
                self.open_manager()
            elif ev == "quit":
                self.quit()
                return

        m = self.monitor
        color, head, sub, line2 = self._state_view()
        self.l_time.configure(text=fmt_hms(m.today_sec))
        self.l_state.configure(text=head, foreground=color)
        self.l_state_sub.configure(text=sub)
        self.c_dot.delete("all")
        self.c_dot.create_oval(1, 1, 13, 13, fill=color, outline="")
        self.l_discord.configure(text=f"Discord: {m.discord_status}")
        self.l_cloud.configure(text=f"アカウント: {self.sync_text()}")
        self._draw_categories()
        progress = self._update_goal(m.today_sec)
        line2 = self.earo.apply_filter("overlay_text", line2)
        self.overlay.update(fmt_hms(m.today_sec), color, line2, progress)
        self.earo.tick()
        self._update_tray(color, f"今日の作業 {fmt_hm(m.today_sec)}（{head}）")
        self.root.after(500, self.tick)

    # ---- 目標 ----
    def _update_goal(self, today_sec):
        """目標の表示を更新し、達成率（0〜1、目標なしなら None）を返す"""
        if date.today() != self.today:   # 日付が変わった
            self.today = date.today()
            self.streak_base = core.goal_streak_before(self.config, self.today)
            self._check_weekly()
            self.earo.new_day(self.today.isoformat())   # 昨日だけオフにした MOD を戻してから day_change

        goal_min = self.config.get("daily_goal_min", 0)
        if goal_min <= 0:
            self.f_goal.pack_forget()
            return None
        if not self.f_goal.winfo_ismapped():
            self.f_goal.pack(fill="x", pady=(12, 0), after=self.l_state_sub)

        goal = goal_min * 60
        done = today_sec >= goal
        streak = self.streak_base + (1 if done else 0)
        self.pb_goal.configure(value=min(100, today_sec / goal * 100))
        if done:
            self.l_goal.configure(text=f"🎉 目標 {fmt_goal(goal_min)} を達成！", foreground=app_icon.GREEN)
        else:
            self.l_goal.configure(text=f"目標 {fmt_goal(goal_min)} まで あと{fmt_hm(goal - today_sec)}",
                                  foreground="")
        self.l_streak.configure(text=f"🔥 {streak}日連続" if streak else "")

        today_str = self.today.isoformat()
        if done and self.config["notified"]["goal_date"] != today_str:
            self.config["notified"]["goal_date"] = today_str
            core.save_config(self.config)
            self._notify(f"今日の目標 {fmt_goal(goal_min)} を達成しました！" + (f"（🔥{streak}日連続）" if streak > 1 else ""))
            self.earo.emit("goal_reached", goal_min, streak)
        return min(1.0, today_sec / goal)

    def _check_weekly(self):
        """週が変わって最初の起動時に、先週のまとめを通知する"""
        year, week, _ = self.today.isocalendar()
        key = f"{year}-W{week:02d}"
        if self.config["notified"]["week"] == key:
            return
        last, before = core.last_week_summary(self.config, self.today)
        self.config["notified"]["week"] = key
        core.save_config(self.config)
        if last <= 0:
            return
        msg = f"先週の作業時間は {fmt_hm(last)} でした。"
        if before > 0:
            diff = (last - before) / before * 100
            msg += f"（前の週より {diff:+.0f}%）"
        self._notify(msg, "先週のまとめ")

    # ---- アップデート確認 ----
    def _scheduled_update_check(self):
        if self.config.get("update_check", True):
            self.check_update()
        self.root.after(UPDATE_INTERVAL_MS, self._scheduled_update_check)

    def check_update(self, manual=False):
        """別スレッドで GitHub に問い合わせ、結果はイベントで受け取る"""
        def worker():
            self.events.put(("update", updater.check_latest(), manual))
        threading.Thread(target=worker, daemon=True).start()

    def _on_update_result(self, info, manual):
        if info:
            self.update_info = info
            self.l_update.configure(text=f"新しいバージョン {info[0]} があります")
            if not self.f_update.winfo_ismapped():
                self.f_update.pack(fill="x", before=self.f_main)
            if self.config["notified"]["update_version"] != info[0]:
                self.config["notified"]["update_version"] = info[0]
                core.save_config(self.config)
                self._notify(f"新しいバージョン {info[0]} が公開されています。メイン画面からダウンロードできます。",
                             "アップデートのお知らせ")
        if manual:
            parent = self.settings if self.settings and self.settings.winfo_exists() else self.root
            if info:
                if messagebox.askyesno("アップデート", f"新しいバージョン {info[0]} があります。\nダウンロードページを開きますか？",
                                       parent=parent):
                    webbrowser.open(info[1])
            else:
                messagebox.showinfo("アップデート", f"最新のバージョン（{core.APP_VERSION}）です。\n"
                                    "（インターネットにつながっていない場合も、こう表示されます）", parent=parent)

    # ---- MOD の自動更新（ストアから入れた MOD。初期はオフ） ----
    def _scheduled_mod_update(self):
        self.update_mods()
        self.root.after(modstore.AUTO_UPDATE_INTERVAL_MS, self._scheduled_mod_update)

    def update_mods(self):
        if self.earo.enabled and self.earo.settings.get("auto_update") and self.earo.settings.get("store"):
            modstore.auto_update(self)

    # ---- アカウント・同期 ----
    def run_cloud(self, fn, done=None):
        """通信を別スレッドで実行し、done(結果, エラー文) を画面のスレッドで呼ぶ"""
        def worker():
            with self.cloud_lock:
                try:
                    result, err = fn(), None
                except cloud.CloudError as e:
                    result, err = None, str(e)
                except Exception as e:  # 想定外でもアプリは落とさない
                    result, err = None, f"エラーが起きました: {e}"
            if done:
                self.events.put(lambda: done(result, err))
        threading.Thread(target=worker, daemon=True).start()

    def sync_now(self, full=False, days=None, done=None):
        if not self.cloud.logged_in:
            return
        days = days or (cloud.FULL_SYNC_DAYS if full else 2)
        cfg = copy.deepcopy(self.config)
        today_by_app = dict(self.monitor.today_by_app)
        self.run_cloud(lambda: self.cloud.sync(cfg, today_by_app, days),
                       done or (lambda _r, err: setattr(self, "sync_error", err)))

    def _scheduled_sync(self, days=2):
        if self.config.get("cloud_sync", True):
            self.sync_now(days=days)
        self.root.after(SYNC_INTERVAL_MS, self._scheduled_sync)

    def sync_text(self):
        c = self.cloud
        if not c.logged_in:
            return f"⚠ {c.notice}" if c.notice else "ログインしていません（クリックで設定）"
        if self.sync_error:
            return f"⚠ {self.sync_error}"
        if not self.config.get("cloud_sync", True):
            return f"{c.email}（同期オフ）"
        if c.last_sync:
            t = time.strftime("%H:%M", time.localtime(c.last_sync))
            return f"{c.email}・{t} に同期"
        return f"{c.email}・同期待ち"

    def _notify(self, text, title="WorkMonitor"):
        if self.tray:
            try:
                self.tray.notify(text, title)
            except Exception:
                pass

    # ---- 操作 ----
    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        if not self.tray:
            self.quit()
            return
        self.root.withdraw()
        if not self.tray_notified:
            try:
                self.tray.notify("タスクトレイで記録を続けています。終了はアイコンの右クリックから。", "WorkMonitor")
            except Exception:
                pass
            self.tray_notified = True

    def _apply_window_options(self):
        self.root.attributes("-topmost", self.config["always_on_top"])
        self.v_top.set(self.config["always_on_top"])
        self.v_overlay.set(self.config["overlay"]["enabled"])
        self.overlay.apply(self.config["overlay"])

    def _toggle_top(self):
        self.config["always_on_top"] = self.v_top.get()
        self.apply_config(self.config)

    def set_overlay(self, enabled):
        self.config["overlay"]["enabled"] = enabled
        self.apply_config(self.config)

    def _overlay_moved(self, x, y):
        self.config["overlay"]["x"], self.config["overlay"]["y"] = x, y
        core.save_config(self.config)

    def open_web(self):
        """ウェブサイトの「記録を見る」ページを開く（ログインしていなければログイン画面）"""
        webbrowser.open(core.WEBSITE_URL + "app.html")
        if not self.cloud.logged_in:
            self._notify("ウェブで見るには、アプリの「設定 → アカウント」でもログインして記録を同期してください。")

    def open_dashboard(self):
        try:
            build_dashboard(self.config)
        except OSError as e:
            messagebox.showerror("ダッシュボード", f"開けませんでした。\n{e}")

    def open_settings(self, tab=0):
        self.show()
        if self.settings and self.settings.winfo_exists():
            self.settings.lift()
            self.settings.nb.select(tab)
            return
        self.settings = SettingsDialog(self, tab)

    def _on_drop(self, paths):
        """メイン画面にファイルがドロップされたら、MOD マネージャーを開いて追加する"""
        self.open_manager()
        done = modmanager.install_paths(self, paths, self.manager)
        if done and self.manager:
            self.manager.select(done[-1].id)

    # ---- MOD マネージャー・ストア ----
    def _dialog_parent(self):
        """確認ダイアログを出す画面（いちばん前にあるもの）"""
        for w in (self.store, self.manager, self.settings):
            if w is not None and w.winfo_exists():
                return w
        return self.root

    def open_manager(self, select=None):
        self.show()
        if self.manager is None or not self.manager.winfo_exists():
            self.manager = modmanager.ManagerWindow(self, decorate=lambda w: dark_title_bar(w, self.dark))
        self.manager.lift()
        self.manager.focus_force()
        if select:
            self.manager.select(select)

    def open_store(self, select=None, pack=None):
        """MOD ストアを開く。select / pack を渡すと、その MOD・パックを選んだ状態で開く（導入リンク）"""
        self.show()
        if self.store is not None and self.store.winfo_exists():
            self.store.lift()
            self.store.focus_force()
            if select or pack:
                self.store.focus_on(select, pack)
            return
        parent = self._dialog_parent()
        self.store = modstore.StoreWindow(self, parent, decorate=lambda w: dark_title_bar(w, self.dark),
                                          select=select, pack=pack)

    # ---- 導入リンク（workmonitor://install/<名前>・workmonitor://pack/<名前>） ----
    def handle_open_url(self, url):
        m = re.fullmatch(r"workmonitor://(install|pack)/([a-z0-9][a-z0-9_-]{1,39})/?", str(url).strip().lower())
        if not m:
            self._notify("開けないリンクでした。", "MOD ストア")
            return
        # 入れる前に必ず MOD ストアで確認してもらう（リンクを開いただけでは入らない）
        if m.group(1) == "install":
            self.open_store(select=m.group(2))
        else:
            self.open_store(pack=m.group(2))

    def _check_open_requests(self):
        """2 つ目に起動された WorkMonitor（リンクを開いたとき）から渡された依頼を受け取る"""
        try:
            with open(OPEN_REQUEST_PATH, encoding="utf-8") as f:
                req = json.load(f)
            os.remove(OPEN_REQUEST_PATH)
        except (OSError, ValueError):
            return
        if time.time() - float(req.get("time", 0)) < 120:
            self.handle_open_url(req.get("url", ""))

    def _boot_guard(self, loading):
        """続けて起動に失敗していたら、MOD を止めて起動するか聞く"""
        mod_name = loading
        if loading:
            info = earo.read_info(loading, os.path.join(earo.MODS_DIR, loading, "__init__.py")) \
                if os.path.isdir(os.path.join(earo.MODS_DIR, loading)) \
                else earo.read_info(loading, os.path.join(earo.MODS_DIR, loading + ".py"))
            mod_name = info.get("name") or loading
            answer = messagebox.askyesnocancel(
                "WorkMonitor",
                f"前回までの起動が、MOD「{mod_name}」を読み込んでいる途中で止まったようです。\n\n"
                f"はい: MOD「{mod_name}」をオフにして起動する\n"
                "いいえ: MOD を 1 つも読み込まずに起動する（セーフモード）\n"
                "キャンセル: そのまま起動する")
            if answer is True:
                self.earo.settings.setdefault("active", {})[loading] = False
                core.save_config(self.config)
            elif answer is False:
                self.earo.safe_mode = True
        elif messagebox.askyesno("WorkMonitor", "前回までの起動がうまくいかなかったようです。\n"
                                 "MOD を 1 つも読み込まずに起動しますか？（セーフモード。MOD は消えません）"):
            self.earo.safe_mode = True

    def after_data_deleted(self):
        """PC の記録を消したあと、画面の集計と連続達成日数を作り直す"""
        self._cats_key = None
        self.streak_base = core.goal_streak_before(self.config, self.today)

    def apply_config(self, cfg):
        core.save_config(cfg)
        self.config = cfg
        self.monitor.apply_config(cfg)
        if self._theme_is_dark() != self.dark:
            self._rebuild()
        self._cats_key = None  # カテゴリ設定が変わったかもしれないので描き直す
        # 目標やアプリ別ルールが変わると過去の達成状況も変わるので数え直す
        self.streak_base = core.goal_streak_before(cfg, self.today)
        self._apply_window_options()

    def quit(self):
        earo.Earo.boot_ok()   # 自分で終了したときは、起動の失敗に数えない
        self.earo.shutdown()
        self.monitor.stop()
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高 DPI 画面でぼやけないように
    except (AttributeError, OSError):
        pass

    # 導入リンク（workmonitor://...）から起動されたとき
    open_url = None
    if "--open" in sys.argv:
        i = sys.argv.index("--open")
        open_url = sys.argv[i + 1] if i + 1 < len(sys.argv) else None

    mutex = acquire_single_instance()
    if mutex is None:
        if open_url:
            # すでに動いている WorkMonitor に依頼を渡して終わる
            try:
                os.makedirs(core.DATA_DIR, exist_ok=True)
                with open(OPEN_REQUEST_PATH, "w", encoding="utf-8") as f:
                    json.dump({"url": open_url, "time": time.time()}, f)
            except OSError:
                pass
            return
        messagebox.showinfo("WorkMonitor", "すでに起動しています。タスクトレイのアイコンから開いてください。")
        return
    try:
        register_protocol()
    except OSError:
        pass
    App(start_minimized="--minimized" in sys.argv and not open_url, open_url=open_url).run()


if __name__ == "__main__":
    main()
