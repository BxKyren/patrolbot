import os
import re
import asyncio
from datetime import datetime, timedelta

import discord
from discord.ext import commands
from discord import app_commands, Embed, ButtonStyle
from discord.ui import View
import pytz

# ====== CONFIG (edit IDs to match your server) ======
GUILD_ID = 1424083914196254872
PATROL_ROLE_ID = 1424086454832988393
LOG_CHANNEL_ID = 1424157501863235655

# Banner image (same one you provided)
BANNER = "https://images-ext-1.discordapp.net/external/OWM1CW7yTOMynKLial_rGTpmk9cWGGUJJGMxPranHow/https/i.imgur.com/4p7jlBS.png?format=webp&quality=lossless"

# UK timezone
UK_TZ = pytz.timezone("Europe/London")

# ====== BOT SETUP ======
intents = discord.Intents.default()
intents.members = True  # Make sure "Server Members Intent" is enabled in the Discord Dev Portal
bot = commands.Bot(command_prefix="!", intents=intents)

# ====== STATE ======
attending_users: set[int] = set()
not_attending_users: set[int] = set()
main_patrol_message: discord.Message | None = None
patrol_start_time: datetime | None = None
countdown_task: asyncio.Task | None = None


# ====== HELPERS ======
def roster(users: set[int], guild: discord.Guild) -> str:
    names = []
    for uid in users:
        member = guild.get_member(uid)
        if member:
            names.append(f"• {member.display_name}")
    return "\n".join(names) if names else "—"


def has_patrol_permission(interaction: discord.Interaction) -> bool:
    role = interaction.guild.get_role(PATROL_ROLE_ID)
    return role in interaction.user.roles


def parse_time_to_gmt(input_time: str | None) -> datetime | None:
    """
    Parses natural time like '18:30', '6:30pm', 'in 20m', 'in 2 hours', 'now'
    into a tz-aware Europe/London datetime (24h formatted later).
    """
    if not input_time:
        return None

    now = datetime.now(UK_TZ)
    raw = input_time.strip().lower()

    # 'now'/'asap'
    if raw in {"now", "asap"}:
        return now

    # 'in 20m' / 'in 2h' / 'in 2 hours'
    if raw.startswith("in "):
        m = re.search(r"in\s+(\d+)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes)", raw)
        if m:
            val = int(m.group(1))
            unit = m.group(2)[0]  # 'h' or 'm'
            delta = timedelta(hours=val) if unit == "h" else timedelta(minutes=val)
            return now + delta
        # fallback simple digit grab
        num = re.findall(r"(\d+)", raw)
        if num:
            val = int(num[0])
            if "h" in raw:
                return now + timedelta(hours=val)
            if "m" in raw:
                return now + timedelta(minutes=val)

    # clock formats: 24h / 12h with/without minutes
    for fmt in ("%H:%M", "%I:%M%p", "%I%p"):
        try:
            parsed = datetime.strptime(raw.upper(), fmt).replace(
                year=now.year, month=now.month, day=now.day
            )
            parsed = UK_TZ.localize(parsed)
            if parsed < now:
                parsed += timedelta(days=1)  # next day if already passed
            return parsed
        except ValueError:
            continue

    return None


