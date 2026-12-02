"""Cog: welcome messages (/welcome) and the start-up catch-up for members who joined while the bot was offline."""
import asyncio
import re
import sys
import time
from discord import app_commands
from discord.ext import commands
import discord

m = sys.modules.get("main") or sys.modules["__main__"]   # this bot's main.py: shared helpers, data and the bot itself
MainURL = m.MainURL
_embed_color = m._embed_color
autoroleDB = m.autoroleDB
welcomeDB = m.Table("welcome")       # server id -> its welcome settings
botstateDB = m.Table("botstate")     # "lastup" -> {"at": epoch}: when the bot was last running

DEFAULT = {"enabled": False, "channel": "", "message": "Welcome to **{server}**, {user}! You are member #{count}.", "embed": True,
           "title": "Welcome!", "dm": False, "dm_message": "Welcome to {server}, {name}! Have a great time.", "include_bots": False,
           "color": "5865F2", "avatar": True, "ping": True, "footer": "", "delete_after": 0,
           "leave": False, "leave_channel": "", "leave_message": "**{name}** left {server}. We are now {count} members."}
TEXT_LIMITS = {"message": 1500, "dm_message": 1500, "leave_message": 1500, "title": 100, "footer": 200}
BOOLS = ("enabled", "embed", "dm", "include_bots", "avatar", "ping", "leave")
HEX_COLOR = re.compile(r"^#?([0-9a-fA-F]{6})$")
MAX_DELETE_AFTER = 86400


UNKNOWN_WINDOW = 6 * 3600        # no "last running" time saved yet: look at people who joined in the last 6 hours
MAX_WINDOW = 7 * 86400
WELCOME_CAP = 20                 # welcome messages per server in one catch-up
BEAT_EVERY = 120                 # seconds between saves (each one is a database write); joins also save it


def get_cfg(guild_id):
    saved = welcomeDB.get(str(guild_id)) or {}
    return {**DEFAULT, **{k: v for k, v in saved.items() if v is not None}}


def clean_cfg(cfg):
    """The settings as they are stored: booleans, trimmed texts, a 6-digit hex colour, a delete delay in seconds."""
    cfg = {**DEFAULT, **cfg}
    out = {k: bool(cfg[k]) for k in BOOLS}
    out.update({k: str(cfg[k] or "").strip()[:n] for k, n in TEXT_LIMITS.items()})
    out["channel"], out["leave_channel"] = str(cfg["channel"] or "").strip(), str(cfg["leave_channel"] or "").strip()
    found = HEX_COLOR.match(str(cfg["color"] or "").strip())
    out["color"] = found.group(1).upper() if found else DEFAULT["color"]
    try:
        out["delete_after"] = max(0, min(MAX_DELETE_AFTER, int(cfg["delete_after"] or 0)))
    except (TypeError, ValueError):
        out["delete_after"] = 0
    return out


def save_cfg(guild_id, cfg):
    out = clean_cfg(cfg)
    welcomeDB.set(str(guild_id), out)
    welcomeDB.save()
    return out


def validate(guild, v):
    """Checks settings from the dashboard against this server; returns the cleaned dict or raises ValueError with what to fix."""
    for key, limit in TEXT_LIMITS.items():
        if len(str(v.get(key) or "").strip()) > limit:
            raise ValueError(f"The {key.replace('_', ' ')} is too long ({limit} characters at most).")
    if str(v.get("color") or "").strip() and not HEX_COLOR.match(str(v["color"]).strip()):
        raise ValueError("The colour must be 6 hex digits, like 5865F2.")
    out = clean_cfg({**v, "embed": v.get("embed", True), "avatar": v.get("avatar", True), "ping": v.get("ping", True)})
    for key in ("channel", "leave_channel"):
        if out[key]:
            ch = guild.get_channel(int(out[key])) if out[key].isdigit() else None
            if not isinstance(ch, discord.TextChannel):
                raise ValueError("Pick a text channel from this server.")
    if out["enabled"] and not out["channel"] and not out["dm"]:
        raise ValueError("Pick a welcome channel (or turn on the DM) before switching welcoming on.")
    if out["enabled"] and out["channel"] and not out["message"]:
        raise ValueError("Write the welcome message first.")
    if out["leave"] and not (out["leave_channel"] and out["leave_message"]):
        raise ValueError("Pick a channel and write the message for goodbyes before switching them on.")
    return out


