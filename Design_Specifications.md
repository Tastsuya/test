# 観覧車型・勉強サポート照明 ソフトウェア設計書

版数 0.1(ドラフト)｜作成日 2026年10月9日｜元資料: ソフトウェア仕様書 v0.1、製品仕様書 v0.2

## 1. はじめに

### 1.1 位置づけ

ソフトウェア仕様書(以下「仕様書」)が定めた「何をするか」を、「どう作るか」に落とし込む。クラスと責務、データ構造、判定アルゴリズム、スレッドと時間の扱い、エラー処理、運用、テストを定める。仕様書の章番号(例: 6.3)、パラメータのキー(例: drowsy.closed\_s)、確認事項(Q1〜Q19)、リスク(R1〜R13)は、そのまま参照する。

### 1.2 設計方針

1. 判断と機器操作を分ける。状態機械と判定(指標の計算)は、GPIO・カメラ・音に触れない純粋な Python のコードにし、PC 上でテストできるようにする。
2. 時間は Clock 経由で取る。本番は time.monotonic()、テストは進め方を指定できる FakeClock を使う。
3. 機器への操作はドライバ(wheel、led、audio)に閉じ込め、controller はその操作を呼ぶだけにする。
4. 状態を更新するのはメインスレッドだけにする。他のスレッドはキューに値を入れるだけで、ロックは最小限にする。
5. 判定は「レベル方式」にする。判定器は条件が成り立っているかどうかを持ち続け、controller が毎回の周期で見に行く。イベントを取りこぼしても、次の周期で再評価される。
6. 失敗したら出力を止める側に倒す。例外が起きても、モーター・LED・音を出しっぱなしにしない。
7. Python 3.9 で動く書き方にする(Optional\[X\]、match 文なし)。

## 2. アーキテクチャ

### 2.1 層構成

| 層 | 内容 | 機器への依存 |
| --- | --- | --- |
| アプリ層 | main.py(起動と終了、部品の組み立て) | あり(組み立てのみ) |
| ドメイン層 | controller、判定器、回転の計画(純粋関数)、ロックの判断(純粋関数)、設定、イベント、不在の判定 | なし |
| ドライバ層 | GPIO、LEGO モーター(観覧車とロック)、LED、音、カメラ、顔解析、人感センサーとタグリーダーの読み取り、居眠り度モデルの推論 | あり |

依存は上から下の一方向とする。ドメイン層はドライバ層を import しない(controller には、ドライバと同じ操作を持つ部品を外から渡す)。

### 2.2 コンポーネント間の流れ

- 人感センサーの読み取り → イベントキュー → controller
- タグリーダーの読み取り → イベントキュー(TAG\_SCANNED)→ controller → lock
- カメラ → 顔解析 → 観測キュー → 判定器 → controller
- 顔解析 → 居眠り度モデル → 判定器(補助。model\_score を渡す)
- controller → wheel / led / audio / lock(メソッド呼び出し)
- controller → storage(状態の保存)
- 顔解析 → 不在の判定(顔を最後に見た時刻を渡す。仕様書 6.1 の「顔が見えている間は在席」に使う)

### 2.3 ディレクトリ構成

```
wheel_light/
  main.py
  config.ini
  tags.json                    # --register-tag で登録した UID
  assets/
    alert.mp3                  # mp3(受け取り済み)。音量は最大(Q8)
    models/
      face_landmarker.task
      drowsy.pt  drowsy.json  drowsy.prev.pt    # 居眠り度モデル(学習で作る)
  data/
    photos/                    # 開発者が入れる学習用の写真
      awake/  sleepy/  sleeping/
    work/                      # 学習の作業用(作り直せる)
  logs/
  wheel_light/
    core/                      # 機器に依存しない部分
      clock.py  events.py  config.py
      controller.py
      presence_judge.py
      detectors.py             # 閉眼、横向き、居眠り、起床、集中度低下、休憩終了
      rotation_plan.py         # 回転量の計算(純粋関数)
      lock_plan.py             # LockPlanner と TagFilter(純粋関数)
    drivers/
      gpio.py                  # RealGpio / MockGpio
      motor.py  wheel.py  lock.py  led.py  audio.py
      tag_reader.py
      camera.py  face_analyzer.py  drowsy_model.py  pir_reader.py
    tools/                     # Pi で動かす学習用の道具
      prepare_photos.py  train_drowsy.py
    storage.py
  tests/                       # unittest
  systemd/wheel-light.service
```

### 2.4 スレッドとキュー

| スレッド | 周期 | 入力 | 出力 | 備考 |
| --- | --- | --- | --- | --- |
| main(controller) | 100 ms | イベントキュー、観測キュー | ドライバの呼び出し | 状態を持つのはここだけ |
| vision | 約 15 fps | カメラ映像 | 観測キューへ FaceObservation | 遅れたら古いフレームを捨てる |
| model | 約 3 fps | 顔の画像 | 最新の model\_score(共有の 1 値) | 無効のときは動かさない。スレッド数は 1 |
| pir | 200 ms | GPIO | イベントキューへ PIR\_LEVEL(変化時のみ) |  |
| tag | 100 ms | SPI(RC522) | イベントキューへ TAG\_SCANNED(立ち上がりのみ) |  |
| wheel | 命令ごと | 命令キュー | 完了時にイベントキューへ WHEEL\_DONE | モーターの操作と位置の確認 |
| lock | 命令ごと | 命令キュー | 完了時にイベントキューへ LOCK\_DONE | 施錠・解錠。wheel とは独立 |
| led | 50 ms | モード | GPIO | 点滅の制御 |
| audio | 0.5 秒 | 再生プロセス | プロセスの再起動 | 曲の終了を監視する |
| train(別プロセス) | 手動または起動時 | 写真 | モデルのファイル | 本体と同時には動かさない(7.9) |

観測キューは maxsize=64 とし、満杯のときは古い観測を捨てる。メインスレッドは周期ごとに両方のキューを空にする。

### 2.5 使用ライブラリ

| 区分 | ライブラリ | 用途 |
| --- | --- | --- |
| 要確認(仕様書 第2章) | MediaPipe、Picamera2、buildhat | 顔解析、カメラ取り込み、LEGO モーターの制御(Build HAT) |
| 要確認 | RC522 用のライブラリ(mfrc522 など)、spidev | タグリーダーの読み取り |
| 要確認 | torchvision、学習済みの重み | 居眠り度モデルの特徴の取り出し |
| 既存の環境 | RPi.GPIO、OpenCV、NumPy、PyTorch 1.12.1 | GPIO、画像処理、数値計算、推論と学習 |
| 追加 | Pillow | 写真の読み込みと、向き(EXIF)の補正 |
| 標準ライブラリ | threading、queue、dataclasses、enum、configparser、logging、json、subprocess、unittest | 基本機能とテスト |

## 3. クラス設計

### 3.1 共通の型

```
@dataclass(frozen=True)
class Event:
    type: EventType            # 下記
    t: float                   # Clock.now() の値
    data: Optional[dict] = None   # TAG_SCANNED のときは {'uid': [5 個の数値]}

EventType: PIR_LEVEL / WHEEL_DONE / TAG_SCANNED / LOCK_DONE / SHUTDOWN
           (判定の結果はイベントにせず、判定器の状態として持つ)

@dataclass
class FaceObservation:         # 仕様書 3.4
    t: float;  detected: bool
    blink_l: float;  blink_r: float
    yaw: float;  pitch: float;  roll: float
    motion: float

@dataclass
class WheelState:              # 保存の対象(第8章)
    position_deg: float        # 車輪の角度 0 〜 360
    rest_count: int            # 0 〜 8
    direction: int             # +1 または -1
    swing_in_progress: bool

class LockState(Enum):         # 仕様書 5.4
    OPEN / LOCKED / FAULT      # FAULT は保存しない(起動時に確かめ直す)
```

