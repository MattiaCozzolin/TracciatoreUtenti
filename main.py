import discord
from discord.ext import commands
import psycopg2
import datetime
import csv
import os

# ---- CONFIG ----
TOKEN = os.getenv("TOKEN")  # Token del bot su variabile d'ambiente
DATABASE_URL = os.getenv("DATABASE_URL")  # URL Postgres (Railway/Supabase)

# ---- DATABASE ----
conn = psycopg2.connect(DATABASE_URL)
cursor = conn.cursor()

# Creazione tabelle con colonna username
cursor.execute("""
CREATE TABLE IF NOT EXISTS messages (
    user_id BIGINT,
    username TEXT,
    timestamp TIMESTAMPTZ
)
""")
cursor.execute("""
CREATE TABLE IF NOT EXISTS voice_activity (
    user_id BIGINT,
    username TEXT,
    join_time TIMESTAMPTZ,
    leave_time TIMESTAMPTZ,
    duration BIGINT
)
""")
conn.commit()

# ---- BOT ----
intents = discord.Intents.default()
intents.messages = True
intents.message_content = True
intents.voice_states = True
intents.guilds = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

voice_sessions = {}  # per tracciare utenti in voice

@bot.event
async def on_ready():
    print(f"✅ Bot connesso come TracciatoreUtenti ({bot.user})")

# ---- TRACK MESSAGGI ----
@bot.event
async def on_message(message):
    if message.author.bot:
        return
    cursor.execute(
        "INSERT INTO messages (user_id, username, timestamp) VALUES (%s, %s, %s)",
        (message.author.id, str(message.author), datetime.datetime.utcnow())
    )
    conn.commit()
    await bot.process_commands(message)

# ---- TRACK VOICE ----
@bot.event
async def on_voice_state_update(member, before, after):
    now = datetime.datetime.utcnow()
    username = str(member)  # Nome#1234

    # entra in voice
    if before.channel is None and after.channel is not None:
        voice_sessions[member.id] = (now, username)

    # esce da voice
    elif before.channel is not None and after.channel is None:
        session = voice_sessions.pop(member.id, None)
        if session:
            join_time, username = session
            duration = int((now - join_time).total_seconds())
            cursor.execute(
                "INSERT INTO voice_activity (user_id, username, join_time, leave_time, duration) VALUES (%s, %s, %s, %s, %s)",
                (member.id, username, join_time, now, duration)
            )
            conn.commit()

# ---- UTILS ----
def get_date_range(year: int, month: int):
    start = datetime.datetime(year, month, 1)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1)
    else:
        end = datetime.datetime(year, month + 1, 1)
    return start, end

def filter_members_by_role(ctx, user_ids, role):
    if role is None:
        return user_ids
    return [uid for uid in user_ids if ctx.guild.get_member(uid) and role in ctx.guild.get_member(uid).roles]

# ---- COMANDI OTTIMIZZATI ----
@bot.command()
async def stats(ctx, year: int = None, month: int = None, role: discord.Role = None):
    if year and month:
        start, end = get_date_range(year, month)
    else:
        start = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        end = datetime.datetime.utcnow()

    # Query aggregate per tutti gli utenti
    cursor.execute("""
        SELECT user_id, username, COUNT(*) AS msg_count
        FROM messages
        WHERE timestamp BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

    cursor.execute("""
        SELECT user_id, username, SUM(duration) AS total_time
        FROM voice_activity
        WHERE join_time BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    voice_data = {row[0]: (row[1], row[2] or 0) for row in cursor.fetchall()}

    # Unisci tutti gli user_id
    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    msg_texts = []
    for uid in all_users:
        username = messages_data.get(uid, voice_data.get(uid, ("?", 0)))[0]
        msg_count = messages_data.get(uid, ("?", 0))[1] if uid in messages_data else 0
        voice_time = voice_data.get(uid, ("?", 0))[1] if uid in voice_data else 0
        hours = voice_time // 3600
        minutes = (voice_time % 3600) // 60
        msg_texts.append(f"📊 {username}\n📝 Messaggi: {msg_count}\n🎙️ Tempo Voce: {hours}h {minutes}m\n")

    await ctx.send("\n".join(msg_texts) if msg_texts else "Nessun dato per il periodo/ruolo selezionato.")


@bot.command()
async def leaderboard(ctx, year: int = None, month: int = None, role: discord.Role = None):
    if year and month:
        start, end = get_date_range(year, month)
    else:
        start = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        end = datetime.datetime.utcnow()

    # Query aggregate
    cursor.execute("""
        SELECT user_id, username, COUNT(*) AS msg_count
        FROM messages
        WHERE timestamp BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

    cursor.execute("""
        SELECT user_id, username, SUM(duration) AS total_time
        FROM voice_activity
        WHERE join_time BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    voice_data = {row[0]: (row[1], row[2] or 0) for row in cursor.fetchall()}

    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    messages_sorted = sorted(
        [(uid, messages_data.get(uid, ("?", 0))[1]) for uid in all_users],
        key=lambda x: x[1], reverse=True
    )[:5]

    voices_sorted = sorted(
        [(uid, voice_data.get(uid, ("?", 0))[1]) for uid in all_users],
        key=lambda x: x[1], reverse=True
    )[:5]

    msg_text = "\n".join([f"{messages_data.get(uid, voice_data.get(uid, ('?',0)))[0]} - {count} messaggi"
                          for uid, count in messages_sorted]) or "Nessuno"
    voice_text = "\n".join([f"{voice_data.get(uid, messages_data.get(uid, ('?',0)))[0]} - {time//3600}h {(time%3600)//60}m"
                            for uid, time in voices_sorted]) or "Nessuno"

    await ctx.send(f"🏆 **Classifica**\nPeriodo: {start.date()} → {end.date()}\n\n"
                   f"📝 **Messaggi**:\n{msg_text}\n\n"
                   f"🎙️ **Tempo in Voce**:\n{voice_text}")


@bot.command()
async def export(ctx, year: int = None, month: int = None, role: discord.Role = None):
    if year and month:
        start, end = get_date_range(year, month)
    else:
        start = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        end = datetime.datetime.utcnow()

    # Query aggregate
    cursor.execute("""
        SELECT user_id, username, COUNT(*) AS msg_count
        FROM messages
        WHERE timestamp BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

    cursor.execute("""
        SELECT user_id, username, SUM(duration) AS total_time
        FROM voice_activity
        WHERE join_time BETWEEN %s AND %s
        GROUP BY user_id, username
    """, (start, end))
    voice_data = {row[0]: (row[1], row[2] or 0) for row in cursor.fetchall()}

    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    filename = f"export_{start.date()}_{end.date()}.csv"
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["User ID", "Username", "Messaggi", "Tempo Voce (secondi)"])
        for uid in all_users:
            username = messages_data.get(uid, voice_data.get(uid, ("?",0)))[0]
            msg_count = messages_data.get(uid, ("?",0))[1] if uid in messages_data else 0
            voice_time = voice_data.get(uid, ("?",0))[1] if uid in voice_data else 0
            writer.writerow([uid, username, msg_count, voice_time])

    await ctx.send(file=discord.File(filename))


bot.run(TOKEN)
