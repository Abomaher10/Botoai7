# -*- coding: utf-8 -*-
"""
Lucky Unscrew — عميل API خالص بايثون (من غير موبايل ولا ADB ولا USB)

كل حاجة HTTP مباشرة على سيرفر التطبيق: تسجيل دخول ضيف، قائمة المهام، بدء المهمة،
استلام المكافأة، الرصيد، وتحويل النقاط.

التوقيع (مأخوذ من التطبيق نفسه):
    timestamp   = ثواني Unix
    nonce_str   = md5(str(rand(0..99)) + timestamp)
    sign        = md5("k1=v1&k2=v2&...&key=<SIGN_KEY>").upper()   # مفاتيح مرتّبة تصاعديًا

الهيدرز: client / version / device-id / adid / lang / timezone / country / auth-token
"""
import hashlib
import json
import os
import random
import threading
import time

import requests

BASE = "https://api.luckyunscrew.com"
SIGN_KEY = "c6786fd782b1a7967a32bc1238f66998"
APP_VERSION = "2.9.6"

# أسماء المهام اللي بتتكرر
TASK_WATCH = "daily_watch_vad"          # مشاهدة فيديو — أساس الدخل
TASK_ACCUM = "daily_accumulate_watch_vad"
TASK_ACTIVE_PREFIX = "accumulate_active_level_"

DEFAULT_INTERVAL = 62       # ثانية بين كل مهمة (السيرفر بيفرض 60)
DEFAULT_ROUNDS = 5          # 5 مرات في اليوم لكل حساب


class ApiError(Exception):
    """خطأ في الطلب."""


class TaskError(ApiError):
    """السيرفر رفض المهمة (شروط/فاصل زمني)."""


# ================== التوقيع ==================
def sign_params(params):
    """بيضيف timestamp + nonce_str + sign على الباراميترز."""
    ts = str(int(time.time()))
    nonce = hashlib.md5((str(random.randint(0, 99)) + ts).encode()).hexdigest()
    merged = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    merged["timestamp"] = ts
    merged["nonce_str"] = nonce
    items = sorted(((k, str(v)) for k, v in merged.items()), key=lambda kv: kv[0])
    raw = "".join("%s=%s&" % (k, v) for k, v in items) + "key=" + SIGN_KEY
    merged["sign"] = hashlib.md5(raw.encode()).hexdigest().upper()
    return merged


def make_device(device_id=None):
    """بصمة جهاز ثابتة لكل حساب."""
    return {
        "device-name": "SM-G991B",
        "system-version": "13",
        "version": APP_VERSION,
        "client": "android",
        "simulator": "2",
        "vpn": "2",
        "usb": "0",
        "sim": "1",
        "root": "0",
        "power": "1",
        "device-id": device_id or "".join(random.choice("0123456789abcdef") for _ in range(16)),
        "adid": "00000000-0000-0000-0000-000000000000",
        "country": "",
        "lang": "ar",
        "timezone": "Africa/Cairo",
        "auth-token": "",
        "User-Agent": "okhttp/4.9.3",
        "Content-Type": "application/json",
    }


# ================== العميل ==================
class Lucky:
    def __init__(self, token=None, device_id=None, timeout=25):
        self.token = token or ""
        self.device = make_device(device_id)
        self.device["auth-token"] = self.token
        self.timeout = timeout
        self.s = requests.Session()

    # ---------- أساسي ----------
    def post(self, path, **params):
        url = BASE + path if path.startswith("/") else path
        body = sign_params(params)
        last = ""
        for attempt in range(3):
            try:
                r = self.s.post(url, json=body, headers=self.device, timeout=self.timeout)
                data = r.json()
            except ValueError:
                last = "رد غير مفهوم (HTTP %s)" % r.status_code
                time.sleep(2 + attempt * 2)
                continue
            except requests.RequestException as e:
                last = str(e)[:150]
                time.sleep(2 + attempt * 2)
                continue

            code = data.get("error_code", 0)
            msg = data.get("msg") or data.get("message") or ""
            if code in (0, 200):
                return data.get("data")
            raise TaskError("code %s: %s" % (code, msg or "خطأ"))
        raise ApiError(last or "فشل الاتصال")

    # ---------- حساب ----------
    def guest_login(self):
        data = self.post("/v1/login/guest")
        token = (data or {}).get("auth_token")
        if not token:
            raise ApiError("السيرفر مارجّعش توكن")
        self.token = token
        self.device["auth-token"] = token
        return data

    def me_info(self):
        return self.post("/v1/me/info")

    def me_cash(self):
        return self.post("/v1/me/cash")

    def me_screw(self):
        return self.post("/v1/me/screw")

    def task_index(self):
        return self.post("/v1/task/index")

    def active_index(self):
        return self.post("/v1/task/active_index")

    def task_start(self, task_id):
        return self.post("/v1/task/start", task_id=task_id)

    def task_reward(self, task_id):
        return self.post("/v1/task/get_reward", task_id=task_id)

    def invite_index(self):
        return self.post("/v1/task/invite_index")