def render(text, member, plain=False):
    """{user} mentions them, {name} is their name, {server} the server's name, {count} the member number, {id} their id.
    plain=True (embed titles and footers can't show a mention) writes the name where {user} is."""
    return (str(text).replace("{user}", member.display_name if plain else member.mention).replace("{name}", member.display_name).replace("{server}", member.guild.name)
            .replace("{count}", str(member.guild.member_count)).replace("{id}", str(member.id)))


def _embed(cfg, member, text, title=""):
    embed = discord.Embed(description=text, color=int(cfg["color"], 16))
    if title:
        embed.title = render(title, member, plain=True)[:256]
    if cfg["footer"]:
        embed.set_footer(text=render(cfg["footer"], member, plain=True)[:2048])
    if cfg["avatar"]:
        embed.set_thumbnail(url=member.display_avatar.url)
    return embed


async def send_welcome(member, force=False):
    """Welcome one member in the welcome channel and/or by DM. Returns what was sent ("channel", "dm", both, or "")."""
    cfg = get_cfg(member.guild.id)
    if not (cfg["enabled"] or force):
        return ""
    if member.bot and not (cfg["include_bots"] or force):
        return ""
    sent = []
    channel = member.guild.get_channel(int(cfg["channel"])) if str(cfg["channel"]).isdigit() else None
    delay = cfg["delete_after"] or None
    if channel and cfg["message"]:
        try:
            mentions = discord.AllowedMentions(users=[member])
            if cfg["embed"]:
                await channel.send(content=member.mention if cfg["ping"] else None, allowed_mentions=mentions, delete_after=delay,
                                   embed=_embed(cfg, member, render(cfg["message"], member), cfg["title"] if cfg["title"] else ""))
            else:
                await channel.send(render(cfg["message"], member), allowed_mentions=mentions if cfg["ping"] else discord.AllowedMentions.none(), delete_after=delay)
            sent.append("channel")
        except discord.HTTPException as e:
            print(f"[welcome] couldn't post in #{channel.name}: {e}")
    if cfg["dm"] and cfg["dm_message"] and not member.bot:
        try:
            text = render(cfg["dm_message"], member)
            if cfg["embed"]:       # the same look as the channel message, footer included ({user} {name} {server} {count} {id} work there too)
                await member.send(embed=_embed(cfg, member, text))
            else:
                await member.send(text + (f"\n-# {render(cfg['footer'], member, plain=True)}" if cfg["footer"] else ""))
            sent.append("dm")
        except discord.HTTPException as e:
            print(f"[welcome] couldn't DM {member.id}: {e}")
    return "+".join(sent)


async def send_leave(member, force=False):
    """The goodbye message in the goodbye channel. Returns "channel" when it was posted, else ""."""
    cfg = get_cfg(member.guild.id)
    channel = member.guild.get_channel(int(cfg["leave_channel"])) if str(cfg["leave_channel"]).isdigit() else None
    if not ((cfg["leave"] or force) and channel and cfg["leave_message"]) or (member.bot and not (cfg["include_bots"] or force)):
        return ""
    text = render(cfg["leave_message"], member).replace(member.mention, f"**{member.display_name}**")
    try:
        if cfg["embed"]:
            await channel.send(embed=_embed(cfg, member, text), delete_after=cfg["delete_after"] or None)
        else:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), delete_after=cfg["delete_after"] or None)
        return "channel"
    except discord.HTTPException as e:
        print(f"[goodbye] couldn't post in #{channel.name}: {e}")
        return ""


def _autorole_for(member):
    """The role this member should get from /autorole, or None (off, a bot, or the role is gone)."""
    data = autoroleDB.get(f"{member.guild.id}") or {}
    if member.bot or not data.get("enabled") or not data.get("role_id"):
        return None
    return member.guild.get_role(int(data["role_id"]))


