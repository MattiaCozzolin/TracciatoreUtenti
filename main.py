import discord
from discord.ext import commands
import psycopg2
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import csv
import os

# ---- CONFIG ----
TOKEN = os.getenv("TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")

ITALY_TZ = ZoneInfo("Europe/Rome")
TRACKED_ROLES = ["amministratore", "C$Esp", "Talent"]

# ---- DATABASE ----
conn = psycopg2.connect(DATABASE_URL)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS messages (
    user_id BIGINT,
    timestamp TIMESTAMP,
    username TEXT
)
""")
cursor.execute("""
CREATE TABLE IF NOT EXISTS voice_activity (
    user_id BIGINT,
    join_time TIMESTAMP,
    leave_time TIMESTAMP,
    duration BIGINT,
    username TEXT
)
""")
conn.commit()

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

# ---- UTILITIES ----
def format_date(dt: datetime):
    return dt.strftime("%d/%m/%Y")

def get_date_range(year: int, month: int):
    start = datetime(year, month, 1)
    end = datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)
    return start, end

def is_tracked(member):
    return any(role.name in TRACKED_ROLES for role in member.roles)

def get_tracked_user_ids(guild: discord.Guild):
    return [member.id for member in guild.members if is_tracked(member)]

def filter_members_by_role(ctx, user_ids, role):
    if role is None:
        return [uid for uid in user_ids if ctx.guild.get_member(uid) and is_tracked(ctx.guild.get_member(uid))]
    return [uid for uid in user_ids if ctx.guild.get_member(uid) and role in ctx.guild.get_member(uid).roles and is_tracked(ctx.guild.get_member(uid))]

def aggregate_data(start, end, guild: discord.Guild = None):
    user_ids = get_tracked_user_ids(guild) if guild else None

    if user_ids:
        cursor.execute("""
            SELECT user_id, username, COUNT(*) AS msg_count
            FROM messages
            WHERE timestamp BETWEEN %s AND %s
              AND user_id = ANY(%s)
            GROUP BY user_id, username
        """, (start, end, user_ids))
        messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

        cursor.execute("""
            SELECT user_id, username, SUM(duration) AS total_time
            FROM voice_activity
            WHERE join_time BETWEEN %s AND %s
              AND user_id = ANY(%s)
            GROUP BY user_id, username
        """, (start, end, user_ids))
        voice_data = {row[0]: (row[1], row[2] or 0) for row in cursor.fetchall()}
    else:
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

# ---- EVENTI ----
@bot.event
async def on_ready():
    print(f"✅ Bot connesso come {bot.user}")

@bot.event
async def on_message(message):
    if message.author.bot or not is_tracked(message.author):
        return

    now_italy = datetime.now(tz=ITALY_TZ).replace(tzinfo=None)
    cursor.execute(
        "INSERT INTO messages (user_id, username, timestamp) VALUES (%s, %s, %s)",
        (message.author.id, str(message.author), now_italy)
    )
    conn.commit()
    await bot.process_commands(message)

@bot.event
async def on_voice_state_update(member, before, after):
    if not is_tracked(member):
        return

    now_italy = datetime.now(tz=ITALY_TZ).replace(tzinfo=None)
    username = str(member)

    if before.channel is None and after.channel is not None:
        voice_sessions[member.id] = (now_italy, username)
    elif before.channel is not None and after.channel is None:
        session = voice_sessions.pop(member.id, None)
        if session:
            join_time, username = session
            duration = int((now_italy - join_time).total_seconds())
            cursor.execute(
                "INSERT INTO voice_activity (user_id, username, join_time, leave_time, duration) VALUES (%s, %s, %s, %s, %s)",
                (member.id, username, join_time, now_italy, duration)
            )
            conn.commit()

# ---- COMANDI ----
@bot.command()
@commands.has_permissions(administrator=True)
async def clean_db(ctx):
    tracked_user_ids = get_tracked_user_ids(ctx.guild)

    cursor.execute("SELECT COUNT(*) FROM messages WHERE user_id IS NOT NULL AND user_id != ALL(%s)", (tracked_user_ids,))
    messages_count = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM voice_activity WHERE user_id IS NOT NULL AND user_id != ALL(%s)", (tracked_user_ids,))
    voice_count = cursor.fetchone()[0]

    await ctx.send(
        f"⚠️ Verranno eliminati {messages_count} record messaggi e {voice_count} record voce di utenti non tracciati.\n"
        f"Scrivi 'confermo' per procedere entro 30 secondi."
    )

    def check(m):
        return m.author == ctx.author and m.content.lower() == "confermo" and m.channel == ctx.channel

    try:
        await bot.wait_for("message", timeout=30.0, check=check)
        cursor.execute("DELETE FROM messages WHERE user_id IS NOT NULL AND user_id != ALL(%s)", (tracked_user_ids,))
        cursor.execute("DELETE FROM voice_activity WHERE user_id IS NOT NULL AND user_id != ALL(%s)", (tracked_user_ids,))
        conn.commit()
        await ctx.send("✅ Pulizia completata! Solo i dati degli utenti tracciati sono rimasti.")
    except:
        await ctx.send("❌ Pulizia annullata (tempo scaduto o conferma non ricevuta).")

# ---- RESET DB ----
@bot.command()
@commands.has_permissions(administrator=True)
async def reset_db(ctx):
    await ctx.send(
        "⚠️ Questo comando eliminerà **tutti** i dati dal database "
        "e ricreerà le tabelle da zero.\n"
        "Scrivi 'resetto' per confermare entro 30 secondi."
    )

    def check(m):
        return m.author == ctx.author and m.content.lower() == "resetto" and m.channel == ctx.channel

    try:
        await bot.wait_for("message", timeout=30.0, check=check)

        # Drop tabelle se esistono
        cursor.execute("DROP TABLE IF EXISTS messages")
        cursor.execute("DROP TABLE IF EXISTS voice_activity")

        # Ricrea tabelle
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            user_id BIGINT,
            timestamp TIMESTAMP,
            username TEXT
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS voice_activity (
            user_id BIGINT,
            join_time TIMESTAMP,
            leave_time TIMESTAMP,
            duration BIGINT,
            username TEXT
        )
        """)
        conn.commit()

        await ctx.send("✅ Database resettato e tabelle ricreate da zero!")
    except:
        await ctx.send("❌ Reset annullato (tempo scaduto o conferma non ricevuta).")