### 3.2 クラス一覧

| クラス | 層 | 責務 | 主なメソッド |
| --- | --- | --- | --- |
| Controller | core | 状態機械。毎周期、条件を優先順位順に評価し、遷移とドライバ操作を行う。タグのイベントも受ける | tick() |
| PresenceJudge | core | 人感センサーと顔の最終検出時刻から、在席・不在を判定する | update(t, pir\_high, last\_face\_t) |
| EyeStateFilter | core | まばたきスコアのヒステリシス | update(blink\_l, blink\_r) → 閉か |
| ClosedRatioWindow | core | 直近 60 秒の閉眼割合 | add(t, closed)、ratio()、fill\_s() |
| YawHoldTimer | core | 横向きの継続時間 | update(t, obs) → 継続秒 |
| DrowsyDetector | core | 居眠り条件(うつぶせと、居眠り度モデルの補助を含む) | update(t, obs, closed, pir\_high, model\_score)、active |
| WakeDetector | core | 起床条件 | update(t, obs, closed)、active |
| LowFocusDetector | core | 集中度低下の条件 | update(...)、active |
| RestEndDetector | core | 休憩終了の条件 | update(...)、active |
| RotationPlanner | core | 休憩 1 回分の回転先、方向の反転、範囲の検査(純粋関数) | plan\_rest(state) → RotationPlan |
| TagFilter | core | 登録した UID との照合と、続けて読んだ分の無視 | accept(uid, t) → 有効か |
| LockPlanner | core | タグを読んだときの動作(施錠、解錠、何もしない)を決める(純粋関数) | decide(lock\_state, tag\_valid) → LOCK / UNLOCK / NONE |
| WheelController | drivers | 回転命令の実行、往復回転、位置の管理 | rotate\_gondola()、start\_swing()、stop\_and\_return()、return\_to\_base()、is\_idle() |
| LockController | drivers | 閂の施錠・解錠、位置の確認、状態の保存 | lock()、unlock()、state() |
| LegoMotorDriver | drivers | Build HAT 経由のモーター操作と、エンコーダの読み取り(観覧車用とロック用で 1 つずつ) | move\_by(deg)、stop()、position\_deg()、absolute\_deg()、release() |
| TagReader | drivers | RC522 から UID を読む(止まらない読み取り) | poll() → UID または None |
| DrowsyModel | drivers | 顔の画像から、居眠り度を推論する | infer(画像) → 各段階の確率 |
| LedController | drivers | 消灯、照明、警告点滅 | set\_mode(mode) |
| AudioPlayer | drivers | 警告音楽のループ再生と停止 | play\_alert()、stop() |
| CameraSource | drivers | 映像の取り込み(Picamera2 版と、PC 用の OpenCV 版) | read() → 画像 |
| FaceAnalyzer | drivers | MediaPipe で顔を解析し FaceObservation を作る。最新の顔の画像も保持する | analyze(画像, t)、latest\_crop() |
| GpioBackend | drivers | GPIO の抽象。RealGpio と MockGpio | setup\_out()、setup\_in()、write()、read()、cleanup() |
| StateStore | storage | 状態の保存と復元 | load()、save(state) |
| PhotoPipeline | tools | 写真の検査と、顔の切り出し | run(フォルダ) → 学習用の画像とラベル |
| Trainer | tools | 特徴の取り出し、分類部分の学習、評価、書き出し | train(データ) |

## 4. 状態機械(Controller)の設計

### 4.1 周期ごとの処理

Controller は 100 ms ごとに tick() を呼ぶ。条件の判定は、優先順位の高いものから見て、現在の状態で有効な最初の 1 つだけを採用する(仕様書 5.1 の「不在 > 居眠り > 集中度低下」)。

```
def tick():
    now = clock.now()
    handle_system_events()                    # WHEEL_DONE / TAG_SCANNED / SHUTDOWN / PIR_LEVEL
    for obs in drain(obs_queue):
        detectors.feed(obs, pir_high, model_score)                   # 判定器の状態を更新
    presence.update(now, pir_high, last_face_t)

    if state != ABSENT and presence.absent_confirmed:         go(ABSENT)
    elif state == ABSENT and presence.present:                go(STUDYING)
    elif state == STUDYING and detectors.drowsy.active:       go(DROWSY)   # 休憩中は居眠りでも警告しない
    elif state == DROWSY and detectors.wake.active:           go(STUDYING)
    elif state == STUDYING and detectors.low_focus.active \
         and cooldown_ok(now) and wheel.is_idle():            go(RESTING)
    elif state == RESTING and (detectors.rest_end.active
         or now - rest_start_t >= rest_max_s):                go(STUDYING) # 上限で休憩を終える
```

### 4.2 状態ごとの入場・退場処理

| 状態 | 入場時(on\_enter) | 退場時(on\_exit) |
| --- | --- | --- |
| STARTING | 状態の復元、モデルの読み込み、人感センサーの安定待ち | 結果に応じて STUDYING か ABSENT へ |
| ABSENT | 音楽を止める、LED を消す、観覧車を元の位置へ戻してモーターの力を抜く、カメラ解析を止める | カメラ解析を再開、判定器をリセット |
| STUDYING | LED を照明にする。DROWSY・RESTING・ABSENT から来たときは判定器をリセットする | なし |
| RESTING | rest\_start\_t を記録、RotationPlanner で回転先を決め wheel に回転を命じる、状態を保存 | なし |
| DROWSY | LED を警告点滅、警告音楽の再生、wheel の往復回転を開始 | 音楽・LED・往復回転を同時に停止し、wheel に元の位置へ戻る命令を出す |

### 4.3 排他と優先順位

- 回転の命令を出せるのは controller だけで、wheel は命令を 1 つずつ順に実行する。
- 休憩の回転は、wheel が空いている(is\_idle())ときだけ始める。居眠りから戻った直後は、元の位置へ戻る動きが終わるまで休憩を始めない。条件が成り立っていれば、次の周期で再評価される。
- 居眠りの警告が始まるときに wheel が動いていた場合、往復回転の命令は現在の動きの後ろに並ぶ。休憩の回転が終わってから往復が始まる。
- ABSENT への遷移は、RESTING の途中でも行う。DROWSY へは、RESTING からは遷移しない(休憩中に寝ていても、休憩の上限に達するまで起こさない。仕様書 6.4)。

### 4.4 クールダウンとカウント

- cooldown\_ok(now): 前回の休憩開始時刻が無い、または now − last\_rest\_start\_t が rest.cooldown\_s 以上(起点は休憩の開始時刻)。
- カウントと方向は WheelState が持ち、RotationPlanner が更新後の値を計算する(第6章)。controller は計画をそのまま wheel に渡す。

### 4.5 ロックの扱い

- ロックは、勉強中・休憩中などの状態機械の外に置く。タグをかざされたとき(TAG\_SCANNED)に、状態に関わらず、LockPlanner が施錠・解錠・何もしないを決める(仕様書 6.8)。
- handle\_system\_events() の中で、TAG\_SCANNED を次のように扱う。

