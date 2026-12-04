"""Read RC522 card IDs with SPI connection diagnostics; no card writes."""
import argparse
import math
import time

from wheel_light.drivers.rc522 import initialize_rf, read_versions


def diagnose_spi(rdr):
    """Probe host communication, without sending commands to a card.

    WaterLevelReg (0x0B) bits 5:0 are R/W (MFRC522 section 9.3.1.12).
    Restore its FIFO warning level after each temporary write/readback test.
    This is an aid to diagnosis, not a reader or RF self-test.
    """
    previous_speed, previous_mode = rdr.spi.max_speed_hz, rdr.spi.mode
    print("SPI診断: 元のmode=%d / 診断はmode=0" % previous_mode, flush=True)
    print("カードは離してください。リーダー内部設定だけを一時変更し、元に戻します。", flush=True)
    all_ok = True
    try:
        rdr.spi.mode = 0
        for speed in (1000000, 100000, 50000):
            rdr.spi.max_speed_hz = speed
            print("SPI speed=%d Hz" % speed, flush=True)
            versions = read_versions(rdr)
            if len(set(versions)) != 1 or versions[0] in (0x00, 0xFF):
                print("バージョン応答が不正／不安定。読み戻しテストを省略します。", flush=True)
                all_ok = False
                continue
            original = rdr.dev_read(0x0B) & 0x3F
            try:
                for expected in (0x00, 0x15, 0x2A, 0x3F):
                    rdr.dev_write(0x0B, expected)
                    actual = rdr.dev_read(0x0B) & 0x3F
                    ok = actual == expected
                    all_ok = all_ok and ok
                    print("READBACK: write=0x%02X read=0x%02X %s"
                          % (expected, actual, "OK" if ok else "NG"), flush=True)
            finally:
                rdr.dev_write(0x0B, original)
            for name, address in (("TxControlReg", 0x14), ("RFCfgReg", 0x26), ("ModeReg", 0x11)):
                print("%s=0x%02X" % (name, rdr.dev_read(address)), flush=True)
        print("SPI診断終了。これはカード読み取り成功を保証するものではありません。", flush=True)
        return 0 if all_ok else 2
    finally:
        rdr.spi.max_speed_hz = previous_speed
        rdr.spi.mode = previous_mode




def rf_status(rdr, command, error):
    # Read immediately after request(), before anticoll() changes IRQ/FIFO.
    irq, errors, fifo, control = (rdr.dev_read(address) for address in (0x04, 0x06, 0x0A, 0x0C))
    return ("RF: %s result=%s IRQ=0x%02X Error=0x%02X FIFO=%d TxIRQ=%d RxIRQ=%d TimerIRQ=%d last_bits=%d"
            % ("WUPA" if command == 0x52 else "REQA", "失敗" if error else "応答あり",
               irq, errors, fifo & 0x7F, bool(irq & 0x40), bool(irq & 0x20), bool(irq & 1), control & 7))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spi-speed", type=int, default=1000000, help="SPI clock in Hz (default 1000000)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--diagnose", action="store_true", help="compare SPI speeds and register readback, then exit")
    modes.add_argument("--rf-test", action="store_true", help="reinitialize RF modes and report request IRQ/error status")
    parser.add_argument("--gain", type=int, choices=range(8), default=4, help="receiver gain (7 is highest)")
    parser.add_argument("--reset-method", choices=("soft", "hard"), default="hard",
                        help="reset: soft command or pulse the connected RST pin (default hard)")
    parser.add_argument("--recover-after", type=float, default=10.0,
                        help="reinitialize after this many seconds without a UID (default 10; 0 disables)")
    args = parser.parse_args(argv)
    if not 10000 <= args.spi_speed <= 1000000:
        parser.error("spi-speed must be between 10000 and 1000000 Hz")
    if not math.isfinite(args.recover_after) or args.recover_after < 0:
        parser.error("recover-after must be finite and nonnegative")
    rdr = None
    try:
        from pirc522 import RFID
        # pirc522 defaults to physical (BOARD) pin numbers.
        # SDA/SS=24 (GPIO8/CE0), SCK=23 (GPIO11), MOSI=19 (GPIO10),
        # MISO=21 (GPIO9), RST=29 (GPIO5), GND=9, 3.3V=17; IRQ unused.
        rdr = RFID(bus=0, device=0, pin_rst=29, pin_irq=None, speed=args.spi_speed)
        print("RC522: SPI0 CE0 / RST=物理29番（GPIO5） / GND=物理9番 / 3.3V=物理17番 / IRQ未接続", flush=True)
        if args.diagnose:
            return diagnose_spi(rdr)

        # VersionReg is read-only (NXP MFRC522 datasheet section 9.3.4.8).
        # Repeated reads distinguish a stable version from floating SPI data.
        versions = read_versions(rdr)
        if len(set(versions)) != 1 or versions[0] in (0x00, 0xFF):
            print("RC522とのSPI通信を確認できません。", flush=True)
            print("電源を切ってから3.3V・GND・SDA/SS・SCK・MOSI・MISO・RSTの接続を確認してください。", flush=True)
            return 2
        if versions[0] in (0x91, 0x92):
            print("MFRC522のバージョン値を読み取れました。", flush=True)
        elif versions[0] in (0x80, 0x82):
            print("PN512の識別値に一致します。搭載チップの型番確認が必要です。", flush=True)
        else:
            print("標準と異なるバージョン値です。互換品の可能性もあるため、カード読取を続けます。", flush=True)
        initialize_rf(rdr, args.gain, args.reset_method)
        if args.rf_test:
            print("RFテスト: REQAとWUPAを交互に送ります。カードへの書き込みは行いません。", flush=True)
        if args.recover_after:
            print("UIDを%.1f秒取得できなければ再初期化します（カードがない通常の待機中も実施）。"
                  % args.recover_after, flush=True)
        print("付属のカード／キーホルダーを基板のアンテナ面に近づけてください。", flush=True)
        print("終了するには Ctrl+C を押します。", flush=True)
        last_report = time.monotonic()
        last_progress = last_report
        attempt = 0
        while True:
            # Alternate in normal mode too, so detection is not limited to REQA.
            command = 0x52 if attempt % 2 else 0x26
            error, _ = rdr.request(req_mode=command)
            now = time.monotonic()
            radio = rf_status(rdr, command, error) if args.rf_test or now - last_report >= 2 else None
            attempt += 1
            status = "待機中: カードからの応答なし"
            if not error:
                error, uid = rdr.anticoll()
                if not error:
                    print("カードID:", uid, flush=True)
                    last_report = time.monotonic()
                    last_progress = last_report
                    time.sleep(1)
                    continue
                status = "カードの応答あり / ID取得に失敗。一度離して、1枚だけかざしてください。"
            now = time.monotonic()
            if now - last_report >= 2:
                if radio is not None:
                    print(radio, flush=True)
                print(status, flush=True)
                last_report = now
            if args.recover_after and now - last_progress >= args.recover_after:
                print("RECOVER: %.1f秒UID未取得。method=%s / RST=物理29番（GPIO5）で再初期化します。"
                      % (now - last_progress, args.reset_method), flush=True)
                initialize_rf(rdr, args.gain, args.reset_method)
                last_progress = time.monotonic()
                attempt = 0
            time.sleep(.1)
    except KeyboardInterrupt:
        print("\n終了します。", flush=True)
        return 0
    except Exception as exc:
        print("RC522の確認を停止しました: %s" % exc, flush=True)
        return 2
    finally:
        if rdr is not None:
            try:
                rdr.cleanup()
            finally:
                rdr.spi.close()


if __name__ == "__main__":
    raise SystemExit(main())