def build_attendance_embed(guild: discord.Guild, base_title: str) -> Embed:
    embed = Embed(
        title=base_title,
        description="Click below or in DMs to respond.",
        color=discord.Color.blue(),  # light blue theme
    )
    embed.set_image(url=BANNER)
    embed.add_field(
        name=f"🟢 Attending ({len(attending_users)})",
        value=roster(attending_users, guild),
        inline=True,
    )
    embed.add_field(
        name=f"🔴 Not Attending ({len(not_attending_users)})",
        value=roster(not_attending_users, guild),
        inline=True,
    )

    if patrol_start_time:
        now = datetime.now(UK_TZ)
        remaining = max(0, int((patrol_start_time - now).total_seconds()))
        minutes = max(0, remaining // 60)
        embed.set_footer(text=f"⏳ Starts in {minutes} min | GMT UK | System integrated by donut_tv")
    else:
        embed.set_footer(text="System integrated by donut_tv")

    return embed


async def ensure_log_embed(guild: discord.Guild, embed: Embed):
    """Edit the most recent bot embed in the log channel if found, otherwise send a new one."""
    log_channel = guild.get_channel(LOG_CHANNEL_ID)
    if not log_channel:
        return
    found = False
    async for msg in log_channel.history(limit=30):
        if msg.author == bot.user and msg.embeds:
            try:
                await msg.edit(embed=embed)
                found = True
            except Exception:
                pass
            break
    if not found:
        try:
            await log_channel.send(embed=embed)
        except Exception:
            pass


async def update_all_embeds(guild: discord.Guild):
    """Refresh main patrol embed and the log embed."""
    global main_patrol_message

    base_title = "🚨 Patrol Live Status"
    if main_patrol_message and main_patrol_message.embeds:
        base_title = main_patrol_message.embeds[0].title

    embed = build_attendance_embed(guild, base_title)

    # Update main message
    if main_patrol_message:
        try:
            await main_patrol_message.edit(embed=embed, view=AttendanceView(None, guild))
        except Exception:
            pass

    # Update or send log embed
    await ensure_log_embed(guild, embed)


async def send_auto_reminder(guild: discord.Guild):
    """DM only: 10 minutes before start (no pings)."""
    if not attending_users:
        return

    embed = Embed(
        title="🚨 Patrol Reminder",
        description="Patrol begins in **10 minutes**!\nGet ready and **load into the server**.",
        color=discord.Color.blue(),  # light blue
    )
    embed.set_image(url=BANNER)
    embed.set_footer(text="System integrated by donut_tv")

    delivered = 0
    for uid in list(attending_users):
        member = guild.get_member(uid)
        if not member:
            continue
        try:
            await member.send(embed=embed)
            delivered += 1
        except Exception:
            pass

    log_channel = guild.get_channel(LOG_CHANNEL_ID)
    if log_channel:
        try:
            await log_channel.send(f"🔔 Auto reminder sent to {delivered} officers ✅")
        except Exception:
            pass


async def update_countdown(guild: discord.Guild):
    """Updates the footer countdown every minute and triggers the 10-minute reminder."""
    global patrol_start_time, countdown_task
    reminder_sent = False

    while patrol_start_time:
        now = datetime.now(UK_TZ)
        remaining = (patrol_start_time - now).total_seconds()

        if remaining <= 0:
            patrol_start_time = None
            await update_all_embeds(guild)
            return

        if remaining <= 600 and not reminder_sent:
            reminder_sent = True
            await send_auto_reminder(guild)

        await update_all_embeds(guild)
        await asyncio.sleep(60)


# ====== UI ======
class AttendanceView(View):
    def __init__(self, user: discord.User | None, guild: discord.Guild):
        super().__init__(timeout=None)
        self.user = user
        self.guild = guild

    @discord.ui.button(label="✅ Attending", style=ButtonStyle.green)
    async def attending(self, interaction: discord.Interaction, _):
        if self.user and self.user.id != interaction.user.id:
            return await interaction.response.send_message("❌ Not your DM panel", ephemeral=True)

        not_attending_users.discard(interaction.user.id)
        attending_users.add(interaction.user.id)
        await interaction.response.send_message("✅ Marked as Attending!", ephemeral=True)
        await update_all_embeds(self.guild)

    @discord.ui.button(label="❌ Not Attending", style=ButtonStyle.red)
    async def not_attending(self, interaction: discord.Interaction, _):
        if self.user and self.user.id != interaction.user.id:
            return await interaction.response.send_message("❌ Not your DM panel", ephemeral=True)

        attending_users.discard(interaction.user.id)
        not_attending_users.add(interaction.user.id)
        await interaction.response.send_message("🟥 Marked as Not Attending.", ephemeral=True)
        await update_all_embeds(self.guild)


# ====== COMMANDS ======
@bot.tree.command(name="patrol", description="Start patrol attendance")
@app_commands.guilds(discord.Object(id=GUILD_ID))
@app_commands.describe(time="Optional: 18:30 / 6:30PM / in 20m / now")
async def patrol(interaction: discord.Interaction, time: str | None = None):
    """
    Starts a patrol, optionally with a start time.
    - Wipes previous roster
    - DM buttons to patrol role
    - Live countdown to start
    - Auto DM reminder at T-10m (DM only)
    """
    global attending_users, not_attending_users, main_patrol_message, patrol_start_time, countdown_task

    if not has_patrol_permission(interaction):
        return await interaction.response.send_message("⛔ Permission denied!", ephemeral=True)

    guild = interaction.guild

    # Reset rosters
    attending_users.clear()
    not_attending_users.clear()

    # Parse time & build title
    patrol_start_time = parse_time_to_gmt(time)
    title = "🚨 Patrol Live Status"
    if patrol_start_time:
        title += f" - {patrol_start_time.strftime('%H:%M')} GMT"

    # Build embed & view
    embed = build_attendance_embed(guild, title)
    view = AttendanceView(None, guild)

    await interaction.response.defer()
    main_patrol_message = await interaction.followup.send(content="@everyone", embed=embed, view=view)

    # DM buttons to patrol role
    delivered = 0
    role = guild.get_role(PATROL_ROLE_ID)
    if role:
        for member in role.members:
            try:
                await member.send(embed=embed, view=AttendanceView(member, guild))
                delivered += 1
            except Exception:
                pass

    # Start/replace countdown task
    if countdown_task:
        try:
            countdown_task.cancel()
        except Exception:
            pass
    if patrol_start_time:
        countdown_task = asyncio.create_task(update_countdown(guild))

    # Log
    log_channel = guild.get_channel(LOG_CHANNEL_ID)
    if log_channel:
        try:
            await log_channel.send(
                f"📢 Patrol started by {interaction.user.mention} | Time: `{patrol_start_time.strftime('%H:%M') if patrol_start_time else 'Not Set'}` | DMs sent: {delivered} ✅"
            )
        except Exception:
            pass

    await update_all_embeds(guild)


@bot.tree.command(name="dm_all", description="DM users a custom patrol message (embed).")
@app_commands.guilds(discord.Object(id=GUILD_ID))
@app_commands.describe(
    target="Who to send the message to",
    title="Embed title",
    message="Embed message text",
    image="Optional image URL to display in the embed",
    file_attachment="Optional file to attach (image/document/etc.)",
)
@app_commands.choices(target=[
    app_commands.Choice(name="Attending Only", value="attending"),
    app_commands.Choice(name="Not Attending Only", value="not_attending"),
    app_commands.Choice(name="All Patrol Role", value="all"),
])
async def dm_all(
    interaction: discord.Interaction,
    target: app_commands.Choice[str],
    title: str,
    message: str,
    image: str | None = None,
    file_attachment: discord.Attachment | None = None,
):
    if not has_patrol_permission(interaction):
        return await interaction.response.send_message("⛔ Permission denied!", ephemeral=True)

    guild = interaction.guild

    # Determine recipients
    if target.value == "attending":
        user_ids = attending_users.copy()
    elif target.value == "not_attending":
        user_ids = not_attending_users.copy()
    else:
        role = guild.get_role(PATROL_ROLE_ID)
        user_ids = {m.id for m in role.members} if role else set()

    embed = Embed(title=title, description=message, color=discord.Color.blue())
    embed.set_footer(text="System integrated by donut_tv")
    if image:
        embed.set_image(url=image)

    delivered = 0
    for uid in user_ids:
        member = guild.get_member(uid)
        if not member:
            continue
        try:
            if file_attachment is not None:
                file = await file_attachment.to_file()
                await member.send(embed=embed, file=file)
            else:
                await member.send(embed=embed)
            delivered += 1
        except Exception:
            pass

    await interaction.response.send_message(f"📨 Sent to **{delivered}** users ✅", ephemeral=True)


# ====== STARTUP ======
@bot.event
async def on_ready():
    # Sync commands to the target guild only (fast dev cycle)
    try:
        await bot.tree.sync(guild=discord.Object(id=GUILD_ID))
    except Exception as e:
        print(f"Slash sync error: {e}")
    print(f"✅ Logged in as {bot.user}")

# Read token from environment (Railway → Variables → TOKEN)
TOKEN = os.getenv("MTQzMDcyMjYwNDQ0ODIxOTI4OA.GJvCmC.j8QK4Osn2cm96b3mn1t4EDe9cc6fPCiceOLzAk")
if not TOKEN:
    raise RuntimeError("Missing TOKEN environment variable. Set it in Railway/your environment.")
bot.run(TOKEN)