```
valid  = tag_filter.accept(uid, t)
action = lock_planner.decide(lock.state(), valid)      # LOCK / UNLOCK / NONE
if action == LOCK:     lock.lock()
elif action == UNLOCK: lock.unlock()                   # 休憩中、居眠り中、不在でも解錠する
```

- LockController は、施錠・解錠を 1 つずつ実行し、完了を LOCK\_DONE で知らせる。動作中は、新しい命令を受け付けない(LockPlanner が NONE を返す)。
- SHUTDOWN のときは、controller が lock.unlock() を呼び、完了を待ってから終了する(最長 lock.move\_timeout\_s)。
- ロックの状態は、居眠り・休憩・不在の判定に影響せず、影響も受けない。

## 5. 判定ロジックの設計

### 5.1 共通の約束

- 判定器はすべて、観測 FaceObservation と時刻 t を受け取り、内部の状態だけを更新する。結果は active などのプロパティで読む(レベル方式)。
- 顔を検出できなかった観測(detected = False)では、各判定器の時間のカウントを「保留」にする。保留が focus.face\_lost\_s を超えたら、継続時間のカウントを 0 に戻す。顔が取れないことを「閉眼」とは扱わない(仕様書 6.2)。ただし、うつぶせの判定(5.5)は、顔が消えている間も数える。
- 状態が遷移するときに reset() を呼び、窓と継続時間を初期化する(4.2)。

### 5.2 EyeStateFilter(まばたき)

```
closed = False                          # 初期は「開」
def update(blink_l, blink_r):
    s = (blink_l + blink_r) / 2
    if s >= close_threshold:   closed = True     # 0.6 以上で「閉」
    elif s <= open_threshold:  closed = False    # 0.4 以下で「開」
    return closed                                # その間は前の状態を保つ
```

### 5.3 ClosedRatioWindow(閉眼割合)

```
segments = deque()          # (t, dt, closed)
valid = closed_sum = 0.0
def add(t, closed):         # 顔を検出できた観測だけを追加する
    dt = min(t - last_t, MAX_DT)       # MAX_DT = 0.5 秒。欠落した区間を 1 区間として数えない
    last_t = t
    segments.append((t, dt, closed))
    valid += dt;  closed_sum += dt if closed else 0
    while segments and t - segments[0].t > window_s:     # 60 秒を超えた分を捨てる
        _, d, c = segments.popleft();  valid -= d;  closed_sum -= d if c else 0
def ratio():  return closed_sum / valid if valid > 0 else 0.0
def fill_s(): return valid                              # 有効データの量
```

窓は時間で重み付けするため、フレームレートが変わっても割合は変わらない。

### 5.4 YawHoldTimer(横向き)

```
if detected and abs(yaw) >= yaw_limit_deg:
    since = since or t;  held = t - since
elif detected:
    since = None;  held = 0.0
# 未検出: 変更しない(保留)。face_lost_s を超えたら since = None
```

### 5.5 DrowsyDetector(居眠り)

```
pose_ok = abs(yaw) <= max_yaw and abs(pitch) <= max_pitch
if detected:
    prone_since = None;  latched_down = None
    pitch_hist.add(t, pitch)                  # pitch は下向きが正。直近 1 秒だけ残す
    if closed and pose_ok:
        closed_since = closed_since or t
        active = (t - closed_since >= drowsy_closed_s)     # 3 秒
    else:
        closed_since = None;  active = False
else:                                          # 顔を検出できない
    closed_since = None
    if latched_down is None:                   # 消えた瞬間に、消える直前の下向きの最大値を固定する
        latched_down = pitch_hist.max()        # 履歴が空なら 0
    if latched_down >= prone_pitch_deg:        # 下を向いたあとに消えた = うつぶせ
        prone_since = prone_since or t
        active = (t - prone_since >= prone_hold_s) and not pir_high
    else:
        prone_since = None;  active = False    # 上や横に外れて消えた場合は対象にしない
```

顔が下を向いたあとに消えた場合(うつぶせ)も、この判定器の中で扱う(仕様書 6.3)。消えた瞬間に、消える直前 1 秒間の下向きの最大値を固定し、prone.pitch\_deg 以上なら、prone.hold\_s のあいだ顔が戻らず、人感センサーも LOW のときに active にする。顔が上や横に外れて消えた場合は、この値が小さいので対象にならない。

### 5.6 WakeDetector(起床)

DROWSY の間だけ評価する。

```
if detected and not closed:  open_since = open_since or t
else:                        open_since = None
active = (open_since is not None and t - open_since >= wake_open_s)      # 2 秒
         or (wake_motion_thresh > 0 and detected and motion >= wake_motion_thresh)
```

顔の動き量 motion は FaceAnalyzer が計算する。

```
c = (鼻先 + 左目尻 + 右目尻) / 3            # ピクセル座標
scale = |左目尻 - 右目尻|                   # 両目間距離で正規化
speed = |c - c_prev| / scale / (t - t_prev)
motion = 直近 1 秒の speed の平均
```

ランドマークの番号は MediaPipe の定義で確認する(鼻先は 1、目尻は 33 と 263 が一般に使われている)。

### 5.7 LowFocusDetector(集中度低下)

```
enough = window.fill_s() >= min_fill_s
low = (enough and window.ratio() > closed_ratio_limit) or (yaw.held >= yaw_hold_s)
active = low
```

### 5.8 RestEndDetector(休憩終了)

```
if detected and abs(yaw) < rest_end_yaw_deg and not closed:
    since = since or t;  active = (t - since >= rest_end_hold_s)     # 30 秒
else:
    since = None;  active = False
```

### 5.9 顔の向きとまばたきの取得

- 顔の向き: FaceLandmarker の出力 facial\_transformation\_matrixes(4×4)の左上 3×3 を回転行列として、yaw・pitch・roll(度)を求める関数 matrix\_to\_euler(R) を 1 つだけ作る。軸の向きと符号は実機で確かめ(右を向く、うなずく、首をかしげる)、確かめた結果を単体テストにする。
- まばたき: 出力 face\_blendshapes のうち eyeBlinkLeft と eyeBlinkRight のスコアを使う。

### 5.10 居眠り度モデルの併用(仕様書 6.9)

- DrowsyDetector の入力に、model\_score(0〜1。モデルが無いときや無効のときは None)を加える。
- 居眠りの条件は、従来の 2 つ(目の閉じ、うつぶせ)と、モデルの補助のどれかが成り立ったときに満たす。

```
if mode == 'assist' and detected and pose_ok and model_score is not None:
    if model_score >= threshold:
        model_since = model_since or t
        model_active = (t - model_since >= hold_s)      # 3 秒
    else:
        model_since = None;  model_active = False
else:
    model_since = None;  model_active = False
active = rule_active or prone_active or model_active        # どれかが成り立てば居眠り
```

- shadow: 判定には使わず、1 周期ごとに model\_score、rule\_active、prone\_active を CSV(logs/drowsy\_shadow.csv)に並べて記録する。
- model\_score は、model スレッドが出す各段階の確率から (p\_眠そう × 1 + p\_寝ている × 2) ÷ 2 を求め、直近 2 秒で平均した値。2 秒より古い値は無効(None)にする。
- モデルは居眠りの開始だけに使う。起床と休憩の判定には使わない。休憩中の居眠りは、従来どおり警告しない(4.3)。

