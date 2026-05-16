#!/usr/bin/env python3
"""
Discord KI-Moderations-Bot
Erkennt Raids, Nukes, Beleidigungen und moderiert automatisch
"""

import os
import json
import asyncio
from datetime import datetime, timedelta
from collections import defaultdict, deque
from dotenv import load_dotenv
import discord
from discord.ext import commands, tasks
from anthropic import Anthropic

# Lade Environment Variablen
load_dotenv()

# Konfiguration
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
LOG_CHANNEL_ID = os.getenv("LOG_CHANNEL_ID")

CONFIG = {
    "MAX_MESSAGES_PER_MINUTE": 10,
    "MAX_USERS_PER_MINUTE": 5,
    "MUTE_DURATION": 600,  # 10 Minuten in Sekunden
    "WARN_THRESHOLD": 3,   # Ban nach 3 Verwarnungen
}

# Intents einrichten
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guild_messages = True

# Bot initialisieren
bot = commands.Bot(command_prefix="!", intents=intents)

# Anthropic Client
anthropic = Anthropic(api_key=ANTHROPIC_API_KEY)

# Daten-Speicherung
guild_data = {}
user_warnings = defaultdict(lambda: defaultdict(int))
muted_users = defaultdict(set)


def get_guild_data(guild_id):
    """Hole oder erstelle Daten für einen Server"""
    if guild_id not in guild_data:
        guild_data[guild_id] = {
            "messages": deque(maxlen=100),
            "users": set(),
            "raid_detected": False,
            "raid_start_time": None,
            "recent_joins": deque(maxlen=50),
        }
    return guild_data[guild_id]


async def analyze_with_ai(content, analysis_type="general"):
    """Analysiere Inhalt mit Claude KI"""
    try:
        prompt = f"""Du bist ein Discord-Moderator mit KI-Unterstützung. Analysiere folgende Nachricht auf Grundlage des Typs "{analysis_type}".

Nachrichteninhalt: "{content}"

Antworte AUSSCHLIESSLICH mit einem JSON-Objekt (keine zusätzlichen Worte):
{{
  "isMalicious": boolean,
  "severity": "low" | "medium" | "high" | "critical",
  "reason": "string (kurze Erklärung)",
  "recommendedAction": "none" | "mute" | "ban" | "warn"
}}

Kriterien:
- Beleidigungen, Hate Speech, Diskriminierung: high/critical
- Spam, Flooding, Wiederholte Inhalte: medium/high
- Raid-Verhalten (Massen-Einladungen, Spam): critical
- Nuke-Versuche (Channel-Löschung, Spam-Nachrichten): critical
- Normale Nachrichten: low oder nicht malicious"""

        message = anthropic.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
        )

        response_text = message.content[0].text
        
        # Extrahiere JSON aus der Antwort
        start_idx = response_text.find('{')
        end_idx = response_text.rfind('}') + 1
        
        if start_idx == -1 or end_idx == 0:
            return {
                "isMalicious": False,
                "severity": "low",
                "reason": "Analysefehler",
                "recommendedAction": "none",
            }
        
        json_str = response_text[start_idx:end_idx]
        return json.loads(json_str)

    except Exception as e:
        print(f"❌ KI-Analyse Fehler: {e}")
        return {
            "isMalicious": False,
            "severity": "low",
            "reason": "API-Fehler",
            "recommendedAction": "none",
        }


def detect_raid_activity(guild_id):
    """Erkenne Raid-Aktivität"""
    data = get_guild_data(guild_id)
    now = datetime.now()
    one_minute_ago = now - timedelta(minutes=1)

    # Zähle Nachrichten und Nutzer in letzter Minute
    recent_messages = [msg_time for msg_time in data["messages"] if msg_time > one_minute_ago]
    recent_users = len([user_id for user_id in data["users"]])

    message_count = len(recent_messages)
    user_count = recent_users

    # Erkenne Raid
    if message_count > CONFIG["MAX_MESSAGES_PER_MINUTE"] and user_count > CONFIG["MAX_USERS_PER_MINUTE"]:
        data["raid_detected"] = True
        data["raid_start_time"] = now
        return True

    # Raid läuft noch 30 Sekunden
    if data["raid_detected"] and data["raid_start_time"]:
        if (now - data["raid_start_time"]).seconds < 30:
            return True
        else:
            data["raid_detected"] = False

    return False