# ---- STATISTICHE ----
@bot.command()
@commands.has_permissions(administrator=True)
async def stats(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.now() - timedelta(days=30), datetime.now())
    messages_data, voice_data = aggregate_data(start, end, ctx.guild)
    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    msg_texts = []
    for uid in all_users:
        username = messages_data.get(uid, voice_data.get(uid, ("Unknown",0)))[0]
        msg_count = messages_data.get(uid, ("Unknown",0))[1] if uid in messages_data else 0
        voice_time = voice_data.get(uid, ("Unknown",0))[1] if uid in voice_data else 0
        hours = voice_time // 3600
        minutes = (voice_time % 3600) // 60
        seconds = voice_time % 60
        msg_texts.append(f"📊 {username}\n📝 Messaggi: {msg_count}\n🎙️ Tempo Voce: {hours}h {minutes}m {seconds}s\n")

    await ctx.send(f"📋 Statistiche ({format_date(start)} → {format_date(end)}):\n\n" + "\n".join(msg_texts))

# ---- LEADERBOARD ----
@bot.command()
@commands.has_permissions(administrator=True)
async def leaderboard(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.now() - timedelta(days=30), datetime.now())
    messages_data, voice_data = aggregate_data(start, end, ctx.guild)
    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    messages_sorted = sorted([(uid, messages_data.get(uid, ("Unknown",0))[1]) for uid in all_users], key=lambda x: x[1], reverse=True)[:5]
    voices_sorted = sorted([(uid, voice_data.get(uid, ("Unknown",0))[1]) for uid in all_users], key=lambda x: x[1], reverse=True)[:5]

    msg_text = "\n".join([f"{messages_data.get(uid, voice_data.get(uid, ('Unknown',0)))[0]} - {count} messaggi" for uid, count in messages_sorted]) or "Nessuno"
    voice_text = "\n".join([f"{voice_data.get(uid, messages_data.get(uid, ('Unknown',0)))[0]} - {time//3600}h {(time%3600)//60}m {time%60}s" for uid, time in voices_sorted]) or "Nessuno"

    await ctx.send(
        f"🏆 **Classifica**\nPeriodo: {format_date(start)} → {format_date(end)}\n\n📝 **Messaggi**:\n{msg_text}\n\n🎙️ **Tempo in Voce**:\n{voice_text}"
    )