## 6. 回転制御の設計

### 6.1 単位と位置の管理

- 位置は車輪の角度(度)で持つ。範囲は 0〜360°(ねじれ範囲)。1 ゴンドラ = 360° ÷ wheel.gondolas = G(45°)。
- 車輪にモーターを直結するため、モーターの角度 = 車輪の角度(wheel.gear\_ratio = 1.0)。コードでは、モーターへの指示を車輪の角度の差にギア比をかけた値で出す(ギアを足す場合に備える)。
- 位置はモーター内蔵のエンコーダで測る。回転量は get\_position() の差だけを使うので、get\_position() の基準が起動のたびに変わっても影響しない。
- ギアを足す場合は、起動時の位置確認(下記)が使えなくなるため、設計を見直す(R4)。

起動時の位置確認:

1. 保存した位置 p\_s(state.json)を読む。
2. 絶対位置 get\_aposition() から home\_abs\_deg を引き、0〜360° に折り返して θ\_abs とする。
3. θ\_abs と p\_s の差 d を、360° を周期とした最短の差で求める(0° と 360° は同じ角度として扱う)。
4. |d| が wheel.position\_tol\_deg 以下なら一致とみなし、現在位置を p\_s + d とする。0° と 360° のどちらかは、保存した位置が決める。
5. 一致しなければ「位置不確定」にする(8.1)。

### 6.2 RotationPlanner(純粋関数)

```
def plan_rest(state, G, gondolas=8):
    new_pos   = state.position_deg + state.direction * G
    new_count = state.rest_count + 1
    new_dir   = state.direction
    if not (0 <= new_pos <= gondolas * G):  raise RotationLimitError
    if new_count == gondolas:               # 8 回目の回転が終わったら反転する
        new_dir = -new_dir;  new_count = 0
    return RotationPlan(delta_deg=state.direction * G,
                        new_state=WheelState(new_pos, new_count, new_dir, False))
```

検証用の値(G = 45): 休憩 1〜8 回目は + 方向で、位置が 45、90、…、360 になる。8 回目のあとに方向が − になり、カウントが 0 になる。9〜16 回目は − 方向で、位置が 315、…、0 になる。16 回目のあとに方向が + に戻る。

### 6.3 WheelController のコマンド

| コマンド | 内容 | 完了時 |
| --- | --- | --- |
| ROTATE(plan) | plan.delta\_deg だけ回し、位置を確認して new\_state を確定・保存する | WHEEL\_DONE |
| SWING\_START | 往復回転を開始する(止めるまで続く) | なし |
| SWING\_STOP\_RETURN | 往復を直ちに止め、基準位置まで戻る | WHEEL\_DONE |
| RETURN\_TO\_BASE | 基準位置からずれていれば戻る(ずれていなければ何もしない) | WHEEL\_DONE |
| RELEASE | モーターの力を抜く | なし |

内部は 1 本のワーカースレッドと命令キューで構成する。is\_idle() は、実行中の命令も待っている命令も無いことを返す。

### 6.4 往復回転

- 基準位置 p0 は、開始時の位置(車輪の角度)とする。振れの向きは、ねじれ範囲(0〜360°)の内側へ向ける: p0 + A が 360° 以下なら + 方向、そうでなければ − 方向。A は wheel.alert\_swing\_deg。
- 動き: 振れの向きへ A、反対へ A(p0 に戻る)を、止められるまで繰り返す。基準からのずれは、エンコーダの位置から求める。
- 開始時に swing\_in\_progress を True にして保存する。基準位置へ戻り終えたら False にして保存する(途中で電源が切れたときに、位置が不確かだと分かるようにする。第8章)。
- 停止命令を受けたら、その場で止め、現在位置と p0 の差だけ戻る。
- 警告中の回転は往復で確定している。ゴンドラ LED の配線方式は未決だが、ねじれ範囲を 0〜360° に保つ設計なので、ソフトウェアには影響しない(Q2)。

### 6.5 LegoMotorDriver

buildhat の Motor クラスを 1 つ包む(観覧車用とロック用に、1 つずつ作る)。ポートは wheel.motor\_port、速さは set\_default\_speed に wheel.speed を渡す。

```
class LegoMotorDriver:
    def __init__(self, port, speed):
        self.motor = Motor(port);  self.motor.set_default_speed(speed)
    def position_deg(self):  return self.motor.get_position()    # 相対位置(モーターの角度)
    def absolute_deg(self):  return self.motor.get_aposition()   # 絶対位置(1 回転の範囲)
    def move_by(self, motor_deg):                                # 差を指定して回す
        self.motor.run_for_degrees(motor_deg, blocking=False)
    def stop(self):          self.motor.stop()
    def release(self):       self.motor.coast()                  # 力を抜く
```

ワーカーの回し方(wheel.py):

```
def rotate(delta_wheel_deg):
    start  = driver.position_deg()
    target = start + delta_wheel_deg * gear_ratio
    driver.move_by(delta_wheel_deg * gear_ratio)
    deadline = now() + move_timeout_s
    while not abort_flag:
        pos = driver.position_deg()
        if abs(target - pos) <= position_tol_deg * gear_ratio:  break    # 到達
        if now() > deadline:  driver.stop();  raise MotorTimeout
        sleep(0.02)
    if abort_flag:  driver.stop()
    return (driver.position_deg() - start) / gear_ratio       # 実際に動いた車輪の角度
```

- 到達の判定は、エンコーダの位置が目標の許容(wheel.position\_tol\_deg)に入ったかどうかで行う。
- 打ち切り(move\_timeout\_s、仮 10 秒。設計で追加するパラメータ)を超えたら止めて、エラーとして扱う(第10章)。

### 6.6 位置の確認と補正

- 回転のたびに、実際に動いた角度(エンコーダの差)を位置に加える。目標との差が wheel.position\_tol\_deg を超えたら、記録して 1 回だけ補正の回転を行う。それでも超えるときは、位置不確定として扱う(8.1)。
- 起動時は 6.1 の手順で、絶対位置と保存した位置を照らす。
- 方向を反転するたびに累積のずれが出ないかを、実機で 10 周ぶん測る(仕様書 11.2)。
- 回転が終わるたびに release() で力を抜くか、保持するかは、実機で決める(ゴンドラが重力で動くなら保持が必要)。

## 7. 入出力の設計

### 7.1 GpioBackend

- RealGpio: RPi.GPIO のラッパ(BCM 番号)。MockGpio: 呼び出しを記録するだけ。--sim と単体テストで使う。
- ピンの設定は config.ini の \[pins\] から読む。Build HAT が使うピン(GPIO 0, 1, 4, 14, 15, 16, 17)は、GpioBackend では設定しない。
- 終了時に cleanup() を必ず 1 回だけ呼ぶ。

### 7.2 人感センサー(pir\_reader と PresenceJudge)

- pir\_reader は 0.2 秒ごとに読み取り、前回と値が変わったときだけ PIR\_LEVEL をキューへ入れる。起動後 presence.warmup\_s の間は結果を使わない。
- PresenceJudge(core)は、次の規則で不在を確定する。仕様書 6.1 の 2 つの条件(人感センサーが LOW、顔を検出していない)が同時に成り立った時間で数える。

```
face_recent = last_face_t is not None and t - last_face_t < face_grace_s
if pir_high:
    candidate_since = None;  absent = False;  present = True
else:
    present = False
    if face_recent:  candidate_since = None            # 顔が見えている間は在席
    else:
        candidate_since = candidate_since or t
        absent = (t - candidate_since >= absence_timeout_s)    # 120 秒
```

