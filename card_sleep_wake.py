#!/usr/bin/env python3
"""カード認証から睡眠・起床判定までを実行する専用の起動プログラム。

カラーLEDの配線: DATA=物理31、CLOCK=物理13、LATCH=物理33。
実行: python3 /home/sozo/card_sleep_wake.py
ロッカーはポートBで施錠60°・解錠0°。--no-lockでロッカーだけ模擬動作。
観覧車の実回転は無効。認証後に白色・カラーLED全系統と4個のインジケーターを点灯。
睡眠警告時は元の照明演出、起床時は白色・カラーLED全点灯へ戻る。
起床状態60秒で15秒休憩。休憩ごとにカラーの組を1・2→3・4→…と進め、同じ2系統だけ点滅。
白色は点灯を維持。物理16・18・22・32のインジケーターは15秒ごとに1個消灯し、休憩終了で再点灯。
終了: Ctrl+C
設定: wheel_light/config.ini（--config で変更可能）
"""


def main(argv=None):
    import sys

    # 既存の session を使い、認証・判定・機器の終了処理を共通化する。
    from wheel_light.session import main as run_session

    arguments = list(sys.argv[1:] if argv is None else argv)
    return run_session(["--no-motor", "--indicator", "--color-led"] + arguments)


if __name__ == "__main__":
    raise SystemExit(main())