class WelcomeCog(commands.Cog, name="Welcome"):
    """/welcome, the join listener and the start-up catch-up."""
    welcome = app_commands.Group(name="welcome", description="Welcome new members (server managers)", guild_only=True,
                                 default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot):
        self.bot = bot
        self._started = False

    # ------------------------------------------------------------------ settings
    @staticmethod
    def _embed(interaction, cfg, note=None):
        embed = discord.Embed(title="Welcome messages", color=int(cfg["color"], 16))
        where = f"in <#{cfg['channel']}>" if cfg["channel"] else "(no channel chosen)"
        embed.description = (f"✅ {note}\n\n" if note else "") + f"Welcoming is **{'on' if cfg['enabled'] else 'off'}** {where}."
        embed.add_field(name="Message", value=(cfg["message"] or "Not set")[:1000], inline=False)
        embed.add_field(name="DM", value=("On: " + cfg["dm_message"][:300]) if cfg["dm"] else "Off", inline=False)
        embed.add_field(name="Style", value=(f"Embed `#{cfg['color']}`" if cfg["embed"] else "Plain text") + (", with the member's picture" if cfg["avatar"] else "") + (", pings the member" if cfg["ping"] else "")
                        + (", bots included" if cfg["include_bots"] else ", bots skipped") + (f", deleted after {cfg['delete_after']}s" if cfg["delete_after"] else "") + (f"\nFooter: {cfg['footer']}" if cfg["footer"] else ""), inline=False)
        embed.add_field(name="Goodbye", value=(f"On in <#{cfg['leave_channel']}>: " if cfg["leave"] else "Off. ") + (cfg["leave_message"] or "")[:300], inline=False)
        embed.set_footer(text="Use {user} {name} {server} {count} {id} in the text")
        return embed

    async def _save(self, interaction, cfg, note):
        save_cfg(interaction.guild_id, cfg)
        await interaction.response.send_message(embed=self._embed(interaction, cfg, note), ephemeral=True)

    @welcome.command(name="status", description="Show the welcome settings")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=self._embed(interaction, get_cfg(interaction.guild_id)), ephemeral=True)

    @welcome.command(name="channel", description="Where welcome messages are posted")
    @app_commands.describe(channel="The welcome channel")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        cfg = get_cfg(interaction.guild_id)
        cfg["channel"] = str(channel.id)
        await self._save(interaction, cfg, f"Welcome messages go to {channel.mention}.")

    @welcome.command(name="message", description="The welcome message ({user} {name} {server} {count} {id})")
    @app_commands.describe(text="For example: Welcome {user} to {server}!", title="Embed title (optional)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def message(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 1500], title: app_commands.Range[str, 0, 100] = None):
        cfg = get_cfg(interaction.guild_id)
        cfg["message"] = text
        if title is not None:
            cfg["title"] = title
        await self._save(interaction, cfg, "Message saved.")

    @welcome.command(name="dm", description="Also send new members a DM")
    @app_commands.describe(enabled="Send the DM?", text="The DM text (optional)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def dm(self, interaction: discord.Interaction, enabled: bool, text: app_commands.Range[str, 1, 1500] = None):
        cfg = get_cfg(interaction.guild_id)
        cfg["dm"] = enabled
        if text:
            cfg["dm_message"] = text
        await self._save(interaction, cfg, "DM welcome is " + ("on." if enabled else "off."))

    @welcome.command(name="style", description="Embed or plain text, the member's picture, pinging, bots and auto-delete")
    @app_commands.describe(embed="Send the message as an embed?", avatar="Show the member's picture in the embed?", ping="Mention the member?", bots="Welcome bots too?",
                           delete_after="Delete the message after this many seconds (0 keeps it)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def style(self, interaction: discord.Interaction, embed: bool = None, avatar: bool = None, ping: bool = None, bots: bool = None,
                    delete_after: app_commands.Range[int, 0, MAX_DELETE_AFTER] = None):
        cfg = get_cfg(interaction.guild_id)
        for key, value in (("embed", embed), ("avatar", avatar), ("ping", ping), ("include_bots", bots), ("delete_after", delete_after)):
            if value is not None:
                cfg[key] = value
        await self._save(interaction, cfg, "Saved.")

    @welcome.command(name="appearance", description="The embed's colour and footer")
    @app_commands.describe(color="6 hex digits, like 5865F2", footer="Small text at the bottom, variables like {name} {server} {count} work (empty text clears it)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def appearance(self, interaction: discord.Interaction, color: str = None, footer: app_commands.Range[str, 0, 200] = None):
        cfg = get_cfg(interaction.guild_id)
        if color is not None:
            if not HEX_COLOR.match(color.strip()):
                return await interaction.response.send_message("Give the colour as 6 hex digits, like `5865F2`.", ephemeral=True)
            cfg["color"] = color.strip().lstrip("#").upper()
        if footer is not None:
            cfg["footer"] = footer
        await self._save(interaction, cfg, "Saved.")

    @welcome.command(name="goodbye", description="Post a message when someone leaves")
    @app_commands.describe(enabled="Post goodbyes?", channel="Where to post them", message="The text ({name} {server} {count} {id})")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def goodbye(self, interaction: discord.Interaction, enabled: bool, channel: discord.TextChannel = None, message: app_commands.Range[str, 1, 1500] = None):
        cfg = get_cfg(interaction.guild_id)
        if channel:
            cfg["leave_channel"] = str(channel.id)
        if message:
            cfg["leave_message"] = message
        if enabled and not (cfg["leave_channel"] and cfg["leave_message"]):
            return await interaction.response.send_message("Pick a channel first: `/welcome goodbye enabled:True channel:#goodbyes`", ephemeral=True)
        cfg["leave"] = enabled
        await self._save(interaction, cfg, "Goodbyes are " + ("on." if enabled else "off."))

    @welcome.command(name="goodbyetest", description="Send a test goodbye")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def goodbyetest(self, interaction: discord.Interaction):
        result = await send_leave(interaction.user, force=True)
        await interaction.response.send_message("Sent a test goodbye." if result else "Nothing was sent. Set the goodbye channel and message first.", ephemeral=True)

    @welcome.command(name="toggle", description="Turn welcoming on or off")
    @app_commands.describe(enabled="On or off")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def toggle(self, interaction: discord.Interaction, enabled: bool):
        cfg = get_cfg(interaction.guild_id)
        if enabled and not (cfg["channel"] or cfg["dm"]):
            return await interaction.response.send_message("Pick a channel first: `/welcome channel`", ephemeral=True)
        cfg["enabled"] = enabled
        await self._save(interaction, cfg, "Welcoming is " + ("on." if enabled else "off."))

    @welcome.command(name="test", description="Send yourself a test welcome")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def test(self, interaction: discord.Interaction):
        result = await send_welcome(interaction.user, force=True)
        await interaction.response.send_message(f"Sent a test welcome ({result})." if result else "Nothing was sent. Set a channel and message first.", ephemeral=True)

    # ------------------------------------------------------------------ joins
    @commands.Cog.listener()
    async def on_member_join(self, member):
        try:
            await send_welcome(member)
        except Exception as e:
            print(f"[welcome] {type(e).__name__}: {e}")
        try:
            botstateDB.set("lastup", {"at": int(time.time())})      # handled live: the start-up catch-up must not repeat it
            botstateDB.save()
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        try:
            await send_leave(member)
        except Exception as e:
            print(f"[goodbye] {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ start-up catch-up
    @commands.Cog.listener()
    async def on_ready(self):
        if not self._started:                      # on_ready also fires after every reconnect: do this once
            self._started = True
            asyncio.get_running_loop().create_task(self._start())

    async def _start(self):
        await asyncio.sleep(20)                    # let the Roblox hooks and the member cache finish loading
        try:
            await self.catch_up()
        except Exception as e:
            print(f"[catchup] failed: {type(e).__name__}: {e}")
        while True:
            try:
                botstateDB.set("lastup", {"at": int(time.time())})
                botstateDB.save()
            except Exception as e:
                print(f"[catchup] couldn't save the running time: {e}")
            await asyncio.sleep(BEAT_EVERY)

    async def catch_up(self):
        """Give people who joined while the bot was down what a live join would have: autorole, welcome, Roblox auto-verify."""
        now = time.time()
        last = int((botstateDB.get("lastup") or {}).get("at") or 0)
        since = max(last or now - UNKNOWN_WINDOW, now - MAX_WINDOW)
        print(f"[catchup] looking for members who joined in the last {int((now - since) / 60)} minutes")
        given = welcomed = checked = 0
        verify = getattr(m, "rverify_join", None)
        for guild in list(self.bot.guilds):
            recent = sorted((mem for mem in guild.members if mem.joined_at and mem.joined_at.timestamp() >= since), key=lambda mem: mem.joined_at)
            sent = 0
            for member in recent:
                try:
                    role = _autorole_for(member)
                    if role and role not in member.roles:
                        await member.add_roles(role, reason="Autorole (catch-up after downtime)")
                        given += 1
                    if sent < WELCOME_CAP and not member.bot and await send_welcome(member):
                        sent += 1
                        welcomed += 1
                    if verify and not member.bot:
                        await verify(member)
                        checked += 1
                except Exception as e:
                    print(f"[catchup] {guild.id}/{member.id}: {type(e).__name__}: {e}")
        print(f"[catchup] done: {given} roles given, {welcomed} welcomes sent, {checked} members checked for Roblox verification")


async def setup(bot):
    await bot.add_cog(WelcomeCog(bot))