- 人感センサーが LOW でも、顔が見えている間は不在にならない。顔が見えなくなってから absence\_timeout\_s のあいだ両方の条件が続いたときに確定する。ノートを見て顔が下を向いても、その間に人感センサーが手の動きなどを拾えば、確定しない。
- 不在が確定したあとは、人感センサーが HIGH になるまで不在を保つ(カメラ解析を止めているため、顔では復帰しない)。

### 7.3 LedController

- スレッド 1 本。モード(OFF / ILLUMINATION / ALERT)を受け取り、ALERT のときは 1 ÷ (2 × blink\_hz) 秒ごとに出力を反転する。モードの変更は 50 ms 以内に反映する。
- OFF のときと終了時は GPIO を LOW にする。

### 7.4 AudioPlayer

- 起動時に audio.file の存在を確認する。拡張子でコマンドを決める: .mp3 は mpg123 -q -a 出力デバイス、.wav は aplay -q -D 出力デバイス。
- play\_alert(): 監視スレッドを起動し、subprocess.Popen で再生する。プロセスが終了したら(曲が終わったら)すぐに再起動する。
- stop(): フラグを立てて terminate() し、1 秒待って終わらなければ kill() する。
- 出力デバイスと音量(audio.alert\_volume)は config.ini で指定する。デバイスが見つからないときは警告を記録し、音なしで動作を続ける(第10章)。

### 7.5 CameraSource と FaceAnalyzer

- Picamera2: create\_video\_configuration で 640×480、フォーマット RGB888 を指定し、capture\_array() で NumPy 配列を得る。Picamera2 の RGB888 は並び順が BGR のため、MediaPipe へ渡す前に RGB へ並べ替える(実機で確認)。
- MediaPipe: FaceLandmarker を running\_mode=VIDEO、num\_faces=1、output\_face\_blendshapes=True、output\_facial\_transformation\_matrixes=True で作る。モデルは assets/models/face\_landmarker.task。detect\_for\_video(画像, ミリ秒の時刻)で呼ぶ。
- ループ: 目標間隔(1 ÷ fps)で回す。1 フレームの処理が間隔を超えたら、古いフレームを処理せず最新のものを取る(遅れをためない)。
- 顔を検出できたフレームでは、顔を最後に見た時刻 last\_face\_t を更新する。
- 開発用に、OpenCV の VideoCapture 版 CameraSource を用意する(PC の Web カメラ。--sim)。
- 一時停止と再開に対応する。ABSENT の間はカメラ自体を stop() して消費電力を下げる。

### 7.6 TagReader(タグリーダー)

- RC522 を SPI0(CE0)につなぐ。リセットは GPIO22(rfid.rst\_pin)、電源は 3.3V。
- poll(): ライブラリの止まらない読み取りで、タグがあれば UID(5 個の数値のリスト)を返し、無ければ None を返す。
- tag スレッド: 100 ms ごとに poll() し、前回 None で今回 UID になった瞬間(立ち上がり)だけ、TAG\_SCANNED(uid)をキューへ入れる。タグが置かれたままでも、続けては入れない。
- TagFilter(core): accept(uid, t) は、次の両方を満たすときだけ有効にする。(1) 登録済みの UID(lock.tag\_uids と tags.json)のどれかと、5 個の数値が全部一致する。(2) 前回の有効な読み取りから lock.tag\_debounce\_s 以上たっている。
- 登録(--register-tag): かざしたタグの UID を、tags.json に追記する(複数登録できる)。config.ini の lock.tag\_uids(カードとキーホルダーの初期値)と合わせて使う。
- ライブラリは mfrc522 などを想定する。バージョンで関数の名前が違うため、TagReader の中に閉じ込め、外へは UID だけを出す。

### 7.7 LockController(ロック)

- LegoMotorDriver を、ポート B(lock.motor\_port)で 1 つ持つ。速さは lock.speed。観覧車用とは別のインスタンスで、別のワーカースレッドで動かす。
- lock(): 命令キューに LOCK を入れる。ワーカーは、絶対位置から施錠位置(lock.locked\_deg)までの差を求め、move\_by で動かし、到達を位置で確認する(許容は wheel.position\_tol\_deg と同じ値)。施錠位置と解錠位置の差は 180° 未満とし、差は最短の向きで求める(D7)。
- unlock(): 同様に、解錠位置(lock.unlocked\_deg)へ動かす。
- 届かないときは、lock.move\_timeout\_s で打ち切り、1 回やり直す。だめなら state を FAULT にして記録し、LED でエラーを示す。
- 状態の保存: 成功したら、lock\_state(OPEN か LOCKED)と、施錠した時刻 locked\_at(壁時計)を state.json に保存する。FAULT は保存しない。
- 起動時の確認: 保存が LOCKED で、絶対位置が施錠位置の許容内なら、LOCKED を保つ。許容外なら、解錠を試みて OPEN にする。保存が OPEN で、絶対位置が解錠位置の許容内でないときは、解錠位置へ動かす。タグリーダーが使えないときは、LOCKED を保たず解錠する(第10章)。
- 停止後の保持: 施錠位置で、モーターの力を抜くか保持するかは、実機で決める(閂が戻らない構造なら、力を抜く)。
- 終了時: unlock() してから release() する。

### 7.8 DrowsyModel(居眠り度の推論)

- 読み込み: assets/models/drowsy.pt と drowsy.json(入力の大きさ、正規化の値、段階の名前)。読めないときは None を返し、mode が assist でも従来の判定だけで動く。
- 前処理: FaceAnalyzer が、最新の顔の画像(顔の外接矩形で切り出したもの)を保持し、latest\_crop() で渡す。映像はキューに流さない。余白 20% で切り出し、drowsy\_model.input\_px 四方に縮小し、RGB にして、drowsy.json の値で正規化する。この処理(preprocess())は、学習(7.9)と同じ関数を使う。
- 構成: 特徴を取り出す部分(MobileNetV2 など。重みは固定)と、分類の部分(全結合、出力は 3 つ)。出力は softmax で、\[p\_起きている、p\_眠そう、p\_寝ている\]。
- model スレッド: drowsy\_model.fps ごとに、最新の顔の画像を取って推論し、結果を直近 2 秒で平均して、model\_score として公開する(ロック付きの 1 値)。torch.set\_num\_threads(1) とし、推論は no\_grad で行う。1 回あたり 50 ms 以内を目標にする(仮)。顔が無いときは更新しない。

### 7.9 学習(PhotoPipeline と Trainer)

- 起動: python3 main.py --train。別プロセスで動かし、本体の通常動作とは同時に動かさない(CPU とメモリを使うため)。drowsy\_model.auto\_train が on のときは、起動時に、写真の一覧と大きさ・更新時刻から作った指紋(photo\_digest)を、前回の学習時のもの(drowsy.json)と比べ、違えば本体を始める前に学習する。
- 負荷: torch.set\_num\_threads(drowsy\_model.train\_threads)、os.nice(19)。温度が 80℃ 以上になったら、下がるまで待つ。
- 前提: torchvision と学習済みの重みが使えること。使えないときは、重みのファイルを assets/models/ に置く方法を、先に決める(R13)。

手順:

1. 検査: jpg、jpeg、png だけを読む。EXIF の向きを直し、長辺 1280 px に縮小する。段階ごとの枚数が drowsy\_model.min\_per\_class に満たないときは、枚数を表示して終了する。
2. 顔の切り出し: MediaPipe で顔を検出し、preprocess() で切り出す。検出できなかった写真は、data/work/rejected.txt に書く。検出できなかった割合が 3 割を超えたら、警告する(D6)。
3. 水増し: 明るさと左右反転の版を作る(写真 1 枚につき数枚)。
4. 特徴の取り出し: 重みを固定したモデルで、全部の画像の特徴を 1 回だけ計算して、メモリに持つ。
5. 分類部分の学習: 最大 30 エポック、5 エポック改善しなければ止める。段階ごとの枚数が偏るときは、クラスの重みで補正する。
6. 評価: 撮影のまとまり(サブフォルダ)単位で分けた評価用のデータで、段階ごとの正解率、混同行列、「眠そう」以上の見逃しと誤検出を出す。サブフォルダが無いときは、写真を無作為に分け、警告を出す。
7. 書き出し: 前のモデルを drowsy.prev.pt に移し、drowsy.pt と drowsy.json(学習日、写真の枚数、各段階の枚数、正解率、photo\_digest)を書く。評価が前のモデルより悪いときは、書き換えず、結果だけを表示する。

## 8. データ設計

### 8.1 state.json

```
{
  "version": 1,
  "position_deg": 135.0,
  "rest_count": 3,
  "direction": 1,
  "home_abs_deg": 42,
  "lock_state": "LOCKED",
  "locked_at": "2026-10-09T15:30:00+09:00",
  "swing_in_progress": false,
  "clean_shutdown": true,
  "saved_at": "2026-10-09T15:31:00+09:00"
}
```

- 保存: 一時ファイルに書き、flush と fsync のあと os.replace で置き換える(書き込み中の電源断で壊れないようにする)。
- clean\_shutdown: 起動時に false を書き、正常に終了するときに true を書く。
- 起動時の検査: 読み込めない、version が合わない、clean\_shutdown が false、swing\_in\_progress が true、絶対位置との照合(6.1)が合わない、のいずれかなら、位置が不確定として警告し、基準位置合わせ(--set-home。ゴンドラの 0 番が真下に来た状態で、モーターの絶対位置を home\_abs\_deg に登録する)を促す。位置が不確定の間は、休憩の回転を行わない(誤った位置から回すのを避ける。提案。D4)。

### 8.2 config.ini(抜粋)

```
[pins]
pir = 24
led = 25

[camera]
width = 640
height = 480
fps = 15

[blink]
close_threshold = 0.6
open_threshold = 0.4

[focus]
window_s = 60
closed_ratio_limit = 0.15
yaw_limit_deg = 30
yaw_hold_s = 10
min_fill_s = 30
face_lost_s = 10

[rest]
cooldown_s = 300
end_hold_s = 30
end_yaw_deg = 20
max_s = 900

[drowsy]
closed_s = 3
max_yaw_deg = 30
max_pitch_deg = 25

[prone]
pitch_deg = 30
hold_s = 10

[wake]
open_s = 2
motion_thresh = 0        # 0 は動きによる起床判定を使わない。実測してから正の値にする

[presence]
warmup_s = 30
absence_timeout_s = 120
face_grace_s = 10

[wheel]
gondolas = 8
motor_port = A
gear_ratio = 1.0
speed = 30
position_tol_deg = 3
move_timeout_s = 10      # 設計で追加するパラメータ(仮)
alert_swing_deg = 90     # 警告中の回転は往復(固定)

[led]
alert_blink_hz = 2

[audio]
file = assets/alert.mp3
output_device = (aplay -l で確認した名称)
alert_volume = 100       # 最大(なるべく大きく)

[lock]
motor_port = B
locked_deg = 0           # 実測で決める(モーターの絶対位置)
unlocked_deg = 90        # 実測で決める(施錠位置との差は 180 未満にする)
speed = 20
move_timeout_s = 5
tag_uids = 17,34,51,68,68;85,102,119,136,204    # カード;キーホルダー
tag_debounce_s = 3

[rfid]
rst_pin = 22

[drowsy_model]
mode = off               # off / shadow / assist
threshold = 0.7
hold_s = 3
fps = 3
input_px = 112
photo_dir = data/photos
min_per_class = 30
auto_train = off
train_threads = 2
```

読み込み時の検査: 必須のキーがある、数値の範囲が正しい、open\_threshold < close\_threshold、gondolas が 8、ピン番号が重複しない、motor\_port が A〜D のどれか、gear\_ratio が正の数、lock.tag\_uids が 1 件以上、drowsy\_model.mode が off、shadow、assist のどれか。違反があれば、キー名を示して終了する。

### 8.3 調整用ログ(CSV)

--log-metrics を付けたときだけ出力する。1 行が 1 観測。 列: t、detected、blink\_l、blink\_r、closed、closed\_ratio、yaw、pitch、roll、motion、state

### 8.4 通常ログ

- 形式: 日時、レベル、モジュール名、メッセージ。
- 状態の遷移は、根拠を 1 行で書く。例: STUDYING -> DROWSY (closed 3.0s, yaw 4.1, pitch 2.3)。
- RotatingFileHandler(1 MB × 5 世代)。映像と音声は保存しない。

### 8.5 写真とモデルのファイル

- 写真: data/photos/(awake、sleepy、sleeping の下に、サブフォルダ可)に、jpg か png を入れる。開発者が入れるもので、システムは読むだけで、書き換えない。
- 作業用: data/work/(顔の切り出し、特徴、rejected.txt、学習のログ)。学習のたびに作り直せる。
- モデル: assets/models/drowsy.pt、drowsy.json、drowsy.prev.pt。
- タグ: tags.json(--register-tag で登録した UID)。config.ini の lock.tag\_uids と合わせて使う。
- shadow のログ: logs/drowsy\_shadow.csv(t、model\_score、rule\_active、prone\_active、state)。
- 画像の保存: 本体の動作中は、カメラの映像も顔の画像も、保存しない。

## 9. 主要な処理の流れ

### 9.1 起動

1. main が config.ini を読み込み、検査する(範囲外ならエラーで終了)。
2. GPIO、Build HAT と 2 つのモーター、タグリーダー、カメラ、MediaPipe、居眠り度モデル(読めなければ無効)、音声を初期化する(auto\_train が on で写真に変化があれば、ここで学習する。9.7)。失敗した部品は第10章の扱いにする。
3. StateStore.load() で状態を復元し、モーターの絶対位置と照らして位置を確かめ(6.1)、ロックの状態も確かめ(7.7)、clean\_shutdown を false にして保存する。
4. 判定器、Controller、各スレッドを生成して開始する。
5. STARTING: presence.warmup\_s の間、人感センサーの結果を待つ。結果に応じて STUDYING か ABSENT へ遷移する。

### 9.2 居眠りの検知から起床まで

1. vision が FaceObservation を観測キューへ入れる。
2. Controller.tick() が観測を判定器へ流す。DrowsyDetector が 3 秒の閉眼を数えて active になる。
3. 状態が STUDYING なら、DROWSY へ遷移する(休憩中は遷移しない。4.3)。led.set\_mode(ALERT)、audio.play\_alert()、wheel.start\_swing() を同じ周期で呼ぶ。
4. 警告中も観測は流れ続ける。WakeDetector が「開が 2 秒」または「動き量」で active になる。
5. STUDYING へ遷移する。audio.stop()、led.set\_mode(ILLUMINATION)、wheel.stop\_and\_return() を同じ周期で呼ぶ(音・LED・回転が同時に止まる)。判定器をリセットする。
6. wheel が元の位置へ戻り終わると WHEEL\_DONE が届く。以後、休憩の回転ができる。

