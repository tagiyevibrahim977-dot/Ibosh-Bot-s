import logging
import os
import random
import re
import sqlite3
import time
from collections import deque
from functools import wraps
from pathlib import Path
from urllib.parse import quote_plus

from telegram import (
    BotCommand, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, ReplyKeyboardRemove, ReactionTypeEmoji,
)
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, MessageHandler, filters

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
# HTTP logging may contain the Bot API token: never enable it in production.
logging.getLogger("httpx").setLevel(logging.CRITICAL)
logging.getLogger("httpcore").setLevel(logging.CRITICAL)
log = logging.getLogger("ibosh")
log.setLevel(logging.INFO)

NAME = "Ibosh Bots v2.0"
DATA = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.environ.get("DATA_DIR", "data"))
DB = None
VOICE = None
BURSTS = {}
JOKES = [
    "Telefon niyə yatmır? Çünki daim enerjiyə ehtiyacı var! 😂",
    "Proqramçı niyə çay içir? Çünki Java sevir! ☕",
    "Musiqiçi niyə xoşbəxtdir? Çünki həyatı ritmlidir! 🎵",
]
SONGS = ["The Weeknd - Blinding Lights", "Imagine Dragons - Believer", "Alan Walker - Faded"]
MENU = ReplyKeyboardMarkup([
    ["😂 Zarafat", "🎵 Musiqi tövsiyəsi"],
    ["🧠 Viktorina", "ℹ️ Haqqında"],
    ["🎧 Musiqi", "🛡️ Əmrlər"],
    ["👋 Çıxış"],
], resize_keyboard=True)
HELP = """🔥 Ibosh Bots v2.0

🎧 MUSİQİ
/search ad — şəxsi/qrupdakı audio arxivi
/song ad — arxivdən audio göndər
/addsong — audio mesajına cavab olaraq arxivə əlavə et
/removesong ID — arxivdən sil
/play ad və ya audioya cavab — səsli çatda çal/növbəyə əlavə et
/pause · /resume · /skip · /stop · /queue
/music — musiqi menyusu
Mahnıları yalnız paylaşmağa icazən olduqda əlavə et.

🛡️ QRUP (adminlər)
 /ban · /unban · /kick
 /mute 10m · /unmute
 /block · /unblock (bu qrupda botdan istifadə)
 /warn · /unwarn · /warnings
 /pin · /unpin · /del
 /react ❤️ (mesaja cavab)
 /antispam on/off
 /filteradd söz · /filterdel söz · /filterlist
 /welcome on/off
Hədəf üzvün mesajına cavab ver və ya rəqəmli ID yaz.

ℹ️ /admins · /id · /info · /joke · /quiz · /about
Səsli çat üçün ayrıca köməkçi hesab və qrup icazəsi lazımdır."""
MUSIC = """🎧 Musiqi

1. Telegram-a MP3/M4A audio göndər.
2. Audio mesajına cavab olaraq /addsong yaz.
3. /search mahnı adı — arxivdə axtar.
4. /song mahnı adı — audio göndər.
/play mahnı adı — qrupun aktiv səsli çatında səsləndir.
 /pause · /resume · /skip · /stop · /queue

Arxiv hər söhbət üçün ayrıdır. /search nəticəsində rəsmi musiqi platformalarına da keçə bilərsən."""

def init_db(path):
    global DB
    path.parent.mkdir(parents=True, exist_ok=True)
    DB = sqlite3.connect(path)
    DB.row_factory = sqlite3.Row
    DB.executescript("""
    CREATE TABLE IF NOT EXISTS blocklist(chat INTEGER, uid INTEGER, PRIMARY KEY(chat,uid));
    CREATE TABLE IF NOT EXISTS warnings(chat INTEGER, uid INTEGER, n INTEGER NOT NULL, PRIMARY KEY(chat,uid));
    CREATE TABLE IF NOT EXISTS settings(chat INTEGER, name TEXT, value TEXT, PRIMARY KEY(chat,name));
    CREATE TABLE IF NOT EXISTS banned_words(chat INTEGER, word TEXT, PRIMARY KEY(chat,word));
    CREATE TABLE IF NOT EXISTS tracks(id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER,
      title TEXT, file_id TEXT, unique_id TEXT, size INTEGER, duration INTEGER, UNIQUE(chat,unique_id));
    """)
    DB.commit()

def write(sql, params=()):
    with DB:
        return DB.execute(sql, params)

def read(sql, params=()):
    return DB.execute(sql, params).fetchall()

