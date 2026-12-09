==============================================================
  WorkMonitor の MOD の作り方（Earo MOD ローダー / API 3）
==============================================================

WorkMonitor には MOD ローダー「Earo」が入っています。
MOD はふつうの Python のプログラムです。setup(api) という関数を書くと、
WorkMonitor の起動時（または MOD をオンにしたとき）に呼ばれます。

  ⚠ MOD はこのアプリと同じ権限で動きます（ファイルの読み書き・通信もできます）。
    人からもらった MOD は、中身を確認するか、信頼できる人のものだけ入れてください。


--------------------------------------------------------------
 1. いちばん小さい MOD
--------------------------------------------------------------

  メモ帳などで、次の内容を「my_first_mod.py」という名前で保存します
  （文字コードは UTF-8）。

    MOD_INFO = {
        "name": "はじめての MOD",
        "version": "1.0.0",
        "author": "あなたの名前",
        "description": "作業中になったら通知します。",
    }

    def setup(api):
        @api.on("state_change")
        def changed(old, new, status):
            if new == "working":
                api.notify(f"{status['app_name']} で作業を始めました")

  このファイルを WorkMonitor のメイン画面（または MOD マネージャー）に
  ドラッグ＆ドロップすると、確認のあとで追加され、すぐに動き始めます。


--------------------------------------------------------------
 2. MOD の置き場所と形
--------------------------------------------------------------

  置き場所:  %APPDATA%\WorkMonitor\mods
             （設定 → Mods → MOD マネージャー →「📁 フォルダ」で開けます）

  MOD の形は3つあります。
    ・my_mod.py                 … ファイル1つの MOD
    ・my_mod\__init__.py        … フォルダの MOD（ファイルを分けたいとき）
                                   フォルダの中の別ファイルは
                                   from . import helper のように読み込めます
    ・my_mod.zip                … 上のどちらかを zip にしたもの（配布用）
                                   中身は「__init__.py が入ったフォルダ1つ」
                                   か「.py ファイル1つ」にしてください

  ファイル名（フォルダ名）がその MOD の ID になります。
    ・使える文字: 英数字・日本語・_・-（_ や . で始まる名前は読み込みません）
    ・同じ ID の MOD を入れると上書きされます

  mods フォルダに直接ファイルを置いた場合は、MOD マネージャーの「MOD 全体の設定」の
  「すべて再読み込み」で一覧に出ます（最初はオフなので、オンにしてください）。

  mods\examples に作例があります（このフォルダの中は読み込まれません）。
    ・hello.py     … イベント・通知・ボタンの基本
    ・pomodoro.py  … メイン画面に枠を足す、オーバーレイの文字を変える、データを保存する


--------------------------------------------------------------
 3. MOD_INFO（なくても動きますが、書くのがおすすめ）
--------------------------------------------------------------

    MOD_INFO = {
        "name": "表示名",
        "version": "1.0.0",
        "author": "作者",
        "description": "説明（MOD マネージャーやストアに表示されます）",
        "api": 1,          # 必要な Earo の API の版（1: WorkMonitor 1.6.0〜 / 2: 1.7.0〜 / 3: 1.9.0〜）
                           # 「API 2 から」「API 3 から」と書かれた機能を使うときは、その数にしてください
        "requires": [],    # 【API 3 から】必要な MOD の ID のリスト（例: ["pomodoro_plus"]）
                           # 先にその MOD を読み込みます。MOD ストアでは、いっしょに入ります
        "tags": [],        # 一覧の絞り込みに使うタグ（12 文字まで・5 個まで。例: ["勉強", "集中"]）
    }

  MOD_INFO は、プログラムを実行せずに読み取って一覧に表示します。
  そのため、値は文字や数字をそのまま書いてください（計算や変数は使えません）。


--------------------------------------------------------------
 4. setup と teardown
