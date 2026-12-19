import asyncio
import logging
import os
import random
import re
import sqlite3
import secrets
import time
import unicodedata
import httpx
from collections import deque
from functools import wraps
from pathlib import Path
from urllib.parse import quote_plus, quote, urlsplit, urljoin, urlencode

from telegram import (
    BotCommand, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, ReplyKeyboardRemove, ReactionTypeEmoji, InputFile,
)
from telegram.error import TelegramError, BadRequest
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
# HTTP logging may contain the Bot API token: never enable it in production.
logging.getLogger("httpx").setLevel(logging.CRITICAL)
logging.getLogger("httpcore").setLevel(logging.CRITICAL)
log = logging.getLogger("ibosh")
log.setLevel(logging.INFO)

NAME = "Ibosh Bots v3.4"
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
    ["🎮 Oyunlar"],
    ["👋 Çıxış"],
], resize_keyboard=True)
HELP = """🔥 Ibosh Bots v3.4

🎧 MUSİQİ
/search ad — şəxsi/qrupdakı audio arxivi
/song ad — arxivdən audio göndər
/addsong — audio mesajına cavab olaraq arxivə əlavə et
/removesong ID — arxivdən sil
/play ad və ya audioya cavab — səsli çatda çal/növbəyə əlavə et
/pause · /resume · /skip · /stop · /queue
/music mahnı və ya ifaçı — geniş axtarış, mahnı seçimi və icazəli MP3
/music — axtarış menyusu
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

🎮 OYUNLAR
/games · /mafia · /cards · /quiz · /hangman · /truth · /rps · /dice · /top

ℹ️ /admins · /id · /info · /joke · /quiz · /about
Səsli çat üçün ayrıca köməkçi hesab və qrup icazəsi lazımdır."""
MUSIC = """🎧 Musiqi axtarışı

🔎 /music mahnı adı və ya /music ifaçı adı yaz.
Məsələn: /music piano
Şəxsi söhbətdə mahnının adını ayrıca da yaza bilərsən.
Bot arxiv, Jamendo audio kataloqu və MusicBrainz mahnı məlumatlarını axtarır. Lazım gəldikdə iTunes kataloquna keçir.
İfaçı adı yazanda mahnılar siyahı kimi görünür. Audio yalnız paylaşma icazəsi olduqda göndərilir.

📁 Öz audio arxivin:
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
    CREATE TABLE IF NOT EXISTS game_scores(chat INTEGER,uid INTEGER,name TEXT,points INTEGER NOT NULL,wins INTEGER NOT NULL,PRIMARY KEY(chat,uid));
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
    c.user_data.pop("music_pending",None)
    await say(u, f"🔥 {NAME}\n\nSalam, {u.effective_user.first_name}! 👋\nMusiqi, oyunlar və qrup idarəetməsinə xoş gəldin.\n/help — bütün əmrlər.", reply_markup=MENU)

@guarded
async def help_cmd(u,c):
    await say(u,HELP)

@guarded
async def music(u,c):
    args=getattr(c,"args",None)
    query=" ".join(args or []).strip()
    if query:
        c.user_data.pop("music_pending",None)
        return await music_auto(u,c,query)
    if not is_group(u):
        c.user_data["music_pending"]=(u.effective_chat.id,time.monotonic()+120)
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
    if not u.message:
        return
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
    if t=="🧠 Viktorina": return await game_quiz(u,c)
    if t=="🎮 Oyunlar": return await games_menu(u,c)
    if t=="ℹ️ Haqqında": return await about(u,c)
    if t=="🎧 Musiqi": return await music(u,c)
    if t=="🛡️ Əmrlər": return await help_cmd(u,c)
    if t=="👋 Çıxış":
        c.user_data["quiz"]=False
        c.user_data.pop("music_pending",None)
        return await say(u,"Görüşənədək! /start ilə qayıt.",reply_markup=ReplyKeyboardRemove())
    prefix=re.fullmatch(r"(?:music|musiqi)\s+(.+)",t,re.IGNORECASE)
    if prefix:
        c.user_data.pop("music_pending",None)
        return await music_auto(u,c,prefix.group(1))
    pending=c.user_data.get("music_pending")
    if pending and not is_group(u) and pending[0]==u.effective_chat.id:
        c.user_data.pop("music_pending",None)
        if time.monotonic()<pending[1]:
            return await music_auto(u,c,t)
    if c.user_data.get("quiz")==u.effective_chat.id:
        if t.casefold() in ("gitara","gitar","klassik gitara"):
            c.user_data["quiz"]=False
            return await say(u,"Düz tapdın! 🎉")
        return await say(u,"Bir də cəhd et! 😊")
    if not is_group(u):
        await say(u,"Menyudan seçim et və ya /help yaz.",reply_markup=MENU)

# ------------------------- ONLINE MUSIC ----------------------------
# The Jamendo key is read from Railway only; never include it in messages/logs.
MUSIC_RATE = {}
MAX_AUDIO_BYTES = 20_000_000

def music_terms(value):
    value=unicodedata.normalize("NFKD",str(value).casefold()).replace("ı","i")
    value="".join(ch for ch in value if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+",value,flags=re.UNICODE)

def music_relevant(query,track):
    wanted=music_terms(query)
    available=set(music_terms(str(track.get("artist_name",""))+" "+str(track.get("name",""))))
    return bool(wanted) and all(x in available for x in wanted)

def jamendo_url(url):
    # Only a vendor-controlled HTTPS host may be used as a download or
    # redirect target. Arbitrary URLs, ports and userinfo are not accepted.
    if not isinstance(url,str):
        return False
    try:
        p=urlsplit(url)
        host=p.hostname or ""
        return (p.scheme=="https" and (host=="jamendo.com" or host.endswith(".jamendo.com")) and
                p.username is None and p.password is None and p.port in (None,443))
    except ValueError:
        return False

def cc_license(track):
    # Only an explicitly listed Creative Commons licence is accepted.
    # Non-commercial variants are OK for this non-commercial entertainment bot.
    url=str(track.get("license_ccurl",""))
    try:
        p=urlsplit(url)
        if p.scheme not in ("http","https") or p.hostname not in ("creativecommons.org","www.creativecommons.org"):
            return None
        if p.username is not None or p.password is not None or p.port not in (None,80,443):
            return None
        if not re.fullmatch(r"/licenses/(by|by-sa|by-nd|by-nc|by-nc-sa|by-nc-nd)/[1-4]\.[0-9](?:/[a-zA-Z-]{2,12})?/?",p.path):
            return None
        return "https://creativecommons.org"+p.path
    except ValueError:
        return None

def permitted_track(track):
    return (isinstance(track,dict) and track.get("audiodownload_allowed") is True
            and bool(cc_license(track)) and jamendo_url(track.get("audiodownload")))

def source_track_url(track):
    url=track.get("shareurl")
    if jamendo_url(url):
        return url
    tid=str(track.get("id",""))
    return "https://www.jamendo.com/track/"+tid if tid.isdigit() else "https://www.jamendo.com/"

def music_links(query,track=None):
    rows=[]
    if track:
        rows.append([InlineKeyboardButton("🎧 Jamendo-da aç",url=source_track_url(track))])
    rows.append([InlineKeyboardButton("YouTube-da axtar",url="https://www.youtube.com/results?search_query="+quote_plus(query)),
                 InlineKeyboardButton("Spotify-da axtar",url="https://open.spotify.com/search/"+quote(query,safe=""))])
    return InlineKeyboardMarkup(rows)

async def jamendo_lookup(client,query,key):
    r=await client.get("https://api.jamendo.com/v3.0/tracks/",params={
        "client_id":key,"format":"json","limit":20,"search":query,
        "type":"single albumtrack","audiodlformat":"mp32",
    })
    r.raise_for_status()
    payload=r.json()
    if not isinstance(payload,dict) or payload.get("headers",{}).get("status")!="success":
        raise ValueError("Jamendo response unsuccessful")
    tracks=payload.get("results")
    if not isinstance(tracks,list):
        raise ValueError("Invalid track list")
    return [t for t in tracks if isinstance(t,dict) and music_relevant(query,t)]

class AudioDownloadIssue(ValueError):
    """Safe diagnostic label, never a URL or credential."""
    pass

def public_media_redirect(url):
    # The first request is always a Jamendo URL. Redirects may go to
    # recognisable HTTPS public object-storage/CDN services, never to
    # internal network addresses or a URL from a Telegram user.
    if jamendo_url(url):
        return True
    try:
        p=urlsplit(url)
        host=p.hostname or ""
        if p.scheme!="https" or p.username is not None or p.password is not None or p.port not in (None,443):
            return False
        return (host=="storage.googleapis.com" or host.endswith(".storage.googleapis.com")
                or host=="s3.amazonaws.com" or bool(re.fullmatch(r"[a-z0-9.-]+\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com",host))
                or bool(re.fullmatch(r"[a-z0-9-]+\.cloudfront\.net",host)))
    except ValueError:
        return False

def looks_like_mp3(data):
    if len(data)<128:
        return False
    header=data[:1024].lstrip(b"\x00")
    if header.startswith(b"ID3"):
        return True
    return len(header)>2 and header[0]==255 and (header[1]&224)==224

async def jamendo_mp3(client,url):
    if not jamendo_url(url):
        raise AudioDownloadIssue("invalid_initial_url")
    for i in range(6):
        if not public_media_redirect(url):
            raise AudioDownloadIssue("unrecognised_redirect_host")
        async with client.stream("GET",url,headers={"Accept":"audio/mpeg,application/octet-stream,*/*"}) as r:
            if r.status_code in (301,302,303,307,308):
                dest=r.headers.get("location")
                if not dest:
                    raise AudioDownloadIssue("redirect_without_location")
                url=urljoin(url,dest)
                continue
            r.raise_for_status()
            length=r.headers.get("content-length","")
            if length.isdigit() and int(length)>MAX_AUDIO_BYTES:
                raise AudioDownloadIssue("audio_size_limit")
            # CDN MIME types may be missing or vary. Validate the actual
            # MP3 header rather than rejecting an otherwise valid download.
            data=bytearray()
            async for chunk in r.aiter_bytes(chunk_size=65536):
                if len(data)+len(chunk)>MAX_AUDIO_BYTES:
                    raise AudioDownloadIssue("audio_size_limit")
                data.extend(chunk)
            if not looks_like_mp3(data):
                raise AudioDownloadIssue("response_is_not_mp3")
            return bytes(data)
    raise AudioDownloadIssue("redirect_limit")

def download_endpoint(track,key):
    tid=str(track.get("id",""))
    if not tid.isdigit():
        return None
    # Official API documented file endpoint (download, never stream):
    # the Client ID stays within the application/provider request.
    return "https://api.jamendo.com/v3.0/tracks/file/?"+urlencode({
        "client_id":key,"id":tid,"audioformat":"mp31","action":"download"})

async def fetch_permitted_audio(client,track,key):
    if not permitted_track(track):
        raise AudioDownloadIssue("download_not_permitted")
    urls=[track["audiodownload"],download_endpoint(track,key)]
    for i,url in enumerate(urls):
        if not url:
            continue
        try:
            return await asyncio.wait_for(jamendo_mp3(client,url),timeout=22)
        except AudioDownloadIssue as err:
            log.warning("Music download method %d: %s",i+1,str(err))
        except httpx.HTTPStatusError as err:
            log.warning("Music download method %d: HTTP %d",i+1,err.response.status_code)
        except (httpx.HTTPError,asyncio.TimeoutError,ValueError) as err:
            log.warning("Music download method %d: %s",i+1,type(err).__name__)
    return None

async def send_permitted_audio(u,track,key,data):
    # Both multipart and URL methods send an actual Telegram audio message,
    # not a search link. Never pass the API Client ID to Telegram.
    title=str(track.get("name") or "Mahnı")[:100]
    artist=str(track.get("artist_name") or "İfaçı")[:100]
    page=source_track_url(track)
    licence=cc_license(track)
    filename=re.sub(r"[^\w.-]+","_",f"{artist}-{title}",flags=re.UNICODE)[:100].strip("._") or "mahni"
    caption=f"🎵 {title}\n🎤 {artist}\nMənbə: Jamendo\nLisenziya: {licence}\n{page}"
    kwargs={"title":title,"performer":artist,"caption":caption,"read_timeout":60,"write_timeout":60,
            "reply_markup":InlineKeyboardMarkup([[InlineKeyboardButton("Jamendo mənbə",url=page)]])}
    if data is not None:
        try:
            await u.effective_message.reply_audio(InputFile(data,filename=filename+".mp3"),**kwargs)
            log.info("Music delivered via multipart")
            return True
        except BadRequest:
            log.warning("Music multipart rejected by Telegram; trying approved media URL")
    url=track["audiodownload"]
    if permitted_track(track) and jamendo_url(url) and key.casefold() not in url.casefold():
        try:
            # Telegram Bot API officially accepts an HTTP URL as sendAudio.
            # This URL is the permitted download URL returned by Jamendo,
            # not the private Client-ID-bearing tracks/file endpoint.
            await u.effective_message.reply_audio(url,**kwargs)
            log.info("Music delivered via Telegram URL download")
            return True
        except BadRequest:
            log.warning("Music URL rejected by Telegram")
    return False

# --------------------- MUSIC CATALOGUE v3.4 --------------------------
# MusicBrainz is a metadata catalogue, NOT a source of full audio files.
# Results are clearly marked by source/availability.
MB_LAST_REQUEST = 0.0
MB_LOCK = asyncio.Lock()
MB_CACHE = {}
MB_PAUSE_UNTIL = 0.0
ITUNES_LAST_REQUEST = 0.0
ITUNES_LOCK = asyncio.Lock()
ITUNES_CACHE = {}
ITUNES_PAUSE_UNTIL = 0.0
MUSIC_SESSIONS = {}

def mb_query(query_text):
    # Quote only letters/numbers from the user; no raw Lucene operators.
    tokens=re.findall(r"[^\W_]+",query_text,flags=re.UNICODE)[:12]
    if not tokens:
        raise ValueError("Empty music search")
    return " AND ".join(f'(recording:"{t}" OR artist:"{t}")' for t in tokens)

def mb_artist(recording):
    credits=recording.get("artist-credit") or []
    if not isinstance(credits,list):
        return ""
    pieces=[]
    for x in credits:
        if isinstance(x,dict):
            artist=x.get("artist") or {}
            if not isinstance(artist,dict): artist={}
            pieces.append(str(x.get("name") or artist.get("name") or "")+str(x.get("joinphrase") or ""))
        elif isinstance(x,str):
            pieces.append(x)
    return "".join(pieces).strip()[:140]

def mb_parse(query_text,payload):
    rows=payload.get("recordings",[]) if isinstance(payload,dict) else []
    if not isinstance(rows,list):
        return []
    seen=set()
    out=[]
    for r in rows:
        if not isinstance(r,dict):
            continue
        name=str(r.get("title") or "").strip()[:140]
        artist=mb_artist(r)
        rid=str(r.get("id") or "")
        if not name or not artist or not re.fullmatch(r"[0-9a-fA-F-]{36}",rid):
            continue
        if not music_relevant(query_text,{"name":name,"artist_name":artist}):
            continue
        sig=(tuple(music_terms(artist)),tuple(music_terms(name)))
        if sig in seen:
            continue
        seen.add(sig)
        try: duration=max(0,int(r.get("length") or 0)//1000)
        except (ValueError,TypeError): duration=0
        out.append({"kind":"metadata","title":name,"artist":artist,"duration":duration,"id":rid})
        if len(out)>=12:
            break
    return out

def catalogue_error(source, err):
    # Only coarse status codes/types; never log request URLs or credentials.
    if isinstance(err,httpx.HTTPStatusError):
        log.warning("%s search failed: HTTP %d",source,err.response.status_code)
    else:
        log.warning("%s search failed: %s",source,type(err).__name__)

def retry_delay(response, default=60):
    try:
        return min(600,max(default,int(response.headers.get("Retry-After",""))))
    except (ValueError,TypeError):
        return default

async def mb_search(client,query_text):
    global MB_LAST_REQUEST,MB_PAUSE_UNTIL
    ck=" ".join(music_terms(query_text))
    async with MB_LOCK:
        now=time.monotonic()
        hit=MB_CACHE.get(ck)
        if hit and now-hit[0]<300:
            return [dict(x) for x in hit[1]]
        if now<MB_PAUSE_UNTIL:
            raise RuntimeError("MusicBrainz cooldown")
        delay=1.1-(now-MB_LAST_REQUEST)
        if delay>0:
            await asyncio.sleep(delay)
        MB_LAST_REQUEST=time.monotonic()
        r=await client.get("https://musicbrainz.org/ws/2/recording",params={
            "query":mb_query(query_text),"fmt":"json","limit":35,
        },headers={"User-Agent":"IboshBots/3.4 (https://github.com/tagiyevibrahim977-dot/Ibosh-Bot-s)","Accept":"application/json"})
        if r.status_code in (429,503):
            MB_PAUSE_UNTIL=time.monotonic()+retry_delay(r)
        r.raise_for_status()
        items=mb_parse(query_text,r.json())
        if len(MB_CACHE)>=150:
            MB_CACHE.pop(next(iter(MB_CACHE)),None)
        MB_CACHE[ck]=(time.monotonic(),items)
        return [dict(x) for x in items]

def itunes_link(url):
    if not isinstance(url,str) or len(url)>1000:
        return ""
    try:
        p=urlsplit(url)
        if (p.scheme=="https" and p.hostname in ("music.apple.com","itunes.apple.com")
                and p.username is None and p.password is None and p.port in (None,443)):
            return url
    except ValueError:
        pass
    return ""

def itunes_parse(query_text,payload):
    rows=payload.get("results") if isinstance(payload,dict) else None
    if not isinstance(rows,list):
        raise ValueError("Unexpected iTunes response")
    out=[]
    seen=set()
    for r in rows:
        if not isinstance(r,dict) or r.get("kind")!="song":
            continue
        title=str(r.get("trackName") or "").strip()[:140]
        artist=str(r.get("artistName") or "").strip()[:140]
        tid=str(r.get("trackId") or "")
        if not title or not artist or not tid.isdigit():
            continue
        if not music_relevant(query_text,{"name":title,"artist_name":artist}):
            continue
        signature=(tuple(music_terms(artist)),tuple(music_terms(title)))
        if signature in seen:
            continue
        seen.add(signature)
        # Metadata + official store links only. Never use previews/artwork.
        out.append({"kind":"metadata","title":title,"artist":artist,
                    "duration":safe_duration(r.get("trackTimeMillis"))//1000,
                    "id":"itunes:"+tid,"store_url":itunes_link(r.get("trackViewUrl"))})
        if len(out)>=12:
            break
    return out

async def itunes_search(client,query_text):
    global ITUNES_LAST_REQUEST,ITUNES_PAUSE_UNTIL
    # Turkish storefront by default; configurable without another API key.
    country=os.environ.get("ITUNES_COUNTRY","TR").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}",country):
        country="TR"
    ck=(country," ".join(music_terms(query_text)))
    async with ITUNES_LOCK:
        now=time.monotonic()
        hit=ITUNES_CACHE.get(ck)
        if hit and now-hit[0]<300:
            return [dict(x) for x in hit[1]]
        if now<ITUNES_PAUSE_UNTIL:
            raise RuntimeError("iTunes cooldown")
        delay=3.2-(now-ITUNES_LAST_REQUEST)
        if delay>0:
            await asyncio.sleep(delay)
        ITUNES_LAST_REQUEST=time.monotonic()
        r=await client.get("https://itunes.apple.com/search",params={
            "term":query_text,"country":country,"media":"music",
            "entity":"song","limit":50,"explicit":"Yes",
        },headers={"Accept":"application/json","User-Agent":"IboshBots/3.4 (catalogue search)"})
        if r.status_code in (429,503):
            ITUNES_PAUSE_UNTIL=time.monotonic()+retry_delay(r)
        r.raise_for_status()
        items=itunes_parse(query_text,r.json())
        if len(ITUNES_CACHE)>=150:
            ITUNES_CACHE.pop(next(iter(ITUNES_CACHE)),None)
        ITUNES_CACHE[ck]=(time.monotonic(),items)
        return [dict(x) for x in items]

def safe_duration(n):
    try:return max(0,int(n or 0))
    except (ValueError,TypeError):return 0

def archive_entry(row):
    return {"kind":"archive","title":str(row["title"])[:180],"artist":"","duration":safe_duration(row["duration"]),"id":int(row["id"])}

def jamendo_entry(track):
    return {"kind":"jamendo","title":str(track.get("name") or "Mahnı")[:140],
            "artist":str(track.get("artist_name") or "")[:140],"duration":safe_duration(track.get("duration")),
            "id":str(track.get("id") or "")}

def entry_label(e):
    return (e["artist"]+" – " if e["artist"] else "")+e["title"]

def track_signature(entry):
    return tuple(music_terms(entry["artist"])),tuple(music_terms(entry["title"]))

def merge_entries(*parts):
    out=[]
    seen=set()
    for part in parts:
        for e in part:
            sig=track_signature(e)
            if sig in seen:
                continue
            seen.add(sig)
            out.append(e)
            if len(out)>=12:
                return out
    return out

def exact_song(query_text,entry):
    q=music_terms(query_text)
    name=music_terms(entry["title"])
    artist=music_terms(entry["artist"])
    # An artist-only query should display a list, not choose a random song.
    if artist and q==artist:
        return False
    return bool(q) and (q==name or (artist and q==artist+name) or (artist and q==name+artist))

def exact_archive(chat,artist,title):
    allrows=read("SELECT * FROM tracks WHERE chat=? ORDER BY id DESC LIMIT 500",(chat,))
    target=set(music_terms(artist+" "+title))
    for row in allrows:
        if target and target.issubset(set(music_terms(row["title"]))):
            return row
    return None

async def jamendo_track_id(client,tid,key):
    # Refresh the track metadata immediately before downloading;
    # the artist might have revoked download permission.
    if not str(tid).isdigit():
        return None
    r=await client.get("https://api.jamendo.com/v3.0/tracks/",params={
        "client_id":key,"format":"json","id":str(tid),"limit":1,"type":"single albumtrack","audiodlformat":"mp32"})
    r.raise_for_status()
    data=r.json()
    if not isinstance(data,dict) or data.get("headers",{}).get("status")!="success":
        return None
    for t in data.get("results",[]):
        if isinstance(t,dict) and str(t.get("id"))==str(tid) and permitted_track(t):
            return t
    return None

async def exact_jamendo(client,entry,key):
    # A metadata match is never assumed to be the same song merely
    # because it has a similar title. Artist AND title must match.
    title=music_terms(entry["title"])
    artist=music_terms(entry["artist"])
    if not title or not artist:
        return None
    query_text=entry["artist"]+" "+entry["title"]
    tracks=await jamendo_lookup(client,query_text[:160],key)
    for t in tracks:
        if (permitted_track(t) and music_terms(t.get("name",""))==title
                and music_terms(t.get("artist_name",""))==artist):
            return t
    return None

async def deliver_catalog_entry(u,c,entry,client,status=None):
    if entry["kind"]=="archive":
        rows=read("SELECT * FROM tracks WHERE chat=? AND id=?",(u.effective_chat.id,entry["id"]))
    else:
        row=exact_archive(u.effective_chat.id,entry["artist"],entry["title"])
        rows=[row] if row else []
    if rows:
        try:
            await u.effective_message.reply_audio(rows[0]["file_id"],caption=rows[0]["title"])
        except BadRequest:
            log.warning("Archive audio unavailable")
        else:
            if status:
                try: await status.edit_text("✅ Arxivdən audio göndərildi.")
                except TelegramError: pass
            return True
    key=os.environ.get("JAMENDO_CLIENT_ID","").strip()
    track=None
    if key and entry["kind"]!="archive":
        if entry["kind"]=="jamendo":
            track=await asyncio.wait_for(jamendo_track_id(client,entry["id"],key),timeout=18)
        else:
            track=await asyncio.wait_for(exact_jamendo(client,entry,key),timeout=18)
    if not track:
        text="🎵 "+entry_label(entry)+"\nBu mahnının audio faylını paylaşmağa icazə verən mənbə tapılmadı."
        store=itunes_link(entry.get("store_url"))
        kwargs={"reply_markup":InlineKeyboardMarkup([[InlineKeyboardButton("Apple Music / iTunes",url=store)]])} if store else {}
        if status: await status.edit_text(text,**kwargs)
        else: await say(u,text,**kwargs)
        return False
    data=await fetch_permitted_audio(client,track,key)
    if await send_permitted_audio(u,track,key,data):
        if status:
            try: await status.edit_text("✅ Mahnı tapıldı və audio göndərildi.")
            except TelegramError: pass
        return True
    text="⚠️ Mahnı tapıldı, amma audio göndərilə bilmədi. Bir az sonra yenidən yoxla."
    if status: await status.edit_text(text)
    else: await say(u,text)
    return False

def prune_music_sessions():
    now=time.monotonic()
    for k,v in list(MUSIC_SESSIONS.items()):
        if v["expiry"]<=now:
            MUSIC_SESSIONS.pop(k,None)
    while len(MUSIC_SESSIONS)>=200:
        MUSIC_SESSIONS.pop(next(iter(MUSIC_SESSIONS)),None)

async def music_result_list(u,status,query_text,entries):
    prune_music_sessions()
    token=secrets.token_hex(6)
    MUSIC_SESSIONS[token]={"chat":u.effective_chat.id,"owner":u.effective_user.id,
        "entries":entries[:12],"expiry":time.monotonic()+600}
    lines=["🎧 Nəticələr: "+query_text,""]
    rows=[]
    for i,e in enumerate(entries[:12]):
        marker="🎵" if e["kind"] in ("archive","jamendo") else "📋"
        duration=e["duration"]
        dur=f" ({duration//60}:{duration%60:02d})" if duration else ""
        lines.append(f"{i+1}. {marker} {entry_label(e)}{dur}")
        label=f"{i+1}. {marker} {entry_label(e)}"
        rows.append([InlineKeyboardButton(label[:60],callback_data=f"im|{token}|{i}")])
    lines.extend(["","🎵 Yüklənə bilən audio mənbəyi","📋 Kataloq məlumatı; seçəndə audio icazəsi yoxlanacaq.",
                  "Mahnını seç:"])
    await status.edit_text("\n".join(lines),reply_markup=InlineKeyboardMarkup(rows))

async def music_auto(u,c,query):
    query=" ".join(query.split())[:160]
    if not music_terms(query):
        return await say(u,"🎧 /music mahnı adı və ya ifaçı adı yaz.")
    key=os.environ.get("JAMENDO_CLIENT_ID","").strip()
    now=time.monotonic()
    rate_key=(u.effective_chat.id,u.effective_user.id)
    if now-MUSIC_RATE.get(rate_key,float("-inf"))<8:
        return await say(u,"⏳ Bir neçə saniyə gözlə, sonra yenidən axtar.")
    if len(MUSIC_RATE)>=1000:
        for k,v in list(MUSIC_RATE.items()):
            if now-v>60:MUSIC_RATE.pop(k,None)
        if len(MUSIC_RATE)>=1000:MUSIC_RATE.clear()
    MUSIC_RATE[rate_key]=now
    status=await say(u,f"🔎 Axtarılır: {query}")
    try:
        local=[archive_entry(x) for x in lookup(u.effective_chat.id,query,limit=12)]
        # Prefer exact local audio, or present all relevant candidates.
        if len(local)==1 and (exact_song(query,local[0]) or query.startswith("#")):
            async with httpx.AsyncClient(timeout=httpx.Timeout(12.0,connect=8.0),follow_redirects=False) as client:
                return await deliver_catalog_entry(u,c,local[0],client,status)
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0,connect=8.0),follow_redirects=False) as client:
            jam=[]
            jam_failed=False
            if key:
                try:
                    tracks=await asyncio.wait_for(jamendo_lookup(client,query,key),timeout=18)
                    jam=[jamendo_entry(t) for t in tracks if permitted_track(t) and str(t.get("id","")).isdigit()]
                except (httpx.HTTPError,asyncio.TimeoutError,ValueError,TypeError,KeyError,AttributeError) as err:
                    jam_failed=True
                    log.warning("Music Jamendo search failed: %s",type(err).__name__)
            # Preserve immediate MP3 for an unambiguous exact song.
            direct=[e for e in local+jam if exact_song(query,e)]
            if len(direct)==1:
                return await deliver_catalog_entry(u,c,direct[0],client,status)
            more=[]
            fallback=[]
            mb_failed=False
            itunes_failed=False
            # Fall back on catalogue errors OR no relevant catalogue matches.
            if len(local)+len(jam)<12:
                try:
                    more=await asyncio.wait_for(mb_search(client,query),timeout=16)
                except (httpx.HTTPError,asyncio.TimeoutError,ValueError,TypeError,KeyError,AttributeError,RuntimeError) as err:
                    mb_failed=True
                    catalogue_error("MusicBrainz",err)
                if not more:
                    try:
                        fallback=await asyncio.wait_for(itunes_search(client,query),timeout=16)
                        log.info("iTunes fallback search: %d matching result(s)",len(fallback))
                    except (httpx.HTTPError,asyncio.TimeoutError,ValueError,TypeError,KeyError,AttributeError,RuntimeError) as err:
                        itunes_failed=True
                        catalogue_error("iTunes",err)
            entries=merge_entries(local,jam,more,fallback)
            if not entries:
                if mb_failed and itunes_failed:
                    return await status.edit_text("⚠️ Hər iki musiqi kataloqu müvəqqəti cavab vermir. Bir az sonra yenidən yoxla.")
                if mb_failed or itunes_failed or jam_failed:
                    return await status.edit_text("⚠️ Axtarış qismən tamamlandı. Hazırda uyğun nəticə yoxdur; sonra təkrar yoxla.")
                return await status.edit_text("🎵 Bu mahnı və ya ifaçı kataloqda tapılmadı.")
            # A single actual audio result can be sent immediately unless
            # the query is exactly the artist's name.
            if len(entries)==1 and entries[0]["kind"]!="metadata" and music_terms(query)!=music_terms(entries[0]["artist"]):
                return await deliver_catalog_entry(u,c,entries[0],client,status)
            return await music_result_list(u,status,query,entries)
    except httpx.HTTPStatusError as err:
        log.warning("Music catalogue HTTP %d",err.response.status_code)
        try: await status.edit_text("⚠️ Musiqi xidməti müvəqqəti cavab vermir.")
        except TelegramError: pass
    except (httpx.HTTPError,TelegramError,asyncio.TimeoutError,ValueError,TypeError,KeyError,AttributeError) as err:
        log.warning("Music catalogue operation failed: %s",type(err).__name__)
        try: await status.edit_text("⚠️ Musiqi əməliyyatı alınmadı. Bir az sonra təkrar yoxla.")
        except TelegramError: pass

async def music_result_callback(u,c):
    q=u.callback_query
    if not q or not q.from_user or q.from_user.is_bot or not q.data or not q.message:
        return
    try:
        _,token,idx=q.data.split("|")
        i=int(idx)
    except (ValueError,TypeError):
        return await q.answer("Yanlış seçim.")
    prune_music_sessions()
    session=MUSIC_SESSIONS.get(token)
    if not session or q.message.chat.id!=session["chat"] or not 0<=i<len(session["entries"]):
        return await q.answer("Axtarışın vaxtı bitib. /music ilə yenidən axtar.",show_alert=True)
    if q.from_user.id!=session["owner"]:
        return await q.answer("Bu seçim axtarış edən şəxsə məxsusdur.",show_alert=True)
    if game_blocked(session["chat"],q.from_user.id):
        return await q.answer("Giriş məhdudlaşdırılıb.",show_alert=True)
    now=time.monotonic()
    if now-session.get("last_select",float("-inf"))<4:
        return await q.answer("Bir neçə saniyə gözlə.",show_alert=True)
    session["last_select"]=now
    entry=session["entries"][i]
    await q.answer("Audio mənbəyi yoxlanılır.")
    status=await say(u,"🔎 "+entry_label(entry)+" — audio yoxlanılır...")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0,connect=8.0),follow_redirects=False) as client:
            await deliver_catalog_entry(u,c,entry,client,status)
    except (httpx.HTTPError,TelegramError,asyncio.TimeoutError,ValueError,TypeError,KeyError,AttributeError) as err:
        log.warning("Music selection failed: %s",type(err).__name__)
        try: await status.edit_text("⚠️ Seçimi göndərmək alınmadı. Bir az sonra yenidən yoxla.")
        except TelegramError: pass


# =========================== IBOSH GAMES v3 =========================
# All game state is group-scoped. Secret information is sent only by DM.
GAMES = {}
GAME_CODES = {}
MINIS = {}
HANGMAN = {}
COLORS = ["🔴", "🔵", "🟢", "🟡"]
SHAPES = ["●", "▲", "■", "◆", "★"]
ROLES = {"mafia":"🕵️ Mafiya", "doctor":"🩺 Həkim", "detective":"🔍 Detektiv", "citizen":"🏘️ Sakin"}
GAME_HELP = """🎮 IBOSH OYUN DÜNYASI