# ================== عامل الحساب ==================
class AccountRunner:
    """بيشغّل حساب واحد: مهمة المشاهدة بالتكرار + مكافآت النشاط."""

    def __init__(self, token=None, device_id=None, rounds=DEFAULT_ROUNDS,
                 interval=DEFAULT_INTERVAL, stop_event=None, log=None):
        self.client = Lucky(token=token, device_id=device_id)
        self.rounds = max(1, int(rounds))
        self.interval = max(5, int(interval))
        self.stop = stop_event or threading.Event()
        self.log = log or (lambda *a, **k: None)
        self.stats = {
            "uid": None, "screw_before": 0, "screw_after": 0,
            "cash": "0", "done": 0, "failed": 0, "state": "بداية",
        }

    # ---------- أدوات ----------
    def _sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self.stop.is_set():
                return False
            time.sleep(min(1.0, end - time.time()))
        return True

    def _watch_task(self):
        data = self.client.task_index() or {}
        tasks = data.get("task_list") or []
        for t in tasks:
            if t.get("task_spcid") == TASK_WATCH and int(t.get("left_cnt") or 0) > 0:
                return t
        for t in tasks:  # أي مهمة فيها فاصل زمني
            if int(t.get("interval_time") or 0) > 0 and int(t.get("left_cnt") or 0) > 0:
                return t
        return None

    def _claim_active(self):
        """مكافآت مراحل النشاط (25/50/75/100)."""
        got = 0
        try:
            stages = self.client.task_index() or {}
            progress = int(stages.get("daily_active_stage_progress") or 0)
            tasks = self.client.active_index() or []
            for t in tasks:
                if int(t.get("finished") or 0) == 1:
                    continue
                need = int(t.get("join_limit") or 0)
                if need and progress >= need:
                    try:
                        self.client.task_reward(t.get("task_id"))
                        got += 1
                        self.log("🎁 مكافأة نشاط %d اتقبضت" % need)
                    except ApiError:
                        continue
        except ApiError:
            pass
        return got

    # ---------- التشغيل ----------
    def run(self):
        st = self.stats
        try:
            if not self.client.token:
                self.client.guest_login()
            info = self.client.me_info() or {}
            st["uid"] = info.get("uid")
            st["screw_before"] = int(info.get("screw") or 0)
            st["cash"] = str(info.get("cash") or "")
            self.log("👤 حساب %s — نقاط: %d" % (st["uid"], st["screw_before"]))
        except ApiError as e:
            st["state"] = "فشل الدخول"
            raise ApiError("تسجيل الدخول فشل: %s" % e)

        for i in range(1, self.rounds + 1):
            if self.stop.is_set():
                st["state"] = "اتوقف"
                break
            try:
                task = self._watch_task()
                if not task:
                    st["state"] = "خلصت مهام النهاردة"
                    break
                tid = task.get("task_id")
                st["state"] = "مهمة %d/%d" % (i, self.rounds)
                self.client.task_start(tid)
                if not self._sleep(self.interval):
                    st["state"] = "اتوقف"
                    break
                self.client.task_reward(tid)
                st["done"] += 1
                self.log("✅ مهمة %d/%d خلصت" % (i, self.rounds))
            except TaskError as e:
                msg = str(e)
                st["failed"] += 1
                if "206" in msg or "الفاصل" in msg:
                    self.log("⏳ لسه ميعاد المهمة الجاية — هستنى")
                    if not self._sleep(self.interval):
                        st["state"] = "اتوقف"
                        break
                elif "204" in msg or "شروط" in msg:
                    st["state"] = "الشروط مش مكتملة — بوقف"
                    break
                else:
                    self.log("⚠️ %s" % msg)
                    self._sleep(5)
            except ApiError as e:
                st["failed"] += 1
                self.log("⚠️ خطأ: %s" % e)
                self._sleep(5)

        # مكافآت النشاط
        self._claim_active()

        try:
            info = self.client.me_info() or {}
            st["screw_after"] = int(info.get("screw") or 0)
            st["cash"] = str(info.get("cash") or st["cash"])
        except ApiError:
            st["screw_after"] = st["screw_before"]
        st["state"] = "خلص" if st["state"] not in ("اتوقف",) else st["state"]
        return st


# ================== إدارة الحسابات ==================
def new_account(rounds=DEFAULT_ROUNDS, interval=DEFAULT_INTERVAL, stop_event=None, log=None):
    """بيعمل حساب ضيف جديد وبيشغّله."""
    runner = AccountRunner(rounds=rounds, interval=interval, stop_event=stop_event, log=log)
    runner.client.guest_login()
    return runner


if __name__ == "__main__":
    # تجربة سريعة من التيرمنال: حساب واحد × 1 مهمة
    r = AccountRunner(rounds=1, log=print)
    print(json.dumps(r.run(), ensure_ascii=False, indent=2))
