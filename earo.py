"""Earo — WorkMonitor の MOD ローダー

MOD は Python のファイル（.py）か、__init__.py の入ったフォルダ。
%APPDATA%\\WorkMonitor\\mods に置いてオンにすると読み込まれ、setup(api) が呼ばれる。
MOD の作り方は mods/modreadme.txt を参照（起動時に mods フォルダにもコピーする）。

MOD の処理で例外が起きてもアプリは落とさない。エラーが続いた MOD は自動で止める。
そのほかの仕組み:
- 使う前の許可: 通信・ファイルの書き込みなどをする MOD は、初めてオンにするときに確認する
- 重さ: MOD ごとに処理にかかった時間を測り、重い MOD を知らせる
- 必要な MOD（MOD_INFO の requires）を先に読み込む
- プロファイル（オン・オフの組み合わせ）・表示の順番・表示する場所・今日だけオフ
- 通知のまとめ・おやすみ時間・MOD ごとのミュート
- 自動で再読み込み（MOD のファイルを保存したら読み込み直す。作る人向け）
- 前の版に戻す（入れ替える前の版を残しておく）・書き出しと読み込み
"""

import ast
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import zipfile
from collections import deque, namedtuple
from datetime import date, datetime
from tkinter import ttk

import core

try:   # 「使う前の許可」で、MOD が行うことを調べるのに使う（公開の自動審査と同じ仕組み）
    from tools import mod_review
except ImportError:
    mod_review = None

# exe 版でも MOD から使えるように、よく使う標準モジュールを同梱させる（PyInstaller は import したものだけを入れるため）
import calendar, csv, hashlib, math, random, statistics, string, textwrap, urllib.parse, urllib.request, uuid, winsound  # noqa: E401,F401,E402
from tkinter import colorchooser, filedialog, simpledialog  # noqa: F401,E402