--------------------------------------------------------------

  def setup(api):      … 必須。MOD を読み込んだときに1回呼ばれる
  def teardown(api):   … なくてもよい。MOD を止めるとき・アプリを終了するときに呼ばれる

  api.on() や api.after() で登録したものは、止めるときに自動で外れます。
  自分で作ったスレッドや開いたファイルは teardown で片付けてください。


--------------------------------------------------------------
 5. イベント   api.on("イベント名", 関数)   ／   @api.on("イベント名")
--------------------------------------------------------------

  "tick"           (status)                  約1秒ごと
  "state_change"   (old, new, status)        作業中・休憩中などが変わったとき
  "app_change"     (old_app, new_app, status) 前面のアプリが変わったとき（exe 名）
  "goal_reached"   (goal_min, streak)        1日の目標を達成したとき（1日1回）
                                              goal_min=目標（分）、streak=連続日数
  "day_change"     (day)                     日付が変わったとき（"2026-10-28" の形）
  "quit"           ()                        アプリを終了するとき
  "setting_change" (key, value)              【API 3 から】この MOD の設定が変わったとき（9 番を見てください）

  状態（old / new / status["state"]）は次の3つです。
    "working"   … 作業中（数えるアプリを操作している）
    "idle"      … 休憩中（しばらく操作していない）
    "excluded"  … 数えないアプリを使っている

  status は次のような dict です（api.status() でいつでも取れます）。
    {
      "state": "working",
      "app": "code.exe",                 # 前面のアプリの exe 名
      "app_name": "VS Code",             # 表示名
      "category": "開発",
      "counted": True,                   # 作業に数えるアプリか
      "today_sec": 5025,                 # 今日の作業時間（秒）
      "today_by_app": {"VS Code": 3600, "Chrome": 1425},   # 表示名ごとの秒数
      "goal_min": 180,                   # 1日の目標（分。0 なら目標なし）
      "goal_done": False,
    }


--------------------------------------------------------------
 6. フィルター（表示する文字を書き換える）   @api.filter("名前")
--------------------------------------------------------------

  関数は文字を受け取り、書き換えた文字を返します。
  None や文字以外を返すと、元の文字のままになります。
  複数の MOD が登録したときは、読み込んだ順につながります。

  "overlay_text"  (text)        オーバーレイの2行目（例: "VS Code · 今日 1時間23分"）
  "discord_text"  (text, info)  Discord に出す文（例: "作業中"）
                                info は {"name", "category", "count", "discord"}
                                ※ これだけは裏のスレッドから呼ばれます。
                                  画面（Tk）を触らず、すぐ終わる処理にしてください。

    @api.filter("overlay_text")
    def add_emoji(text):
        return "🔥 " + text

  "notify"  (text, title, mod_id)   【API 2 から】MOD が通知を出すとき（WorkMonitor 本体の通知は対象外）
                                    False を返すとその通知を出さず、文字を返すと文を変えます。
                                    mod_id は通知を出そうとした MOD の ID（自分なら api.id）

    @api.filter("notify")
    def mute_at_night(text, title, mod_id):
        if mod_id != api.id and 22 <= datetime.now().hour:
            return False


--------------------------------------------------------------
 7. 画面に足す
--------------------------------------------------------------

  api.add_panel(build, title=None)
      メイン画面（今日のアプリ別の下）に枠を足します。
      build(frame) には ttk.Frame が渡されるので、その中に部品を置きます。
      テーマを変えたときや、ほかの MOD をオン・オフしたときに
      作り直されるため、build は何度呼ばれてもよいように書き、
      値は部品ではなく変数（や api.data）に持っておいてください。

        from tkinter import ttk

        def setup(api):
            def build(frame):
                ttk.Label(frame, text="こんにちは").pack(anchor="w")
            api.add_panel(build, title="私の MOD")

  api.add_action(text, func)
      MOD マネージャーでこの MOD を選んだときに出るボタンを足します。
      枠は、使う人がメイン画面の見出しの ▽ で畳んだり、右クリックで別の小窓に出したり、
      MOD マネージャーで順番を変えたりできます。

  api.refresh_panels()   … 枠を作り直します
  api.colors             … テーマの色 {"text", "sub", "bg", "accent", "green", "orange", "red"}
  api.dark               … ダークテーマなら True