def enabled(chat, name, default=False):
    r = read("SELECT value FROM settings WHERE chat=? AND name=?", (chat,name))
    return r[0]["value"] == "on" if r else default

def set_setting(chat,name,value):
    write("INSERT INTO settings VALUES(?,?,?) ON CONFLICT(chat,name) DO UPDATE SET value=excluded.value", (chat,name,value))

def warnings_count(chat,uid):
    r=read("SELECT n FROM warnings WHERE chat=? AND uid=?", (chat,uid))
    return r[0]["n"] if r else 0

def is_group(u):
    return u.effective_chat and u.effective_chat.type in ("group","supergroup")

def cmd(u):
    return u.effective_message.text.split()[0].split("@")[0][1:].lower()

async def say(u, text, **kw):
    return await u.effective_message.reply_text(text, **kw)

async def admin_member(u,c,permission=None):
    if not is_group(u):
        await say(u,"Bu əmr yalnız qrupda işləyir.")
        return None
    if not u.effective_user or u.effective_message.sender_chat:
        await say(u,"Əmri öz hesabınla göndər; anonim admin dəstəklənmir.")
        return None
    m=await c.bot.get_chat_member(u.effective_chat.id,u.effective_user.id)
    if m.status not in ("administrator","creator"):
        await say(u,"⛔ Bu əmri yalnız qrup admini istifadə edə bilər.")
        return None
    if permission and m.status != "creator" and not getattr(m,permission,False):
        await say(u,"Bu əməliyyat üçün admin icazən çatmır.")
        return None
    return m

async def bot_permission(u,c,permission):
    m=await c.bot.get_chat_member(u.effective_chat.id,c.bot.id)
    if m.status != "administrator" or not getattr(m,permission,False):
        await say(u,"⚠️ Botu admin et və bu əməliyyata uyğun icazə ver.")
        return False
    return True

def guarded(fn):
    @wraps(fn)
    async def wrapper(u,c):
        if not u.effective_message or not u.effective_user or not u.effective_chat:
            return
        if u.effective_user.is_bot:
            return
        if is_group(u) and read("SELECT 1 FROM blocklist WHERE chat=? AND uid=?", (u.effective_chat.id,u.effective_user.id)):
            m=await c.bot.get_chat_member(u.effective_chat.id,u.effective_user.id)
            if m.status not in ("administrator","creator"):
                # No message response to a blocked member.
                return
        try:
            return await fn(u,c)
        except TelegramError:
            await say(u,"⚠️ Telegram əməliyyatı qəbul etmədi. İcazələri, hədəfi və qrup növünü yoxla.")
    return wrapper

def parse_duration(s):
    m=re.fullmatch(r"([1-9][0-9]{0,4})([smhd])", s.lower())
    if not m:
        raise ValueError("Müddət: 10m, 2h, 1d")
    seconds=int(m[1])*{"s":1,"m":60,"h":3600,"d":86400}[m[2]]
    # Telegram treats <30 sec and >366 days as permanent.
    if not 60 <= seconds <= 30*86400:
        raise ValueError("Mute müddəti 1 dəqiqə – 30 gün olmalıdır.")
    return seconds

def target_args(u,c):
    args=list(c.args)
    r=u.effective_message.reply_to_message
    if r:
        if r.sender_chat or not r.from_user:
            raise ValueError("Kanal/anonim mesaj deyil, üzvün mesajını seç.")
        return r.from_user.id,args
    if args and re.fullmatch(r"[1-9][0-9]{0,18}",args[0]):
        return int(args[0]),args[1:]
    raise ValueError("Üzvün mesajına cavab ver və ya rəqəmli istifadəçi ID-si yaz.")

async def protected(u,c,uid):
    if uid in (c.bot.id,u.effective_user.id):
        await say(u,"Özünə və ya bota bu əmri tətbiq etmək olmaz.")
        return True
    m=await c.bot.get_chat_member(u.effective_chat.id,uid)
    if m.status in ("administrator","creator"):
        await say(u,"Qrup sahibinə və adminə bu əmri tətbiq etmək olmaz.")
        return True
    return False

@guarded
async def start(u,c):
    c.user_data["quiz"] = False
    await say(u, f"🔥 {NAME}\n\nSalam, {u.effective_user.first_name}! 👋\nMusiqi və qrup idarəetməsinə xoş gəldin.\n/help — bütün əmrlər.", reply_markup=MENU)

@guarded
async def help_cmd(u,c):
    await say(u,HELP)