🕵️ /mafia — Mafiya (4–12 oyunçu; gizli rollar)
🃏 /cards — Rəng Dövrəsi (2–8 oyunçu; rəng və simvol kartları)
/uno — Rəng Dövrəsinə qısa keçid
🏆 /top — bu söhbətin xalları
🧠 /quiz — düyməli viktorina
📝 /hangman — söz tap
🔤 /guess hərf — hərf və ya söz sınamaq
🎲 /dice — zər
✊ /rps — daş, kağız, qayçı
🎭 /truth — doğruluq və cəsarət

Qrup oyunlarında iştirak üçün əvvəl botun şəxsi söhbətində /start yaz.
 /gameinfo — cari oyun
 /hand — kartlarını şəxsi mesajda gör
 /role — gizli rolunu və səs seçimini gör
 /advance — ev sahibi/admin vaxt bitəndə mərhələni keçsin
 /endgame — ev sahibi/admin oyunu bitirsin

Rəng Dövrəsi: 5 kart, üst kartla eyni rəng və ya simvol qoy. Tam eyni kart bir dəfə əlavə növbə verir. Kart çəkəndə növbə keçir. Əlini boşalt, qalib ol."""
QUESTIONS = [
    ("Azərbaycanın paytaxtı hansıdır?", ["Gəncə","Bakı","Şəki","Lənkəran"], 1),
    ("Hansı planet Günəşə ən yaxındır?", ["Mars","Venera","Merkuri","Yupiter"], 2),
    ("8 × 7 neçədir?", ["54","56","64","48"], 1),
    ("Gitara adətən neçə simlidir?", ["4","5","6","8"], 2),
    ("Su normal atmosfer təzyiqində neçə °C-də donur?", ["0","4","10","100"], 0),
    ("Dünyanın ən böyük okeanı?", ["Atlantik","Hind","Sakit","Şimal Buzlu"], 2),
    ("HTML əsasən nə üçün istifadə edilir?", ["Veb məzmunu","Video montaj","Audio yazma","Şəbəkə kabeli"], 0),
    ("Şahmatda başlanğıcda hər oyunçunun neçə fiquru var?", ["12","14","16","18"], 2),
    ("Azərbaycan bayrağında neçə əsas rəng var?", ["2","3","4","5"], 1),
    ("Bir saat neçə dəqiqədir?", ["30","45","60","100"], 2),
    ("Hansı heyvan məməlidir?", ["Köpəkbalığı","Delfin","İlan","Qurbağa"], 1),
    ("Alman dilində 'Danke' nə deməkdir?", ["Salam","Təşəkkür","Axşam","Bəli"], 1),
]
WORDS = ["kitab","kompüter","telefon","gitara","universitet","ulduz","dəniz","futbol","musiqi","şəhər","qələm","robot","təyyarə","nar","kəpənək","pəncərə"]
TRUTHS = ["Ən sevdiyin mahnı hansıdır?", "Uşaqlıqda ən gülməli xatirən nədir?",
          "Bir gün hər yerə gedə bilsəydin, hara gedərdin?", "Sənin ən böyük istedadın nədir?",
          "Dostluqda ən vacib xüsusiyyət nədir?", "Ən çox sevdiyin film hansıdır?"]
DARES = ["Bir emoji ilə bugünkü əhvalını göstər!", "Qrupdakı birinə səmimi kompliment yaz.",
         "10 saniyə içində 3 şəhər adı yaz!", "Yalnız emojilərlə bir film təsvir et.",
         "Sevdiyin mahnını üç sözlə təsvir et.", "Gülməli bir zərərsiz ləqəb uydur."]

def game_id():
    return secrets.token_hex(5)

def gname(user):
    return user.full_name.strip()[:60] or str(user.id)

def who(g,uid):
    return g["names"].get(uid,str(uid))

def game_points(chat,uid,name,points):
    write("""INSERT INTO game_scores(chat,uid,name,points,wins) VALUES(?,?,?,?,1)
          ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name,
          points=points+excluded.points,wins=wins+1""",(chat,uid,name[:60],points))

def game_blocked(chat,uid):
    return bool(read("SELECT 1 FROM blocklist WHERE chat=? AND uid=?",(chat,uid)))

def button_game(g, label, action, value="0"):
    return InlineKeyboardButton(label, callback_data=f"ig|{g['code']}|{g['step']}|{action}|{value}")

def game_kb(rows):
    return InlineKeyboardMarkup(rows) if rows else None

def drop_game(g):
    if GAMES.get(g["chat"]) is g:
        GAMES.pop(g["chat"],None)
    GAME_CODES.pop(g["code"],None)

def prune_games():
    now=time.monotonic()
    for g in list(GAMES.values()):
        if now-g["updated"]>7200:
            drop_game(g)
    for code,m in list(MINIS.items()):
        if now>m["expiry"]:
            MINIS.pop(code,None)

def active_game(chat):
    prune_games()
    return GAMES.get(chat)

def touch(g):
    g["updated"]=time.monotonic()

def next_step(g,phase,seconds=60):
    g["step"]+=1
    g["phase"]=phase
    g["deadline"]=time.monotonic()+seconds
    touch(g)

async def dm(bot,uid,text,markup=None):
    try:
        await bot.send_message(uid,text,reply_markup=markup)
        return True
    except TelegramError:
        return False

async def group_msg(bot,g,text,markup=None):
    return await bot.send_message(g["chat"],text,reply_markup=markup)

async def game_host(u,c,g):
    if u.effective_user.id==g["host"]:
        return True
    if u.effective_message.sender_chat:
        return False
    try:
        m=await c.bot.get_chat_member(g["chat"],u.effective_user.id)
        return m.status in ("creator","administrator")
    except TelegramError:
        return False

def lobby_panel(g, username):
    cap=12 if g["kind"]=="mafia" else 8
    title="🕵️ Mafiya" if g["kind"]=="mafia" else "🃏 Rəng Dövrəsi"
    min_players=4 if g["kind"]=="mafia" else 2
    players="\n".join(f"{i}. {who(g,p)}" for i,p in enumerate(g["players"],1))
    text=f"{title} — qoşulma\n\n👥 {len(g['players'])}/{cap}\n{players}\n\nMinimum {min_players} oyunçu. Ev sahibi Başlat düyməsinə basır."
    return text,game_kb([
        [InlineKeyboardButton("🤖 Əvvəl botu şəxsi aç",url=f"https://t.me/{username}?start=games")],
        [button_game(g,"➕ Qoşul","join"),button_game(g,"➖ Ayrıl","leave")],
        [button_game(g,"▶️ Başlat","begin")]])

@guarded
async def games_menu(u,c):
    await say(u,GAME_HELP)

@guarded
async def open_game(u,c):
    if not is_group(u):
        return await say(u,"Oyun üçün botu Telegram qrupuna əlavə et və əmri orada yaz.")
    chat=u.effective_chat.id
    old=active_game(chat)
    if old:
        return await say(u,"Bu qrupda oyun mövcuddur. /gameinfo və ya /endgame")
    if len(GAMES)>=100:
        return await say(u,"Oyun serveri hazırda doludur.")
    uid=u.effective_user.id
    if not await dm(c.bot,uid,"🎮 Hazırsan! Qrupda oyun yaratdın. Gizli məlumatları burada alacaqsan."):
        return await say(u,"Əvvəl @iboshsh_bot botunu şəxsi açıb /start yaz, sonra yenidən cəhd et.")
    kind="mafia" if cmd(u)=="mafia" else "cards"
    g={"chat":chat,"code":game_id(),"kind":kind,"host":uid,"players":[uid],"names":{uid:gname(u.effective_user)},
       "phase":"lobby","step":0,"updated":time.monotonic(),"deadline":time.monotonic()+7200}
    GAMES[chat]=g
    GAME_CODES[g["code"]]=g
    text,markup=lobby_panel(g,c.bot.username)
    await say(u,text,reply_markup=markup)

async def game_finish(bot,g,winners,reason,points=3):
    # Remove active state first so stale callbacks cannot score a second time.
    drop_game(g)
    for uid in winners:
        game_points(g["chat"],uid,who(g,uid),points)
    await group_msg(bot,g,reason + ("\n🏆 " + ", ".join(who(g,x) for x in winners)+ f" (+{points} xal)" if winners else ""))

# ----------------------------- MAFIA --------------------------------
def mafia_roles(players):
    n=len(players)
    n_mafia=1 if n<=6 else (2 if n<=9 else 3)
    bag=["mafia"]*n_mafia+["doctor","detective"]+["citizen"]*(n-n_mafia-2)
    random.shuffle(bag)
    return dict(zip(players,bag))

def mafia_winners(g):
    alive=g["alive"]
    n=sum(g["roles"][x]=="mafia" for x in alive)
    if n==0:
        return "citizen",[x for x in g["players"] if g["roles"][x]!="mafia"]
    if n>=len(alive)-n:
        return "mafia",[x for x in g["players"] if g["roles"][x]=="mafia"]
    return None,[]

def mafia_reveal(g):
    return "\n".join(f"{who(g,p)} — {ROLES[g['roles'][p]]}" for p in g["players"])

def plurality(votes):
    counts={}
    for v in votes:
        counts[v]=counts.get(v,0)+1
    if not counts:
        return None
    best=max(counts.values())
    winners=[k for k,v in counts.items() if v==best]
    return winners[0] if len(winners)==1 and winners[0]!=0 else None

def mafia_choices(g,uid):
    if uid not in g["alive"]:
        return [],None
    role=g["roles"][uid]
    if g["phase"]=="night":
        if role=="mafia":
            return [i for i in g["players"] if i in g["alive"] and g["roles"][i]!="mafia"],"Hədəf seç (gizli)."
        if role=="doctor":
            return [i for i in g["players"] if i in g["alive"]],"Qorumaq istədiyin şəxsi seç."
        if role=="detective":
            return [i for i in g["players"] if i in g["alive"] and i!=uid],"Araşdırmaq istədiyin şəxsi seç."
        return [],None
    if g["phase"]=="day":
        return [i for i in g["players"] if i in g["alive"] and i!=uid]+[0],"Gündüz səsverməsi: şübhələndiyin şəxsi seç."
    return [],None

async def send_mafia_ballot(bot,g,uid,show_role=False):
    if uid not in g["roles"]:
        return False
    role=g["roles"][uid]
    intro=f"🕵️ Mafiya — rolun: {ROLES[role]}\n" if show_role else ""
    if show_role and role=="mafia":
        teammates=[who(g,x) for x in g["players"] if g["roles"][x]=="mafia" and x!=uid]
        if teammates:
            intro+="Komandan: "+", ".join(teammates)+"\n"
    if uid not in g["alive"]:
        return await dm(bot,uid,intro+"Bu oyunda artıq kənardasan.")
    opts,prompt=mafia_choices(g,uid)
    if uid in g["votes"]:
        return await dm(bot,uid,intro+"Səsin qeydə alınıb.")
    if not prompt:
        return await dm(bot,uid,intro+"Gecədir. Səhəri gözlə.")
    rows=[[button_game(g,who(g,p) if p else "⏭ Bitərəf", "vote",p)] for p in opts]
    return await dm(bot,uid,intro+prompt,game_kb(rows))

async def check_mafia_end(bot,g):
    kind,winners=mafia_winners(g)
    if kind:
        reason=("🏙️ Sakinlər qalib gəldi!" if kind=="citizen" else "🕵️ Mafiya qalib gəldi!")+"\n\n🎭 Rollar:\n"+mafia_reveal(g)
        await game_finish(bot,g,winners,reason)
        return True
    if g["round"]>=25:
        await game_finish(bot,g,[],"Oyun bərabərliklə bitdi.\n"+mafia_reveal(g))
        return True
    return False

async def mafia_phase(bot,g,phase):
    next_step(g,phase,60 if phase=="night" else 90)
    g["votes"]={}
    if phase=="night":
        g["round"]+=1
        required={p for p in g["alive"] if g["roles"][p]!="citizen"}
        text=f"🌙 Gecə {g['round']}\nRollu oyunçular şəxsi mesajda seçim etsin. (60 saniyə sonra /advance mümkündür.)"
    else:
        required=set(g["alive"])
        text="☀️ Gündüz! Şübhəliləri müzakirə edin. Hər sağ oyunçu şəxsi mesajda bir dəfə səs versin. (90 saniyə sonra /advance mümkündür.)"
    g["required"]=required
    await group_msg(bot,g,text)
    for uid in required:
        await send_mafia_ballot(bot,g,uid)

async def begin_mafia(bot,g):
    g["roles"]=mafia_roles(g["players"])
    g["alive"]=set(g["players"])
    g["round"]=0
    g["votes"]={}
    # If a role cannot be delivered, abort rather than continue with an
    # unknown role or reveal it publicly.
    for uid in g["players"]:
        role=g["roles"][uid]
        txt=f"🎭 Gizli rolun: {ROLES[role]}."
        if role=="mafia":
            mates=[who(g,x) for x in g["players"] if g["roles"][x]=="mafia" and x!=uid]
            if mates:
                txt+="\nKomandan: "+", ".join(mates)
        if not await dm(bot,uid,txt):
            drop_game(g)
            await group_msg(bot,g,"Bir iştirakçıya gizli rol çatmadı. Oyun ləğv edildi; hamı botu şəxsi açıb /start yazsın.")
            return
    await group_msg(bot,g,"🎭 Mafiya başladı! Rolları şəxsi mesajdan yoxla.")
    await mafia_phase(bot,g,"night")

async def resolve_mafia(bot,g):
    votes=g["votes"]
    if g["phase"]=="night":
        kill=plurality([v for uid,v in votes.items() if g["roles"][uid]=="mafia"])
        saved={v for uid,v in votes.items() if g["roles"][uid]=="doctor"}
        for uid,target in votes.items():
            if g["roles"][uid]=="detective":
                await dm(bot,uid,f"🔍 {who(g,target)}: "+("Mafiyadır." if g["roles"][target]=="mafia" else "Mafiya deyil."))
        if kill and kill not in saved:
            g["alive"].discard(kill)
            text=f"🌅 Bu gecə {who(g,kill)} oyundan çıxdı."
        else:
            text="🌅 Bu gecə heç kim oyundan çıxmadı."
        await group_msg(bot,g,text)
        if not await check_mafia_end(bot,g):
            await mafia_phase(bot,g,"day")
    else:
        removed=plurality(list(votes.values()))
        if removed:
            g["alive"].discard(removed)
            await group_msg(bot,g,f"⚖️ Səsvermə: {who(g,removed)} oyundan çıxdı.")
        else:
            await group_msg(bot,g,"⚖️ Səsvermə bərabərdir və ya bitərəfdir. Heç kim çıxmadı.")
        if not await check_mafia_end(bot,g):
            await mafia_phase(bot,g,"night")

# -------------------------- RƏNG DÖVRƏSİ ----------------------------
# Original shedding game: symbols, five-card hands, exact-match pulse.
def card_label(card):
    return COLORS[card[0]] + SHAPES[card[1]]

def card_deck():
    deck=[(c,s) for c in range(len(COLORS)) for s in range(len(SHAPES)) for _ in range(3)]
    random.shuffle(deck)
    return deck

def matching(card,top):
    return card[0]==top[0] or card[1]==top[1]

def take_card(g):
    if not g["deck"] and g["discard"]:
        g["deck"]=g["discard"]
        g["discard"]=[]
        random.shuffle(g["deck"])
    return g["deck"].pop() if g["deck"] else None

def card_actor(g):
    return g["players"][g["turn"]]

async def hand_dm(bot,g,uid):
    if uid not in g["hands"]:
        return False
    hand=g["hands"][uid]
    rows=[]
    if card_actor(g)==uid:
        rows=[[button_game(g,card_label(card)+f" ({i+1})","card",i)]
              for i,card in enumerate(hand) if matching(card,g["top"])]
        rows.append([button_game(g,"📥 Kart çək və keç","draw")])
    text="🃏 Kartların: "+ "  ".join(card_label(card) for card in hand) +f"\nÜst kart: {card_label(g['top'])}\n"+("Növbə sənindir." if uid==card_actor(g) else "Növbəni gözlə.")
    return await dm(bot,uid,text,game_kb(rows))

async def card_turn(bot,g,notice=""):
    next_step(g,"cards",60)
    uid=card_actor(g)
    counts=" • ".join(f"{who(g,p)}: {len(g['hands'][p])}" for p in g["players"])
    await group_msg(bot,g,(notice+"\n" if notice else "")+f"🃏 Üst kart: {card_label(g['top'])}\n▶️ Növbə: {who(g,uid)}\n{counts}\nKartlarını şəxsi bot mesajında gör.\n60 saniyədən sonra /advance mümkündür.",
                    game_kb([[button_game(g,"📲 Kartlarımı göstər","hand")]]))
    if not await hand_dm(bot,g,uid):
        await group_msg(bot,g,f"{who(g,uid)}, şəxsi botu aç və /start yaz. Sonra /hand.")

async def begin_cards(bot,g):
    g["deck"]=card_deck()
    g["hands"]={p:[g["deck"].pop() for _ in range(5)] for p in g["players"]}
    g["top"]=g["deck"].pop()
    g["discard"]=[]
    g["turn"]=0
    g["turn_count"]=0
    g["pulse"]=False
    for uid in g["players"]:
        if not await dm(bot,uid,"🃏 Rəng Dövrəsi başladı! Kartların gizlidir. /hand əmri ilə qrupdan kartlarını istəyə bilərsən."):
            drop_game(g)
            await group_msg(bot,g,"İştirakçıya şəxsi mesaj çatmadı, oyun ləğv edildi.")
            return
    await card_turn(bot,g)

async def card_action(bot,g,uid,action,index=0):
    if card_actor(g)!=uid:
        return False
    g["turn_count"]+=1
    hand=g["hands"][uid]
    bonus=False
    if action=="card":
        if index<0 or index>=len(hand) or not matching(hand[index],g["top"]):
            g["turn_count"]-=1
            return False
        card=hand.pop(index)
        bonus=card==g["top"] and not g["pulse"]
        g["discard"].append(g["top"])
        g["top"]=card
        if not hand:
            await game_finish(bot,g,[uid],"🏅 Rəng Dövrəsi: əlində kart qalmadı!")
            return True
        note=f"{who(g,uid)} {card_label(card)} qoydu."
        if bonus:
            note+=" ✨ Tam uyğunluq! Əlavə növbə."
    else:
        card=take_card(g)
        if card is not None:
            hand.append(card)
        note=f"{who(g,uid)} kart çəkdi və keçdi." if card is not None else f"{who(g,uid)} keçdi; kart qalmayıb."
    if g["turn_count"]>=200:
        best=min(len(x) for x in g["hands"].values())
        winners=[p for p,h in g["hands"].items() if len(h)==best]
        await game_finish(bot,g,winners if len(winners)==1 else [],"⏳ 200 gediş tamamlandı. Ən az kartı qalan qalibdir.")
        return True
    g["pulse"]=bonus
    if not bonus:
        g["turn"]=(g["turn"]+1)%len(g["players"])
    await card_turn(bot,g,note)
    return True

# -------------------------- COMMANDS --------------------------------
@guarded
async def game_info(u,c):
    g=active_game(u.effective_chat.id)
    if not g:
        return await say(u,"Aktiv qrup oyunu yoxdur. /mafia və ya /cards.")
    if g["phase"]=="lobby":
        text,markup=lobby_panel(g,c.bot.username)
        return await say(u,text,reply_markup=markup)
    if g["kind"]=="mafia":
        await say(u,"🕵️ Mafiya — "+("🌙 Gecə" if g["phase"]=="night" else "☀️ Gündüz")+"\nSağ oyunçular:\n"+", ".join(who(g,p) for p in g["players"] if p in g["alive"]))
    else:
        await say(u,f"🃏 Üst kart: {card_label(g['top'])}\nNövbə: {who(g,card_actor(g))}",reply_markup=game_kb([[button_game(g,"📲 Kartlarım","hand")]]))

@guarded
async def game_private(u,c):
    g=active_game(u.effective_chat.id)
    uid=u.effective_user.id
    if not g or g["phase"]=="lobby" or uid not in g["players"]:
        return await say(u,"Bu əmri başladığın qrup oyununda yaz.")
    op=cmd(u)
    if op=="role" and g["kind"]=="mafia":
        ok=await send_mafia_ballot(c.bot,g,uid,True)
    elif op=="hand" and g["kind"]=="cards":
        ok=await hand_dm(c.bot,g,uid)
    else:
        return await say(u,"Bu əmr həmin oyuna aid deyil.")
    await say(u,"📨 Şəxsi mesajını yoxla." if ok else "Botu şəxsi aç və /start yaz.")

@guarded
async def game_manage(u,c):
    g=active_game(u.effective_chat.id)
    if not g:
        return await say(u,"Aktiv qrup oyunu yoxdur.")
    if not await game_host(u,c,g):
        return await say(u,"Yalnız oyunu yaradan şəxs və ya qrup admini.")
    if cmd(u)=="endgame":
        drop_game(g)
        return await say(u,"🛑 Oyun bitirildi. Xal verilmədi.")
    if g["phase"]=="lobby":
        return await say(u,"Əvvəl Başlat düyməsinə bas.")
    if time.monotonic()<g["deadline"]:
        wait=max(1,int(g["deadline"]-time.monotonic()))
        return await say(u,f"⏳ Mərhələni keçmək üçün {wait} saniyə gözlə.")
    if g["kind"]=="mafia":
        await resolve_mafia(c.bot,g)
    else:
        await card_action(c.bot,g,card_actor(g),"draw")

@guarded
async def game_top(u,c):
    rows=read("SELECT name,points,wins FROM game_scores WHERE chat=? ORDER BY points DESC,wins DESC,uid LIMIT 10",(u.effective_chat.id,))
    if not rows:
        return await say(u,"🏆 Hələ xal yoxdur. /games ilə bir oyun başlat.")
    await say(u,"🏆 Bu söhbətin oyun reytinqi\n\n"+"\n".join(f"{i}. {r['name']} — {r['points']} xal ({r['wins']} qələbə)" for i,r in enumerate(rows,1)))

# -------------------------- MINI GAMES ------------------------------
def mini_button(m,label,value):
    return InlineKeyboardButton(label,callback_data=f"ig|{m['code']}|0|mini|{value}")

def mini_new(u,kind,seconds=120,**kw):
    prune_games()
    # One current quiz per chat; a fresh command invalidates older buttons.
    if kind=="quiz":
        for code,v in list(MINIS.items()):
            if v["kind"]=="quiz" and v["chat"]==u.effective_chat.id:
                MINIS.pop(code,None)
    if len(MINIS)>=500:
        MINIS.pop(next(iter(MINIS)),None)
    m={"code":game_id(),"kind":kind,"chat":u.effective_chat.id,"owner":u.effective_user.id,
       "expiry":time.monotonic()+seconds,**kw}
    MINIS[m["code"]]=m
    return m

@guarded
async def game_quiz(u,c):
    question,opts,answer=random.choice(QUESTIONS)
    m=mini_new(u,"quiz",question=question,opts=opts,answer=answer,answered=set())
    await say(u,"🧠 Viktorina\n"+question+"\n\nİlk düzgün cavab: +1 xal.",
              reply_markup=game_kb([[mini_button(m,x,i)] for i,x in enumerate(opts)]))

@guarded
async def mini_game(u,c):
    op=cmd(u)
    if op=="dice":
        return await u.effective_message.reply_dice()
    if op=="truth":
        if c.args and c.args[0].lower() in ("dare","cesaret","cəsarət"):
            return await say(u,"🎭 Cəsarət: "+random.choice(DARES))
        if c.args and c.args[0].lower() in ("truth","dogruluq","doğruluq"):
            return await say(u,"💬 Doğruluq: "+random.choice(TRUTHS))
        m=mini_new(u,"truth")
        return await say(u,"🎭 Seçimini et:",reply_markup=game_kb([[mini_button(m,"💬 Doğruluq",0),mini_button(m,"🔥 Cəsarət",1)]]))
    m=mini_new(u,"rps")
    await say(u,"✊ Daş, kağız, qayçı — botla oyna!",
              reply_markup=game_kb([[mini_button(m,"✊ Daş",0),mini_button(m,"✋ Kağız",1),mini_button(m,"✌️ Qayçı",2)]]))

def aznorm(s):
    return s.replace("İ","i").replace("I","ı").casefold()

def hang_view(h):
    return " ".join(x if x in h["letters"] else "＿" for x in h["word"]) +f"\nQalan cəhd: {6-h['misses']}\nSınanan: "+", ".join(sorted(h["letters"]))

@guarded
async def hang_game(u,c):
    chat=u.effective_chat.id
    h=HANGMAN.get(chat)
    if h and h["expiry"]>time.monotonic():
        return await say(u,"📝 Söz tap\n"+hang_view(h)+"\n/guess hərf")
    for k,v in list(HANGMAN.items()):
        if v["expiry"]<=time.monotonic():
            HANGMAN.pop(k,None)
    if len(HANGMAN)>=200:
        HANGMAN.pop(next(iter(HANGMAN)),None)
    h={"word":random.choice(WORDS),"letters":set(),"wrong_words":set(),"misses":0,"expiry":time.monotonic()+1200}
    HANGMAN[chat]=h
    await say(u,"📝 Söz tap!\n"+hang_view(h)+"\n/guess a — hərf təxmin et.")

@guarded
async def hang_guess(u,c):
    chat=u.effective_chat.id
    h=HANGMAN.get(chat)
    if not h or h["expiry"]<=time.monotonic():
        HANGMAN.pop(chat,None)
        return await say(u,"/hangman ilə yeni oyun başlat.")
    guess=aznorm(" ".join(c.args).strip())
    if not guess.isalpha() or len(guess)>30:
        return await say(u,"/guess a və ya /guess söz")
    if guess==h["word"]:
        HANGMAN.pop(chat,None)
        game_points(chat,u.effective_user.id,gname(u.effective_user),2)
        return await say(u,"🎉 Düz tapdın! "+h["word"]+" (+2 xal)")
    if len(guess)==1:
        if guess in h["letters"]:
            return await say(u,"Bu hərf artıq sınanıb.")
        h["letters"].add(guess)
        if guess not in h["word"]:
            h["misses"]+=1
    else:
        if guess in h["wrong_words"]:
            return await say(u,"Bu söz artıq sınanıb.")
        h["wrong_words"].add(guess)
        h["misses"]+=1
    if all(ch in h["letters"] for ch in h["word"]):
        HANGMAN.pop(chat,None)
        game_points(chat,u.effective_user.id,gname(u.effective_user),2)
        return await say(u,"🎉 Söz tamamlandı: "+h["word"]+" (+2 xal)")
    if h["misses"]>=6:
        HANGMAN.pop(chat,None)
        return await say(u,"❌ Cəhdlər bitdi. Söz: "+h["word"])
    await say(u,hang_view(h))

async def mini_callback(q,c,m,value):
    uid=q.from_user.id
    if not q.message or q.message.chat.id!=m["chat"] or time.monotonic()>m["expiry"]:
        return await q.answer("Bu düymənin vaxtı bitib.",show_alert=True)
    if game_blocked(m["chat"],uid):
        return await q.answer("Bu oyuna girişin məhdudlaşdırılıb.",show_alert=True)
    if m["kind"]=="quiz":
        if value not in range(len(m["opts"])):
            return await q.answer("Yanlış seçim.")
        if uid in m["answered"]:
            return await q.answer("Artıq cavab vermisən.",show_alert=True)
        m["answered"].add(uid)
        if value!=m["answer"]:
            return await q.answer("Yanlış cavab.",show_alert=True)
        MINIS.pop(m["code"],None)
        game_points(m["chat"],uid,gname(q.from_user),1)
        await q.answer("Düz tapdın!")
        return await q.edit_message_text(f"🧠 {m['question']}\n✅ {m['opts'][value]}\n🏆 {gname(q.from_user)} (+1 xal)")
    if uid!=m["owner"]:
        return await q.answer("Bu seçim yalnız oyunu açan şəxs üçündür.",show_alert=True)
    if m["kind"]=="truth" and value in (0,1):
        MINIS.pop(m["code"],None)
        await q.answer()
        return await q.edit_message_text(("💬 Doğruluq: "+random.choice(TRUTHS)) if value==0 else ("🔥 Cəsarət: "+random.choice(DARES)))
    if m["kind"]=="rps" and value in (0,1,2):
        MINIS.pop(m["code"],None)
        rival=random.randrange(3)
        labels=["✊ Daş","✋ Kağız","✌️ Qayçı"]
        win=(value-rival)%3==1
        result="🏆 Qazandın! (+1 xal)" if win else ("🤝 Bərabərlik!" if value==rival else "🤖 Bot qazandı!")
        if win:
            game_points(m["chat"],uid,gname(q.from_user),1)
        await q.answer()
        return await q.edit_message_text(f"Sən: {labels[value]}\nBot: {labels[rival]}\n\n{result}")
    await q.answer("Yanlış seçim.")

# ----------------------- INLINE BUTTON ROUTER ----------------------
async def game_callback(u,c):
    q=u.callback_query
    if not q or not q.from_user or q.from_user.is_bot or not q.data or not q.message:
        return
    try:
        _,code,phase,action,raw=q.data.split("|")
        phase,value=int(phase),int(raw)
    except (ValueError,TypeError):
        return await q.answer("Yanlış düymə.")
    prune_games()
    if action=="mini":
        m=MINIS.get(code)
        if not m:
            return await q.answer("Bu oyun bitib.",show_alert=True)
        return await mini_callback(q,c,m,value)
    g=GAME_CODES.get(code)
    uid=q.from_user.id
    if not g or g["step"]!=phase:
        return await q.answer("Bu mərhələ bitib.",show_alert=True)
    if game_blocked(g["chat"],uid):
        return await q.answer("Bu oyuna girişin məhdudlaşdırılıb.",show_alert=True)
    msgchat=q.message.chat.id
    if action in ("join","leave","begin") and msgchat==g["chat"] and g["phase"]=="lobby":
        if action=="join":
            if uid in g["players"]:
                return await q.answer("Artıq oyundasan.")
            if len(g["players"]) >= (12 if g["kind"]=="mafia" else 8):
                return await q.answer("Oyun doludur.",show_alert=True)
            if not await dm(c.bot,uid,"🎮 Oyuna qoşuldun! Gizli məlumat burada göndəriləcək."):
                return await q.answer("Əvvəl @iboshsh_bot botunda /start yaz, sonra qoşul.",show_alert=True)
            g["players"].append(uid)
            g["names"][uid]=gname(q.from_user)
        elif action=="leave":
            if uid==g["host"]:
                return await q.answer("Ev sahibi /endgame ilə oyunu bağlaya bilər.",show_alert=True)
            if uid not in g["players"]:
                return await q.answer("Oyunda deyilsən.")
            g["players"].remove(uid)
            g["names"].pop(uid,None)
        elif action=="begin":
            if uid!=g["host"]:
                return await q.answer("Yalnız ev sahibi başlada bilər.",show_alert=True)
            minimum=4 if g["kind"]=="mafia" else 2
            if len(g["players"])<minimum:
                return await q.answer(f"Minimum {minimum} oyunçu lazımdır.",show_alert=True)
            await q.answer("Oyun başlayır!")
            try: await q.edit_message_text("🎮 Oyun başladı!")
            except TelegramError: pass
            if g["kind"]=="mafia": await begin_mafia(c.bot,g)
            else: await begin_cards(c.bot,g)
            return
        touch(g)
        await q.answer("Hazırdır!")
        text,markup=lobby_panel(g,c.bot.username)
        try: await q.edit_message_text(text,reply_markup=markup)
        except TelegramError: pass
        return
    if action=="hand" and g["kind"]=="cards" and uid in g.get("hands",{}):
        await q.answer("Şəxsi mesajını yoxla.")
        await hand_dm(c.bot,g,uid)
        return
    # Secret actions are accepted only in the intended player's private chat.
    if msgchat!=uid or uid not in g["players"]:
        return await q.answer("Bu seçim şəxsi mesaj üçündür.",show_alert=True)
    if action=="vote" and g["kind"]=="mafia" and g["phase"] in ("night","day"):
        choices,_=mafia_choices(g,uid)
        if uid not in g["required"] or uid in g["votes"] or value not in choices:
            return await q.answer("Artıq səs vermisən və ya seçim etibarsızdır.",show_alert=True)
        g["votes"][uid]=value
        touch(g)
        await q.answer("Səsin qeydə alındı.")
        try: await q.edit_message_text("✅ Gizli seçimin qeydə alındı.")
        except TelegramError: pass
        if g["required"].issubset(g["votes"]):
            await resolve_mafia(c.bot,g)
        return
    if action in ("card","draw") and g["kind"]=="cards" and g["phase"]=="cards":
        if uid!=card_actor(g):
            return await q.answer("Növbə səninki deyil.",show_alert=True)
        hand=g["hands"][uid]
        if action=="card" and (value<0 or value>=len(hand) or not matching(hand[value],g["top"])):
            return await q.answer("Bu kart uyğun deyil.",show_alert=True)
        await q.answer("Qəbul edildi.")
        try: await q.edit_message_text("✅ Gedişin qeydə alındı.")
        except TelegramError: pass
        await card_action(c.bot,g,uid,action,value)
        return
    await q.answer("Bu seçim etibarsızdır.",show_alert=True)

# ========================= END IBOSH GAMES ==========================


async def post_init(app):
    global VOICE
    init_db(DATA/"ibosh.sqlite3")
    await app.bot.set_my_commands([BotCommand(*x) for x in [
        ("start","Əsas menyu"),("help","Bütün əmrlər"),("music","Mahnı axtar və MP3 göndər"),
        ("search","Audio axtar"),("song","Audio göndər"),("addsong","Audio arxivə əlavə et"),
        ("play","Səsli çatda çal"),("queue","Mahnı növbəsi"),("pause","Fasilə"),("resume","Davam et"),
        ("skip","Növbəti mahnı"),("stop","Səsləndirməni bitir"),("id","ID məlumatı"),
        ("ban","Üzvü ban et"),("unban","Banı ləğv et"),("mute","Yazmağı məhdudlaşdır"),
        ("unmute","Mute ləğv et"),("block","Botdan blok et"),("unblock","Bloku ləğv et"),
        ("react","Mesaja reaksiya"),("warn","Xəbərdarlıq"),("admins","Qrup adminləri"),
        ("games","Oyun menyusu"),("mafia","Mafiya oyunu"),("cards","Rəng Dövrəsi kart oyunu"),
        ("quiz","Viktorina"),("truth","Doğruluq və cəsarət"),("hangman","Söz tap"),
        ("guess","Hərf və ya söz təxmin et"),("dice","Zər at"),("rps","Daş kağız qayçı"),
        ("top","Oyun reytinqi"),("gameinfo","Cari oyun"),("hand","Kartların"),
        ("role","Gizli rol"),("advance","Mərhələni keç"),("endgame","Oyunu bağla")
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
    log.info("Ibosh Bots v3.4 active")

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
        start:["start"],help_cmd:["help"],music:["music"],joke:["joke"],game_quiz:["quiz"],about:["about"],
        moderate:["ban","unban","kick","mute","unmute","block","unblock","warn","unwarn","warnings"],
        message_admin:["pin","unpin","del","react"],info:["id","info","admins"],
        settings:["antispam","welcome","filteradd","filterdel","filterlist"],
        add_song:["addsong"],remove_song:["removesong"],search:["search"],song:["song"],
        voice_command:["play","pause","resume","skip","stop","queue"],
        games_menu:["games"],open_game:["mafia","cards","uno"],game_info:["gameinfo"],
        game_private:["hand","role"],game_manage:["advance","endgame"],game_top:["top"],
        mini_game:["dice","rps","truth"],hang_game:["hangman"],hang_guess:["guess"],
    }
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND,auto_moderate),group=-1)
    for handler,commands in groups.items():
        app.add_handler(CommandHandler(commands,handler))
    app.add_handler(CallbackQueryHandler(game_callback,pattern=r"^ig\|"))
    app.add_handler(CallbackQueryHandler(music_result_callback,pattern=r"^im\|"))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS,welcome))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,menu_text))
    app.add_error_handler(error_handler)
    app.run_polling(allowed_updates=["message","callback_query"])

if __name__=="__main__":
    main()