async def log_action(guild, action_data):
    """Logge eine Moderations-Aktion"""
    if not LOG_CHANNEL_ID:
        return

    try:
        log_channel = await bot.fetch_channel(int(LOG_CHANNEL_ID))
        if not log_channel:
            return

        embed = discord.Embed(
            title=action_data.get("title", "Aktion"),
            description=action_data.get("description", ""),
            color=action_data.get("color", discord.Color.red()),
            timestamp=datetime.now(),
        )

        if "fields" in action_data:
            for field in action_data["fields"]:
                embed.add_field(
                    name=field["name"],
                    value=field["value"],
                    inline=field.get("inline", True),
                )

        await log_channel.send(embed=embed)

    except Exception as e:
        print(f"❌ Log-Fehler: {e}")


async def mute_user(guild, member, duration_seconds=600):
    """Mute einen Nutzer"""
    try:
        mute_role = discord.utils.get(guild.roles, name="Muted")

        if not mute_role:
            # Erstelle Muted-Rolle wenn nicht vorhanden
            mute_role = await guild.create_role(name="Muted")
            # Entferne Permissions für alle Channels
            for channel in guild.channels:
                await channel.set_permissions(
                    mute_role, send_messages=False, speak=False
                )

        await member.add_roles(mute_role)
        muted_users[guild.id].add(member.id)

        # Auto-Unmute nach Duration
        async def unmute():
            await asyncio.sleep(duration_seconds)
            try:
                await member.remove_roles(mute_role)
                muted_users[guild.id].discard(member.id)
            except:
                pass

        asyncio.create_task(unmute())
        return True

    except Exception as e:
        print(f"❌ Mute-Fehler: {e}")
        return False


@bot.event
async def on_ready():
    """Bot ist online"""
    print(f"✅ Bot ist online als {bot.user.name}#{bot.user.discriminator}")
    await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name="die Server überwachen 👀"))
    
    # Registriere Slash-Commands
    try:
        await bot.tree.sync()
        print("✅ Slash-Commands synchronisiert!")
    except Exception as e:
        print(f"❌ Command-Sync Fehler: {e}")


@bot.event
async def on_message(message):
    """Verarbeite Nachrichten"""
    if message.author.bot or not message.guild:
        await bot.process_commands(message)
        return

    try:
        guild_id = message.guild.id
        data = get_guild_data(guild_id)

        # Speichere Nachricht für Raid-Erkennung
        data["messages"].append(datetime.now())
        data["users"].add(message.author.id)

        # Erkenne Raids
        if detect_raid_activity(guild_id):
            print(f"🚨 RAID erkannt in {message.guild.name}!")
            try:
                await message.delete()
                await log_action(
                    message.guild,
                    {
                        "title": "🚨 RAID ERKANNT",
                        "description": f"Raid-Verhalten von {message.author.mention} erkannt und gestoppt.",
                        "color": discord.Color.red(),
                        "fields": [
                            {"name": "Nutzer", "value": str(message.author), "inline": True},
                            {"name": "Aktion", "value": "Nachricht gelöscht", "inline": True},
                        ],
                    },
                )
            except:
                pass
            await bot.process_commands(message)
            return

        # KI-Analyse
        analysis = await analyze_with_ai(message.content, "message")

        if analysis["isMalicious"] and analysis["severity"] != "low":
            print(f"⚠️ Problem erkannt: {analysis['reason']}")

            # Lösche Nachricht
            try:
                await message.delete()
            except:
                pass

            # Action basierend auf Schweregrad
            if analysis["recommendedAction"] == "ban" or analysis["severity"] == "critical":
                try:
                    await message.guild.ban(
                        message.author, reason=f"KI-Moderation: {analysis['reason']}"
                    )
                    await log_action(
                        message.guild,
                        {
                            "title": "🔨 Nutzer gebannt",
                            "description": f"{message.author.mention} wurde gebannt.",
                            "color": discord.Color.red(),
                            "fields": [
                                {"name": "Grund", "value": analysis["reason"], "inline": False},
                                {
                                    "name": "Inhalt",
                                    "value": message.content[:100],
                                    "inline": False,
                                },
                            ],
                        },
                    )
                except Exception as e:
                    print(f"❌ Ban-Fehler: {e}")

            elif analysis["recommendedAction"] == "mute" or analysis["severity"] == "high":
                if await mute_user(message.guild, message.author, CONFIG["MUTE_DURATION"]):
                    await log_action(
                        message.guild,
                        {
                            "title": "🔇 Nutzer gemutet",
                            "description": f"{message.author.mention} wurde für 10 Minuten gemutet.",
                            "color": discord.Color.orange(),
                            "fields": [
                                {"name": "Grund", "value": analysis["reason"], "inline": False},
                                {
                                    "name": "Inhalt",
                                    "value": message.content[:100],
                                    "inline": False,
                                },
                            ],
                        },
                    )

            elif analysis["recommendedAction"] == "warn":
                user_warnings[guild_id][message.author.id] += 1
                warnings = user_warnings[guild_id][message.author.id]

                try:
                    await message.author.send(
                        f"⚠️ Du hast eine Verwarnung in **{message.guild.name}** erhalten.\n\nGrund: {analysis['reason']}"
                    )
                except:
                    pass

                await log_action(
                    message.guild,
                    {
                        "title": "⚠️ Verwarnung",
                        "description": f"{message.author.mention} hat eine Verwarnung erhalten.",
                        "color": discord.Color.yellow(),
                        "fields": [
                            {"name": "Grund", "value": analysis["reason"], "inline": False},
                            {"name": "Verwarnungen", "value": f"{warnings}/3", "inline": True},
                        ],
                    },
                )

                # Ban nach 3 Verwarnungen
                if warnings >= CONFIG["WARN_THRESHOLD"]:
                    try:
                        await message.guild.ban(
                            message.author, reason="KI-Moderation: 3 Verwarnungen"
                        )
                        await log_action(
                            message.guild,
                            {
                                "title": "🔨 Nutzer gebannt (3 Verwarnungen)",
                                "description": f"{message.author.mention} wurde nach 3 Verwarnungen gebannt.",
                                "color": discord.Color.red(),
                            },
                        )
                    except Exception as e:
                        print(f"❌ Ban-Fehler: {e}")

    except Exception as e:
        print(f"❌ Fehler in on_message: {e}")

    await bot.process_commands(message)