@guarded
async def music(u,c):
    await say(u,MUSIC)

@guarded
async def joke(u,c):
    await say(u,random.choice(JOKES))

@guarded
async def quiz(u,c):
    c.user_data["quiz"]=u.effective_chat.id
    await say(u,"🧠 Hansı klassik musiqi aləti adətən 6 simlidir?")

@guarded
async def about(u,c):
    await say(u,f"🤖 {NAME}\n🎵 Music & Entertainment\n👑 Qrup idarəetməsi\n@iboshsh_bot")

@guarded
async def moderate(u,c):
    op=cmd(u)
    permission="can_restrict_members"
    if not await admin_member(u,c,permission):
        return
    chat=u.effective_chat.id
    try:
        uid,args=target_args(u,c)
        if op != "unban" and await protected(u,c,uid):
            return
        if op in ("ban","unban","kick","mute","unmute") and not await bot_permission(u,c,permission):
            return
        if op in ("mute","unmute") and u.effective_chat.type!="supergroup":
            return await say(u,"Mute üçün superqrup lazımdır.")
        if op=="ban":
            await c.bot.ban_chat_member(chat,uid)
        elif op=="unban":
            await c.bot.unban_chat_member(chat,uid,only_if_banned=True)
        elif op=="kick":
            await c.bot.ban_chat_member(chat,uid)
            await c.bot.unban_chat_member(chat,uid,only_if_banned=True)
        elif op=="mute":
            duration=parse_duration(args[0] if args else "10m")
            await c.bot.restrict_chat_member(chat,uid,ChatPermissions.no_permissions(),until_date=int(time.time())+duration)
        elif op=="unmute":
            await c.bot.restrict_chat_member(chat,uid,ChatPermissions.all_permissions())
        elif op=="block":
            write("INSERT OR IGNORE INTO blocklist VALUES(?,?)",(chat,uid))
        elif op=="unblock":
            write("DELETE FROM blocklist WHERE chat=? AND uid=?",(chat,uid))
        elif op=="warn":
            write("INSERT INTO warnings VALUES(?,?,1) ON CONFLICT(chat,uid) DO UPDATE SET n=n+1",(chat,uid))
            n=warnings_count(chat,uid)
            if n>=3 and u.effective_chat.type=="supergroup":
                if await bot_permission(u,c,permission):
                    await c.bot.restrict_chat_member(chat,uid,ChatPermissions.no_permissions(),until_date=int(time.time())+600)
                    write("DELETE FROM warnings WHERE chat=? AND uid=?",(chat,uid))
                    return await say(u,f"⚠️ {uid}: 3 xəbərdarlıq — 10 dəqiqə mute.")
            return await say(u,f"⚠️ {uid}: xəbərdarlıq sayı {n}/3.")
        elif op=="unwarn":
            write("UPDATE warnings SET n=max(0,n-1) WHERE chat=? AND uid=?",(chat,uid))
            return await say(u,f"Xəbərdarlıq sayı: {warnings_count(chat,uid)}")
        elif op=="warnings":
            return await say(u,f"Xəbərdarlıq sayı: {warnings_count(chat,uid)}")
        labels={"ban":"ban edildi","unban":"ban ləğv edildi","kick":"qrupdan çıxarıldı","mute":"mute edildi","unmute":"mute ləğv edildi","block":"bu qrupda botdan bloklandı","unblock":"bot bloku ləğv edildi"}
        await say(u,f"✅ {uid}: {labels[op]}")
    except ValueError as e:
        await say(u,str(e))

@guarded
async def message_admin(u,c):
    op=cmd(u)
    perm={"pin":"can_pin_messages","unpin":"can_pin_messages","del":"can_delete_messages","react":None}[op]
    if not await admin_member(u,c,perm):
        return
    if perm and not await bot_permission(u,c,perm):
        return
    chat=u.effective_chat.id
    r=u.effective_message.reply_to_message
    if not r and op!="unpin":
        return await say(u,"Əmri tətbiq edəcəyin mesaja cavab ver.")
    if op=="pin":
        await c.bot.pin_chat_message(chat,r.message_id,disable_notification=True)
    elif op=="unpin":
        await c.bot.unpin_chat_message(chat,message_id=r.message_id if r else None)
    elif op=="del":
        await c.bot.delete_message(chat,r.message_id)
    elif op=="react":
        emoji=c.args[0] if c.args else "👍"
        await c.bot.set_message_reaction(chat,r.message_id,reaction=[ReactionTypeEmoji(emoji)])
    await say(u,"✅ Hazırdır.")

