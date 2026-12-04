import pygame
import time
from pathlib import Path

# WAVファイルの保存先
music_file = Path("/home/sozo/test/Kikuta/music.wav")

# 音声再生機能の初期化
pygame.mixer.init()

# WAVファイルの読み込み
pygame.mixer.music.load(str(music_file))

# 再生開始
pygame.mixer.music.play()

# 再生終了まで待機
while pygame.mixer.music.get_busy():
    time.sleep(0.1)

# 終了処理
pygame.mixer.quit()
