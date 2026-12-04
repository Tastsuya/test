# 観覧車型・勉強サポート照明

Raspberry Piで観覧車の回転、ロッカー、RFIDカード、カメラによる睡眠・起床判定、照明、音声を制御するプログラムです。

## ファイル構成

- `wheel_light/`: 制御本体、機器ドライバー、設定、確認ツール、単体テスト、実行用モデル・音声。
- `main.py`: 制御アプリの起動入口。
- `card_sleep_wake.py`: カード認証・ロッカー・睡眠／起床判定・照明の一括起動。
- `rfid_read.py`: RC522の読み取り・接続診断。
- `turn_simple.py`、`wheel_led.py`: モーター・照明の単体プログラム。
- `test/`: カメラ、モーター、LED、スピーカーの試作・確認プログラムと音声。
- `assets/`: 既存の顔認識モデル。
- `Design_Specifications.md`、`sozo_shiyosho.pdf`、`prot(3).sim1`: 設計資料と回路シミュレーション。

詳しい配線、依存パッケージ、起動方法は [wheel_light/README.md](wheel_light/README.md) を参照してください。モデルの出典は [wheel_light/assets/models/README.md](wheel_light/assets/models/README.md) に記載しています。従来の試作ファイルはリポジトリ直下にも残しています。

## 設定と起動

既存プログラムには `/home/sozo` を前提とするパスが含まれています。別の場所へ配置する場合は、設定の音声ファイルパス、起動コマンド、systemdサービスのパスを配置先へ合わせてください。

アップロード版の設定・説明・テストで使用するカードIDはサンプル値です。実機で使用する前に `wheel_light/config.ini` の `[lock] tag_uids` に登録するカードのIDを設定してください。実機にある元ファイルは変更していません。

```sh
python3 card_sleep_wake.py
```

この起動入口は観覧車用モーターを無効にして、カード認証・ロッカー・判定・照明を実行します。回転制御を含む各モードの使い方は詳細READMEを参照してください。

## テスト

リポジトリのルートで実行します。

```sh
python3 -m unittest discover -s wheel_light/tests
```

ログ、実行中のロックやモーター位置、顔写真、ローカルで学習した個人用モデル、Pythonキャッシュはアップロード対象から除外しています。