### 9.3 休憩の判定から回転まで

1. LowFocusDetector が LOW で、cooldown\_ok() と wheel.is\_idle() が成り立つ。
2. RESTING へ遷移する。RotationPlanner.plan\_rest(state) で計画を作る。範囲外(RotationLimitError)なら、ログに記録して遷移しない。
3. wheel.rotate\_gondola(plan) を呼ぶ。回し終えたら新しい WheelState を確定し、StateStore.save() する。
4. RestEndDetector が active になるか、休憩が rest.max\_s に達したら、STUDYING へ戻る。

### 9.4 不在の確定と復帰

1. PresenceJudge が absent を確定し、Controller が ABSENT へ遷移する。
2. 音楽を止める、LED を消す、wheel.return\_to\_base()、完了後に release()、カメラを止める。
3. 人感センサーが HIGH になると present になり、ABSENT から STUDYING へ遷移する。カメラを再開し、判定器をリセットする。

### 9.5 終了

SIGINT または SIGTERM を受けたら SHUTDOWN をキューへ入れる。Controller が次の順に実行する: audio.stop() → LED を消す → wheel.return\_to\_base()(最長 10 秒)→ release() → lock.unlock()(解錠。最長 lock.move\_timeout\_s)→ StateStore.save(clean\_shutdown = true) → カメラを解放 → GpioBackend.cleanup()。

### 9.6 タグをかざしたとき(施錠・解錠)

1. tag スレッドが、タグの立ち上がりを検出して、TAG\_SCANNED(UID)をキューへ入れる。
2. Controller.tick() が TAG\_SCANNED を取り出し、TagFilter.accept(uid, t) で有効かどうかを調べる。無効なら、何もせず、記録だけ残す。
3. 有効なら、LockPlanner.decide(lock.state(), True) で、OPEN なら LOCK、LOCKED なら UNLOCK を得る。ロックが動作中、または FAULT のときは NONE になる。
4. LOCK か UNLOCK を、LockController に命じる。状態(休憩中、居眠り中、不在)は見ない。
5. LockController が閂を動かして位置を確認し、LOCK\_DONE を返す。成功なら、lock\_state と locked\_at を保存する。失敗なら、FAULT にして、LED でエラーを示す。

### 9.7 学習(--train)

1. 写真のフォルダを検査する(拡張子、向き、大きさ、枚数)。枚数が足りなければ、表示して終了する。
2. 顔を切り出す。検出できなかった写真は、rejected.txt に書く。
3. 特徴を取り出す(重みを固定。使うスレッド数と優先度を抑える)。
4. 分類部分を学習し、撮影のまとまりごとに分けて評価する。
5. 前のモデルより良ければ、drowsy.pt と drowsy.json を書き換える。悪ければ、結果だけを表示する。
6. 終了する。起動時の自動学習のときは、続けて本体を始める。

## 10. エラー処理とフェイルセーフ

方針: ドライバの例外は、状態機械へ波及させない。ドライバの中で捕まえて記録し、そのドライバだけを無効にする。

| 事象 | 検知 | 対処 |
| --- | --- | --- |
| 設定の値が範囲外 | 起動時の検査 | キー名を表示して終了する |
| カメラの取得に失敗 | read() の例外、一定時間フレームが来ない | 3 回まで再初期化する。だめなら LED をエラー点滅にして記録する。人感センサーによる在席・不在と照明は続け、居眠り・休憩の判定は止まる |
| MediaPipe の例外 | analyze() の例外 | そのフレームを未検出として扱い、記録する。連続 30 回で解析を再初期化する |
| vision スレッドが止まった | 観測の最終受信が 5 秒以上前 | 再起動を試みる。だめなら DEGRADED(居眠り・休憩の判定を止め、照明のみ)で続ける |
| Build HAT が見つからない、モーターが接続されていない | 起動時の buildhat の例外 | 記録して回転を無効にする。判定、LED、音の警告は続ける(居眠りの警告は回転なしで行う)。ロック用のモーターが使えないときは、ロックを無効にする |
| モーターが目標へ届かない(ストール、電圧の低下) | 回転が wheel.move\_timeout\_s を超える、位置が目標から wheel.position\_tol\_deg を超えてずれる | 止めて記録し、1 回だけ補正する。続けて起きたら、位置不確定として回転を無効にする |
| ロックのモーターが届かない・動かない | 施錠・解錠が lock.move\_timeout\_s を超える | 1 回やり直し、だめなら FAULT として記録し、LED でエラーを示す。解錠に失敗したときは、非常解除を使う(仕様書 Q14) |
| タグリーダーが読めない(SPI が開けない、応答が無い) | 起動時の初期化の例外、読み取りの例外が続く | タグ機能を無効にして記録し、LED でエラーを示す。施錠中だったときは、タグで解錠できなくなるため、閉じ込めないよう解錠する |
| 居眠り度モデルが読めない、推論が失敗 | 起動時の読み込み、推論の例外 | 記録して無効にし、従来の判定だけで動く |
| 学習の失敗(写真が足りない、顔を検出できない、メモリ不足) | --train の終了コードとログ | 前のモデルは変えない。理由と枚数を表示する |
| GPIO の例外 | write() や read() の例外 | 記録して該当ドライバ(人感センサー、LED)を停止する |
| state.json が壊れている、不確定 | load()、起動時の位置確認(6.1) | 位置不確定として警告し、休憩の回転を止める(8.1) |
| 音楽ファイルが無い、再生に失敗 | 起動時の確認、プロセスの終了コード | 警告を記録し、音なしで LED と回転の警告は続ける |
| 音の出力デバイスが無い | 同上 | 同上 |
| tick() の例外 | main の try/except | 記録して、その周期は何もしない。10 周期続けて起きたら、解錠してから全出力を止めて終了する(systemd が再起動) |
| 過熱 | /sys/class/thermal/thermal\_zone0/temp が 80℃ 以上 | 記録する。DEGRADED への切り替えは行わない(提案)。学習中は、一時停止して待つ(7.9) |

DEGRADED は状態機械の状態ではなく、機能を制限するフラグとして持つ。

## 11. 運用設計

- 配置: /home/sozo/wheel\_light(ユーザー sozo はセミナー環境のもの)。学習用の写真は data/photos/ に入れる。
- 権限: ユーザーを gpio、video、audio、spi のグループに入れる(通常の Raspberry Pi OS では gpio、video、audio は既定で入っている)。
- パッケージ: セミナー環境の既存パッケージは更新しない。追加分は pip3 install --user で入れ、バージョンを requirements.txt に固定する。buildhat、タグリーダーのライブラリ(mfrc522 など。spidev を含む)、Pillow も、pip3 install --user で入れる。torchvision と学習済みの重みがセミナー環境に入っているかは、先に確認する。
- Build HAT の設定: シリアルポートを有効にする(raspi-config で、シリアルのハードウェアを有効、ログインシェルは無効)。Raspberry Pi OS の版が Build HAT に対応しているかを、事前に確認する(仕様書 第2章)。
- Build HAT の電源: DC 8V ±10% の外部電源をつなぐ。常時使い、モーターが 2 つあるため、AC アダプターで容量に余裕のあるものを使う(確認中。Q9、Q12)。
- SPI の設定: タグリーダー用に、raspi-config で SPI を有効にする。
- コマンド: python3 main.py(通常の動作)、--register-tag(タグの登録)、--set-home(基準位置の登録)、--train(居眠り度の学習)。
- 起動と確認: sudo systemctl enable --now wheel-light。ログは journalctl -u wheel-light と、ログファイルで見る。