@guarded
async def info(u,c):
    op=cmd(u)
    m=u.effective_message
    r=m.reply_to_message
    person = r.from_user if r and r.from_user and not r.sender_chat else u.effective_user
    if op=="id":
        return await say(u,f"👤 User ID: {person.id}\n💬 Chat ID: {u.effective_chat.id}")
    if op=="admins":
        if not is_group(u):
            return await say(u,"Bu əmr yalnız qrupda işləyir.")
        admins=await c.bot.get_chat_administrators(u.effective_chat.id)
        return await say(u,"👑 Adminlər:\n"+"\n".join(a.user.full_name for a in admins))
    status=""
    if is_group(u):
        member=await c.bot.get_chat_member(u.effective_chat.id,person.id)
        status=f"\nQrup statusu: {member.status}"
    await say(u,f"👤 {person.full_name}\nID: {person.id}\nUsername: @{person.username or 'yoxdur'}{status}")

@guarded
async def settings(u,c):
    op=cmd(u)
    if not await admin_member(u,c,"can_delete_messages" if op.startswith("filter") or op=="antispam" else None):
        return
    chat=u.effective_chat.id
    if op in ("antispam","welcome"):
        if not c.args or c.args[0] not in ("on","off"):
            return await say(u,f"/{op} on və ya /{op} off")
        set_setting(chat,op,c.args[0])
        return await say(u,f"✅ {op}: {c.args[0]}")
    word=normalize(" ".join(c.args).strip())
    if op=="filterlist":
        rows=read("SELECT word FROM banned_words WHERE chat=? ORDER BY word LIMIT 100",(chat,))
        return await say(u,"Filtr sözləri:\n"+("\n".join(x["word"] for x in rows) or "Boşdur."))
    if not 2<=len(word)<=64:
        return await say(u,f"/{op} söz (2–64 simvol)")
    if op=="filteradd":
        if len(read("SELECT 1 FROM banned_words WHERE chat=?",(chat,)))>=100:
            return await say(u,"Filtr limiti: 100 söz.")
        write("INSERT OR IGNORE INTO banned_words VALUES(?,?)",(chat,word))
    else:
        write("DELETE FROM banned_words WHERE chat=? AND word=?",(chat,word))
    await say(u,"✅ Filtr yeniləndi.")

async def welcome(u,c):
    if enabled(u.effective_chat.id,"welcome",True):
        for member in u.effective_message.new_chat_members:
            if not member.is_bot:
                await say(u,f"👋 Xoş gəlmisən, {member.first_name}!")

async def auto_moderate(u,c):
    if not is_group(u) or not u.effective_user or u.effective_user.is_bot or u.effective_message.sender_chat:
        return
    chat=u.effective_chat.id
    uid=u.effective_user.id
    text=normalize(u.effective_message.text or u.effective_message.caption or "")
    words=read("SELECT word FROM banned_words WHERE chat=?",(chat,))
    hit=any(re.search(r"(?<!\w)"+re.escape(r["word"])+r"(?!\w)",text) for r in words)
    spam=False
    if enabled(chat,"antispam"):
        now=time.monotonic()
        if len(BURSTS)>2000:
            for key,last in list(BURSTS.items()):
                if not last or now-last[-1]>60:
                    BURSTS.pop(key,None)
            if len(BURSTS)>2000:
                BURSTS.clear()
        q=BURSTS.setdefault((chat,uid),deque(maxlen=7))
        q.append(now)
        spam=len(q)>=7 and now-q[0]<10
    if not (hit or spam):
        return
    try:
        m=await c.bot.get_chat_member(chat,uid)
        if m.status in ("administrator","creator"):
            return
        await u.effective_message.delete()
        # Prevent deleted text from also being interpreted as a bot command.
        from telegram.ext import ApplicationHandlerStop
    except TelegramError:
        return
    raise ApplicationHandlerStop

def normalize(s):
    return s.casefold().replace('\u0307','')

def lookup(chat, query, limit=10):
    query=query.strip()
    if query.startswith("#") and re.fullmatch(r"[0-9]{1,18}",query[1:]):
        return read("SELECT * FROM tracks WHERE chat=? AND id=?",(chat,int(query[1:])))
    # Escape SQL LIKE wildcards; matching case-insensitively also across Azerbaijani text.
    terms=normalize(query).split()
    rows=read("SELECT * FROM tracks WHERE chat=? ORDER BY id DESC LIMIT 500",(chat,))
    return [r for r in rows if all(t in normalize(r["title"]) for t in terms)][:limit]

