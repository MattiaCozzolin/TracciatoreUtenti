import discord
from discord.ext import commands
import psycopg2
import datetime
import csv
import os

# ---- CONFIG ----
TOKEN = os.getenv("TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")

# ---- DATABASE ----
conn = psycopg2.connect(DATABASE_URL)
cursor = conn.cursor()

# Creazione tabelle se non esistono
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

# Aggiungi colonna username se non esiste
cursor.execute("""
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='messages' AND column_name='username') THEN
        ALTER TABLE messages ADD COLUMN username TEXT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='voice_activity' AND column_name='username') THEN
        ALTER TABLE voice_activity ADD COLUMN username TEXT;
    END IF;
END
$$;
""")
conn.commit()

# Popola username mancanti con "Unknown"
cursor.execute("UPDATE messages SET username = 'Unknown' WHERE username IS NULL")
cursor.execute("UPDATE voice_activity SET username = 'Unknown' WHERE username IS NULL")
conn.commit()

# ---- BOT ----
intents = discord.Intents.default()
intents.messages = True
intents.message_content = True
intents.voice_states = True
intents.guilds = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
voice_sessions = {}

@bot.event
async def on_ready():
    print(f"✅ Bot connesso come {bot.user}")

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
    username = str(member)

    if before.channel is None and after.channel is not None:
        voice_sessions[member.id] = (now, username)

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
    end = datetime.datetime(year + 1, 1, 1) if month == 12 else datetime.datetime(year, month + 1, 1)
    return start, end

def filter_members_by_role(ctx, user_ids, role):
    if role is None:
        return user_ids
    return [uid for uid in user_ids if ctx.guild.get_member(uid) and role in ctx.guild.get_member(uid).roles]

def aggregate_data(start, end):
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

    return messages_data, voice_data

# ---- COMANDI ESISTENTI ----
@bot.command()
@commands.has_permissions(administrator=True)
async def stats(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.datetime.utcnow() - datetime.timedelta(days=30), datetime.datetime.utcnow())
    messages_data, voice_data = aggregate_data(start, end)

    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    msg_texts = []
    for uid in all_users:
        username = messages_data.get(uid, voice_data.get(uid, ("Unknown", 0)))[0]
        msg_count = messages_data.get(uid, ("Unknown", 0))[1] if uid in messages_data else 0
        voice_time = voice_data.get(uid, ("Unknown", 0))[1] if uid in voice_data else 0
        hours = voice_time // 3600
        minutes = (voice_time % 3600) // 60
        seconds = voice_time % 60
        msg_texts.append(f"📊 {username}\n📝 Messaggi: {msg_count}\n🎙️ Tempo Voce: {hours}h {minutes}m {seconds}s\n")

    await ctx.send("\n".join(msg_texts) if msg_texts else "Nessun dato per il periodo/ruolo selezionato.")

@bot.command()
@commands.has_permissions(administrator=True)
async def leaderboard(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.datetime.utcnow() - datetime.timedelta(days=30), datetime.datetime.utcnow())
    messages_data, voice_data = aggregate_data(start, end)

    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    messages_sorted = sorted([(uid, messages_data.get(uid, ("Unknown", 0))[1]) for uid in all_users], key=lambda x: x[1], reverse=True)[:5]
    voices_sorted = sorted([(uid, voice_data.get(uid, ("Unknown", 0))[1]) for uid in all_users], key=lambda x: x[1], reverse=True)[:5]

    msg_text = "\n".join([f"{messages_data.get(uid, voice_data.get(uid, ('Unknown',0)))[0]} - {count} messaggi" for uid, count in messages_sorted]) or "Nessuno"
    voice_text = "\n".join([f"{voice_data.get(uid, messages_data.get(uid, ('Unknown',0)))[0]} - {time//3600}h {(time%3600)//60}m {time%60}s" for uid, time in voices_sorted]) or "Nessuno"

    await ctx.send(f"🏆 **Classifica**\nPeriodo: {start.date()} → {end.date()}\n\n📝 **Messaggi**:\n{msg_text}\n\n🎙️ **Tempo in Voce**:\n{voice_text}")

