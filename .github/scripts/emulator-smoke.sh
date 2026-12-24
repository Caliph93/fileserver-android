#!/usr/bin/env bash
set -euo pipefail

APK=app/build/outputs/apk/release/app-release.apk
adb wait-for-device
timeout 180 adb install -r "$APK"
adb shell pm path com.caliph.fileserver
adb shell appops set com.caliph.fileserver MANAGE_EXTERNAL_STORAGE allow
adb shell pm grant com.caliph.fileserver android.permission.POST_NOTIFICATIONS
adb shell am start -W -n com.caliph.fileserver/.MainActivity
sleep 25
adb shell pidof com.caliph.fileserver
adb forward tcp:8000 tcp:8000

CODE=000
for i in $(seq 1 30); do
  CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:8000/ || true)
  echo "server attempt $i HTTP $CODE"
  if [ "$CODE" = "200" ]; then
    break
  fi
  sleep 2
done
[ "$CODE" = "200" ]

adb shell uiautomator dump /sdcard/window_dump.xml >/dev/null || true
adb shell cat /sdcard/window_dump.xml > /tmp/window_dump.xml || true
adb exec-out screencap -p > /tmp/fs-screen.png || true

adb shell input tap 300 650
sleep 4
adb exec-out screencap -p > /tmp/fs-screen-sub.png || true

grep -o '<node[^>]*>' /tmp/window_dump.xml | grep -iE 'Exit|WebView|serverinfo' | head -20 || true
BOUNDS=$(python3 - <<'PY'
import re
xml = open('/tmp/window_dump.xml', encoding='utf-8', errors='ignore').read()
patterns = [
    r'resource-id="[^"]*exitServerBtn"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',
    r'content-desc="Exit"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',
    r'text="Exit"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',
]
for pattern in patterns:
    m = re.search(pattern, xml)
    if m:
        x1, y1, x2, y2 = map(int, m.groups())
        print((x1 + x2) // 2, (y1 + y2) // 2)
        break
else:
    print('990 230')
PY
)
read -r X Y <<< "$BOUNDS"
echo "Tapping Exit at $X,$Y"
adb shell input tap "$X" "$Y"
sleep 2
adb exec-out screencap -p > /tmp/fs-screen-after.png || true

FREED=0
for i in $(seq 1 20); do
  sleep 1
  CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 http://127.0.0.1:8000/ || true)
  echo "after exit $i HTTP $CODE"
  if [ "$CODE" = "000" ]; then
    FREED=1
    break
  fi
done
[ "$FREED" = "1" ]
echo "Port 8000 freed after Exit"

STOPPED=0
for i in $(seq 1 10); do
  if ! adb shell dumpsys activity services com.caliph.fileserver 2>/dev/null | grep -q 'FileServerService'; then
    STOPPED=1
    break
  fi
  sleep 1
done
[ "$STOPPED" = "1" ]
echo "FileServerService stopped"

adb logcat -d -t 600 | grep -E 'AndroidRuntime|FATAL EXCEPTION|Chaquopy|fileserver|FileServer' | tail -60 || true
