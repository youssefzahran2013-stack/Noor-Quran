"""NOOR QURAN MAX — interactive Arabic Discord Quran bot.
Python 3.11+; install FFmpeg on the host for voice playback.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from surahs_data import SURAHS, FEATURED_RECITERS, get_featured_audio_url, get_surah_info
from tajweed import analyze_verse_tajweed

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("noor-quran")

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
GUILD_ID = os.getenv("GUILD_ID", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", "noor_quran.sqlite3")
DEFAULT_CITY = os.getenv("CITY", "Alexandria")
DEFAULT_COUNTRY = os.getenv("COUNTRY", "Egypt")
DEFAULT_TZ = os.getenv("TIMEZONE", "Africa/Cairo")
PRAYER_METHOD = int(os.getenv("PRAYER_METHOD", "5"))

MP3_API = "https://www.mp3quran.net/api/v3"
ALADHAN_API = "https://api.aladhan.com/v1"
ALQURAN_API = "https://api.alquran.cloud/v1"
FFMPEG_BEFORE = "-nostdin -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 10"

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
http: Optional[aiohttp.ClientSession] = None
DB: Optional[sqlite3.Connection] = None
playback: dict[int, dict] = {}
reciter_cache: list[dict] = []
prayer_cache: dict[tuple, tuple[datetime, dict]] = {}

AZKAR = {
    "أذكار الصباح": [
        "أصبحنا وأصبح الملك لله، والحمد لله، لا إله إلا الله وحده لا شريك له، له الملك وله الحمد وهو على كل شيء قدير.",
        "اللهم بك أصبحنا وبك أمسينا وبك نحيا وبك نموت وإليك النشور.",
        "رضيت بالله رباً، وبالإسلام ديناً، وبمحمد ﷺ نبياً.",
        "اللهم إني أسألك العفو والعافية في الدنيا والآخرة.",
    ],
    "أذكار المساء": [
        "أمسينا وأمسى الملك لله، والحمد لله، لا إله إلا الله وحده لا شريك له، له الملك وله الحمد وهو على كل شيء قدير.",
        "اللهم بك أمسينا وبك أصبحنا وبك نحيا وبك نموت وإليك المصير.",
        "رضيت بالله رباً، وبالإسلام ديناً، وبمحمد ﷺ نبياً.",
        "أعوذ بكلمات الله التامات من شر ما خلق.",
    ],
    "أذكار النوم": ["باسمك اللهم أموت وأحيا.", "اللهم قني عذابك يوم تبعث عبادك."],
    "أذكار الاستيقاظ": ["الحمد لله الذي أحيانا بعدما أماتنا وإليه النشور."],
    "بعد الصلاة": ["أستغفر الله (ثلاثاً).", "اللهم أنت السلام ومنك السلام، تباركت يا ذا الجلال والإكرام."],
    "أذكار عامة": ["سبحان الله وبحمده، سبحان الله العظيم.", "لا حول ولا قوة إلا بالله.", "أستغفر الله وأتوب إليه."],
}
PRAYER_LABELS = [("الفجر", "Fajr"), ("الشروق", "Sunrise"), ("الظهر", "Dhuhr"),
                 ("العصر", "Asr"), ("المغرب", "Maghrib"), ("العشاء", "Isha")]
COUNTRIES = {
    "Egypt": ("مصر", "Africa/Cairo"), "Saudi Arabia": ("السعودية", "Asia/Riyadh"),
    "United Arab Emirates": ("الإمارات", "Asia/Dubai"), "Kuwait": ("الكويت", "Asia/Kuwait"),
    "Qatar": ("قطر", "Asia/Qatar"), "Jordan": ("الأردن", "Asia/Amman"),
    "Morocco": ("المغرب", "Africa/Casablanca"), "Algeria": ("الجزائر", "Africa/Algiers"),
    "Turkey": ("تركيا", "Europe/Istanbul"), "United Kingdom": ("بريطانيا", "Europe/London"),
    "United States": ("الولايات المتحدة", "America/New_York"), "Canada": ("كندا", "America/Toronto"),
}

# ---------- Persistent settings ----------
def db_init():
    global DB
    DB = sqlite3.connect(DB_PATH)
    DB.execute("""CREATE TABLE IF NOT EXISTS settings (
        guild_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(guild_id,key))""")
    DB.execute("""CREATE TABLE IF NOT EXISTS sent_events (
        guild_id INTEGER NOT NULL, event_key TEXT NOT NULL, sent_at TEXT NOT NULL,
        PRIMARY KEY(guild_id,event_key))""")
    DB.commit()

def setting(guild_id: int, key: str, default=None):
    row = DB.execute("SELECT value FROM settings WHERE guild_id=? AND key=?", (guild_id, key)).fetchone()
    return json.loads(row[0]) if row else default

def set_setting(guild_id: int, key: str, value):
    DB.execute("""INSERT INTO settings(guild_id,key,value) VALUES(?,?,?)
        ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value""",
        (guild_id, key, json.dumps(value, ensure_ascii=False)))
    DB.commit()

def already_sent(guild_id: int, event_key: str) -> bool:
    return DB.execute("SELECT 1 FROM sent_events WHERE guild_id=? AND event_key=?", (guild_id, event_key)).fetchone() is not None

def mark_sent(guild_id: int, event_key: str):
    DB.execute("INSERT OR IGNORE INTO sent_events VALUES(?,?,?)",
               (guild_id, event_key, datetime.utcnow().isoformat()))
    DB.commit()

def default_location():
    return {"city": DEFAULT_CITY, "country": DEFAULT_COUNTRY, "timezone": DEFAULT_TZ}

# ---------- APIs ----------
async def get_json(url: str, params=None):
    if http is None or http.closed:
        raise RuntimeError("HTTP session is not ready")
    async with http.get(url, params=params) as response:
        response.raise_for_status()
        return await response.json(content_type=None)

async def get_extra_reciters(force=False):
    global reciter_cache
    if not reciter_cache or force:
        data = await get_json(f"{MP3_API}/reciters", {"language": "ar"})
        reciter_cache = data.get("reciters", [])
    return reciter_cache

async def resolve_audio_url(reciter_id: str | int, surah_no: int) -> tuple[str, str]:
    key = str(reciter_id)
    if key in FEATURED_RECITERS:
        info = FEATURED_RECITERS[key]
        return get_featured_audio_url(surah_no, key), info["ar_name"]
    data = await get_json(f"{MP3_API}/reciters", {"language": "ar", "reciter": key})
    reciters = data.get("reciters", [])
    if not reciters:
        raise RuntimeError("لم يتم العثور على بيانات القارئ.")
    rec = reciters[0]
    for mushaf in rec.get("moshaf", []):
        server = (mushaf.get("server") or "").rstrip("/")
        available = {int(x) for x in (mushaf.get("surah_list") or "").split(",") if x.strip().isdigit()}
        if server and (not available or surah_no in available):
            return f"{server}/{surah_no:03d}.mp3", rec.get("name", "قارئ")
    raise RuntimeError("هذه السورة غير متاحة لهذا القارئ.")

async def prayer_data(city: str, country: str, tz_name: str):
    local_now = datetime.now(ZoneInfo(tz_name))
    date_str = local_now.strftime("%d-%m-%Y")
    key = (city.casefold(), country.casefold(), tz_name, date_str, PRAYER_METHOD)
    cached = prayer_cache.get(key)
    if cached and (datetime.utcnow() - cached[0]).total_seconds() < 3600:
        return cached[1], local_now
    data = await get_json(f"{ALADHAN_API}/timingsByCity/{date_str}",
                          {"city": city, "country": country, "method": PRAYER_METHOD})
    timings = data["data"]["timings"]
    prayer_cache[key] = (datetime.utcnow(), timings)
    return timings, local_now

# ---------- Embeds ----------
def green_embed(title: str, description: str) -> discord.Embed:
    embed = discord.Embed(title=title, description=description,
                          color=discord.Color.from_rgb(29, 85, 72))
    embed.set_footer(text="نُور القرآن الكريم • NOOR QURAN MAX")
    return embed

def build_player_embed(state: dict, channel=None):
    no = state.get("surah_no", 1)
    info = get_surah_info(no)
    vc_text = channel.mention if channel else f"<#{state.get('voice_channel_id')}>"
    mode = "📻 إذاعة متواصلة" if state.get("radio") else "📖 سورة كاملة"
    status = "⏸️ متوقف مؤقتاً" if state.get("paused") else "🟢 يعمل الآن"
    embed = green_embed(f"۞ سورة {info['ar']} ({info['en']})",
        f"🎙️ **القارئ:** {state.get('reciter_name', 'مشاري راشد العفاسي')}\n"
        f"📖 **السورة:** {info['ar']} — {info['ayahs']} آية ({no}/114)\n"
        f"🎧 **الروم:** {vc_text}\n**الوضع:** {mode} · **الحالة:** {status}")
    return embed

# ---------- Playback ----------
async def stop_playback(guild: discord.Guild):
    state = playback.get(guild.id)
    if state:
        state["stopping"] = True
    playback.pop(guild.id, None)
    vc = guild.voice_client
    if vc:
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await vc.disconnect(force=True)

async def play_surah(guild, reciter_id, surah_no, radio, retries=2, retry_count=0):
    state = playback.get(guild.id)
    if not state or state.get("stopping"):
        return
    voice = guild.voice_client
    if not voice or not voice.is_connected():
        channel_id = state.get("voice_channel_id") or setting(guild.id, "voice_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.VoiceChannel):
            playback.pop(guild.id, None)
            raise RuntimeError("لم يتم إعداد روم القرآن الصوتي. استخدم /setup أولاً.")
        voice = await channel.connect(reconnect=True, timeout=20)
    if voice.is_playing() or voice.is_paused():
        state["skipping"] = True
        voice.stop()
        await asyncio.sleep(0.2)
        state["skipping"] = False

    info = get_surah_info(surah_no)
    try:
        url, reciter_name = await resolve_audio_url(reciter_id, surah_no)
        source = discord.FFmpegPCMAudio(url, before_options=FFMPEG_BEFORE,
                                        options="-vn -loglevel warning")
        state.update({"reciter_id": str(reciter_id), "reciter_name": reciter_name,
                      "surah_no": surah_no, "surah_name": info["ar"], "radio": radio,
                      "paused": False, "voice_channel_id": voice.channel.id, "retry": retry_count})

        def after(error):
            current = playback.get(guild.id)
            if not current or current.get("stopping") or current.get("skipping"):
                return
            if error:
                log.warning("Audio stream error: %s", error)
                current["retry"] = current.get("retry", 0) + 1
                if current["retry"] <= retries:
                    next_coro = play_surah(guild, reciter_id, surah_no, radio, retries, current["retry"])
                elif current.get("auto_move", True) or radio:
                    next_no = 1 if surah_no >= 114 else surah_no + 1
                    next_coro = play_surah(guild, reciter_id, next_no, radio, retries)
                else:
                    playback.pop(guild.id, None)
                    return
            elif current.get("auto_move", True) or radio:
                next_no = 1 if surah_no >= 114 else surah_no + 1
                next_coro = play_surah(guild, reciter_id, next_no, radio, retries)
            else:
                playback.pop(guild.id, None)
                return
            asyncio.run_coroutine_threadsafe(next_coro, bot.loop)

        voice.play(source, after=after)
    except Exception:
        log.exception("Unable to play Surah %s", surah_no)
        if retry_count < retries:
            await asyncio.sleep(1.5)
            await play_surah(guild, reciter_id, surah_no, radio, retries, retry_count + 1)
        elif radio or state.get("auto_move", True):
            await play_surah(guild, reciter_id, 1 if surah_no >= 114 else surah_no + 1, radio, retries)
        else:
            playback.pop(guild.id, None)
            raise

async def start_playback(interaction, reciter_id, surah_no, radio):
    guild = interaction.guild
    if guild is None:
        raise RuntimeError("هذا الأمر يعمل داخل السيرفر فقط.")
    channel_id = setting(guild.id, "voice_channel_id")
    channel = guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.VoiceChannel):
        raise RuntimeError("حدد روم القرآن الصوتي أولاً من /setup.")
    me = guild.me
    perms = channel.permissions_for(me)
    if not perms.connect or not perms.speak:
        raise RuntimeError("أحتاج صلاحيات Connect وSpeak في روم القرآن.")
    old = guild.voice_client
    if old and old.is_connected() and old.channel != channel:
        await old.move_to(channel)
    elif not old or not old.is_connected():
        await channel.connect(reconnect=True, timeout=20)
    playback[guild.id] = {"stopping": False, "skipping": False, "paused": False,
                          "auto_move": True, "radio": radio, "voice_channel_id": channel.id,
                          "reciter_id": str(reciter_id), "surah_no": surah_no}
    await play_surah(guild, reciter_id, surah_no, radio)
    state = playback.get(guild.id)
    if not state:
        raise RuntimeError("لم يبدأ التشغيل. تحقق من FFmpeg وصلاحيات الروم.")
    return channel, state

# ---------- Interactive Quran/radio panels ----------
class SurahSelect(discord.ui.Select):
    def __init__(self, quran_view):
        self.quran_view = quran_view
        start = quran_view.page * 25
        items = SURAHS[start:start + 25]
        options = [discord.SelectOption(
            label=f"{s['number']}. {s['ar']} ({s['en']})"[:100],
            value=str(s["number"]), default=(s["number"] == quran_view.surah_no))
            for s in items]
        super().__init__(placeholder="📖 اختر السورة", min_values=1, max_values=1, options=options, row=0)

    async def callback(self, interaction):
        self.quran_view.surah_no = int(self.values[0])
        await interaction.response.edit_message(embed=self.quran_view.embed(), view=self.quran_view)

class QuranStartView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)
        self.page = 0
        self.surah_no = 1
        self.reciter_id = "ar.alafasy"
        self.add_item(SurahSelect(self))
        reciter_options = [discord.SelectOption(label=v["ar_name"], value=k, emoji=v["emoji"],
                                                 default=(k == self.reciter_id))
                           for k, v in FEATURED_RECITERS.items()]
        rec = discord.ui.Select(placeholder="🎙️ اختر القارئ", options=reciter_options, row=1)
        rec.callback = self.reciter_callback
        self.add_item(rec)
        prev = discord.ui.Button(label="السابق", emoji="◀️", row=2)
        nxt = discord.ui.Button(label="التالي", emoji="▶️", row=2)
        start = discord.ui.Button(label="تشغيل السورة", emoji="▶️", style=discord.ButtonStyle.success, row=2)
        prev.callback = self.prev_page
        nxt.callback = self.next_page
        start.callback = self.start
        self.add_item(prev); self.add_item(nxt); self.add_item(start)

    def embed(self):
        info = get_surah_info(self.surah_no)
        return green_embed("📖 NOOR QURAN • اختر السورة والقارئ",
            f"**السورة المختارة:** {info['ar']} ({info['en']})\n"
            f"**القارئ:** {FEATURED_RECITERS[self.reciter_id]['ar_name']}\n"
            f"**صفحة السور:** {self.page + 1}/5")

    async def reciter_callback(self, interaction):
        self.reciter_id = interaction.data["values"][0]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def prev_page(self, interaction):
        self.page = max(0, self.page - 1)
        self.clear_items(); self.__init_items()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def next_page(self, interaction):
        self.page = min(4, self.page + 1)
        self.clear_items(); self.__init_items()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    def __init_items(self):
        self.add_item(SurahSelect(self))
        rec = discord.ui.Select(placeholder="🎙️ اختر القارئ", options=[
            discord.SelectOption(label=v["ar_name"], value=k, emoji=v["emoji"],
                                 default=(k == self.reciter_id))
            for k, v in FEATURED_RECITERS.items()], row=1)
        rec.callback = self.reciter_callback
        self.add_item(rec)
        prev = discord.ui.Button(label="السابق", emoji="◀️", row=2, disabled=self.page == 0)
        nxt = discord.ui.Button(label="التالي", emoji="▶️", row=2, disabled=self.page == 4)
        start = discord.ui.Button(label="تشغيل السورة", emoji="▶️", style=discord.ButtonStyle.success, row=2)
        prev.callback = self.prev_page; nxt.callback = self.next_page; start.callback = self.start
        self.add_item(prev); self.add_item(nxt); self.add_item(start)

    async def start(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel, state = await start_playback(interaction, self.reciter_id, self.surah_no, False)
            await interaction.followup.send(embed=build_player_embed(state, channel),
                                            view=PlayerView(interaction.guild.id), ephemeral=False)
            await interaction.delete_original_response()
        except Exception as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)

class RadioStartView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)
        self.reciter_id = "ar.alafasy"
        self.add_reciter_select()
        start = discord.ui.Button(label="تشغيل الإذاعة", emoji="📻", style=discord.ButtonStyle.success, row=1)
        start.callback = self.start
        self.add_item(start)

    def add_reciter_select(self):
        select = discord.ui.Select(placeholder="🎙️ اختر قارئ الإذاعة", row=0, options=[
            discord.SelectOption(label=v["ar_name"], value=k, emoji=v["emoji"],
                                 default=(k == self.reciter_id))
            for k, v in FEATURED_RECITERS.items()])
        select.callback = self.pick
        self.add_item(select)

    async def pick(self, interaction):
        self.reciter_id = interaction.data["values"][0]
        await interaction.response.edit_message(embed=green_embed("📻 NOOR QURAN RADIO",
            f"القارئ المختار: **{FEATURED_RECITERS[self.reciter_id]['ar_name']}**\n"
            "ستبدأ الإذاعة من سورة البقرة وتنتقل تلقائياً بين السور."), view=self)

    async def start(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel, state = await start_playback(interaction, self.reciter_id, 2, True)
            await interaction.followup.send(embed=build_player_embed(state, channel),
                                            view=PlayerView(interaction.guild.id), ephemeral=False)
            await interaction.delete_original_response()
        except Exception as exc:
            await interaction.followup.send(f"❌ {exc}", ephemeral=True)

class PlayerView(discord.ui.View):
    def __init__(self, guild_id):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        state = playback.get(guild_id, {})
        rec = discord.ui.Select(placeholder="🎙️ تغيير القارئ", row=0, options=[
            discord.SelectOption(label=v["ar_name"], value=k, emoji=v["emoji"],
                                 default=(k == state.get("reciter_id", "ar.alafasy")))
            for k, v in FEATURED_RECITERS.items()])
        rec.callback = self.change_reciter
        self.add_item(rec)
        for label, emoji, callback, style in [
            ("السابقة", "⏮️", self.previous, discord.ButtonStyle.secondary),
            ("إيقاف مؤقت", "⏸️", self.pause, discord.ButtonStyle.primary),
            ("التالية", "⏭️", self.next, discord.ButtonStyle.secondary),
            ("خروج", "⏹️", self.stop, discord.ButtonStyle.danger),
        ]:
            b = discord.ui.Button(label=label, emoji=emoji, style=style, row=1)
            b.callback = callback
            self.add_item(b)

    async def refresh(self, interaction):
        state = playback.get(self.guild_id)
        vc = interaction.guild.voice_client
        await interaction.response.edit_message(embed=build_player_embed(state, vc.channel if vc else None),
                                                view=PlayerView(self.guild_id))

    async def change_reciter(self, interaction):
        state = playback.get(self.guild_id)
        if not state:
            return await interaction.response.send_message("لا توجد تلاوة نشطة.", ephemeral=True)
        reciter = interaction.data["values"][0]
        await play_surah(interaction.guild, reciter, state["surah_no"], state.get("radio", False))
        await self.refresh(interaction)

    async def previous(self, interaction):
        state = playback.get(self.guild_id)
        if not state: return await interaction.response.send_message("لا توجد تلاوة.", ephemeral=True)
        no = 114 if state["surah_no"] <= 1 else state["surah_no"] - 1
        await play_surah(interaction.guild, state["reciter_id"], no, state.get("radio", False))
        await self.refresh(interaction)

    async def next(self, interaction):
        state = playback.get(self.guild_id)
        if not state: return await interaction.response.send_message("لا توجد تلاوة.", ephemeral=True)
        no = 1 if state["surah_no"] >= 114 else state["surah_no"] + 1
        await play_surah(interaction.guild, state["reciter_id"], no, state.get("radio", False))
        await self.refresh(interaction)

    async def pause(self, interaction):
        state = playback.get(self.guild_id)
        vc = interaction.guild.voice_client
        if vc and vc.is_playing():
            vc.pause(); state["paused"] = True
        elif vc and vc.is_paused():
            vc.resume(); state["paused"] = False
        await self.refresh(interaction)

    async def stop(self, interaction):
        await stop_playback(interaction.guild)
        await interaction.response.edit_message(content="⏹️ تم إيقاف التلاوة ومغادرة الروم.", embed=None, view=None)

# ---------- Setup panel ----------
class CityModal(discord.ui.Modal, title="اختيار المدينة"):
    city = discord.ui.TextInput(label="City (English)", default="Alexandria", max_length=60)

    def __init__(self, country: str, timezone: str):
        super().__init__()
        self.country_name = country
        self.timezone_name = timezone

    async def on_submit(self, interaction):
        city = self.city.value.strip()
        try:
            await prayer_data(city, self.country_name, self.timezone_name)
        except Exception as exc:
            return await interaction.response.send_message(
                f"لم أتمكن من التحقق من المدينة. اكتب اسمها بالإنجليزية. ({exc})", ephemeral=True)
        set_setting(interaction.guild.id, "location", {
            "city": city, "country": self.country_name, "timezone": self.timezone_name})
        await interaction.response.send_message(
            f"✅ تم حفظ الموقع: **{city}, {self.country_name}**\nالتوقيت: `{self.timezone_name}`", ephemeral=True)

class CountrySelect(discord.ui.Select):
    def __init__(self):
        options = [discord.SelectOption(label=country, description=arabic, value=country)
                   for country, (arabic, _tz) in COUNTRIES.items()]
        super().__init__(placeholder="🌍 اختر الدولة أولاً", options=options, row=3)

    async def callback(self, interaction):
        country = self.values[0]
        await interaction.response.send_modal(CityModal(country, COUNTRIES[country][1]))

class SetupView(discord.ui.View):
    def __init__(self, guild_id):
        super().__init__(timeout=300)
        self.guild_id = guild_id
        text_select = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.text],
                                               placeholder="اختر قناة الأذكار ومواقيت الصلاة", row=0)
        voice_select = discord.ui.ChannelSelect(channel_types=[discord.ChannelType.voice],
                                                placeholder="اختر روم القرآن الصوتي", row=1)
        text_select.callback = self.set_text_channel
        voice_select.callback = self.set_voice_channel
        self.add_item(text_select); self.add_item(voice_select)
        interval = discord.ui.Select(placeholder="⏱️ تكرار الأذكار التلقائي", row=2, options=[
            discord.SelectOption(label=f"كل {n} دقيقة", value=str(n), default=(n == 30))
            for n in range(10, 61, 5)])
        interval.callback = self.set_interval
        self.add_item(interval)
        self.add_item(CountrySelect())
        toggle = discord.ui.Button(label="إيقاف/تشغيل الأذكار التلقائية", emoji="🌿", row=4)
        toggle.callback = self.toggle_azkar
        self.add_item(toggle)

    async def set_text_channel(self, interaction):
        channel = interaction.data["values"][0]
        set_setting(self.guild_id, "text_channel_id", int(channel))
        await interaction.response.send_message(f"✅ قناة التنبيهات: <#{channel}>", ephemeral=True)

    async def set_voice_channel(self, interaction):
        channel = interaction.data["values"][0]
        set_setting(self.guild_id, "voice_channel_id", int(channel))
        await interaction.response.send_message(
            f"✅ روم القرآن الصوتي: <#{channel}>. سيستخدمه `/quran` و`/radio` تلقائياً.",
            ephemeral=True)

    async def set_interval(self, interaction):
        minutes = int(interaction.data["values"][0])
        set_setting(self.guild_id, "adhkar_interval", minutes)
        set_setting(self.guild_id, "adhkar_enabled", True)
        await interaction.response.send_message(
            f"✅ سيتم إرسال الأذكار تلقائياً كل **{minutes} دقيقة**.", ephemeral=True)

    async def toggle_azkar(self, interaction):
        enabled = not setting(self.guild_id, "adhkar_enabled", True)
        set_setting(self.guild_id, "adhkar_enabled", enabled)
        await interaction.response.send_message(
            "🌿 الأذكار التلقائية مفعّلة." if enabled else "⏸️ الأذكار التلقائية متوقفة.",
            ephemeral=True)

# ---------- Commands: /quran and /radio have no parameters, so Discord shows Send ----------
@bot.tree.command(name="quran", description="افتح لوحة اختيار السورة والقارئ")
async def quran_cmd(interaction: discord.Interaction):
    await interaction.response.send_message(embed=green_embed(
        "📖 NOOR QURAN • تشغيل القرآن",
        "اختر السورة والقارئ ثم اضغط **تشغيل السورة**. سيتصل البوت بروم القرآن المحدد في الإعدادات."),
        view=QuranStartView(), ephemeral=True)

@bot.tree.command(name="radio", description="افتح لوحة إذاعة القرآن المتواصلة")
async def radio_cmd(interaction: discord.Interaction):
    await interaction.response.send_message(embed=green_embed(
        "📻 NOOR QURAN RADIO",
        "اختر القارئ ثم اضغط **تشغيل الإذاعة**. تبدأ من سورة البقرة وتتابع تلقائياً."),
        view=RadioStartView(), ephemeral=True)

@bot.tree.command(name="setup", description="افتح لوحة إعداد قنوات القرآن والأذكار والصلاة")
@app_commands.checks.has_permissions(manage_guild=True)
async def setup_cmd(interaction: discord.Interaction):
    await interaction.response.send_message(embed=green_embed(
        "⚙️ إعداد NOOR QURAN",
        "حدد قناة التنبيهات وروم القرآن، واضبط تكرار الأذكار، ثم أدخل الدولة والمدينة."),
        view=SetupView(interaction.guild.id), ephemeral=True)

@bot.tree.command(name="ayah", description="عرض آية مع التفسير والترجمة وأحكام التجويد")
@app_commands.describe(surah="رقم السورة (1-114)", number="رقم الآية")
async def ayah_cmd(interaction: discord.Interaction,
                   surah: app_commands.Range[int, 1, 114],
                   number: app_commands.Range[int, 1, 286]):
    await interaction.response.defer(thinking=True)
    try:
        editions = await get_json(f"{ALQURAN_API}/ayah/{surah}:{number}/editions/quran-uthmani,en.sahih")
        tafsir = await get_json(f"{ALQURAN_API}/ayah/{surah}:{number}/ar.muyassar")
        if editions.get("code") != 200:
            return await interaction.followup.send("❌ رقم الآية غير صحيح لهذه السورة.", ephemeral=True)
        ar, en = editions["data"][0], editions["data"][1]
        rules = analyze_verse_tajweed(ar["text"])
        tajweed = "\n".join(f"• **{r['phrase']}**: {r['rule']}" for r in rules[:10]) or "لم تُكتشف قاعدة محددة آلياً."
        embed = green_embed(f"۞ {ar['surah']['name']} — الآية {number}",
            f"**📖 النص القرآني**\n{ar['text']}\n\n**🌐 الترجمة**\n{en['text']}\n\n"
            f"**📚 التفسير الميسّر**\n{tafsir.get('data', {}).get('text', 'غير متوفر')[:900]}\n\n"
            f"**🎙️ التجويد (تحليل آلي مساعد)**\n{tajweed[:900]}")
        await interaction.followup.send(embed=embed)
    except Exception as exc:
        log.exception("ayah command failed")
        await interaction.followup.send(f"❌ تعذر جلب الآية: {exc}", ephemeral=True)

@bot.tree.command(name="azkar", description="عرض نوع من الأذكار")
@app_commands.choices(category=[app_commands.Choice(name=k, value=k) for k in AZKAR])
async def azkar_cmd(interaction: discord.Interaction, category: app_commands.Choice[str]):
    body = "\n\n".join(f"**{i}.** {v}" for i, v in enumerate(AZKAR[category.value], 1))
    await interaction.response.send_message(embed=green_embed(f"🌿 {category.value}", body))

@bot.tree.command(name="prayer_times", description="عرض مواقيت الصلاة للموقع المحفوظ")
async def prayer_times_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        loc = setting(interaction.guild.id, "location", default_location())
        timings, _ = await prayer_data(loc["city"], loc["country"], loc["timezone"])
        body = "\n".join(f"**{ar}:** {timings[key].split()[0]}" for ar, key in PRAYER_LABELS)
        await interaction.followup.send(embed=green_embed(
            f"🕌 مواقيت الصلاة — {loc['city']}, {loc['country']}",
            body + f"\n\nالتوقيت: `{loc['timezone']}`"))
    except Exception as exc:
        await interaction.followup.send(f"تعذر جلب المواقيت: {exc}", ephemeral=True)

@bot.tree.command(name="next_prayer", description="معرفة الصلاة القادمة")
async def next_prayer_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        loc = setting(interaction.guild.id, "location", default_location())
        timings, now = await prayer_data(loc["city"], loc["country"], loc["timezone"])
        upcoming = []
        for ar, key in PRAYER_LABELS:
            if key == "Sunrise": continue
            hh, mm = map(int, timings[key].split()[0].split(":")[:2])
            target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target > now: upcoming.append((target, ar))
        if upcoming:
            target, ar = min(upcoming)
            minutes = int((target - now).total_seconds() // 60)
            message = f"الصلاة القادمة: **{ar}** بعد {minutes // 60} ساعة و{minutes % 60} دقيقة."
        else:
            message = "الصلاة القادمة هي الفجر غداً."
        await interaction.followup.send(message)
    except Exception as exc:
        await interaction.followup.send(f"تعذر حساب الصلاة القادمة: {exc}", ephemeral=True)

@bot.tree.command(name="daily_azkar", description="إرسال أذكار الصباح أو المساء الآن")
@app_commands.choices(category=[app_commands.Choice(name=k, value=k) for k in AZKAR])
@app_commands.checks.has_permissions(manage_guild=True)
async def daily_azkar_cmd(interaction: discord.Interaction, category: app_commands.Choice[str]):
    channel_id = setting(interaction.guild.id, "text_channel_id")
    channel = interaction.guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        return await interaction.response.send_message("حدد قناة التنبيهات من /setup أولاً.", ephemeral=True)
    body = "\n\n".join(AZKAR[category.value])
    await channel.send(embed=green_embed(f"🌿 {category.value}", body))
    await interaction.response.send_message(f"تم الإرسال إلى {channel.mention}.", ephemeral=True)

@bot.tree.command(name="reciters", description="تصفح القراء الإضافيين من MP3Quran")
async def reciters_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        entries = [(r.get("name", "قارئ"), str(r.get("id"))) for r in await get_extra_reciters()
                   if r.get("id") is not None]
        pages = [entries[i:i+25] for i in range(0, len(entries), 25)]
        if not pages:
            return await interaction.followup.send("لم يتم العثور على قراء إضافيين.", ephemeral=True)
        opts = [discord.SelectOption(label=name[:100], value=value[:100]) for name, value in pages[0]]
        select = discord.ui.Select(placeholder="اختر قارئاً إضافياً", options=opts)
        async def picked(i):
            reciter = select.values[0]
            await i.response.send_message(
                f"تم اختيار القارئ رقم `{reciter}`. استخدم لوحة /quran أو /radio لاختيار أحد القراء المميزين.",
                ephemeral=True)
        select.callback = picked
        view = discord.ui.View(timeout=180); view.add_item(select)
        await interaction.followup.send(f"دليل MP3Quran — {len(entries)} قارئاً.", view=view, ephemeral=True)
    except Exception as exc:
        await interaction.followup.send(f"تعذر تحميل القراء: {exc}", ephemeral=True)

@bot.tree.command(name="pause", description="إيقاف التلاوة مؤقتاً أو استكمالها")
async def pause_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    state = playback.get(interaction.guild.id)
    if vc and vc.is_playing():
        vc.pause(); state["paused"] = True; msg = "⏸️ تم الإيقاف المؤقت."
    elif vc and vc.is_paused():
        vc.resume(); state["paused"] = False; msg = "▶️ تم الاستكمال."
    else: msg = "لا توجد تلاوة تعمل الآن."
    await interaction.response.send_message(msg, ephemeral=True)

@bot.tree.command(name="resume", description="استكمال التلاوة المتوقفة مؤقتاً")
async def resume_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    state = playback.get(interaction.guild.id)
    if vc and vc.is_paused():
        vc.resume()
        if state: state["paused"] = False
        message = "▶️ تم استكمال التلاوة."
    else:
        message = "لا توجد تلاوة متوقفة مؤقتاً."
    await interaction.response.send_message(message, ephemeral=True)

class CountrySetupOnlyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(CountrySelect())

@bot.tree.command(name="set_prayer_location", description="تحديد الدولة والمدينة لمواقيت الصلاة")
@app_commands.checks.has_permissions(manage_guild=True)
async def set_prayer_location_cmd(interaction: discord.Interaction):
    await interaction.response.send_message("اختر الدولة من القائمة، ثم اكتب المدينة بالإنجليزية.",
                                            view=CountrySetupOnlyView(), ephemeral=True)

@bot.tree.command(name="set_adhkar_schedule", description="اختيار فترة إرسال الأذكار تلقائياً")
@app_commands.checks.has_permissions(manage_guild=True)
async def set_adhkar_schedule_cmd(interaction: discord.Interaction):
    select = discord.ui.Select(placeholder="اختر الفترة من 10 إلى 60 دقيقة", options=[
        discord.SelectOption(label=f"كل {n} دقيقة", value=str(n)) for n in range(10, 61, 5)])
    async def chosen(i):
        minutes = int(select.values[0])
        set_setting(i.guild.id, "adhkar_interval", minutes)
        set_setting(i.guild.id, "adhkar_enabled", True)
        await i.response.send_message(f"🌿 تم ضبط إرسال الأذكار كل {minutes} دقيقة.", ephemeral=True)
    select.callback = chosen
    view = discord.ui.View(timeout=180); view.add_item(select)
    await interaction.response.send_message("اختر فترة الأذكار التلقائية:", view=view, ephemeral=True)

@bot.tree.command(name="say", description="إرسال رسالة مخصصة في قناة نصية")
@app_commands.describe(message="الرسالة المراد إرسالها", channel="القناة المستهدفة (اختياري)")
@app_commands.checks.has_permissions(manage_messages=True)
async def say_cmd(interaction: discord.Interaction, message: str,
                  channel: Optional[discord.TextChannel] = None):
    target = channel or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
    if not isinstance(target, discord.TextChannel):
        return await interaction.response.send_message("اختر قناة نصية صالحة.", ephemeral=True)
    try:
        await target.send(message)
        await interaction.response.send_message(f"✅ تم الإرسال إلى {target.mention}.", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ لا أملك صلاحية الإرسال هناك.", ephemeral=True)

@bot.tree.command(name="skip", description="تخطي السورة الحالية")
async def skip_cmd(interaction: discord.Interaction):
    state = playback.get(interaction.guild.id)
    if not state: return await interaction.response.send_message("لا توجد تلاوة.", ephemeral=True)
    state["skipping"] = False
    no = 1 if state["surah_no"] >= 114 else state["surah_no"] + 1
    await play_surah(interaction.guild, state["reciter_id"], no, state.get("radio", False))
    await interaction.response.send_message(f"⏭️ انتقلنا إلى سورة {get_surah_info(no)['ar']}.", ephemeral=True)

@bot.tree.command(name="stop", description="إيقاف التلاوة ومغادرة الروم")
async def stop_cmd(interaction: discord.Interaction):
    if interaction.guild.voice_client: await stop_playback(interaction.guild)
    await interaction.response.send_message("⏹️ تم إيقاف التلاوة.", ephemeral=True)

@bot.tree.command(name="nowplaying", description="عرض التلاوة الحالية")
async def nowplaying_cmd(interaction: discord.Interaction):
    state = playback.get(interaction.guild.id)
    if not state: return await interaction.response.send_message("لا توجد تلاوة نشطة.", ephemeral=True)
    vc = interaction.guild.voice_client
    await interaction.response.send_message(embed=build_player_embed(state, vc.channel if vc else None),
                                            view=PlayerView(interaction.guild.id), ephemeral=True)

@bot.tree.command(name="settings", description="عرض إعدادات NOOR QURAN")
@app_commands.checks.has_permissions(manage_guild=True)
async def settings_cmd(interaction: discord.Interaction):
    loc = setting(interaction.guild.id, "location", default_location())
    text_id = setting(interaction.guild.id, "text_channel_id")
    voice_id = setting(interaction.guild.id, "voice_channel_id")
    interval = setting(interaction.guild.id, "adhkar_interval", 30)
    enabled = setting(interaction.guild.id, "adhkar_enabled", True)
    body = (f"**قناة التنبيهات:** {f'<#{text_id}>' if text_id else 'غير محددة'}\n"
            f"**روم القرآن:** {f'<#{voice_id}>' if voice_id else 'غير محدد'}\n"
            f"**الموقع:** {loc['city']}, {loc['country']} (`{loc['timezone']}`)\n"
            f"**الأذكار:** {'مفعّلة' if enabled else 'متوقفة'} كل {interval} دقيقة")
    await interaction.response.send_message(embed=green_embed("⚙️ إعدادات نور القرآن", body), ephemeral=True)

@bot.tree.command(name="status", description="عرض حالة البوت")
async def status_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    body = (f"🟢 متصل\n**Ping:** {round(bot.latency * 1000)} ms\n"
            f"**الروم:** {vc.channel.mention if vc and vc.is_connected() else 'غير متصل'}\n"
            f"**التلاوة:** {'نشطة' if interaction.guild.id in playback else 'لا توجد'}")
    await interaction.response.send_message(embed=green_embed("حالة نور القرآن", body), ephemeral=True)

@bot.tree.command(name="help", description="عرض دليل أوامر NOOR QURAN")
async def help_cmd(interaction: discord.Interaction):
    body = ("**القرآن والصوت**\n`/quran` اختيار السورة والقارئ\n`/radio` إذاعة متواصلة\n"
            "`/reciters` دليل القراء\n`/pause` `/resume` `/skip` `/stop` `/nowplaying`\n\n"
            "**الأذكار والصلاة**\n`/azkar` `/daily_azkar` `/prayer_times` `/next_prayer`\n\n"
            "**الإدارة**\n`/setup` `/set_prayer_location` `/set_adhkar_schedule` `/say` `/settings` `/status`")
    await interaction.response.send_message(embed=green_embed("📚 دليل نور القرآن", body), ephemeral=True)

# ---------- Automatic Azkar and prayer notifications ----------
async def post_scheduled(guild, event_key, title, body):
    if already_sent(guild.id, event_key): return
    channel_id = setting(guild.id, "text_channel_id")
    channel = guild.get_channel(channel_id) if channel_id else None
    if isinstance(channel, discord.TextChannel):
        try:
            await channel.send(embed=green_embed(title, body))
            mark_sent(guild.id, event_key)
        except discord.Forbidden:
            log.warning("Missing send permission in guild %s", guild.id)

@tasks.loop(minutes=1)
async def scheduler():
    for guild in bot.guilds:
        try:
            loc = setting(guild.id, "location", default_location())
            now = datetime.now(ZoneInfo(loc["timezone"]))
            day = now.strftime("%Y-%m-%d")
            channel_id = setting(guild.id, "text_channel_id")
            channel = guild.get_channel(channel_id) if channel_id else None

            # Send a complete morning/evening set at the configured 10–60 minute interval.
            if isinstance(channel, discord.TextChannel) and setting(guild.id, "adhkar_enabled", True):
                interval = max(10, min(60, int(setting(guild.id, "adhkar_interval", 30))))
                last_iso = setting(guild.id, "last_adhkar_sent")
                last = datetime.fromisoformat(last_iso) if last_iso else None
                if last is None or (now - last).total_seconds() >= interval * 60:
                    category = "أذكار الصباح" if 5 <= now.hour < 17 else "أذكار المساء"
                    body = "\n\n".join(f"**{i}.** {v}" for i, v in enumerate(AZKAR[category], 1))
                    await channel.send(embed=green_embed(f"🌿 {category}", body))
                    set_setting(guild.id, "last_adhkar_sent", now.isoformat())

            # Prayer notifications are sent once per prayer per local date.
            if isinstance(channel, discord.TextChannel):
                timings, _ = await prayer_data(loc["city"], loc["country"], loc["timezone"])
                hm = now.strftime("%H:%M")
                for ar, key in PRAYER_LABELS:
                    if key == "Sunrise": continue
                    prayer_hm = timings[key].split()[0][:5]
                    if hm == prayer_hm:
                        await post_scheduled(guild, f"prayer-{key}-{day}", "🕌 حان وقت الصلاة",
                                             f"حان الآن وقت صلاة **{ar}** في **{loc['city']}، {loc['country']}**.")
        except Exception:
            log.exception("Scheduler error in guild %s", guild.id)

@scheduler.before_loop
async def before_scheduler():
    await bot.wait_until_ready()

@bot.event
async def on_ready():
    global http
    if http is None or http.closed:
        http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25),
                                     headers={"User-Agent": "NOOR-QURAN-DISCORD/3.0"})
    try:
        if GUILD_ID.isdigit():
            guild = discord.Object(id=int(GUILD_ID))
            bot.tree.copy_global_to(guild=guild)
            await bot.tree.sync(guild=guild)
        else:
            await bot.tree.sync()
        log.info("Bot ready as %s; slash commands synced.", bot.user)
    except Exception:
        log.exception("Command sync failed")
    if not scheduler.is_running():
        scheduler.start()

@bot.tree.error
async def command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    original = getattr(error, "original", error)
    log.error("Application command error: %r", original, exc_info=original)
    message = "حدث خطأ غير متوقع. راجع سجل الاستضافة."
    if isinstance(error, app_commands.MissingPermissions):
        message = "هذا الأمر يحتاج صلاحية إدارة السيرفر."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)

async def main():
    global http
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing. Add it to host Secrets/Environment Variables.")
    db_init()
    async with bot:
        http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25),
                                     headers={"User-Agent": "NOOR-QURAN-DISCORD/3.0"})
        try:
            await bot.start(TOKEN)
        finally:
            if http and not http.closed:
                await http.close()
            if DB:
                DB.close()

if __name__ == "__main__":
    asyncio.run(main())