@bot.command()
@commands.has_permissions(administrator=True)
async def export(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.datetime.utcnow() - datetime.timedelta(days=30), datetime.datetime.utcnow())
    messages_data, voice_data = aggregate_data(start, end)

    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    filename = f"export_{start.date()}_{end.date()}.csv"
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["User ID", "Username", "Messaggi", "Tempo Voce (secondi)"])
        for uid in all_users:
            username = messages_data.get(uid, voice_data.get(uid, ("Unknown",0)))[0]
            msg_count = messages_data.get(uid, ("Unknown",0))[1] if uid in messages_data else 0
            voice_time = voice_data.get(uid, ("Unknown",0))[1] if uid in voice_data else 0
            writer.writerow([uid, username, msg_count, voice_time])

    await ctx.send(file=discord.File(filename))

# ---- NUOVI COMANDI ----
@bot.command()
@commands.has_permissions(administrator=True)
async def voicetime(ctx, username: str, year: int, month: int):
    start, end = get_date_range(year, month)
    cursor.execute("""
        SELECT SUM(duration)
        FROM voice_activity
        WHERE username = %s
          AND join_time >= %s
          AND join_time < %s
    """, (username, start, end))
    result = cursor.fetchone()[0]
    total_seconds = result or 0
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    await ctx.send(f"🎙️ L'utente **{username}** ha trascorso **{hours}h {minutes}m {seconds}s** in voce nel {month}/{year}.")

@bot.command()
@commands.has_permissions(administrator=True)
async def msgcount(ctx, username: str, year: int, month: int):
    start, end = get_date_range(year, month)
    cursor.execute("""
        SELECT COUNT(*)
        FROM messages
        WHERE username = %s
          AND timestamp >= %s
          AND timestamp < %s
    """, (username, start, end))
    result = cursor.fetchone()[0] or 0
    await ctx.send(f"📝 L'utente **{username}** ha inviato **{result} messaggi** nel {month}/{year}.")

@bot.command()
@commands.has_permissions(administrator=True)
async def rolestats(ctx, role: discord.Role, year: int, month: int):
    start, end = get_date_range(year, month)

    # Prendi tutti gli user_id dei membri con il ruolo
    user_ids = [member.id for member in role.members]

    if not user_ids:
        await ctx.send(f"Nessun membro trovato per il ruolo {role.name}.")
        return

    # Messaggi
    cursor.execute("""
        SELECT user_id, username, COUNT(*) AS msg_count
        FROM messages
        WHERE user_id = ANY(%s)
          AND timestamp >= %s
          AND timestamp < %s
        GROUP BY user_id, username
    """, (user_ids, start, end))
    messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

    # Tempo voce
    cursor.execute("""
        SELECT user_id, username, SUM(duration) AS total_time
        FROM voice_activity
        WHERE user_id = ANY(%s)
          AND join_time >= %s
          AND join_time < %s
        GROUP BY user_id, username
    """, (user_ids, start, end))
    voice_data = {row[0]: (row[1], row[2] or 0) for row in cursor.fetchall()}

    msg_texts = []
    for uid in user_ids:
        username = messages_data.get(uid, voice_data.get(uid, ("Unknown",0)))[0]
        msg_count = messages_data.get(uid, ("Unknown",0))[1] if uid in messages_data else 0
        voice_time = voice_data.get(uid, ("Unknown",0))[1] if uid in voice_data else 0
        hours = voice_time // 3600
        minutes = (voice_time % 3600) // 60
        seconds = voice_time % 60
        msg_texts.append(f"📊 {username}\n📝 Messaggi: {msg_count}\n🎙️ Tempo Voce: {hours}h {minutes}m {seconds}s\n")

    await ctx.send(f"📋 Statistiche per il ruolo **{role.name}** ({year}/{month}):\n\n" + "\n".join(msg_texts))

# ---- ERROR HANDLER ----
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ Non hai i permessi per usare questo comando.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("⚠️ Uso errato del comando. Controlla i parametri richiesti.")
    elif isinstance(error, commands.CommandNotFound):
        return  # ignora comandi inesistenti
    else:
        await ctx.send(f"⚠️ Errore: {str(error)}")

bot.run(TOKEN)
