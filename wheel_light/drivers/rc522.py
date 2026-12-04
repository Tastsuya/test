"""Shared RC522 initialization, including the hardware reset verified on this Pi."""
import time


def open_reader(rst_pin=22, speed=1000000, gain=7):
    """Open only the reader; rst_pin uses physical BOARD numbering."""
    from pirc522 import RFID
    import RPi.GPIO as gpio
    try:
        reader = RFID(bus=0, device=0, pin_rst=rst_pin, pin_irq=None,
                      pin_mode=gpio.BOARD, speed=speed)
    except OSError as exc:
        raise RuntimeError("RC522を開けません（SPI0 CE0: /dev/spidev0.0）: %s" % exc) from exc
    try:
        versions = read_versions(reader)
        if len(set(versions)) != 1 or versions[0] in (0x00, 0xFF):
            raise RuntimeError("RC522のSPI応答が不正／不安定です: %s" % versions)
        initialize_rf(reader, gain=gain, reset_method="hard")
        return reader
    except BaseException:
        try:
            reader.cleanup()
        finally:
            reader.spi.close()
        raise


def read_versions(rdr):
    versions = []
    for _ in range(5):
        versions.append(rdr.dev_read(0x37))
        time.sleep(.05)
    print("VersionReg: " + " ".join("0x%02X" % value for value in versions), flush=True)
    return versions


def initialize_rf(rdr, gain, reset_method="soft"):
    """Initialize Type A at 106 kbit/s after allowing reset to settle.

    The installed pirc522 initializes immediately after reset. This diagnostic
    waits as the reference MFRC522 library does, then explicitly sets RF modes.
    Register definitions: NXP MFRC522 sections 9.3.2 and 9.3.3.
    """
    rdr.spi.mode = 0
    print("RESET: method=%s / before CommandReg=0x%02X" % (reset_method, rdr.dev_read(0x01)), flush=True)
    if reset_method == "hard":
        import RPi.GPIO as gpio
        # RFID has already configured its selected RST pin as an output.
        # Preserve its GPIO numbering mode and leave other pins alone.
        try:
            gpio.output(rdr.pin_rst, gpio.LOW)
            time.sleep(.01)
        finally:
            gpio.output(rdr.pin_rst, gpio.HIGH)
    else:
        rdr.dev_write(0x01, 0x0F)  # SoftReset
    time.sleep(.05)
    deadline = time.monotonic() + .5
    command = rdr.dev_read(0x01)
    while command & 0x10:  # PowerDown; oscillator not ready yet
        if time.monotonic() >= deadline:
            raise RuntimeError("リセット後もPowerDownが解除されません: method=%s CommandReg=0x%02X "
                               "Status1Reg=0x%02X VersionReg=0x%02X。電源・RST配線・発振回路・搭載チップを確認してください。"
                               % (reset_method, command, rdr.dev_read(0x07), rdr.dev_read(0x37)))
        time.sleep(.01)
        command = rdr.dev_read(0x01)
    print("RESET: ready CommandReg=0x%02X" % command, flush=True)
    settings = ((0x12, 0x00), (0x13, 0x00), (0x24, 0x26),  # TxMode, RxMode, ModWidth
                (0x2A, 0x80), (0x2B, 0xA9), (0x2C, 0x03), (0x2D, 0xE8),  # 25 ms timeout
                (0x15, 0x40), (0x11, 0x3D))  # TxASK, Mode
    for address, value in settings:
        rdr.dev_write(address, value)
        actual = rdr.dev_read(address)
        if actual != value:
            raise RuntimeError("RF初期化の読み戻し不一致: reg=0x%02X write=0x%02X read=0x%02X"
                               % (address, value, actual))
    # Preserve reserved bits; only RxGain[2:0] is writable in RFCfgReg.
    rdr.dev_write(0x26, (rdr.dev_read(0x26) & 0x8F) | (gain << 4))
    rdr.dev_write(0x14, rdr.dev_read(0x14) | 0x03)  # Antenna output enable
    time.sleep(.01)
    print("RF_INIT: TxMode=0x%02X RxMode=0x%02X ModWidth=0x%02X RFCfg=0x%02X TxControl=0x%02X"
          % tuple(rdr.dev_read(address) for address in (0x12, 0x13, 0x24, 0x26, 0x14)), flush=True)