@bot.event
async def on_member_join(member):
    """Erkenne schnelle Joins als Raid-Indikator"""
    try:
        guild_id = member.guild.id
        data = get_guild_data(guild_id)

        data["recent_joins"].append(datetime.now())
        data["users"].add(member.id)

        # Zähle Joins in letzter Minute
        one_minute_ago = datetime.now() - timedelta(minutes=1)
        recent = [t for t in data["recent_joins"] if t > one_minute_ago]

        if len(recent) > CONFIG["MAX_USERS_PER_MINUTE"]:
            data["raid_detected"] = True
            data["raid_start_time"] = datetime.now()
            print(f"🚨 Möglicher Raid: {len(recent)} Joins in 1 Minute")

            await log_action(
                member.guild,
                {
                    "title": "🚨 RAID-ALARM",
                    "description": f"{len(recent)} schnelle Joins erkannt!",
                    "color": discord.Color.red(),
                },
            )

    except Exception as e:
        print(f"❌ Fehler in on_member_join: {e}")


# Slash-Commands
@bot.tree.command(name="warn", description="Warnt einen Nutzer")
async def warn_command(interaction: discord.Interaction, user: discord.User, reason: str):
    """Warne einen Nutzer"""
    try:
        if not interaction.user.guild_permissions.moderate_members:
            await interaction.response.send_message("❌ Du hast keine Permission!", ephemeral=True)
            return

        guild_id = interaction.guild.id
        user_warnings[guild_id][user.id] += 1
        warnings = user_warnings[guild_id][user.id]

        await interaction.response.send_message(
            f"⚠️ {user.mention} hat eine Verwarnung erhalten. ({warnings}/3)"
        )

        await log_action(
            interaction.guild,
            {
                "title": "⚠️ Manuelle Verwarnung",
                "description": f"{user.mention} wurde von {interaction.user.mention} verwarnt.",
                "color": discord.Color.yellow(),
                "fields": [
                    {"name": "Grund", "value": reason, "inline": False},
                    {"name": "Verwarnungen", "value": f"{warnings}/3", "inline": True},
                ],
            },
        )

        # Ban nach 3 Verwarnungen
        if warnings >= CONFIG["WARN_THRESHOLD"]:
            try:
                await interaction.guild.ban(user, reason=f"KI-Moderation: 3 Verwarnungen")
                await interaction.followup.send(f"🔨 {user.mention} wurde nach 3 Verwarnungen gebannt!")

                await log_action(
                    interaction.guild,
                    {
                        "title": "🔨 Nutzer gebannt",
                        "description": f"{user.mention} wurde nach 3 Verwarnungen gebannt.",
                        "color": discord.Color.red(),
                    },
                )
            except Exception as e:
                print(f"❌ Ban-Fehler: {e}")

    except Exception as e:
        await interaction.response.send_message(f"❌ Fehler: {e}", ephemeral=True)