```
[Unit]
Description=Wheel Light

[Service]
Type=simple
User=sozo
WorkingDirectory=/home/sozo/wheel_light
ExecStart=/usr/bin/python3 /home/sozo/wheel_light/main.py --config config.ini
Restart=on-failure
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
```

本体はネットワークを使わないため、After にネットワークは入れない。

## 12. テスト設計

テストは標準の unittest で書く。時刻は FakeClock(advance(秒) で進める)、機器は MockGpio と偽のドライバで置き換える。

| テスト | 対象 | 内容 | 仕様書 |
| --- | --- | --- | --- |
| test\_rotation\_plan | RotationPlanner | 6.2 の検証値(16 回分)、範囲外で例外 | 6.5 |
| test\_position\_check | 起動時の位置確認(6.1) | 一致、食い違い、0° と 360° の境目 | 6.5、第8章 |
| test\_eye\_filter | EyeStateFilter | 0.5 は前の状態を保つ、0.6 で閉、0.4 で開 | 6.2 |
| test\_closed\_window | ClosedRatioWindow | フレームレートが変わっても同じ割合、60 秒を超えた分が消える、欠落区間を数えない | 6.2 |
| test\_detectors | 各判定器 | 3 秒ちょうどと 2.9 秒、顔未検出での解除、姿勢の条件、30 秒の休憩終了、うつぶせ(下向きのあとに消える、横に消える、人感センサーが HIGH) | 6.3、6.4 |
| test\_drowsy\_assist | DrowsyDetector(5.10) | assist で model\_score が閾値以上を 3 秒続けると active、shadow では判定に影響しない、model\_score が無いときは従来どおり | 6.9 |
| test\_presence\_judge | PresenceJudge | 人感センサーが LOW で顔あり・顔なし、120 秒の境目 | 6.1 |
| test\_controller | Controller | 仕様書 5.3 の遷移のすべての行、優先順位、クールダウン、wheel の空き待ち、休憩中の居眠り(休憩の上限で警告) | 第5章 |
| test\_tag\_filter | TagFilter | カードとキーホルダーの両方が有効、未登録は無効、続けて読んだ分を無視 | 6.8 |
| test\_lock\_planner | LockPlanner | OPEN なら施錠、LOCKED なら解錠、休憩中・居眠り中・不在でも解錠、動作中と FAULT は何もしない | 6.8 |
| test\_photo\_pipeline | PhotoPipeline | 拡張子、向きの補正、枚数不足で停止、検出できなかった写真の一覧 | 6.9 |
| test\_trainer | Trainer | 撮影のまとまりが学習用と評価用に分かれない、前のモデルより悪いと置き換えない | 6.9 |
| test\_state\_store | StateStore | 保存の途中失敗、不正な JSON、不確定の判定、lock\_state の保存と復元 | 第8章 |
| test\_config | Config | 範囲の検査、wake.motion\_thresh = 0 の扱い、lock.tag\_uids の読み込み | 第7章 |

実機の確認は仕様書 11.2〜11.4 のとおり。実機の試験に入る条件は、PC 上のテストがすべて通ることとする。

## 13. 仕様書との対応と未決事項

### 13.1 対応表

| 仕様書 | 設計書 |
| --- | --- |
| 6.1 在席検知 | 4.1、7.2、9.4 |
| 6.2 顔の指標 | 5.2〜5.4、5.9 |
| 6.3 居眠り検知 | 5.5、5.6、5.10、6.4、9.2 |
| 6.4 集中度検知と休憩管理 | 4.4、5.7、5.8、9.3 |
| 6.5 回転制御 | 6.1〜6.3、6.5 |
| 6.6 LED | 7.3 |
| 6.7 警告音楽 | 7.4 |
| 4.5 預かり箱、5.4 ロックの状態、6.8 スマホの預かりとロック | 4.5、7.6、7.7、9.6 |
| 6.9 居眠り度の学習 | 5.10、7.8、7.9、8.5、9.7 |
| 第8章 永続化・設定・ログ | 第8章 |
| 第9章 起動・停止・運用 | 9.1、9.5、第11章 |
| 第10章 非機能要件 | 第10章、第12章 |

### 13.2 設計上の追加確認事項

- D1: 決定: 顔が下を向いたあとに消えた場合は、うつぶせとみなして警告する(5.5)。残る課題は、本を読むなど下を向いて動かないときの誤警告と、警告中に席を立ったときに不在の確定(120 秒)まで警告が続くこと。
- D2: 回転の音や振動が学習の妨げにならないか。wheel.speed を、実機で決める。
- D3: Build HAT の電源。8.4V の積層電池では常時運転に向かず、電圧が下がるとモーターの動きに影響する恐れがある。AC アダプターを使うかを確認する(Q9)。
- D4: 位置が不確定のときの動作。本書は休憩の回転を止める案(提案)。
- D5: モーターが 2 つになり、Build HAT の電源の負荷が増える。タグによる解錠を最優先にするため、観覧車の回転中でも、ロックのモーターは動かす。電源の容量が足りないときに限り、観覧車の回転を止める案とし、実機で確かめる。
- D6: 学習用の写真のうち、顔を検出できないものの割合が高いと、学習に使える枚数が減る。検出できなかった割合が 3 割を超えたときは、警告を表示する(提案)。
- D7: ロックの施錠位置と解錠位置の差が 180° を超えると、絶対位置による確認(7.7)があいまいになる。差を 180° 未満にする。

### 13.3 仕様書の確認事項と、設計上の切り替え点

| 確認事項 | 設計上の切り替え点 |
| --- | --- |
| Q1 不在の判定 | PresenceJudge の規則(7.2)。顔検出の併用で確定 |
| Q2 警告中の回転 | 往復で確定(配線方式は未決だが、ソフトウェアには影響しない) |
| Q3 基準位置 | --set-home、位置不確定の扱い(8.1、D4) |
| Q5 クールダウンの起点 | 起点は rest\_start\_t で確定。cooldown\_ok() の 1 か所に集約している |
| Q8 警告音楽 | audio.file、audio.alert\_volume(最大 100) |
| Q9 モーターと Build HAT | LegoMotorDriver、wheel.speed、起動時の位置確認(6.1) |
| Q11 勉強の始まりと終わり | TagFilter、LockPlanner(状態に関わらず、タグで施錠・解錠。4.5、7.6) |
| Q12 ロック用モーター | LockController(ポート B)、D5 |
| Q14 非常解除 | 機械的な手段で行う。ソフトウェアは異常時に解錠する側に倒す(7.7、第10章) |
| Q15 タグリーダーの置き場所 | ソフトウェアには影響しない(SPI の配線のみ) |
| Q16 勉強の前後の判定 | 現状は常時動作。変える場合は、Controller の tick(4.1)に、勉強中かどうかの条件を足す |
| Q17〜Q19 居眠り度の学習 | 3 段階、Pi 上で学習、写真をフォルダに入れて自動で学習(5.10、7.8、7.9) |