--------------------------------------------------------------
 8. そのほかの機能
--------------------------------------------------------------

  api.notify(text, title=None)   Windows の通知を出す（title を省くと MOD の名前）
  api.log(*values)               MOD マネージャーの「ログ」に書く（print の代わりに）
  api.after(ms, func, *args)     ms ミリ秒後に func を呼ぶ（取り消すときは api.cancel(戻り値)）
                                  くり返したいときは、func の中でもう一度 api.after を呼ぶ
  api.call_soon(func, *args)     別スレッドから、画面のスレッドで func を呼んでもらう
  api.open_path(path)            【API 2 から】フォルダか、見るだけのファイル（.html .md .txt .csv .json
                                  .log .png .jpg .gif .svg .pdf）を Windows の既定のアプリで開く。
                                  .exe や .bat などプログラムとして動くファイルは開かず False を返す
                                  （os.startfile は公開する MOD では使えないので、こちらを使ってください）
  api.data                       MOD 専用の保存用 dict（起動時に読み込まれる）
  api.save_data()                api.data をファイルに保存する
                                  （%APPDATA%\WorkMonitor\mod_data\<MOD の ID>.json）
  api.config()                   WorkMonitor の設定のコピー（変えても反映されません）
  api.version                    WorkMonitor のバージョン（例: "1.6.0"）
  api.id                         この MOD の ID
  api.mod_dir                    この MOD のフォルダ（フォルダの MOD なら、そのフォルダ）
  api.root                       Tk のメインウィンドウ（ダイアログを出すときの親などに）
  api.app                        WorkMonitor 本体。上級者向けで、中身は予告なく変わります


--------------------------------------------------------------
 9. 設定（使う人が変えられる値）  【API 3 から】
--------------------------------------------------------------

  api.setting(key, label, default, kind=None, choices=None, minimum=None, maximum=None, note="")
      設定を 1 つ登録して、いまの値を返します。MOD マネージャーの「設定」に入力欄が自動で並び、
      使う人が変えて「保存」できます（値は mod_data\<MOD の ID>.settings.json に保存されます）。
      kind: "bool"（オン・オフ）/ "int" / "float"（数）/ "str"（文字）/ "choice"（choices から選ぶ）
            省略すると default の型で決まります
  api.get_setting(key)           いまの値
  api.settings                   いまの値の dict（読むだけ）
  "setting_change" イベント      設定が保存されて変わったときに (key, value) で呼ばれます

    MOD_INFO = {"name": "休憩のお知らせ", "version": "1.0.0", "author": "あなた",
                "description": "決めた分だけ作業したら知らせます。", "api": 3}

    def setup(api):
        api.setting("minutes", "何分ごとに知らせるか", 50, minimum=5, maximum=180)
        api.setting("sound", "音も鳴らす", True)
        api.setting("style", "知らせ方", "通知", choices=["通知", "ログだけ"])

        @api.on("setting_change")
        def changed(key, value):
            api.log(f"{key} を {value} にしました")

        @api.on("tick")
        def tick(status):
            if status["today_sec"] and status["today_sec"] % (api.get_setting("minutes") * 60) == 0:
                api.notify("休憩しましょう")


--------------------------------------------------------------
 10. 使う人が MOD をどう扱えるか（作るときに知っておくと便利）
--------------------------------------------------------------

  MOD マネージャー（設定 → Mods）で、使う人は次のことができます。
    ・オン・オフ、今日だけオフ（次の日に自動でオンに戻る）、再読み込み、削除
    ・プロファイル（「作業用」「休日用」などオン・オフの組み合わせ）の切り替え
    ・メイン画面の枠の順番、枠を出す場所（メイン画面・別の小窓・表示しない）
    ・この MOD の通知を出さない、おやすみ時間（MOD の通知をまとめて止める）
      同時にたくさんの通知が来たときは、1 つの通知にまとめられます
    ・前の版に戻す（入れ替える前の版を 3 つまで残します）
    ・MOD・MOD のデータ・設定の書き出しと読み込み（PC を移すとき）

  使う前の許可
    通信・ファイルの書き込み・作業記録の読み取り・ファイルを開く・ほかの MOD の通知の変更などを
    する MOD は、初めてオンにするとき（と、更新で新しくそれをするようになったとき）に
    「この MOD は次のことをします。許可しますか？」と聞かれます。
    公開の自動審査で不合格になる書き方（subprocess など）がある MOD は「強い権限」として
    赤い字で表示されます。

