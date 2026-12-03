#!/bin/bash
# Flash the two Stage 4 examples to the TARGET Pico and check them.
#   bash ~/picosim-t1/tools/board_flash_examples.sh
# This OVERWRITES the program on the target (as Flash in picosim does).
# picotool needs the target in BOOTSEL mode: the debugger leaves it halted,
# so it cannot be rebooted into BOOTSEL from USB.

cd "$(dirname "$0")/.." || exit 1
if [ "$1" != "--inner" ]; then
    LOG="$HOME/picosim-board-logs/flash-$(date +%Y%m%d-%H%M%S).log"
    mkdir -p "$HOME/picosim-board-logs"
    exec > >(tee -a "$LOG") 2>&1
    echo "Log: $LOG"
fi

bootsel() {
    echo
    echo ">>> Put the TARGET Pico in BOOTSEL mode:"
    echo "    1. unplug the TARGET's USB cable (not the probe's)"
    echo "    2. hold the BOOTSEL button on the TARGET"
    echo "    3. plug its USB cable back in, then let go"
    read -r -p "    Press Enter when done: " _
    for i in $(seq 1 20); do
        picotool info 2>&1 | grep -q "Program Information" && return 0
        ls /Volumes/RPI-RP2 >/dev/null 2>&1 && return 0
        sleep 0.5
    done
    echo "    The target is not showing up in BOOTSEL mode (no RPI-RP2 drive, picotool finds nothing)."
    return 1
}

FAILS=0

# 11_systick: five dots over USB serial
if bootsel && python3 -m picosim.sim --flash examples/11_systick.s; then
    python3 - <<'PY'
import sys, time
import serial
from serial.tools import list_ports
port, t0 = None, time.time()
while time.time() - t0 < 20 and port is None:
    for p in list_ports.comports():
        if p.vid == 0x2E8A and p.pid == 0x000A:      # the SDK's USB serial (the probe is 000C)
            port = p.device
    time.sleep(0.5)
if port is None:
    print("FAIL  11_systick: the target's USB serial port did not appear within 20 s")
    sys.exit(1)
s = serial.Serial(port, 115200, timeout=0.5)
out, t0 = b'', time.time()
while time.time() - t0 < 12 and b'.....' not in out:
    out += s.read(64)
ok = b'.....' in out
print(("PASS" if ok else "FAIL") + "  11_systick: received " + repr(out))
sys.exit(0 if ok else 1)
PY
    [ $? -eq 0 ] || FAILS=$((FAILS + 1))
else
    echo "FAIL  11_systick: not flashed"; FAILS=$((FAILS + 1))
fi

# 12_timer_blink: watch the LED on GP15
if bootsel && python3 -m picosim.sim --flash examples/12_timer_blink.s; then
    echo
    echo ">>> WATCH the LED on GP15 now: it flips 6 times, a quarter second apart (1.5 s), then stays."
    read -r -p "Did it? Type y or n, then Enter: " seen
    if [ "$seen" = "y" ]; then echo "PASS  12_timer_blink: LED flipped 6 times"
    else echo "FAIL  12_timer_blink: not seen (is an LED wired to GP15?)"; FAILS=$((FAILS + 1)); fi
else
    echo "FAIL  12_timer_blink: not flashed"; FAILS=$((FAILS + 1))
fi

echo
[ $FAILS -eq 0 ] && echo "Both Stage 4 examples work on the chip." || echo "$FAILS of 2 failed (above)."
exit $FAILS
