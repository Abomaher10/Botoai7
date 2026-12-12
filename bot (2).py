# -*- coding: utf-8 -*-
"""
Lucky Unscrew — بوت تيليجرام (بايثون صافي 100%)

مفيش ADB، مفيش موبايل، مفيش USB. البوت بيكلّم سيرفر التطبيق بـ HTTP مباشرة:
بيعمل حسابات ضيف، بيلفّ على مهام اليوم، وبيسحب المكافآت — وكل حاجة محفوظة في ملف.

التشغيل:
    pip install -r requirements.txt
    python3 bot.py

التوكن: من BOT_TOKEN أو من ملف token.txt جنب الكود.
"""
import json
import os
import threading
import time
import traceback

import requests

import api as apilib

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
USERS = os.path.join(DATA, "users")
os.makedirs(USERS, exist_ok=True)


# ================== التوكن ==================
def load_token():
    t = (os.environ.get("BOT_TOKEN") or "").strip()
    if t:
        return t
    for name in ("token.txt", ".env"):
        p = os.path.join(HERE, name)
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.upper().startswith("BOT_TOKEN="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
                    if name == "token.txt":
                        return line
        except Exception:
            pass
    return ""


TOKEN = load_token()
API = "https://api.telegram.org/bot%s/" % TOKEN


# ================== تيليجرام ==================
def tg(method, **params):
    try:
        return requests.post(API + method, json=params, timeout=45).json()
    except Exception as e:
        print("TG ERR:", e, flush=True)
        return {"ok": False}


def send(chat_id, text, kb=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True}
    if kb is not None:
        params["reply_markup"] = kb
    res = tg("sendMessage", **params)
    if not res.get("ok"):
        params.pop("parse_mode", None)
        res = tg("sendMessage", **params)
    return res


def send_doc(chat_id, path, caption=""):
    try:
        with open(path, "rb") as f:
            r = requests.post(API + "sendDocument",
                              data={"chat_id": chat_id, "caption": caption},
                              files={"document": f}, timeout=180)
        return r.json().get("ok", False)
    except Exception:
        return False


MAIN_KB = {
    "keyboard": [
        [{"text": "▶️ تشغيل 5 حسابات"}, {"text": "🔢 عدد مخصص"}],
        [{"text": "⏹ إيقاف"}, {"text": "📊 الحالة"}],
        [{"text": "👤 حساب واحد"}, {"text": "💰 الرصيد"}],
        [{"text": "📄 ملف الحسابات"}, {"text": "⚙️ الإعدادات"}],
        [{"text": "🧪 اختبار الاتصال"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

CANCEL_KB = {"keyboard": [[{"text": "إلغاء"}]], "resize_keyboard": True,
             "is_persistent": True}


# ================== حالة كل مستخدم ==================
_LOCK = threading.RLock()
_USERS = {}
_JOBS = {}


def user_dir(chat_id):
    d = os.path.join(USERS, str(chat_id))
    os.makedirs(d, exist_ok=True)
    return d


def accounts_file(chat_id):
    return os.path.join(user_dir(chat_id), "accounts.txt")


def log_file(chat_id):
    return os.path.join(user_dir(chat_id), "log.txt")


def ustate(chat_id):
    with _LOCK:
        if chat_id in _USERS:
            return _USERS[chat_id]
    path = os.path.join(user_dir(chat_id), "state.json")
    st = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f) or {}
        except Exception:
            st = {}
    st.setdefault("rounds", apilib.DEFAULT_ROUNDS)
    st.setdefault("interval", apilib.DEFAULT_INTERVAL)
    st.setdefault("count", 5)
    with _LOCK:
        _USERS[chat_id] = st
    return st


def usave(chat_id, st):
    path = os.path.join(user_dir(chat_id), "state.json")
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(path + ".tmp", path)
    except Exception:
        pass


def append_account(chat_id, st, rounds):
    """بيسجّل الحساب في الملف: الوقت | UID | التوكن | الجهاز | نقاط | مكسب."""
    earned = st.get("screw_after", 0) - st.get("screw_before", 0)
    line = ("%s | %s | %s | %s | مهام %d | +%d نقطة | رصيد %s | نقاط %s\n" % (
        time.strftime("%Y-%m-%d %H:%M"), st.get("uid"), st.get("token", ""),
        st.get("device_id", ""), st.get("done", 0), max(0, earned),
        st.get("cash", ""), st.get("screw_after", 0)))
    with open(accounts_file(chat_id), "a", encoding="utf-8") as f:
        f.write(line)


def write_log(chat_id, text):
    try:
        with open(log_file(chat_id), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M"), text))
    except Exception:
        pass


def job_running(chat_id):
    j = _JOBS.get(chat_id)
    return bool(j and j["stats"].get("running"))


# ================== التشغيل ==================
class Job(threading.Thread):
    def __init__(self, chat_id, accounts, rounds, interval):
        super().__init__(daemon=True)
        self.chat_id = chat_id
        self.target = max(1, int(accounts))
        self.rounds = max(1, int(rounds))
        self.interval = max(5, int(interval))
        self.stop = threading.Event()
        self.stats = {
            "running": True, "index": 0, "target": self.target,
            "ok": 0, "failed": 0, "tasks": 0, "screws": 0,
            "started": time.time(), "current": "", "last_uid": None,
            "last_token": "", "last_device": "",
        }
        _JOBS[chat_id] = {"thread": self, "stop": self.stop, "stats": self.stats}

    def notify(self, text):
        send(self.chat_id, text, MAIN_KB)

    def run(self):
        s = self.stats
        try:
            self.notify("🚀 <b>بدأت</b>\n👥 حسابات: <b>%d</b>\n"
                        "📋 مهام لكل حساب: <b>%d</b>\n"
                        "⏱ فاصل بين المهام: <b>%d ثانية</b>\n\n"
                        "الحساب الواحد بياخد ~%d دقيقة. هبعتلك تحديث كل حساب."
                        % (self.target, self.rounds, self.interval,
                           max(1, self.rounds * self.interval // 60)))

            for n in range(1, self.target + 1):
                if self.stop.is_set():
                    break
                s["index"] = n
                s["current"] = "حساب %d/%d" % (n, self.target)

                def log(msg, _n=n):
                    write_log(self.chat_id, msg)
                    s["current"] = msg

                runner = apilib.AccountRunner(
                    rounds=self.rounds, interval=self.interval,
                    stop_event=self.stop, log=log)
                try:
                    st = runner.run()
                except Exception as e:
                    s["failed"] += 1
                    self.notify("❌ <b>حساب %d/%d فشل</b>\n<code>%s</code>"
                                % (n, self.target, _esc(str(e)[:200])))
                    if self.stop.is_set():
                        break
                    time.sleep(5)
                    continue

                st["token"] = runner.client.token
                st["device_id"] = runner.client.device.get("device-id", "")
                append_account(self.chat_id, st, self.rounds)

                s["ok"] += 1
                s["tasks"] += st.get("done", 0)
                s["screws"] += max(0, st.get("screw_after", 0) - st.get("screw_before", 0))
                s["last_uid"] = st.get("uid")
                s["last_token"] = st["token"]
                s["last_device"] = st["device_id"]

                self.notify("✅ <b>حساب %d/%d خلص</b>\n\n"
                            "🆔 UID: <code>%s</code>\n"
                            "📋 مهام: <b>%d</b>\n"
                            "💰 مكسب: <b>+%d نقطة</b>\n"
                            "🏦 الرصيد: <b>%s</b> · نقاط: <b>%s</b>\n\n"
                            "📊 إجمالي: %d مهام · %d نقطة"
                            % (n, self.target, st.get("uid"), st.get("done", 0),
                               max(0, st.get("screw_after", 0) - st.get("screw_before", 0)),
                               st.get("cash", "—"), st.get("screw_after", 0),
                               s["tasks"], s["screws"]))

                if n < self.target and not self.stop.is_set():
                    time.sleep(3)

        except Exception:
            self.notify("💥 <b>خطأ غير متوقع</b>\n<code>%s</code>"
                        % _esc(traceback.format_exc()[-400:]))
        finally:
            s["running"] = False
            el = int(time.time() - s["started"])
            head = "⏹ <b>وقفت</b>" if self.stop.is_set() else "🎉 <b>خلص التشغيل</b>"
            self.notify("%s\n\n✅ حسابات ناجحة: <b>%d</b>\n❌ فاشلة: <b>%d</b>\n"
                        "📋 إجمالي المهام: <b>%d</b>\n💰 إجمالي النقاط: <b>%d</b>\n"
                        "⏱ الوقت: %d دقيقة"
                        % (head, s["ok"], s["failed"], s["tasks"], s["screws"],
                           max(1, el // 60)))
            if os.path.exists(accounts_file(self.chat_id)) and \
                    os.path.getsize(accounts_file(self.chat_id)) > 0:
                send_doc(self.chat_id, accounts_file(self.chat_id), "📄 حسابات التشغيل")


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def status_text(chat_id):
    j = _JOBS.get(chat_id)
    st = ustate(chat_id)
    if j and j["stats"].get("running"):
        s = j["stats"]
        el = int(time.time() - s["started"])
        pct = int(s["index"] * 100 / max(1, s["target"]))
        return ("🏃 <b>شغال دلوقتي</b>\n\n"
                "📊 الحساب: <b>%d/%d</b> (%d%%)\n"
                "🔧 الحالة: <code>%s</code>\n\n"
                "✅ ناجح: %d · ❌ فاشل: %d\n"
                "📋 مهام: %d · 💰 نقاط: +%d\n"
                "⏱ مضى: %d دقيقة\n\n"
                "⏹ تقدر توقف في أي وقت."
                % (s["index"], s["target"], pct, _esc(s["current"]),
                   s["ok"], s["failed"], s["tasks"], s["screws"], el // 60))
    lines = ["😴 <b>مش شغال دلوقتي</b>", "",
             "⚙️ الإعدادات: %d حساب × %d مهمة · فاصل %d ثانية"
             % (st["count"], st["rounds"], st["interval"])]
    if os.path.exists(accounts_file(chat_id)):
        try:
            with open(accounts_file(chat_id), encoding="utf-8") as f:
                n = sum(1 for _ in f)
            lines.append("📄 عندك <b>%d</b> حساب في الملف." % n)
        except Exception:
            pass
    lines += ["", "دوس <b>▶️ تشغيل 5 حسابات</b> تبدأ."]
    return "\n".join(lines)


# ================== المعالجة ==================
WELCOME = (
    "👋 <b>Lucky Unscrew — بوت API</b>\n\n"
    "ده بوت بايثون صافي بيكلّم سيرفر التطبيق مباشرة — <b>مفيش موبايل ولا USB ولا ADB</b>.\n\n"
    "بيعمل حسابات ضيف لوحده، بيلفّ على مهام اليوم، وبيسحب المكافآت، "
    "وبيحفظ كل حساب (UID + التوكن) في ملف.\n\n"
    "▶️ <b>تشغيل 5 حسابات</b> — الافتراضي\n"
    "🔢 <b>عدد مخصص</b> — تكتب عدد الحسابات والمهام\n"
    "👤 <b>حساب واحد</b> — تجربة سريعة\n"
    "📊 <b>الحالة</b> · ⏹ <b>إيقاف</b> · 📄 <b>ملف الحسابات</b> · 💰 <b>الرصيد</b>"
)


def handle(update):
    msg = update.get("message") or update.get("edited_message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    if not chat_id:
        return
    text = (msg.get("text") or "").strip()
    low = text.lower()
    st = ustate(chat_id)
    wait = st.get("await")

    if text in ("إلغاء", "الغاء", "cancel", "/cancel") and wait:
        st.pop("await", None)
        usave(chat_id, st)
        send(chat_id, "تم الإلغاء ✅", MAIN_KB)
        return

    if wait == "count":
        nums = [int(p) for p in text.replace("×", " ").replace("x", " ").split()
                if p.isdigit()]
        if not nums:
            send(chat_id, "ابعت أرقام صح زي <code>10 5</code> (حسابات ومهام)، أو اكتب إلغاء.",
                 CANCEL_KB)
            return
        st.pop("await", None)
        accs = max(1, min(500, nums[0]))
        rounds = max(1, min(50, nums[1])) if len(nums) > 1 else st["rounds"]
        st["count"], st["rounds"] = accs, rounds
        usave(chat_id, st)
        start_job(chat_id, accs, rounds, st["interval"])
        return

    if low.startswith("/start") or text in ("ابدأ", "بداية", "/help", "مساعدة"):
        send(chat_id, WELCOME, MAIN_KB)
        return

    if text in ("▶️ تشغيل 5 حسابات", "/run", "تشغيل", "run"):
        start_job(chat_id, st["count"], st["rounds"], st["interval"])
        return

    if text in ("👤 حساب واحد", "/one", "حساب واحد"):
        start_job(chat_id, 1, 1, st["interval"])
        return

    if text in ("🔢 عدد مخصص", "/custom", "عدد مخصص"):
        st["await"] = "count"
        usave(chat_id, st)
        send(chat_id, "🔢 ابعت <b>عدد الحسابات</b>، وتقدر تحدد المهام معاها:\n\n"
                      "<code>10</code> → 10 حسابات بالمهام الافتراضية\n"
                      "<code>10 3</code> → 10 حسابات × 3 مهام\n\n"
                      "للإلغاء اكتب: إلغاء", CANCEL_KB)
        return

    if text in ("⏹ إيقاف", "/stop", "ايقاف", "إيقاف", "stop"):
        j = _JOBS.get(chat_id)
        if not j or not j["stats"].get("running"):
            send(chat_id, "مفيش تشغيل شغال دلوقتي.", MAIN_KB)
            return
        j["stop"].set()
        send(chat_id, "⏹ هستنى الخطوة الحالية وأوقف.", MAIN_KB)
        return

    if text in ("📊 الحالة", "/status", "حالة"):
        send(chat_id, status_text(chat_id), MAIN_KB)
        return

    if text in ("💰 الرصيد", "/balance", "رصيد"):
        j = _JOBS.get(chat_id)
        token = (j or {}).get("stats", {}).get("last_token") or st.get("last_token")
        if not token:
            send(chat_id, "مفيش حساب متسجل لسه. دوس ▶️ تشغيل الأول.", MAIN_KB)
            return
        send(chat_id, "⏳ بجيب الرصيد...")
        try:
            c = apilib.Lucky(token=token, device_id=st.get("last_device"))
            info = c.me_info() or {}
            send(chat_id, "👤 <b>الحساب</b>: <code>%s</code>\n\n"
                          "💰 النقاط: <b>%s</b>\n🏦 الرصيد: <b>%s</b>"
                 % (info.get("uid"), info.get("screw"), info.get("cash")), MAIN_KB)
        except apilib.ApiError as e:
            send(chat_id, "❌ %s" % _esc(str(e)), MAIN_KB)
        return

    if text in ("📄 ملف الحسابات", "/file", "ملف"):
        if os.path.exists(accounts_file(chat_id)) and os.path.getsize(accounts_file(chat_id)) > 0:
            send_doc(chat_id, accounts_file(chat_id), "📄 كل الحسابات اللي اتعملت")
        else:
            send(chat_id, "لسه مفيش حسابات اتعملت.", MAIN_KB)
        return

    if text in ("🧪 اختبار الاتصال", "/test", "اختبار"):
        send(chat_id, "⏳ بفحص السيرفر...")
        try:
            c = apilib.Lucky()
            data = c.guest_login()
            info = c.me_info() or {}
            tasks = (c.task_index() or {}).get("task_list") or []
            watch = [t for t in tasks if t.get("task_spcid") == apilib.TASK_WATCH]
            send(chat_id,
                 "✅ <b>الاتصال سليم</b>\n\n"
                 "🆔 UID جديد: <code>%s</code>\n"
                 "💰 نقاط: %s\n🏦 رصيد: %s\n"
                 "📋 مهام متاحة: %d (فيديو: %s)"
                 % (data.get("uid"), info.get("screw"), info.get("cash"),
                    len(tasks), (watch[0].get("left_cnt") if watch else "—")),
                 MAIN_KB)
        except apilib.ApiError as e:
            send(chat_id, "❌ <b>فشل</b>\n<code>%s</code>" % _esc(str(e)[:400]), MAIN_KB)
        return

    if text in ("⚙️ الإعدادات", "/config", "اعدادات", "إعدادات"):
        send(chat_id,
             "⚙️ <b>الإعدادات</b>\n\n"
             "👥 عدد الحسابات: <b>%d</b>\n"
             "📋 مهام لكل حساب: <b>%d</b>\n"
             "⏱ فاصل بين المهام: <b>%d ثانية</b>\n\n"
             "غيّرهم من 🔢 عدد مخصص (بتكتب: حسابات مهام).\n"
             "الفاصل الأدنى 5 ثواني — والسيرفر نفسه بيفرض 60 ثانية."
             % (st["count"], st["rounds"], st["interval"]), MAIN_KB)
        return

    if low.startswith("/"):
        send(chat_id, WELCOME, MAIN_KB)
        return

    send(chat_id, "دوس على الأزرار تحت 👇", MAIN_KB)


def start_job(chat_id, accounts, rounds, interval):
    if job_running(chat_id):
        send(chat_id, "⚠️ فيه تشغيل شغال بالفعل. استنى يخلص أو دوس ⏹ إيقاف.", MAIN_KB)
        return
    Job(chat_id, accounts, rounds, interval).start()


# ================== الحلقة الرئيسية ==================
def main():
    if not TOKEN:
        print("❌ مفيش توكن. حطّه في token.txt أو في BOT_TOKEN.", flush=True)
        return
    print("BOT STARTED", flush=True)
    offset = 0
    while True:
        try:
            r = requests.get(API + "getUpdates",
                             params={"offset": offset, "timeout": 25},
                             timeout=70).json()
            if not r.get("ok"):
                desc = (r.get("description") or "").lower()
                print("TG ERR:", r.get("description"), flush=True)
                time.sleep(10 if "conflict" in desc else 5)
                continue
            for up in r.get("result", []):
                offset = up["update_id"] + 1
                try:
                    handle(up)
                except Exception:
                    traceback.print_exc()
        except Exception:
            time.sleep(3)


if __name__ == "__main__":
    main()
