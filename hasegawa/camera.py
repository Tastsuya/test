#!/usr/bin/env python3
"""Raspberry Pi Camera (Rev 1.3) の映像を、接続したディスプレイに表示するプログラム。

使い方:
    python3 camera_preview.py                  # ラズパイ標準のプレビュー表示(軽い)
    python3 camera_preview.py --mode opencv    # OpenCVのウィンドウで表示(画像処理に使いやすい)
    python3 camera_preview.py --mirror         # 左右反転(鏡のように表示)
    python3 camera_preview.py --seconds 10     # 10秒だけ表示して終了

終了: ターミナルで Ctrl+C(opencvモードでは、ウィンドウ上で q キーでも終了)
"""

import argparse
import os
import time

from libcamera import Transform
from picamera2 import Picamera2, Preview


def parse_args():
    parser = argparse.ArgumentParser(description="カメラ映像をディスプレイに表示する")
    parser.add_argument("--width", type=int, default=640, help="映像の幅(既定: 640)")
    parser.add_argument("--height", type=int, default=480, help="映像の高さ(既定: 480)")
    parser.add_argument(
        "--mode",
        choices=["native", "opencv"],
        default="native",
        help="native: Picamera2標準のプレビュー / opencv: OpenCVのウィンドウ",
    )
    parser.add_argument("--mirror", action="store_true", help="左右反転する")
    parser.add_argument("--flip", action="store_true", help="上下反転する(カメラの向きに合わせる)")
    parser.add_argument(
        "--seconds", type=float, default=0, help="表示する秒数(0なら終了操作をするまで表示)"
    )
    return parser.parse_args()


def run_native(cam, args):
    """Picamera2標準のプレビュー機能で表示する。"""
    # デスクトップ上ではQTGL、デスクトップのないコンソールではDRMを使う
    has_desktop = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    preview = Preview.QTGL if has_desktop else Preview.DRM

    cam.start_preview(preview)
    cam.start()

    started = time.time()
    try:
        while True:
            time.sleep(0.2)
            if args.seconds and time.time() - started >= args.seconds:
                break
    except KeyboardInterrupt:
        pass


def run_opencv(cam, args):
    """OpenCVのウィンドウで表示する。1フレームずつ取得するので、顔認識などの処理を足しやすい。"""
    import cv2  # sudo apt install python3-opencv

    cam.start()

    window = "Camera (q to quit)"
    started = time.time()
    last = started
    fps = 0.0

    try:
        while True:
            # RGB888 は、メモリ上では B, G, R の順に並ぶので、そのままOpenCVで使える
            frame = cam.capture_array("main")

            now = time.time()
            fps = 0.9 * fps + 0.1 * (1.0 / max(now - last, 1e-6))
            last = now
            cv2.putText(
                frame, f"{fps:.1f} FPS", (10, 25),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2,
            )

            cv2.imshow(window, frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
            if args.seconds and now - started >= args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cv2.destroyAllWindows()


def main():
    args = parse_args()

    cam = Picamera2()
    transform = Transform(hflip=args.mirror, vflip=args.flip)
    size = (args.width, args.height)

    if args.mode == "opencv":
        config = cam.create_preview_configuration(
            main={"size": size, "format": "RGB888"}, transform=transform
        )
    else:
        config = cam.create_preview_configuration(main={"size": size}, transform=transform)
    cam.configure(config)

    try:
        if args.mode == "opencv":
            run_opencv(cam, args)
        else:
            run_native(cam, args)
    finally:
        cam.stop()
        cam.close()


if __name__ == "__main__":
    main()