--------------------------------------------------------------
 11. 守ってほしいこと
--------------------------------------------------------------

  ・setup やイベントの関数は、すぐに終わらせてください。
    time.sleep() や長い処理をすると、アプリの画面が固まります。
    時間のかかる処理（通信など）は threading で別スレッドにして、
    結果を画面に出すときは api.call_soon() を使ってください。
  ・画面（Tk の部品）は、画面のスレッド（イベント・after・call_soon の中）でだけ触ってください。
  ・MOD の中で例外が起きてもアプリは止まりません。エラーは MOD マネージャーの「ログ」に出ます。
    同じ MOD で 10 回エラーが起きると、その MOD は自動で止まります。
    直してから「再読み込み」を押してください。
  ・記録ファイル（%APPDATA%\WorkMonitor\logs）や設定を書き換える MOD は作らないでください。
    記録が壊れることがあります。
  ・パスワードやアカウントの情報を扱う MOD は作らないでください。


--------------------------------------------------------------
 12. 使えるモジュール
--------------------------------------------------------------

  Python 版（python app.py）で動かしているときは、入っているものは何でも使えます。

  exe 版（配布版）では、アプリに同梱されているものだけ使えます。
    ・tkinter（ttk・messagebox・filedialog・simpledialog・colorchooser）
    ・json, os, re, time, datetime, calendar, math, random, statistics, string,
      csv, threading, urllib.request, urllib.parse, hashlib, uuid, textwrap,
      winsound, zipfile, ctypes など
    ・PIL（Pillow）
  そのほかのライブラリが必要なときは、MOD のフォルダの中に入れて
  from . import ～ で読み込んでください（純粋な Python のものに限ります）。


--------------------------------------------------------------
 13. うまく動かないとき
--------------------------------------------------------------

  ・MOD マネージャーで MOD を選ぶと、「ログ」にエラーの内容が出ます。
  ・ファイルを直したら「再読み込み」で読み込み直せます（アプリの再起動は不要）。
    MOD マネージャーの「MOD 全体の設定」で「MOD のファイルを保存したら、自動で読み込み直す」を
    オンにすると、保存するたびに自動で読み込み直します（作るときに便利です）。
  ・MOD マネージャーの「重さ」で、直近 1 分間に MOD の処理にかかった時間が分かります。
    重すぎるとアプリが知らせます。1 回の処理が 0.5 秒を超えると、ログに ⚠ が出ます。
  ・起動に 2 回続けて失敗すると、次の起動で「MOD を止めて起動しますか？」と聞きます。
  ・MOD のせいでアプリが起動しなくなったときは、次のどちらかをしてください。
      - WorkMonitor.exe --no-mods で起動する（MOD を読み込まないセーフモード）
      - mods フォルダから、その MOD を消す（または名前の先頭に _ を付ける）

  質問や不具合の報告: https://github.com/kaikomziu/WorkMonitor/issues


--------------------------------------------------------------
 14. 公式サイトへの投稿