@bot.tree.command(name="mute", description="Mutet einen Nutzer")
async def mute_command(interaction: discord.Interaction, user: discord.User, duration: int = 10):
    """Mute einen Nutzer"""
    try:
        if not interaction.user.guild_permissions.moderate_members:
            await interaction.response.send_message("❌ Du hast keine Permission!", ephemeral=True)
            return

        duration_seconds = duration * 60
        member = await interaction.guild.fetch_member(user.id)

        if await mute_user(interaction.guild, member, duration_seconds):
            await interaction.response.send_message(
                f"🔇 {user.mention} wurde für {duration} Minuten gemutet."
            )

            await log_action(
                interaction.guild,
                {
                    "title": "🔇 Nutzer gemutet",
                    "description": f"{user.mention} wurde manuell gemutet.",
                    "color": discord.Color.orange(),
                    "fields": [
                        {"name": "Dauer", "value": f"{duration} Minuten", "inline": True},
                        {"name": "Von", "value": interaction.user.mention, "inline": True},
                    ],
                },
            )
        else:
            await interaction.response.send_message("❌ Mute fehlgeschlagen!", ephemeral=True)

    except Exception as e:
        await interaction.response.send_message(f"❌ Fehler: {e}", ephemeral=True)


@bot.tree.command(name="ban", description="Bannt einen Nutzer")
async def ban_command(interaction: discord.Interaction, user: discord.User, reason: str = "Keine Begründung"):
    """Banne einen Nutzer"""
    try:
        if not interaction.user.guild_permissions.ban_members:
            await interaction.response.send_message("❌ Du hast keine Permission!", ephemeral=True)
            return

        await interaction.guild.ban(user, reason=reason)
        await interaction.response.send_message(f"🔨 {user.mention} wurde gebannt.")

        await log_action(
            interaction.guild,
            {
                "title": "🔨 Nutzer gebannt",
                "description": f"{user.mention} wurde manuell gebannt.",
                "color": discord.Color.red(),
                "fields": [
                    {"name": "Grund", "value": reason, "inline": False},
                    {"name": "Von", "value": interaction.user.mention, "inline": True},
                ],
            },
        )

    except Exception as e:
        await interaction.response.send_message(f"❌ Fehler: {e}", ephemeral=True)


@bot.tree.command(name="status", description="Zeigt den Moderations-Status")
async def status_command(interaction: discord.Interaction):
    """Zeige Bot-Status"""
    try:
        data = get_guild_data(interaction.guild.id)

        embed = discord.Embed(
            title="📊 Moderations-Status",
            color=discord.Color.blue(),
            timestamp=datetime.now(),
        )

        one_minute_ago = datetime.now() - timedelta(minutes=1)
        recent_messages = [m for m in data["messages"] if m > one_minute_ago]

        embed.add_field(
            name="Nachrichten (letzte Min)", value=str(len(recent_messages)), inline=True
        )
        embed.add_field(
            name="Nutzer (letzte Min)", value=str(len(data["users"])), inline=True
        )
        embed.add_field(
            name="Raid aktiv", value="🔴 JA" if data["raid_detected"] else "🟢 NEIN", inline=True
        )

        await interaction.response.send_message(embed=embed)

    except Exception as e:
        await interaction.response.send_message(f"❌ Fehler: {e}", ephemeral=True)


@bot.tree.command(name="setup", description="Erstellt die Muted-Rolle")
async def setup_command(interaction: discord.Interaction):
    """Setup für den Bot"""
    try:
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("❌ Du hast keine Permission!", ephemeral=True)
            return

        # Erstelle Muted-Rolle
        mute_role = await interaction.guild.create_role(
            name="Muted", color=discord.Color.from_rgb(100, 100, 100)
        )

        # Setze Permissions
        for channel in interaction.guild.channels:
            try:
                await channel.set_permissions(
                    mute_role, send_messages=False, speak=False, add_reactions=False
                )
            except:
                pass

        await interaction.response.send_message(
            "✅ Muted-Rolle erstellt und Permissions gesetzt!"
        )

    except Exception as e:
        await interaction.response.send_message(f"❌ Fehler: {e}", ephemeral=True)


def main():
    """Starte den Bot"""
    if not DISCORD_TOKEN:
        print("❌ DISCORD_TOKEN nicht in .env gefunden!")
        return

    if not ANTHROPIC_API_KEY:
        print("❌ ANTHROPIC_API_KEY nicht in .env gefunden!")
        return

    print("🚀 Starte Discord Bot...")
    bot.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
