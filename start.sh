#!/usr/bin/env bash
# تشغيل البوت مع إعادة تشغيل تلقائي لو وقع
cd "$(dirname "$0")" || exit 1

python3 -m pip install -q -r requirements.txt 2>/dev/null

while true; do
  echo "[start] $(date) تشغيل البوت..."
  python3 bot.py
  code=$?
  if [ "$code" -eq 0 ]; then
    echo "[stop] البوت قفل بنفسه (كود 0)."
    break
  fi
  echo "[crash] البوت وقع (كود $code) — إعادة تشغيل بعد 5 ثواني..."
  sleep 5
done