LOADER_NAME = "Earo"
LOADER_VERSION = "2.0.0"
# MOD_INFO["api"] がこれより大きい MOD は読み込まない（2: open_path・notify フィルター / 3: 設定・requires）
API_VERSION = 3
MODS_DIR = os.path.join(core.DATA_DIR, "mods")
MOD_DATA_DIR = os.path.join(core.DATA_DIR, "mod_data")
BACKUP_DIR = os.path.join(core.DATA_DIR, "mod_backups")
BOOT_PATH = os.path.join(core.DATA_DIR, "earo_boot.json")
# 同梱の modreadme.txt と作例（exe 版は展開先の一時フォルダ、Python 版はこのファイルの隣）
RESOURCE_DIR = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "mods")
README_NAME = "modreadme.txt"
EXAMPLES_NAME = "examples"
MAX_ERRORS = 10                 # これだけエラーが続いたら、その MOD を止める
KEEP_BACKUPS = 3                # MOD ごとに残す前の版の数
HEAVY_MS_PER_MIN = 3000         # 1 分間にこれだけ処理に使ったら「重い」と知らせる（5%）
SLOW_CALL_MS = 500              # 1 回の処理がこれより長ければログに残す
NOTIFY_GATHER_MS = 1500         # この間に来た MOD の通知は 1 つにまとめる
EVENTS = ("tick", "state_change", "app_change", "goal_reached", "day_change", "quit", "setting_change")
FILTERS = ("overlay_text", "discord_text", "notify")
# api.open_path で開いてよいもの（プログラムとして動くファイルは開かない）
OPEN_EXTENSIONS = {".html", ".htm", ".md", ".txt", ".csv", ".json", ".log", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf"}
STATUS_TEXT = {"off": "オフ", "on": "✓ 動作中", "error": "✗ エラー", "stopped": "✗ 停止（エラーが続いた）",
               "waiting": "待機（MOD 読み込みがオフ）", "snoozed": "💤 今日はオフ", "permission": "🔒 許可待ち"}
# 使う前に許可がいること（mod_review.PERMISSIONS のキー）。"danger" は公開する MOD では使えない強い書き方
SENSITIVE = {"network", "browser", "file_write", "wm_logs", "open", "notify_filter", "danger"}
PERMISSION_TEXT = {
    "network": "インターネットに接続します", "browser": "ブラウザでページを開きます", "file_write": "ファイルを書き込みます",
    "file_read": "ファイルを読み込みます", "wm_logs": "WorkMonitor の作業記録を読みます", "thread": "裏で処理を動かします",
    "panel": "メイン画面に表示を追加します", "overlay": "オーバーレイの表示を変えます", "discord": "Discord の表示を変えます",
    "notify": "通知を出します", "sound": "音を鳴らします", "dialog": "ウィンドウを開きます",
    "open": "フォルダやファイル（見るだけのもの）を開きます", "notify_filter": "ほかの MOD の通知を止めたり変えたりします",
    "danger": "強い権限を使います（ほかのプログラムの起動・Windows の機能の直接操作など。公開の自動審査では不合格になる書き方）",
}
PLACES = {"main": "メイン画面", "window": "別の小窓", "hidden": "表示しない"}


class InstallError(Exception):
    pass


# ドロップされたものを調べた結果。kind: "py" / "dir" / "zip"。member: zip の中の MOD の場所
Plan = namedtuple("Plan", "path mod_id kind member exists")


def safe_mode():
    """--no-mods 付きで起動したら MOD を一切読み込まない（MOD のせいで起動できないとき用）"""
    return "--no-mods" in sys.argv


def read_info(mod_id, entry):
    """MOD_INFO をプログラムを実行せずに読む（オフの MOD も一覧に名前や説明を出すため）"""
    info = {"name": mod_id, "version": "", "author": "", "description": "", "api": 1, "requires": [], "tags": []}
    try:
        with open(entry, "rb") as f:
            tree = ast.parse(f.read())
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MOD_INFO" for t in node.targets):
                value = ast.literal_eval(node.value)
                if isinstance(value, dict):
                    for k in info:
                        if k not in value:
                            continue
                        if k == "api":
                            info[k] = value[k]
                        elif k in ("requires", "tags"):
                            info[k] = [str(x) for x in value[k]] if isinstance(value[k], (list, tuple)) else []
                        else:
                            info[k] = str(value[k])
    except (OSError, SyntaxError, ValueError):
        pass
    return info


def valid_id(mod_id):
    return bool(re.fullmatch(r"[^\W_][\w\-]*", mod_id)) and mod_id.lower() != EXAMPLES_NAME


def version_key(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


def mod_files(path, is_pkg, limit=2 * 1024 * 1024):
    """MOD のファイルを読む → {MOD の中のパス: 中身}（差分や「使う前の許可」の確認用）"""
    if not is_pkg:
        with open(path, "rb") as f:
            return {os.path.basename(path): f.read(limit)}
    files, total = {}, 0
    for root, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in names:
            if n.endswith(".pyc"):
                continue
            full = os.path.join(root, n)
            rel = os.path.relpath(full, path).replace(os.sep, "/")
            with open(full, "rb") as f:
                data = f.read(limit)
            total += len(data)
            if total > limit:
                return files
            files[rel] = data
    return files


class Mod:
    def __init__(self, mod_id, path, is_pkg):
        self.id = mod_id
        self.path = path
        self.is_pkg = is_pkg
        self.entry = os.path.join(path, "__init__.py") if is_pkg else path
        self.info = read_info(mod_id, self.entry)
        self.module = None
        self.api = None
        self.status = "off"
        self.error = ""
        self.errors = 0
        self.logs = deque(maxlen=300)
        self.costs = deque()        # (時刻, かかった秒数)。直近 1 分
        self.heavy_warned = 0.0
        self.heavy_checked = 0.0
        self.mtime = self.signature()
        self._scan = None           # (signature, permissions, blocks)

    @property
    def loaded(self):
        return self.api is not None

    @property
    def name(self):
        return self.info["name"] or self.id

    def log(self, text):
        for line in str(text).rstrip().splitlines() or [""]:
            self.logs.append(f"{time.strftime('%H:%M:%S')}  {line}")

    def signature(self):
        """ファイルが変わったかを見るための値（更新時刻の合計）"""
        try:
            if not self.is_pkg:
                return os.path.getmtime(self.path)
            total = 0.0
            for root, dirs, names in os.walk(self.path):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                total += sum(os.path.getmtime(os.path.join(root, n)) for n in names if n.endswith(".py"))
            return total
        except OSError:
            return 0.0

    def cost_ms(self):
        """直近 1 分間に処理に使った時間（ミリ秒）"""
        cutoff = time.monotonic() - 60
        while self.costs and self.costs[0][0] < cutoff:
            self.costs.popleft()
        return int(sum(d for _, d in self.costs) * 1000)

    def scan(self):
        """この MOD が行うこと（と公開する MOD では使えない書き方）を調べる。ファイルが変わるまで覚えておく"""
        sig = self.signature()
        if self._scan and self._scan[0] == sig:
            return self._scan[1], self._scan[2]
        perms, blocks = [], []
        if mod_review:
            try:
                perms, blocks = mod_review.scan_local(mod_files(self.path, self.is_pkg))
            except (OSError, Exception):   # 調べられなくても読み込みは止めない
                perms, blocks = [], []
        perms = set(perms)
        if blocks:
            perms.add("danger")
        self._scan = (sig, sorted(perms), blocks)
        return self._scan[1], self._scan[2]


class ModAPI:
    """MOD の setup(api) に渡すもの。MOD ができることはこれにまとまっている（使い方は modreadme.txt）"""

    def __init__(self, loader, mod):
        self._loader = loader
        self._mod = mod
        self._handlers = {e: [] for e in EVENTS + FILTERS}
        self._panels = []
        self._actions = []
        self._settings = {}     # キー → 設定の説明（api.setting で登録）
        self._timers = set()
        self._dead = False
        self.id = mod.id
        self.mod_dir = mod.path if mod.is_pkg else MODS_DIR
        self.data_path = os.path.join(MOD_DATA_DIR, f"{mod.id}.json")
        self.settings_path = os.path.join(MOD_DATA_DIR, f"{mod.id}.settings.json")
        self.data = {}
        try:
            with open(self.data_path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            pass
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                self._values = json.load(f)
        except (OSError, ValueError):
            self._values = {}

    # ---- 情報 ----
    @property
    def app(self):
        """WorkMonitor 本体（App）。上級者向け。中身はバージョンアップで変わることがある"""
        return self._loader.app

    @property
    def root(self):
        return self._loader.app.root

    @property
    def version(self):
        return core.APP_VERSION

    @property
    def dark(self):
        return self._loader.app.dark

    @property
    def colors(self):
        app = self._loader.app
        return {"text": "#e8eaf0" if app.dark else "#1d2330", "sub": app.sub_color, "bg": app.bg,
                "accent": "#4f6bed", "green": "#22a06b", "orange": "#e2a03f", "red": "#d9534f"}

    def status(self):
        return self._loader.status()

    def config(self):
        """設定のコピー（変えても本体には反映されない）"""
        return json.loads(json.dumps(self._loader.app.config))

    # ---- イベント・フィルター ----
    def on(self, event, func=None):
        """イベントに関数を登録する。@api.on("tick") のようにデコレーターとしても使える"""
        if event not in EVENTS:
            raise ValueError(f"知らないイベントです: {event}（使えるのは {', '.join(EVENTS)}）")
        return self._register(event, func)

    def filter(self, name, func=None):
        """表示する文字を書き換える関数を登録する。@api.filter("overlay_text") のようにも使える"""
        if name not in FILTERS:
            raise ValueError(f"知らないフィルターです: {name}（使えるのは {', '.join(FILTERS)}）")
        return self._register(name, func)

    def _register(self, name, func):
        if func is None:
            return lambda f: self._register(name, f)
        self._handlers[name].append(func)
        if self._mod.loaded:
            self._loader._rebuild_chains()
        return func

    # ---- 設定（API 3） ----
    def setting(self, key, label, default, kind=None, choices=None, minimum=None, maximum=None, note=""):
        """設定を 1 つ登録して、いまの値を返す。設定 → MOD マネージャーの「設定」に入力欄が自動で並ぶ。
        kind: "bool" / "int" / "float" / "str" / "choice"（省略すると default の型から決める）"""
        if kind is None:
            kind = ("choice" if choices else "bool" if isinstance(default, bool) else "int" if isinstance(default, int)
                    else "float" if isinstance(default, float) else "str")
        self._settings[str(key)] = {"label": str(label), "default": default, "kind": kind,
                                    "choices": list(choices or []), "min": minimum, "max": maximum, "note": str(note)}
        self._loader._changed()
        return self.get_setting(key)

    def get_setting(self, key):
        spec = self._settings.get(str(key))
        value = self._values.get(str(key), spec["default"] if spec else None)
        return value

    @property
    def settings(self):
        """いまの設定の値の dict（読むだけ）"""
        return {k: self.get_setting(k) for k in self._settings}

    def _set_settings(self, values):
        """MOD マネージャーから呼ばれる。保存して setting_change を出す"""
        changed = [k for k, v in values.items() if self.get_setting(k) != v]
        self._values.update(values)
        os.makedirs(MOD_DATA_DIR, exist_ok=True)
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self._values, f, ensure_ascii=False, indent=2)
        for k in changed:
            for func in self._handlers["setting_change"]:
                self._loader._call(self._mod, func, k, self.get_setting(k))
        return changed

    # ---- 画面 ----
    def add_panel(self, build, title=None):
        """メイン画面に枠を足す。build(frame) は画面を作り直すたびに呼ばれる"""
        self._panels.append((title, build))
        if self._mod.loaded:
            self._loader.render_panels()

    def refresh_panels(self):
        self._loader.render_panels()

    def add_action(self, text, func):
        """MOD マネージャーでこの MOD を選んだときに出るボタンを足す"""
        self._actions.append((text, func))
        self._loader._changed()

    def notify(self, text, title=None):
        title = title or self._mod.name
        # notify フィルター（おやすみモードの MOD など）。False を返すと通知を出さない
        for mod, func in self._loader._chains.get("notify", ()):
            result = self._loader._call(mod, func, str(text), title, self.id, default=None)
            if result is False:
                self._loader._history_add(self._mod, title, str(text), "MOD が止めた")
                return
            if isinstance(result, str):
                text = result
        self._loader.queue_notify(self._mod, str(text), title)

    def open_path(self, path):
        """フォルダか、見るだけのファイル（.html .md .txt .csv .png .pdf など）を Windows の既定のアプリで開く。
        プログラムとして動くファイル（.exe .bat .py など）は開かない → 開けたら True"""
        path = os.path.abspath(str(path))
        ok = os.path.isdir(path) or (os.path.isfile(path) and os.path.splitext(path)[1].lower() in OPEN_EXTENSIONS)
        if not ok:
            self.log("開けないファイルです（フォルダか、見るだけのファイルだけ開けます）:", path)
            return False
        os.startfile(path)
        return True

    def after(self, ms, func, *args):
        """ms ミリ秒後に func を画面のスレッドで呼ぶ。MOD を止めると自動で取り消す"""
        if self._dead:
            return None
        holder = []

        def run():
            self._timers.discard(holder[0])
            if not self._dead:
                self._loader._call(self._mod, func, *args)
        holder.append(self.root.after(int(ms), run))
        self._timers.add(holder[0])
        return holder[0]

    def cancel(self, timer_id):
        if timer_id in self._timers:
            self._timers.discard(timer_id)
            self.root.after_cancel(timer_id)

    def call_soon(self, func, *args):
        """別スレッドから、画面のスレッドで func を呼んでもらう（Tk の部品は画面のスレッドでしか触れない）"""
        if not self._dead:
            self._loader.app.events.put(lambda: self._dead or self._loader._call(self._mod, func, *args))

    # ---- 保存・ログ ----
    def save_data(self):
        os.makedirs(MOD_DATA_DIR, exist_ok=True)
        tmp = self.data_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.data_path)

    def log(self, *values):
        self._mod.log(" ".join(str(v) for v in values))
        self._loader._changed()

    def _cleanup(self):
        self._dead = True
        for t in list(self._timers):
            try:
                self.root.after_cancel(t)
            except Exception:
                pass
        self._timers.clear()


class Earo:
    def __init__(self, app):
        self.app = app
        self.mods = {}
        self.safe_mode = safe_mode()
        self.on_change = None          # MOD マネージャーが開いている間、一覧を更新する関数
        self.ask_permission = None     # (mod, 許可がいることのリスト) → 許可したら True。app.py が入れる
        self._chains = {}              # イベント名 → ((mod, 関数), ...)。別スレッドからも読むので丸ごと差し替える
        self._prev = None
        self._last_tick = 0.0
        self._last_watch = 0.0
        self._change_pending = False
        self._loading = set()          # 読み込み中（必要な MOD をたどるときの堂々めぐり防止）
        self._pending_notes = []       # まとめて出す前の MOD の通知
        self._notify_job = None
        self.history = deque(maxlen=200)   # MOD の通知の履歴（時刻, MOD, 題, 文, どうしたか）
        self._migrate()

    # ---- 設定 ----
    @property
    def settings(self):
        return self.app.config.setdefault("mods", {"enabled": True, "active": {}})

    def _get(self, key, default):
        return self.settings.setdefault(key, default)

    @property
    def enabled(self):
        return self.settings.get("enabled", True) and not self.safe_mode

    def _save(self):
        core.save_config(self.app.config)

    def _migrate(self):
        """「使う前の許可」ができる前から入れていた MOD は、すでに使うと決めたものなので許可済みにする"""
        if "granted" not in self.settings:
            self.settings["granted"] = {}
            self.settings["granted_migrate"] = True

    # ---- 準備・一覧 ----
    def prepare(self):
        """mods フォルダを作り、最新の modreadme.txt と作例を置く"""
        os.makedirs(MODS_DIR, exist_ok=True)
        src = os.path.join(RESOURCE_DIR, README_NAME)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(MODS_DIR, README_NAME))
        examples = os.path.join(RESOURCE_DIR, EXAMPLES_NAME)
        if os.path.isdir(examples):
            shutil.copytree(examples, os.path.join(MODS_DIR, EXAMPLES_NAME), dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))

    def scan(self):
        found = {}
        try:
            names = sorted(os.listdir(MODS_DIR), key=str.lower)
        except OSError:
            names = []
        for name in names:
            full = os.path.join(MODS_DIR, name)
            if name.startswith(("_", ".")):
                continue
            if os.path.isdir(full):
                if os.path.isfile(os.path.join(full, "__init__.py")) and valid_id(name):
                    found[name] = (full, True)
            elif name.lower().endswith(".py") and valid_id(name[:-3]):
                found.setdefault(name[:-3], (full, False))
        for mod_id in list(self.mods):
            mod = self.mods[mod_id]
            if found.get(mod_id) != (mod.path, mod.is_pkg):
                self.unload(mod)
                del self.mods[mod_id]
        for mod_id, (path, is_pkg) in found.items():
            if mod_id not in self.mods:
                self.mods[mod_id] = Mod(mod_id, path, is_pkg)
            elif not self.mods[mod_id].loaded:
                self.mods[mod_id].info = read_info(mod_id, self.mods[mod_id].entry)
        self._changed()

    def load_all(self):
        try:
            self.prepare()
        except OSError:
            pass
        self.scan()
        migrate = self.settings.pop("granted_migrate", False)
        if migrate:
            for mod in self.mods.values():
                if self.is_active(mod.id):
                    self.grant(mod, self.missing_permissions(mod), save=False)
            self._save()
        if self.enabled:
            for mod in self.ordered(list(self.mods.values()), by_requires=True):
                if self.is_active(mod.id):
                    self.load(mod)
        else:
            for mod in self.mods.values():
                mod.status = "waiting" if self.is_active(mod.id) else "off"

    def is_active(self, mod_id):
        return bool(self.settings.setdefault("active", {}).get(mod_id))

    def loaded_mods(self):
        return self.ordered([m for m in self.mods.values() if m.loaded])

    def ordered(self, mods, by_requires=False):
        """表示の順番（settings["order"]）に並べる。by_requires なら必要な MOD を先にする"""
        order = {m: i for i, m in enumerate(self._get("order", []))}
        mods = sorted(mods, key=lambda m: (order.get(m.id, len(order)), m.name.lower()))
        if not by_requires:
            return mods
        result, seen = [], set()

        def visit(m, depth=0):
            if m.id in seen or depth > 20:
                return
            seen.add(m.id)
            for req in m.info.get("requires", []):
                if req in self.mods:
                    visit(self.mods[req], depth + 1)
            result.append(m)
        for m in mods:
            visit(m)
        return result

    # ---- 使う前の許可 ----
    def permissions(self, mod):
        return mod.scan()

    def missing_permissions(self, mod):
        perms, _ = mod.scan()
        granted = set(self._get("granted", {}).get(mod.id, []))
        return sorted((set(perms) & SENSITIVE) - granted)

    def grant(self, mod, perms, save=True):
        g = self._get("granted", {})
        g[mod.id] = sorted(set(g.get(mod.id, [])) | set(perms))
        if save:
            self._save()

    # ---- 読み込み・停止 ----
    def _module_name(self, mod):
        return "earo_mod_" + re.sub(r"\W", "_", mod.id)

    def _forget_module(self, mod):
        name = self._module_name(mod)
        for k in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[k]

    def is_snoozed(self, mod_id):
        return self._get("snooze", {}).get(mod_id) == date.today().isoformat()

    def load(self, mod, interactive=True):
        if mod.loaded:
            return True
        mod.info = read_info(mod.id, mod.entry)
        mod.errors, mod.error = 0, ""
        mod.mtime = mod.signature()
        if self.is_snoozed(mod.id):
            mod.status = "snoozed"
            self._changed()
            return False
        need = mod.info.get("api", 1)
        if isinstance(need, int) and need > API_VERSION:
            mod.status = "error"
            mod.error = f"新しい Earo（API {need}）が必要です。アプリを更新してください。"
            mod.log(mod.error)
            self._changed()
            return False
        # 使う前の許可
        missing = self.missing_permissions(mod)
        if missing:
            ok = interactive and self.ask_permission and self.ask_permission(mod, missing)
            if not ok:
                mod.status = "permission"
                mod.error = "許可が必要です: " + "・".join(PERMISSION_TEXT.get(p, p) for p in missing)
                mod.log(mod.error)
                self._changed()
                return False
            self.grant(mod, missing)
        # 必要な MOD を先に読み込む
        self._loading.add(mod.id)
        try:
            for req in mod.info.get("requires", []):
                other = self.mods.get(req)
                if other is None:
                    mod.status = "error"
                    mod.error = f"必要な MOD「{req}」が入っていません（MOD ストアで入れてください）"
                    mod.log(mod.error)
                    self._changed()
                    return False
                if not other.loaded and req not in self._loading:
                    if not self.is_active(req):
                        self.settings.setdefault("active", {})[req] = True
                        self._save()
                        other.log(f"「{mod.name}」に必要なので、オンにしました")
                    if not self.load(other, interactive):
                        mod.status = "error"
                        mod.error = f"必要な MOD「{other.name}」を読み込めませんでした"
                        mod.log(mod.error)
                        self._changed()
                        return False
        finally:
            self._loading.discard(mod.id)
        api = ModAPI(self, mod)
        self._boot_mark(mod.id)
        try:
            self._forget_module(mod)
            spec = importlib.util.spec_from_file_location(
                self._module_name(mod), mod.entry, submodule_search_locations=[mod.path] if mod.is_pkg else None)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            started = time.perf_counter()
            spec.loader.exec_module(module)
            setup = getattr(module, "setup", None)
            if not callable(setup):
                raise InstallError("setup(api) という関数がありません")
            mod.module, mod.api = module, api
            setup(api)
            took = time.perf_counter() - started
            if took * 1000 > SLOW_CALL_MS:
                mod.log(f"⚠ 読み込みに {took:.1f} 秒かかりました")
        except (Exception, SystemExit) as e:
            api._cleanup()
            mod.module = mod.api = None
            self._forget_module(mod)
            mod.status = "error"
            mod.error = f"{type(e).__name__}: {e}" if not isinstance(e, InstallError) else str(e)
            mod.log("読み込みに失敗しました\n" + traceback.format_exc())
            self._changed()
            return False
        finally:
            self._boot_mark(None)
        mod.status = "on"
        mod.log(f"読み込みました（{mod.name} {mod.info['version']}）".replace(" ）", "）"))
        self._rebuild_chains()
        self.render_panels()
        self._changed()
        return True

    def dependents(self, mod_id):
        """この MOD を必要としている、読み込み中の MOD"""
        return [m for m in self.loaded_mods() if mod_id in m.info.get("requires", [])]

    def unload(self, mod, status="off"):
        if mod.api:
            for dep in self.dependents(mod.id):   # これを必要とする MOD も止める
                dep.error = f"必要な MOD「{mod.name}」が止まりました"
                self.unload(dep, "error")
            teardown = getattr(mod.module, "teardown", None)
            if callable(teardown):
                self._call(mod, teardown, mod.api)
            mod.api._cleanup()
            mod.module = mod.api = None
            self._forget_module(mod)
            mod.log("止めました")
            self._rebuild_chains()
            self.render_panels()
        mod.status = status
        self._changed()

    def reload(self, mod):
        self.unload(mod)
        mod.info = read_info(mod.id, mod.entry)
        if self.enabled and self.is_active(mod.id):
            self.load(mod)

    def reload_all(self):
        for mod in self.loaded_mods():
            self.unload(mod)
        self.scan()
        self.load_all()

    def set_active(self, mod, active, interactive=True):
        self.settings.setdefault("active", {})[mod.id] = bool(active)
        if active:
            self._get("snooze", {}).pop(mod.id, None)
        self._save()
        if not active:
            self.unload(mod)
        elif self.enabled:
            self.load(mod, interactive)
        else:
            mod.status = "waiting"
            self._changed()

    def set_enabled(self, enabled):
        self.settings["enabled"] = bool(enabled)
        self._save()
        if self.enabled:
            for mod in self.ordered(list(self.mods.values()), by_requires=True):
                if self.is_active(mod.id):
                    self.load(mod)
        else:
            for mod in self.mods.values():
                self.unload(mod, "waiting" if self.is_active(mod.id) else "off")

    def shutdown(self):
        self.emit("quit")
        self._flush_notify()
        for mod in self.loaded_mods():
            self.unload(mod)

    # ---- 今日だけオフ ----
    def snooze(self, mod, on=True):
        snooze = self._get("snooze", {})
        if on:
            snooze[mod.id] = date.today().isoformat()
            self._save()
            self.unload(mod, "snoozed")
        else:
            snooze.pop(mod.id, None)
            self._save()
            if self.enabled and self.is_active(mod.id):
                self.load(mod)
            else:
                mod.status = "off"
                self._changed()

    def new_day(self, day):
        """日付が変わったとき（app.py から）。昨日だけオフにした MOD を戻してから day_change を出す"""
        snooze = self._get("snooze", {})
        old = [m for m, d in snooze.items() if d != day]
        for mod_id in old:
            snooze.pop(mod_id, None)
        if old:
            self._save()
            for mod_id in old:
                mod = self.mods.get(mod_id)
                if mod and self.enabled and self.is_active(mod_id) and not mod.loaded:
                    self.load(mod, interactive=False)
        self.emit("day_change", day)

    # ---- プロファイル（オン・オフの組み合わせ） ----
    def profiles(self):
        return self._get("profiles", {})

    def save_profile(self, name):
        name = str(name).strip()[:30]
        if not name:
            return None
        self.profiles()[name] = {"active": {k: v for k, v in self._get("active", {}).items() if v}}
        self.settings["profile"] = name
        self._save()
        self._changed()
        return name

    def apply_profile(self, name):
        prof = self.profiles().get(name)
        if prof is None:
            return
        want = {k for k, v in prof.get("active", {}).items() if v}
        self.settings["profile"] = name
        for mod in list(self.mods.values()):
            if self.is_active(mod.id) and mod.id not in want:
                self.set_active(mod, False)
        for mod in self.ordered([m for m in self.mods.values() if m.id in want], by_requires=True):
            if not self.is_active(mod.id) or not mod.loaded:
                self.set_active(mod, True)
        self._save()
        self._changed()

    def delete_profile(self, name):
        self.profiles().pop(name, None)
        if self.settings.get("profile") == name:
            self.settings["profile"] = ""
        self._save()
        self._changed()

    # ---- 表示の順番・場所 ----
    def move(self, mod, delta):
        ids = [m.id for m in self.ordered(list(self.mods.values()))]
        i = ids.index(mod.id)
        j = max(0, min(len(ids) - 1, i + delta))
        ids.insert(j, ids.pop(i))
        self.settings["order"] = ids
        self._save()
        self.render_panels()
        self._changed()

    def place_of(self, key):
        return self._get("place", {}).get(key, "main")

    def set_place(self, key, place):
        places = self._get("place", {})
        if place == "main":
            places.pop(key, None)
        else:
            places[key] = place
        self._save()
        self.render_panels()
        self._changed()

    # ---- 通知（まとめる・おやすみ時間・ミュート） ----
    def quiet_now(self):
        q = self._get("quiet", {"on": False, "start": "22:00", "end": "07:00"})
        if not q.get("on"):
            return False
        now = datetime.now().strftime("%H:%M")
        a, b = q.get("start", "22:00"), q.get("end", "07:00")
        return a <= now < b if a <= b else (now >= a or now < b)

    def _history_add(self, mod, title, text, how):
        self.history.append((time.strftime("%m/%d %H:%M"), mod.name, title, text, how))
        self._changed()

    def queue_notify(self, mod, text, title):
        if self._get("mute", {}).get(mod.id):
            self._history_add(mod, title, text, "ミュート中")
            return
        if self.quiet_now():
            self._history_add(mod, title, text, "おやすみ時間")
            return
        self._history_add(mod, title, text, "通知した")
        self._pending_notes.append((title, text))
        if self._notify_job is None:
            try:
                self._notify_job = self.app.root.after(NOTIFY_GATHER_MS, self._flush_notify)
            except Exception:   # 画面がない（終了中など）
                self._flush_notify()

    def _flush_notify(self):
        self._notify_job = None
        notes, self._pending_notes = self._pending_notes, []
        if not notes:
            return
        if len(notes) == 1:
            self.app._notify(notes[0][1], notes[0][0])
            return
        lines = [f"{t}: {x}" for t, x in notes[:3]]
        if len(notes) > 3:
            lines.append(f"ほか {len(notes) - 3} 件")
        self.app._notify("\n".join(lines), f"MOD からのお知らせ（{len(notes)} 件）")

    def set_mute(self, mod, on):
        mute = self._get("mute", {})
        if on:
            mute[mod.id] = True
        else:
            mute.pop(mod.id, None)
        self._save()
        self._changed()

    # ---- 追加・削除 ----
    def inspect(self, path):
        """ドロップされたものを調べる。MOD として入れられなければ InstallError"""
        path = os.path.abspath(path.rstrip("\\/"))
        name = os.path.basename(path)
        member = None
        if os.path.isdir(path):
            if not os.path.isfile(os.path.join(path, "__init__.py")):
                raise InstallError("フォルダの MOD には __init__.py が必要です")
            mod_id, kind = name, "dir"
        elif name.lower().endswith(".py"):
            mod_id, kind = name[:-3], "py"
        elif name.lower().endswith(".zip"):
            mod_id, member = self._zip_plan(path)
            kind = "zip"
        else:
            raise InstallError("MOD として入れられるのは .py ファイル・フォルダ・.zip です")
        if not valid_id(mod_id):
            raise InstallError(f"「{mod_id}」は MOD の名前に使えません（英数字・日本語・_・- で、_ 以外から始まる名前にしてください）")
        exists = os.path.exists(os.path.join(MODS_DIR, mod_id)) or os.path.exists(os.path.join(MODS_DIR, mod_id + ".py"))
        return Plan(path, mod_id, kind, member, exists)

    @staticmethod
    def _zip_plan(path):
        """zip の中から MOD を探す → (MOD の名前, 中の場所)。場所は "" か "フォルダ/"（パッケージ）、".py ファイル名"（単体）"""
        try:
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if not n.endswith("/")]
        except (OSError, zipfile.BadZipFile):
            raise InstallError("zip ファイルを開けませんでした")
        for n in names:
            parts = n.replace("\\", "/").split("/")
            if n.startswith(("/", "\\")) or ".." in parts or ":" in n:
                raise InstallError("zip の中に危険な場所を指すファイルがあります")
        stem = os.path.basename(path)[:-4]
        if "__init__.py" in names:
            return stem, ""
        tops = {n.split("/")[0] for n in names}
        if len(tops) == 1:
            top = tops.pop()
            if f"{top}/__init__.py" in names:
                return top, top + "/"
        if len(names) == 1 and names[0].lower().endswith(".py") and "/" not in names[0]:
            return names[0][:-3], names[0]
        raise InstallError("zip の中に MOD（__init__.py のあるフォルダか、.py ファイル1つ）が見つかりません")

    def _remove_files(self, mod_id):
        folder = os.path.join(MODS_DIR, mod_id)
        if os.path.isdir(folder):
            shutil.rmtree(folder)
        if os.path.isfile(folder + ".py"):
            os.remove(folder + ".py")

    # ---- 前の版を残す・戻す ----
    def backup(self, mod):
        """入れ替える前の MOD を mod_backups に残す（MOD ごとに KEEP_BACKUPS 個まで）"""
        if mod is None or not os.path.exists(mod.path):
            return None
        version = re.sub(r"[^\w.\-]", "_", mod.info.get("version") or "0") or "0"
        dest = os.path.join(BACKUP_DIR, mod.id, f"{time.strftime('%Y%m%d-%H%M%S')}_{version}")
        os.makedirs(dest, exist_ok=True)
        if mod.is_pkg:
            shutil.copytree(mod.path, os.path.join(dest, mod.id), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copyfile(mod.path, os.path.join(dest, mod.id + ".py"))
        old = self.backups(mod.id)[KEEP_BACKUPS:]
        for b in old:
            shutil.rmtree(b["dir"], ignore_errors=True)
        return dest

    def backups(self, mod_id):
        """残してある前の版（新しい順）→ [{"dir", "path", "version", "time"}]"""
        base = os.path.join(BACKUP_DIR, mod_id)
        try:
            names = sorted(os.listdir(base), reverse=True)
        except OSError:
            return []
        result = []
        for n in names:
            d = os.path.join(base, n)
            for cand in (os.path.join(d, mod_id), os.path.join(d, mod_id + ".py")):
                if os.path.exists(cand):
                    stamp, _, version = n.partition("_")
                    try:
                        when = datetime.strptime(stamp, "%Y%m%d-%H%M%S").strftime("%Y/%m/%d %H:%M")
                    except ValueError:
                        when = stamp
                    result.append({"dir": d, "path": cand, "version": version, "time": when})
                    break
        return result

    def rollback(self, mod, backup):
        """前の版に戻す。ストアから入れた MOD は、自動更新でまた新しくならないよう「自動更新しない」にする"""
        plan = self.inspect(backup["path"])
        restored = self.install(plan, active=self.is_active(mod.id),
                                note=f"前の版（v{backup['version']}・{backup['time']}）に戻しました", keep_backup=False)
        rec = self._get("store", {}).get(mod.id)
        if rec is not None:
            rec["pinned"] = True
            rec["version"] = restored.info.get("version") or rec.get("version", "")
            self._save()
        shutil.rmtree(backup["dir"], ignore_errors=True)
        return restored

    def install(self, plan, active=True, note="追加しました", keep_backup=True):
        """MOD を mods フォルダにコピーしてオンにする（更新のときは active に前のオン・オフを渡す）。
        入れ替える前の版は残しておく。読み込みに失敗しても入れたままにする（一覧でエラーを見られる）"""
        os.makedirs(MODS_DIR, exist_ok=True)
        dest_dir = os.path.join(MODS_DIR, plan.mod_id)
        dest = dest_dir if plan.kind == "dir" or (plan.kind == "zip" and not plan.member.endswith(".py")) \
            else dest_dir + ".py"
        if os.path.abspath(plan.path) != os.path.abspath(dest):   # mods フォルダの中のものならコピー不要
            if plan.mod_id in self.mods:
                old = self.mods[plan.mod_id]
                self.unload(old)
                if keep_backup:
                    try:
                        self.backup(old)
                    except OSError as e:
                        old.log(f"前の版を残せませんでした: {e}")
            self._remove_files(plan.mod_id)
            if plan.kind == "py":
                shutil.copyfile(plan.path, dest)
            elif plan.kind == "dir":
                shutil.copytree(plan.path, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                with zipfile.ZipFile(plan.path) as z:
                    if plan.member.endswith(".py"):
                        with z.open(plan.member) as s, open(dest, "wb") as d:
                            shutil.copyfileobj(s, d)
                    else:
                        for info in z.infolist():
                            if info.is_dir() or not info.filename.startswith(plan.member):
                                continue
                            target = os.path.join(dest, *info.filename[len(plan.member):].split("/"))
                            os.makedirs(os.path.dirname(target), exist_ok=True)
                            with z.open(info) as s, open(target, "wb") as d:
                                shutil.copyfileobj(s, d)
        self.scan()
        mod = self.mods.get(plan.mod_id)
        if mod is None:
            raise InstallError("コピーしたあと MOD が見つかりませんでした")
        mod.log(note)
        self.set_active(mod, active)
        return mod

    def remove(self, mod):
        self.unload(mod)
        try:
            self.backup(mod)   # 消したものも、戻せるように残しておく
        except OSError:
            pass
        self._remove_files(mod.id)
        for key in ("active", "store", "granted", "snooze", "mute", "tags"):
            self._get(key, {}).pop(mod.id, None)
        self._save()
        self.mods.pop(mod.id, None)
        self._changed()

    # ---- タグ ----
    def tags_of(self, mod):
        """MOD_INFO の tags と、自分で付けたタグ"""
        own = self._get("tags", {}).get(mod.id, [])
        return list(dict.fromkeys([t for t in mod.info.get("tags", []) + own if t]))

    def set_tags(self, mod, tags):
        clean = list(dict.fromkeys(t.strip()[:12] for t in tags if t.strip()))[:8]
        if clean:
            self._get("tags", {})[mod.id] = clean
        else:
            self._get("tags", {}).pop(mod.id, None)
        self._save()
        self._changed()

    # ---- 書き出し・読み込み（PC を移すとき） ----
    EXPORT_KEYS = ("active", "order", "place", "profiles", "profile", "tags", "mute", "quiet", "auto_update",
                   "auto_update_mode", "store", "dev_reload")

    def export_zip(self, path):
        """入れた MOD・MOD のデータ・MOD の設定を 1 つの zip にまとめる → 入れた MOD の数"""
        count = 0
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for mod in self.mods.values():
                for rel, data in mod_files(mod.path, mod.is_pkg).items():
                    z.writestr(f"mods/{mod.id}/{rel}" if mod.is_pkg else f"mods/{rel}", data)
                count += 1
            if os.path.isdir(MOD_DATA_DIR):
                for n in os.listdir(MOD_DATA_DIR):
                    full = os.path.join(MOD_DATA_DIR, n)
                    if os.path.isfile(full) and n.endswith(".json"):
                        z.write(full, f"mod_data/{n}")
            meta = {k: self.settings[k] for k in self.EXPORT_KEYS if k in self.settings}
            meta["collapsed"] = self.app.config.get("collapsed", {})
            meta["exported"] = datetime.now().isoformat(timespec="seconds")
            meta["app_version"] = core.APP_VERSION
            z.writestr("workmonitor-mods.json", json.dumps(meta, ensure_ascii=False, indent=2))
        return count

    def inspect_export(self, path):
        """読み込む前に中身を確かめる → (MOD の ID のリスト, 設定)。危ない zip なら InstallError"""
        try:
            z = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile):
            raise InstallError("zip ファイルを開けませんでした")
        with z:
            if "workmonitor-mods.json" not in z.namelist():
                raise InstallError("WorkMonitor の MOD の書き出しファイルではありません")
            total, ids = 0, set()
            for info in z.infolist():
                n = info.filename
                parts = n.split("/")
                if n.startswith("/") or "\\" in n or ":" in n or ".." in parts:
                    raise InstallError("zip の中に危険な場所を指すファイルがあります")
                total += info.file_size
                if total > 50 * 1024 * 1024:
                    raise InstallError("zip が大きすぎます")
                if parts[0] == "mods" and len(parts) >= 2 and parts[1]:
                    ids.add(parts[1][:-3] if len(parts) == 2 and parts[1].endswith(".py") else parts[1])
            meta = json.loads(z.read("workmonitor-mods.json"))
        return sorted(i for i in ids if valid_id(i)), meta

    def import_zip(self, path):
        """書き出した zip を読み込む。同じ名前の MOD は前の版を残して入れ替える。許可はもう一度確認する"""
        ids, meta = self.inspect_export(path)
        for mod in self.loaded_mods():
            self.unload(mod)
        with zipfile.ZipFile(path) as z:
            for mod_id in ids:
                if mod_id in self.mods:
                    try:
                        self.backup(self.mods[mod_id])
                    except OSError:
                        pass
                    self._remove_files(mod_id)
            for info in z.infolist():
                parts = info.filename.split("/")
                if info.is_dir() or len(parts) < 2:
                    continue
                if parts[0] == "mods":
                    top = parts[1][:-3] if len(parts) == 2 else parts[1]
                    if top not in ids:
                        continue
                    target = os.path.join(MODS_DIR, *parts[1:])
                elif parts[0] == "mod_data" and len(parts) == 2 and parts[1].endswith(".json"):
                    target = os.path.join(MOD_DATA_DIR, parts[1])
                else:
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with z.open(info) as s, open(target, "wb") as d:
                    shutil.copyfileobj(s, d)
        for k in self.EXPORT_KEYS:
            if k in meta:
                self.settings[k] = meta[k]
        if isinstance(meta.get("collapsed"), dict):
            self.app.config["collapsed"] = meta["collapsed"]
        for mod_id in ids:   # 読み込んだ MOD は、使う前の許可をもう一度確認する
            self._get("granted", {}).pop(mod_id, None)
        self._save()
        self.scan()
        self.load_all()
        return ids

    # ---- 起動の見張り（MOD のせいで起動できないとき用） ----
    def _boot_mark(self, mod_id):
        """いま読み込んでいる MOD を書いておく（読み込み中にアプリが落ちたら、次の起動で分かる）"""
        try:
            state = self.boot_state()
            state["loading"] = mod_id
            with open(BOOT_PATH, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except OSError:
            pass

    @staticmethod
    def boot_state():
        try:
            with open(BOOT_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"fails": 0, "loading": None}

    @staticmethod
    def boot_begin():
        """起動の始めに呼ぶ → 前回までに続けて失敗した回数と、そのとき読み込んでいた MOD"""
        state = Earo.boot_state()
        fails, loading = int(state.get("fails", 0)), state.get("loading")
        try:
            os.makedirs(core.DATA_DIR, exist_ok=True)
            with open(BOOT_PATH, "w", encoding="utf-8") as f:
                json.dump({"fails": fails + 1, "loading": None}, f)
        except OSError:
            pass
        return fails, loading

    @staticmethod
    def boot_ok():
        """しばらく動いたら呼ぶ（起動は成功した）"""
        try:
            with open(BOOT_PATH, "w", encoding="utf-8") as f:
                json.dump({"fails": 0, "loading": None}, f)
        except OSError:
            pass

    # ---- 呼び出し ----
    def _call(self, mod, func, *args, default=None):
        """MOD の関数を呼ぶ。例外はログに残してアプリは止めない。かかった時間も測る"""
        started = time.perf_counter()
        try:
            return func(*args)
        except (Exception, SystemExit):
            mod.errors += 1
            mod.error = traceback.format_exc().strip().splitlines()[-1]
            mod.log(traceback.format_exc())
            if mod.errors >= MAX_ERRORS and mod.loaded:
                mod.log(f"エラーが {MAX_ERRORS} 回起きたので止めました（直してから「再読み込み」してください）")
                self.app.events.put(lambda: mod.loaded and self.unload(mod, "stopped"))
            self._changed()
            return default
        finally:
            self._measure(mod, time.perf_counter() - started)

    def _measure(self, mod, took):
        now = time.monotonic()
        mod.costs.append((now, took))
        if took * 1000 > SLOW_CALL_MS:
            mod.log(f"⚠ 1 回の処理に {took:.1f} 秒かかりました（アプリが固まる原因になります）")
        if now - mod.heavy_checked < 5:   # 重さの確かめは 5 秒に 1 回
            return
        mod.heavy_checked = now
        if mod.cost_ms() > HEAVY_MS_PER_MIN and now - mod.heavy_warned > 600:
            mod.heavy_warned = now
            msg = f"MOD「{mod.name}」がアプリを重くしています（1 分間に {mod.cost_ms() / 1000:.1f} 秒）。MOD マネージャーで確認できます。"
            mod.log("⚠ " + msg)
            try:
                self.app._notify(msg, "重い MOD")
            except Exception:
                pass

    def _rebuild_chains(self):
        chains = {name: [] for name in EVENTS + FILTERS}
        for mod in self.loaded_mods():
            for name, funcs in mod.api._handlers.items():
                chains[name].extend((mod, f) for f in funcs)
        self._chains = {k: tuple(v) for k, v in chains.items()}

    def emit(self, event, *args):
        for mod, func in self._chains.get(event, ()):
            self._call(mod, func, *args)

    def apply_filter(self, name, value, *args):
        for mod, func in self._chains.get(name, ()):
            result = self._call(mod, func, value, *args, default=value)
            if isinstance(result, str):
                value = result
        return value

    def discord_filter(self, text, info):
        """監視スレッドから呼ばれる（Monitor.discord_filter）"""
        return self.apply_filter("discord_text", text, dict(info))

    def status(self):
        app = self.app
        m = app.monitor
        cfg = app.config
        info = core.app_info(cfg, m.app) if m.app else {"name": "", "category": "", "count": False}
        goal = cfg.get("daily_goal_min", 0)
        return {
            "state": m.state,
            "app": m.app,
            "app_name": info["name"],
            "category": info["category"],
            "counted": bool(info["count"]),
            "today_sec": int(m.today_sec),
            "today_by_app": {k: int(v) for k, v in m.today_by_name().items()},
            "goal_min": goal,
            "goal_done": goal > 0 and m.today_sec >= goal * 60,
        }

    def tick(self):
        """メイン画面の定期更新から呼ばれる。1秒ごとにイベントを出す"""
        now = time.monotonic()
        if self.settings.get("dev_reload") and now - self._last_watch >= 1:
            self._last_watch = now
            self._watch_files()
        if not self._chains or not any(self._chains.get(e) for e in ("tick", "state_change", "app_change")):
            self._prev = None
            return
        if now - self._last_tick < 0.9:   # 画面の更新は 0.5 秒ごとなので、だいたい 1 秒ごとになる
            return
        self._last_tick = now
        st = self.status()
        prev, self._prev = self._prev, st
        if prev:
            if prev["state"] != st["state"]:
                self.emit("state_change", prev["state"], st["state"], st)
            if prev["app"] != st["app"]:
                self.emit("app_change", prev["app"], st["app"], st)
        self.emit("tick", st)

    def _watch_files(self):
        """自動で再読み込み: オンにしている MOD のファイルが変わったら読み込み直す（MOD を作る人向け）"""
        for mod in list(self.mods.values()):
            if not self.is_active(mod.id) or mod.status in ("snoozed", "permission"):
                continue
            sig = mod.signature()
            if sig and sig != mod.mtime:
                mod.mtime = sig
                mod.log("🔄 ファイルが変わったので、読み込み直しました")
                self.reload(mod)

    # ---- 画面 ----
    def panel_keys(self, mod):
        return [f"mod:{mod.id}:{i}" for i in range(len(mod.api._panels))] if mod.loaded else []

    def render_panels(self):
        frame = getattr(self.app, "f_mods", None)
        if frame is None or not frame.winfo_exists():
            return
        for w in frame.winfo_children():
            w.destroy()
        folds = getattr(self.app, "_folds", None)
        if isinstance(folds, dict):   # 消した枠の見出しの記録も消す
            for key in [k for k in folds if k.startswith("mod:")]:
                folds.pop(key, None)
        count = 0
        fold = getattr(self.app, "fold", None)
        window = getattr(self.app, "panel_window", None)
        shown_windows = []
        for mod in self.loaded_mods():
            for i, (title, build) in enumerate(mod.api._panels):
                key = f"mod:{mod.id}:{i}"
                place = self.place_of(key)
                label = title or mod.name
                if place == "hidden":
                    continue
                if place == "window" and window:
                    body = window(key, label, mod)
                    shown_windows.append(key)
                    self._call(mod, build, body)
                    continue
                wrap = ttk.Frame(frame)
                wrap.pack(fill="x", padx=(14, 0), pady=(0 if count == 0 else 10, 0))   # MOD の見出しより一段下げる
                body = ttk.Frame(wrap)
                if fold:
                    # 見出しを押すと畳める（題がなければ MOD の名前を見出しにする）。右クリックでメニュー
                    fold(wrap, key, label, body, menu=lambda e, m=mod, k=key: self.app.panel_menu(e, m, k))
                else:
                    body.pack(fill="x")
                self._call(mod, build, body)
                count += 1
        if hasattr(self.app, "close_panel_windows"):
            self.app.close_panel_windows(keep=shown_windows)
        if hasattr(self.app, "mods_rendered"):
            self.app.mods_rendered(count)

    def _changed(self):
        """MOD マネージャーの表示を更新する（別スレッドからでもよいように、画面のスレッドでまとめて行う）"""
        if self.on_change is None or self._change_pending:
            return
        self._change_pending = True

        def run():
            self._change_pending = False
            if self.on_change:
                self.on_change()
        self.app.events.put(run)