def audio_track(message):
    if not message or not message.audio:
        return None
    a=message.audio
    title=" — ".join(x for x in (a.performer,a.title) if x) or a.file_name or "Audio"
    return {"title":title[:180],"file_id":a.file_id,"unique_id":a.file_unique_id,"size":a.file_size or 0,"duration":a.duration or 0}

async def archive_permission(u,c):
    return not is_group(u) or bool(await admin_member(u,c))

@guarded
async def add_song(u,c):
    if not await archive_permission(u,c):
        return
    t=audio_track(u.effective_message.reply_to_message)
    if not t:
        return await say(u,"MP3/M4A-nı Telegram-da audio kimi göndər və həmin mesaja /addsong ilə cavab ver.")
    if len(read("SELECT 1 FROM tracks WHERE chat=?",(u.effective_chat.id,)))>=500:
        return await say(u,"Arxiv limiti: 500 audio.")
    if c.args:
        t["title"]=" ".join(c.args)[:180]
    chat=u.effective_chat.id
    write("INSERT INTO tracks(chat,title,file_id,unique_id,size,duration) VALUES(?,?,?,?,?,?) ON CONFLICT(chat,unique_id) DO UPDATE SET title=excluded.title,file_id=excluded.file_id,size=excluded.size,duration=excluded.duration",
          (chat,t["title"],t["file_id"],t["unique_id"],t["size"],t["duration"]))
    row=read("SELECT id FROM tracks WHERE chat=? AND unique_id=?",(chat,t["unique_id"]))[0]
    await say(u,f"✅ Arxivə əlavə edildi: #{row['id']} {t['title']}")

@guarded
async def remove_song(u,c):
    if not await archive_permission(u,c):
        return
    if not c.args or not re.fullmatch(r"[0-9]{1,18}",c.args[0].lstrip("#")):
        return await say(u,"/removesong #ID")
    n=write("DELETE FROM tracks WHERE chat=? AND id=?",(u.effective_chat.id,int(c.args[0].lstrip("#")))).rowcount
    await say(u,"✅ Silindi." if n else "Audio tapılmadı.")

@guarded
async def search(u,c):
    q=" ".join(c.args).strip()[:200]
    rows=lookup(u.effective_chat.id,q)
    s="🎧 Arxiv:\n"+("\n".join(f"#{r['id']} — {r['title']}" for r in rows) or "Nəticə yoxdur. /addsong ilə audio əlavə et.")
    buttons=None
    if q:
        url="https://www.youtube.com/results?search_query="+quote_plus(q)
        buttons=InlineKeyboardMarkup([[InlineKeyboardButton("YouTube-da axtar",url=url)]])
    await say(u,s+"\n\n/song #ID · /play #ID",reply_markup=buttons)

def selected_track(u,c):
    r=audio_track(u.effective_message.reply_to_message)
    if r:
        return r
    q=" ".join(c.args).strip()
    if not q:
        return None
    rows=lookup(u.effective_chat.id,q)
    return dict(rows[0]) if rows else None

@guarded
async def song(u,c):
    t=selected_track(u,c)
    if not t:
        return await say(u,"/song mahnı adı və ya /song #ID yaz. /search ilə arxivə bax.")
    await u.effective_message.reply_audio(t["file_id"],caption=t["title"])

@guarded
async def voice_command(u,c):
    op=cmd(u)
    if not is_group(u):
        return await say(u,"Səsli çat əmrləri qrup üçündür. Şəxsi söhbətdə /song işlət.")
    chat=u.effective_chat.id
    if VOICE is None or not VOICE.allowed(chat):
        return await say(u,"Səsli çat bu qrup üçün aktiv deyil. Köməkçi hesab və VOICE_CHAT_IDS quraşdırılmalıdır.")
    if op not in ("queue",) and not await admin_member(u,c):
        return
    if op=="queue":
        return await say(u,VOICE.queue_text(chat))
    if op=="play":
        t=selected_track(u,c)
        if not t:
            return await say(u,"Audio mesajına /play ilə cavab ver və ya /play mahnı adı yaz.")
        if not 0<t["size"]<=20_000_000 or not 1<=t["duration"]<=3600:
            return await say(u,"Səsli çat üçün maksimum 20 MB və 60 dəqiqəlik audio seç.")
        try:
            return await say(u,await VOICE.enqueue(chat,t))
        except Exception as e:
            log.warning("Voice play failed: %s",type(e).__name__)
            return await say(u,"Səsləndirmə alınmadı. Səsli çatı başlat, köməkçi hesabı qrupa əlavə et və Railway loglarını yoxla.")
    try:
        await say(u,await VOICE.control(chat,op))
    except Exception as e:
        log.warning("Voice control failed: %s",type(e).__name__)
        await say(u,"Səsli çat əməliyyatı alınmadı. /queue və qrupun səsli çatını yoxla.")