# ---- EXPORT ----
@bot.command()
@commands.has_permissions(administrator=True)
async def export(ctx, year: int = None, month: int = None, role: discord.Role = None):
    start, end = get_date_range(year, month) if year and month else (datetime.now() - timedelta(days=30), datetime.now())
    messages_data, voice_data = aggregate_data(start, end, ctx.guild)
    all_users = set(messages_data.keys()).union(voice_data.keys())
    if role:
        all_users = filter_members_by_role(ctx, list(all_users), role)

    filename = f"export_{format_date(start)}_{format_date(end)}.csv"
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["User ID", "Username", "Messaggi", "Tempo Voce (hh:mm:ss)"])
        for uid in all_users:
            username = messages_data.get(uid, voice_data.get(uid, ("Unknown",0)))[0]
            msg_count = messages_data.get(uid, ("Unknown",0))[1] if uid in messages_data else 0
            voice_time = voice_data.get(uid, ("Unknown",0))[1] if uid in voice_data else 0
            hours = voice_time // 3600
            minutes = (voice_time % 3600) // 60
            seconds = voice_time % 60
            writer.writerow([uid, username, msg_count, f"{hours:02}:{minutes:02}:{seconds:02}"])

    await ctx.send(file=discord.File(filename))

# ---- VOICETIME ----
@bot.command()
@commands.has_permissions(administrator=True)
async def voicetime(ctx, user: discord.Member, year: int, month: int):
    if not is_tracked(user):
        await ctx.send(f"❌ Utente {user} non appartiene ai ruoli tracciati.")
        return

    start, end = get_date_range(year, month)
    cursor.execute("""
        SELECT SUM(duration)
        FROM voice_activity
        WHERE user_id = %s
          AND join_time >= %s
          AND join_time < %s
    """, (user.id, start, end))
    result = cursor.fetchone()[0] or 0
    hours = result // 3600
    minutes = (result % 3600) // 60
    seconds = result % 60
    await ctx.send(f"🎙️ L'utente **{user.display_name}** ha trascorso **{hours}h {minutes}m {seconds}s** in voce nel {month}/{year}.")

# ---- MSGCOUNT ----
@bot.command()
@commands.has_permissions(administrator=True)
async def msgcount(ctx, user: discord.Member, year: int, month: int):
    if not is_tracked(user):
        await ctx.send(f"❌ Utente {user} non appartiene ai ruoli tracciati.")
        return

    start, end = get_date_range(year, month)
    cursor.execute("""
        SELECT COUNT(*)
        FROM messages
        WHERE user_id = %s
          AND timestamp >= %s
          AND timestamp < %s
    """, (user.id, start, end))
    result = cursor.fetchone()[0] or 0
    await ctx.send(f"📝 L'utente **{user.display_name}** ha inviato **{result} messaggi** nel {month}/{year}.")

# ---- ROLESTATS ----
@bot.command()
@commands.has_permissions(administrator=True)
async def rolestats(ctx, role: discord.Role, year: int, month: int):
    user_ids = [member.id for member in role.members if is_tracked(member)]
    if not user_ids:
        await ctx.send(f"Nessun membro trovato per il ruolo {role.name}.")
        return

    start, end = get_date_range(year, month)

    cursor.execute("""
        SELECT user_id, username, COUNT(*) AS msg_count
        FROM messages
        WHERE user_id = ANY(%s)
          AND timestamp >= %s
          AND timestamp < %s
        GROUP BY user_id, username
    """, (user_ids, start, end))
    messages_data = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}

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

    await ctx.send(f"📋 Statistiche per il ruolo **{role.name}** ({format_date(start)} → {format_date(end)}):\n\n" + "\n".join(msg_texts))

# ---- ERROR HANDLER ----
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ Non hai i permessi per usare questo comando.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("⚠️ Uso errato del comando. Controlla i parametri richiesti.")
    elif isinstance(error, commands.CommandNotFound):
        return
    else:
        await ctx.send(f"⚠️ Errore: {str(error)}")

bot.run(TOKEN)
