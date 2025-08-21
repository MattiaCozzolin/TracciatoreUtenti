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

# Creazione tabelle se non esistono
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

# --- STATISTICHE, EXPORT, LEADERBOARD, ROLEREPORT ---
# Tutti i comandi esistenti (!stats, !leaderboard, !export, !voicetime, !msgcount, !rolestats)
# devono usare aggregate_data(ctx.guild) e is_tracked come nei tuoi ultimi esempi,
# in modo da filtrare solo utenti tracciati. Mantieni la logica originale.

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