@guarded
async def menu_text(u,c):
    t=u.effective_message.text.strip()
    if t=="😂 Zarafat": return await joke(u,c)
    if t=="🎵 Musiqi tövsiyəsi": return await say(u,"🎵 "+random.choice(SONGS))
    if t=="🧠 Viktorina": return await quiz(u,c)
    if t=="ℹ️ Haqqında": return await about(u,c)
    if t=="🎧 Musiqi": return await music(u,c)
    if t=="🛡️ Əmrlər": return await help_cmd(u,c)
    if t=="👋 Çıxış":
        c.user_data["quiz"]=False
        return await say(u,"Görüşənədək! /start ilə qayıt.",reply_markup=ReplyKeyboardRemove())
    if c.user_data.get("quiz")==u.effective_chat.id:
        if t.casefold() in ("gitara","gitar","klassik gitara"):
            c.user_data["quiz"]=False
            return await say(u,"Düz tapdın! 🎉")
        return await say(u,"Bir də cəhd et! 😊")
    if not is_group(u):
        await say(u,"Menyudan seçim et və ya /help yaz.",reply_markup=MENU)

async def post_init(app):
    global VOICE
    init_db(DATA/"ibosh.sqlite3")
    await app.bot.set_my_commands([BotCommand(*x) for x in [
        ("start","Əsas menyu"),("help","Bütün əmrlər"),("music","Musiqi menyusu"),
        ("search","Audio axtar"),("song","Audio göndər"),("addsong","Audio arxivə əlavə et"),
        ("play","Səsli çatda çal"),("queue","Mahnı növbəsi"),("pause","Fasilə"),("resume","Davam et"),
        ("skip","Növbəti mahnı"),("stop","Səsləndirməni bitir"),("id","ID məlumatı"),
        ("ban","Üzvü ban et"),("unban","Banı ləğv et"),("mute","Yazmağı məhdudlaşdır"),
        ("unmute","Mute ləğv et"),("block","Botdan blok et"),("unblock","Bloku ləğv et"),
        ("react","Mesaja reaksiya"),("warn","Xəbərdarlıq"),("admins","Qrup adminləri")
    ]])
    keys=("API_ID","API_HASH","ASSISTANT_SESSION","VOICE_CHAT_IDS")
    if all(os.environ.get(k) for k in keys):
        candidate=None
        try:
            from voice import VoicePlayer
            candidate=VoicePlayer(app.bot)
            await candidate.start()
            VOICE=candidate
            log.info("Voice module connected.")
        except Exception as e:
            log.warning("Voice unavailable (%s); bot continues.",type(e).__name__)
            if candidate:
                await candidate.close()
    else:
        log.info("Voice module disabled until configured.")
    log.info("Ibosh Bots v2.0 active")

async def post_shutdown(app):
    if VOICE:
        await VOICE.close()
    if DB is not None:
        DB.close()

async def error_handler(u,c):
    # Do not print URLs, credentials or raw request objects.
    log.warning("Handler failed: %s",type(c.error).__name__)

def main():
    token=os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN is required in Railway Variables.")
    app=Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()
    groups={
        start:["start"],help_cmd:["help"],music:["music"],joke:["joke"],quiz:["quiz"],about:["about"],
        moderate:["ban","unban","kick","mute","unmute","block","unblock","warn","unwarn","warnings"],
        message_admin:["pin","unpin","del","react"],info:["id","info","admins"],
        settings:["antispam","welcome","filteradd","filterdel","filterlist"],
        add_song:["addsong"],remove_song:["removesong"],search:["search"],song:["song"],
        voice_command:["play","pause","resume","skip","stop","queue"],
    }
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND,auto_moderate),group=-1)
    for handler,commands in groups.items():
        app.add_handler(CommandHandler(commands,handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,welcome))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,menu_text))
    app.add_error_handler(error_handler)
    app.run_polling(allowed_updates=["message"])

if __name__=="__main__":
    main()