--------------------------------------------------------------

  作った MOD は、公式サイトの「MOD」ページから投稿できます。
    https://kaikomziu.github.io/WorkMonitor/mods.html
  WorkMonitor のアカウントでログインして、ファイル（.py か .zip）を選んで投稿します。
  10〜20 分ほどで自動審査が終わり、合格すると GitHub に置かれて、
  誰でも公式サイトからダウンロードできるようになります。

  投稿のきまり
    ・ファイル名が MOD の名前になります。英小文字・数字・_・- で 2〜40 文字にしてください
      （例: my_timer.py / my_timer.zip。zip の中のフォルダ名も my_timer にします）
    ・MOD_INFO に name・version・author・description を書いてください
      version は「1.0.0」のような数字と点の形です。更新するときは大きくしてください
    ・同じ名前の MOD を更新できるのは、最初に公開した人だけです

  公開した MOD を更新する（バージョンアップ）
    1. MOD を直して、MOD_INFO の version を大きくします（例: "1.0.0" → "1.1.0"）
    2. 公式サイトの MOD ページでログインし、「あなたの MOD」の「新しいバージョンを投稿」を押します
       （そのまま同じファイル名で投稿しても、更新として扱われます）
    3. 「更新内容」に何を変えたかを書いて（任意）、投稿します
    4. 自動審査に合格すると新しいバージョンが公開されます。前のバージョンも
       「以前のバージョン」から 10 個までダウンロードできます
    ※ MOD を使っている人は、新しいバージョンをダウンロードしてドラッグ＆ドロップすると
      上書きで更新できます（MOD が保存したデータは残ります）
    ・zip に入れられるのは .py .txt .md .json .csv .png .jpg .gif .ico .wav だけです
    ・スクリーンショットを 3 枚まで（PNG か JPEG、1 枚 300KB まで）いっしょに投稿できます。
      一覧に表示されます。審査で作り直して、撮影情報などは取り除きます
    ・requires に書けるのは、公開中の MOD だけです
    ・api.setting / setting_change を使うときは MOD_INFO の api を 3 以上に、
      api.open_path / notify フィルターを使うときは 2 以上にしてください（不合格になります）

  自動審査で不合格になるもの（投稿された MOD は実行せず、書き方を調べます）
    ・ほかのプログラムの起動（subprocess、os.system、os.startfile など）
    ・Windows の機能やメモリの直接操作（ctypes、winreg など）
    ・文字から組み立てたコードの実行（eval、exec、compile、__import__、importlib、pickle など）
    ・ファイルやフォルダの削除（os.remove、shutil.rmtree、Path.unlink など）
    ・キー入力・マウスの監視や操作（keyboard、pynput など）
    ・通信の仕組みの直接利用（socket など。通信は urllib.request を使ってください）
    ・パスワード・トークン・鍵などが保存された場所を指す文字（ブラウザの Login Data、
      Discord の Local Storage、session.bin など）
    ・WorkMonitor の内部の利用（api.app、import core / cloud など）と、
      ほかの物の非公開の値（api._loader のような _ で始まる名前。自分のクラスの self._x はよい）
    ・getattr(x, 名前の変数) のように、名前を組み立てて使う書き方
    ・見えない文字、1行 2000 文字を超える行、5000 文字を超える文字列
    ・tkinter.Tk() / tkinter.Tcl() の作成と「.tk」の利用（Tcl のコマンドでプログラムを起動できるため）。
      ウィンドウは tkinter.Toplevel(api.root) で作ってください
    ・webbrowser.open に https:// で始まる URL 以外を渡すこと（URL はそのまま書いてください。
      ファイルやフォルダを開くときは api.open_path）、webbrowser.get
    ・api の機能の書き換え（api.notify = ... や type(api) など。ほかの MOD の通知を
      止めたいときは notify フィルターを使ってください）
    ・クリップボードや画面の読み取り（clipboard_get、PIL.ImageGrab）、スタートアップへの登録
  通信・ファイルの読み書き・スレッドなどは使えますが、公式サイトの一覧に
  「この MOD が行うこと」として表示されます。

  自分のパソコンで投稿前に試すには（Python が必要）:
    python tools/mod_review.py my_timer.py
  （WorkMonitor のソースコード https://github.com/kaikomziu/WorkMonitor にあります）

  投稿した MOD の利用と、公開された MOD の利用については、利用規約 第8条を確認してください。
  MOD の利用は自己責任で、運営者は MOD による損害の責任を負いません。
