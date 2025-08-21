import discord
from discord.ext import commands
import psycopg2
import datetime
import csv
import os

# ---- CONFIG ----
TOKEN = os.getenv("MTQwODE0NDAxNTk4NzE4MzY2Ng.G_WaTr.xHcva37FVmmb1RVP_VElDUosLCwAruH5oTT_84")  # Token del bot su variabile d'ambiente
DATABASE_URL = os.getenv("postgresql://postgres:SHZGAldzHxGvZciCYhdUVONimASZwobS@postgres.railway.internal:5432/railway")  # URL Postgres (Railway/Supabase)

# ---- DATABASE ----
conn = psycopg2.connect(DATABASE_URL)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS messages (
    user_id BIGINT,
    timestamp TIMESTAMPTZ
)
""")
cursor.execute("""
CREATE TABLE IF NOT EXISTS voice_activity (
    user_id BIGINT,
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
    cursor.execute("INSERT INTO messages (user_id, timestamp) VALUES (%s, %s)",
                   (message.author.id, datetime.datetime.utcnow()))
    conn.commit()
    await bot.process_commands(message)

# ---- TRACK VOICE ----
@bot.event
async def on_voice_state_update(member, before, after):
    now = datetime.datetime.utcnow()
    # entra in voice
    if before.channel is None and after.channel is not None:
        voice_sessions[member.id] = now
    # esce da voice
    elif before.channel is not None and after.channel is None:
        join_time = voice_sessions.pop(member.id, None)
        if join_time:
            duration = int((now - join_time).total_seconds())
            cursor.execute("INSERT INTO voice_activity (user_id, join_time, leave_time, duration) VALUES (%s, %s, %s, %s)",
                           (member.id, join_time, now, duration))
            conn.commit()

# ---- UTILS ----
def get_date_range(year: int, month: int):
    start = datetime.datetime(year, month, 1)
    if month == 12:
        end = datetime.datetime(year + 1, 1, 1)
    else:
        end = datetime.datetime(year, month + 1, 1)
    return start, end

def format_member(ctx, user_id):
    member = ctx.guild.get_member(user_id)
    if member:
        return f"{member.display_name} ({member.name}#{member.discriminator})"
    return f"<Utente sconosciuto {user_id}>"

def filter_members_by_role(ctx, user_ids, role):
    if role is None:
        return user_ids
    return [uid for uid in user_ids if ctx.guild.get_member(uid) and role in ctx.guild.get_member(uid).roles]

# ---- COMANDI ----
@bot.command()
async def stats(ctx, year: int = None, month: int = None, member: discord.Member = None, role: discord.Role = None):
    if member is None and role is None:
        member = ctx.author

    if year and month:
        start, end = get_date_range(year, month)
    else:
        start = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        end = datetime.datetime.utcnow()

    if member:
        user_ids = [member.id]
    else:
        # tutti gli utenti del ruolo
        cursor.execute("SELECT DISTINCT user_id FROM messages WHERE timestamp BETWEEN %s AND %s", (start, end))
        msg_users = [r[0] for r in cursor.fetchall()]
        cursor.execute("SELECT DISTINCT user_id FROM voice_activity WHERE join_time BETWEEN %s AND %s", (start, end))
        voice_users = [r[0] for r in cursor.fetchall()]
        user_ids = filter_members_by_role(ctx, list(set(msg_users + voice_users)), role)

    msg_texts = []
    for uid in user_ids:
        cursor.execute("SELECT COUNT(*) FROM messages WHERE user_id = %s AND timestamp BETWEEN %s AND %s",
                       (uid, start, end))
        messages_count = cursor.fetchone()[0]

        cursor.execute("SELECT SUM(duration) FROM voice_activity WHERE user_id = %s AND join_time BETWEEN %s AND %s",
                       (uid, start, end))
        voice_time = cursor.fetchone()[0] or 0

        hours = voice_time // 3600
        minutes = (voice_time % 3600) // 60
        msg_texts.append(f"📊 {format_member(ctx, uid)}\n📝 Messaggi: {messages_count}\n🎙️ Tempo Voce: {hours}h {minutes}m\n")

    await ctx.send("\n".join(msg_texts) if msg_texts else "Nessun dato per il periodo/ruolo selezionato.")

@bot.command()
async def leaderboard(ctx, year: int = None, month: int = None, role: discord.Role = None):
    if year and month:
        start, end = get_date_range(year, month)
    else:
        start = datetime.datetime.utcnow() - datetime.timedelta(days=30)
        end = datetime.datetime.utcnow()

    cursor.execute("""
        SELECT user_id, COUNT(*) as msg_count
        FROM messages
        WHERE timestamp BETWEEN %s AND %s
        GROUP BY user_id
    """, (start, end))
    messages_dict = dict(cursor.fetchall())

    cursor.execute("""
        SELECT user_id, SUM(duration) as total_time
        FROM voice_activity
        WHERE join_time BETWEEN %s AND %s
        GROUP BY user_id
    """, (start, end))
    voices_dict = dict(cursor.fetchall())

    # filtro per ruolo
    user_ids = filter_members_by_role(ctx, list(set(list(messages_dict.keys()) + list(voices_dict.keys()))), role)
    messages_sorted = sorted([(uid, messages_dict.get(uid, 0)) for uid in user_ids], key=lambda x: x[1], reverse=True)[:5]
    voices_sorted = sorted([(uid, voices_dict.get(uid, 0)) for uid in user_ids], key=lambda x: x[1], reverse=True)[:5]

    msg_text = "\n".join([f"{i+1}. {format_member(ctx, uid)} - {count} messaggi" for i, (uid, count) in enumerate(messages_sorted)]) or "Nessuno"
    voice_text = "\n".join([f"{i+1}. {format_member(ctx, uid)} - {time//3600}h {(time%3600)//60}m" for i, (uid, time) in enumerate(voices_sorted)]) or "Nessuno"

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

    cursor.execute("SELECT user_id, COUNT(*) FROM messages WHERE timestamp BETWEEN %s AND %s GROUP BY user_id", (start, end))
    messages = dict(cursor.fetchall())

    cursor.execute("SELECT user_id, SUM(duration) FROM voice_activity WHERE join_time BETWEEN %s AND %s GROUP BY user_id", (start, end))
    voices = dict(cursor.fetchall())

    user_ids = filter_members_by_role(ctx, list(set(messages.keys()).union(voices.keys())), role)

    filename = f"export_{start.date()}_{end.date()}.csv"
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["User ID", "Nickname", "Username", "Messaggi", "Tempo Voce (secondi)"])
        for uid in user_ids:
            member = ctx.guild.get_member(uid)
            nickname = member.display_name if member else "?"
            username = f"{member.name}#{member.discriminator}" if member else "?"
            msg_count = messages.get(uid, 0)
            voice_time = voices.get(uid, 0) or 0
            writer.writerow([uid, nickname, username, msg_count, voice_time])

    await ctx.send(file=discord.File(filename))

bot.run(TOKEN)
