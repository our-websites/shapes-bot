"""Cog: moderation: /kick /ban /unban /timeout /untimeout /purge /slowmode /nick /lock /unlock /warn /warnings /clearwarnings."""
import sys
import time
from datetime import timedelta
from discord import app_commands
from discord.ext import commands
import discord

m = sys.modules.get("main") or sys.modules["__main__"]   # this bot's main.py: shared helpers, data and the bot itself
MainURL = m.MainURL
_embed_color = m._embed_color
modcfgDB = m.Table("modcfg")        # server id -> its moderation settings
warnsDB = m.Table("warns")          # "server:user" -> [{"at": epoch, "by": id, "reason": text}, ...]

MAX_WARNS_SHOWN = 15
MODCFG_DEFAULT = {"log_channel": "", "dm_users": True, "require_reason": False, "warn_action": "none", "warn_threshold": 3, "warn_minutes": 60}
WARN_ACTIONS = ("none", "timeout", "kick", "ban")


def get_modcfg(guild_id):
    cfg = {**MODCFG_DEFAULT, **{k: v for k, v in (modcfgDB.get(str(guild_id)) or {}).items() if v is not None}}
    cfg["log_channel"] = str(cfg.get("log_channel") or "")
    return cfg


def validate_modcfg(guild, v):
    """Checks moderation settings (from the dashboard or /modsettings); returns the cleaned dict or raises ValueError with what to fix."""
    cfg = {**MODCFG_DEFAULT, **v}
    action = str(cfg["warn_action"] or "none").lower()
    if action not in WARN_ACTIONS:
        raise ValueError("Warning action must be one of: " + ", ".join(WARN_ACTIONS) + ".")
    try:
        threshold, minutes = int(cfg["warn_threshold"]), int(cfg["warn_minutes"])
    except (TypeError, ValueError):
        raise ValueError("The warning limit and timeout length must be numbers.")
    if not 1 <= threshold <= 50:
        raise ValueError("The warning limit must be between 1 and 50.")
    if not 1 <= minutes <= 40320:
        raise ValueError("The timeout length must be between 1 and 40320 minutes (28 days).")
    channel = str(cfg["log_channel"] or "").strip()
    if channel and not isinstance(guild.get_channel(int(channel)) if channel.isdigit() else None, discord.TextChannel):
        raise ValueError("Pick a text channel from this server for the mod log.")
    return {"log_channel": channel, "dm_users": bool(cfg["dm_users"]), "require_reason": bool(cfg["require_reason"]),
            "warn_action": action, "warn_threshold": threshold, "warn_minutes": minutes}


def save_modcfg(guild_id, cfg):
    modcfgDB.set(str(guild_id), cfg)
    modcfgDB.save()
    return cfg


def _guild_only(fn):
    fn = app_commands.allowed_installs(guilds=True, users=False)(fn)
    return app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)(fn)


def _reason(text):
    return (text or "No reason given")[:400]


class ModerationCog(commands.Cog, name="Moderation"):
    """Kick, ban, timeout, purge, slowmode, lock and warnings. Each needs the matching Discord permission."""

    def __init__(self, bot):
        self.bot = bot

    @staticmethod
    def _embed(interaction, title, description, color=None):
        embed = discord.Embed(title=title, description=description, color=color or _embed_color(interaction.user.id))
        embed.set_footer(text=f"Requested By {interaction.user.name} | {MainURL}")
        return embed

    @staticmethod
    async def _say(interaction, text, ephemeral=True):
        if interaction.response.is_done():
            await interaction.followup.send(embed=discord.Embed(description=text, color=discord.Color.red() if text.startswith("❌") else discord.Color.green()), ephemeral=ephemeral)
        else:
            await interaction.response.send_message(embed=discord.Embed(description=text, color=discord.Color.red() if text.startswith("❌") else discord.Color.green()), ephemeral=ephemeral)

    async def _log(self, interaction, title, text):
        """Post what was done in the server's mod-log channel, if one is set."""
        channel = interaction.guild.get_channel(int(get_modcfg(interaction.guild_id)["log_channel"] or 0))
        if channel is None:
            return
        embed = discord.Embed(title=title, description=text + f"\n**By:** {interaction.user.mention}", color=_embed_color(interaction.user.id))
        embed.set_footer(text=MainURL)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            print(f"[modlog] couldn't post in #{channel.name}: {e}")

    async def _reason_ok(self, interaction, reason):
        """When the server requires a reason for moderation actions, refuse a missing one."""
        if get_modcfg(interaction.guild_id)["require_reason"] and not (reason or "").strip():
            await self._say(interaction, "❌ This server requires a reason for moderation actions. Add one.")
            return False
        return True

    async def _can_act(self, interaction, target):
        """True if the person using the command and the bot may act on `target` (role order); otherwise replies with why."""
        guild = interaction.guild
        if target.id == interaction.user.id:
            await self._say(interaction, "❌ You can't do that to yourself.")
        elif target.id == guild.owner_id:
            await self._say(interaction, "❌ Nobody can do that to the server owner.")
        elif target.id == self.bot.user.id:
            await self._say(interaction, "❌ I won't do that to myself.")
        elif interaction.user.id != guild.owner_id and target.top_role >= interaction.user.top_role:
            await self._say(interaction, "❌ That person's highest role is the same as or above yours.")
        elif target.top_role >= guild.me.top_role:
            await self._say(interaction, "❌ That person's highest role is above mine. Move my role higher in the server settings.")
        else:
            return True
        return False

    async def _dm(self, member, text):
        if not get_modcfg(member.guild.id)["dm_users"]:
            return
        try:
            await member.send(text)
        except discord.HTTPException:
            pass

    # ---------------------------------------------------------------- removing people
    @app_commands.command(name="kick", description="Kick a member from the server")
    @app_commands.describe(member="Who to kick", reason="Why (shown in the audit log)")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.has_permissions(kick_members=True)
    @_guild_only
    async def kick(self, interaction: discord.Interaction, member: discord.Member, reason: str = ""):
        if not await self._can_act(interaction, member) or not await self._reason_ok(interaction, reason):
            return
        await self._dm(member, f"You were kicked from **{interaction.guild.name}**. Reason: {_reason(reason)}")
        try:
            await member.kick(reason=f"{interaction.user} ({interaction.user.id}): {_reason(reason)}")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ Discord wouldn't let me kick them ({e.text or e.status}).")
        await self._log(interaction, "👢 Kicked", f"{member.mention} (`{member.id}`)\n**Reason:** {_reason(reason)}")
        await interaction.response.send_message(embed=self._embed(interaction, "👢 Kicked", f"{member.mention} (`{member.id}`) was kicked.\n**Reason:** {_reason(reason)}"))

    @app_commands.command(name="ban", description="Ban a member from the server")
    @app_commands.describe(member="Who to ban", reason="Why (shown in the audit log)", delete_days="Delete their messages from the last 0 to 7 days")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @_guild_only
    async def ban(self, interaction: discord.Interaction, member: discord.Member, reason: str = "", delete_days: app_commands.Range[int, 0, 7] = 0):
        if not await self._can_act(interaction, member) or not await self._reason_ok(interaction, reason):
            return
        await self._dm(member, f"You were banned from **{interaction.guild.name}**. Reason: {_reason(reason)}")
        try:
            await member.ban(reason=f"{interaction.user} ({interaction.user.id}): {_reason(reason)}", delete_message_seconds=delete_days * 86400)
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ Discord wouldn't let me ban them ({e.text or e.status}).")
        await self._log(interaction, "🔨 Banned", f"{member.mention} (`{member.id}`)\n**Reason:** {_reason(reason)}")
        await interaction.response.send_message(embed=self._embed(interaction, "🔨 Banned", f"{member.mention} (`{member.id}`) was banned.\n**Reason:** {_reason(reason)}"))

    @app_commands.command(name="unban", description="Unban someone by their user ID")
    @app_commands.describe(user_id="The ID of the banned user", reason="Why")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.has_permissions(ban_members=True)
    @_guild_only
    async def unban(self, interaction: discord.Interaction, user_id: str, reason: str = ""):
        if not user_id.strip().isdigit():
            return await self._say(interaction, "❌ Give the user's ID (numbers only).")
        try:
            await interaction.guild.unban(discord.Object(id=int(user_id)), reason=f"{interaction.user} ({interaction.user.id}): {_reason(reason)}")
        except discord.NotFound:
            return await self._say(interaction, "❌ That person isn't banned here.")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ Discord wouldn't let me unban them ({e.text or e.status}).")
        await self._log(interaction, "✅ Unbanned", f"<@{int(user_id)}> (`{int(user_id)}`)")
        await interaction.response.send_message(embed=self._embed(interaction, "✅ Unbanned", f"<@{int(user_id)}> (`{int(user_id)}`) was unbanned."))

    # ---------------------------------------------------------------- timeouts
    @app_commands.command(name="timeout", description="Time a member out (they can't talk or react)")
    @app_commands.describe(member="Who to time out", minutes="How long, 1 to 40320 (28 days)", reason="Why")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @_guild_only
    async def timeout(self, interaction: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320], reason: str = ""):
        if not await self._can_act(interaction, member) or not await self._reason_ok(interaction, reason):
            return
        try:
            await member.timeout(timedelta(minutes=minutes), reason=f"{interaction.user} ({interaction.user.id}): {_reason(reason)}")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ Discord wouldn't let me time them out ({e.text or e.status}).")
        until = int(time.time()) + minutes * 60
        await self._log(interaction, "🔇 Timed out", f"{member.mention} for {minutes} minutes\n**Reason:** {_reason(reason)}")
        await interaction.response.send_message(embed=self._embed(interaction, "🔇 Timed out", f"{member.mention} is timed out until <t:{until}:f> (<t:{until}:R>).\n**Reason:** {_reason(reason)}"))

    @app_commands.command(name="untimeout", description="Remove a member's timeout")
    @app_commands.describe(member="Who to let back in")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @_guild_only
    async def untimeout(self, interaction: discord.Interaction, member: discord.Member):
        try:
            await member.timeout(None, reason=f"{interaction.user} ({interaction.user.id})")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ Discord wouldn't let me do that ({e.text or e.status}).")
        await interaction.response.send_message(embed=self._embed(interaction, "🔊 Timeout removed", f"{member.mention} can talk again."))

    # ---------------------------------------------------------------- channels
    @app_commands.command(name="purge", description="Delete recent messages in this channel")
    @app_commands.describe(amount="How many recent messages to look at (1 to 100)", user="Only delete messages from this person")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.checks.bot_has_permissions(manage_messages=True, read_message_history=True)
    @_guild_only
    async def purge(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100], user: discord.Member = None):
        await interaction.response.defer(ephemeral=True)
        try:
            deleted = await interaction.channel.purge(limit=amount, check=(lambda msg: msg.author.id == user.id) if user else None, bulk=True,
                                                      reason=f"/purge by {interaction.user} ({interaction.user.id})")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ I couldn't delete them ({e.text or e.status}).")
        await self._log(interaction, "🧹 Purged", f"{len(deleted)} message{'s' if len(deleted) != 1 else ''} in {interaction.channel.mention}" + (f" from {user.mention}" if user else ""))
        await self._say(interaction, f"🧹 Deleted **{len(deleted)}** message{'s' if len(deleted) != 1 else ''}" + (f" from {user.mention}" if user else "") + ". (Discord only bulk-deletes messages newer than 14 days.)")

    @app_commands.command(name="slowmode", description="Set this channel's slowmode (0 turns it off)")
    @app_commands.describe(seconds="Seconds between messages, 0 to 21600")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @_guild_only
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
        try:
            await interaction.channel.edit(slowmode_delay=seconds, reason=f"/slowmode by {interaction.user} ({interaction.user.id})")
        except (discord.HTTPException, TypeError) as e:
            return await self._say(interaction, f"❌ I couldn't change this channel ({e}).")
        await self._log(interaction, "🐌 Slowmode", f"{interaction.channel.mention}: " + (f"{seconds}s" if seconds else "off"))
        await interaction.response.send_message(embed=self._embed(interaction, "🐌 Slowmode", "Slowmode is **off**." if not seconds else f"People can now post once every **{seconds}s**."))

    async def _lock(self, interaction, locked):
        channel = interaction.channel
        everyone = interaction.guild.default_role
        overwrite = channel.overwrites_for(everyone)
        overwrite.send_messages = False if locked else None
        try:
            await channel.set_permissions(everyone, overwrite=overwrite, reason=f"{'/lock' if locked else '/unlock'} by {interaction.user} ({interaction.user.id})")
        except (discord.HTTPException, TypeError) as e:
            return await self._say(interaction, f"❌ I couldn't change this channel ({e}).")
        await self._log(interaction, "🔒 Locked" if locked else "🔓 Unlocked", interaction.channel.mention)
        await interaction.response.send_message(embed=self._embed(interaction, "🔒 Locked" if locked else "🔓 Unlocked",
                                                                    "Members can't send messages here until it's unlocked (`/unlock`)." if locked else "Members can send messages here again."))

    @app_commands.command(name="lock", description="Stop members sending messages in this channel")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @_guild_only
    async def lock(self, interaction: discord.Interaction):
        await self._lock(interaction, True)

    @app_commands.command(name="unlock", description="Let members send messages in this channel again")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @_guild_only
    async def unlock(self, interaction: discord.Interaction):
        await self._lock(interaction, False)

    @app_commands.command(name="nick", description="Change (or clear) a member's nickname")
    @app_commands.describe(member="Whose nickname", nickname="The new nickname (leave empty to clear it)")
    @app_commands.default_permissions(manage_nicknames=True)
    @app_commands.checks.has_permissions(manage_nicknames=True)
    @app_commands.checks.bot_has_permissions(manage_nicknames=True)
    @_guild_only
    async def nick(self, interaction: discord.Interaction, member: discord.Member, nickname: str = ""):
        if member.id != interaction.user.id and not await self._can_act(interaction, member):
            return
        try:
            await member.edit(nick=nickname[:32] or None, reason=f"/nick by {interaction.user} ({interaction.user.id})")
        except discord.HTTPException as e:
            return await self._say(interaction, f"❌ I couldn't change it ({e.text or e.status}).")
        await interaction.response.send_message(embed=self._embed(interaction, "✏️ Nickname", f"{member.mention}'s nickname " + (f"is now **{nickname[:32]}**." if nickname else "was cleared.")))

    # ---------------------------------------------------------------- warnings
    @staticmethod
    def _key(guild_id, user_id):
        return f"{guild_id}:{user_id}"

    @app_commands.command(name="warn", description="Warn a member (kept on record, they get a DM)")
    @app_commands.describe(member="Who to warn", reason="Why")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @_guild_only
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: str):
        if member.bot:
            return await self._say(interaction, "❌ Bots can't be warned.")
        if not await self._can_act(interaction, member):
            return
        key = self._key(interaction.guild_id, member.id)
        cfg = get_modcfg(interaction.guild_id)
        rows = list(warnsDB.get(key) or [])
        rows.append({"at": int(time.time()), "by": str(interaction.user.id), "reason": _reason(reason)})
        warnsDB.set(key, rows[-100:])
        warnsDB.save()
        await self._dm(member, f"You were warned in **{interaction.guild.name}**. Reason: {_reason(reason)}")
        await self._log(interaction, "⚠️ Warned", f"{member.mention} now has {len(rows)} warning{'s' if len(rows) != 1 else ''}\n**Reason:** {_reason(reason)}")
        extra = ""
        if cfg["warn_action"] != "none" and len(rows) >= cfg["warn_threshold"] and (len(rows) - cfg["warn_threshold"]) % cfg["warn_threshold"] == 0:
            extra = await self._escalate(interaction, member, len(rows), cfg)
        await interaction.response.send_message(embed=self._embed(interaction, "⚠️ Warned", f"{member.mention} now has **{len(rows)}** warning{'s' if len(rows) != 1 else ''}.\n**Reason:** {_reason(reason)}{extra}"))

    async def _escalate(self, interaction, member, count, cfg):
        """The warning limit was reached: do the server's chosen action. Returns a line for the reply (or "")."""
        action, why = cfg["warn_action"], f"Reached {count} warnings"
        try:
            if action == "timeout":
                await member.timeout(timedelta(minutes=cfg["warn_minutes"]), reason=why)
                done = f"timed out for {cfg['warn_minutes']} minutes"
            elif action == "kick":
                await member.kick(reason=why)
                done = "kicked"
            else:
                await member.ban(reason=why)
                done = "banned"
        except discord.HTTPException as e:
            return f"\n⚠️ They reached the limit of {cfg['warn_threshold']} warnings but I couldn't {action} them ({e.text or e.status})."
        await self._log(interaction, "⚖️ Warning limit reached", f"{member.mention} was {done} automatically ({why}).")
        return f"\n⚖️ They reached the limit of {cfg['warn_threshold']} warnings and were **{done}**."

    @app_commands.command(name="warnings", description="See a member's warnings")
    @app_commands.describe(member="Whose warnings")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @_guild_only
    async def warnings(self, interaction: discord.Interaction, member: discord.Member):
        rows = warnsDB.get(self._key(interaction.guild_id, member.id)) or []
        if not rows:
            return await interaction.response.send_message(embed=self._embed(interaction, "Warnings", f"{member.mention} has no warnings."), ephemeral=True)
        lines = [f"**{i}.** <t:{r['at']}:d> by <@{r['by']}>: {r['reason']}" for i, r in enumerate(rows[-MAX_WARNS_SHOWN:], max(1, len(rows) - MAX_WARNS_SHOWN + 1))]
        await interaction.response.send_message(embed=self._embed(interaction, f"Warnings: {len(rows)}", f"{member.mention}\n\n" + "\n".join(lines)), ephemeral=True)

    @app_commands.command(name="clearwarnings", description="Remove all of a member's warnings")
    @app_commands.describe(member="Whose warnings to clear")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.has_permissions(moderate_members=True)
    @_guild_only
    async def clearwarnings(self, interaction: discord.Interaction, member: discord.Member):
        key = self._key(interaction.guild_id, member.id)
        count = len(warnsDB.get(key) or [])
        warnsDB.remove(key)
        warnsDB.save()
        await self._log(interaction, "🧽 Warnings cleared", f"{member.mention} ({count} removed)")
        await interaction.response.send_message(embed=self._embed(interaction, "🧽 Warnings cleared", f"Removed {count} warning{'s' if count != 1 else ''} from {member.mention}."))

    # ---------------------------------------------------------------- settings
    modsettings = app_commands.Group(name="modsettings", description="Moderation settings (server managers)", guild_only=True,
                                     default_permissions=discord.Permissions(manage_guild=True))

    @staticmethod
    def _settings_embed(interaction, cfg, note=None):
        embed = discord.Embed(title="Moderation settings", color=_embed_color(interaction.user.id))
        embed.description = (f"✅ {note}\n\n" if note else "") + "What the moderation commands log and what repeated warnings do."
        embed.add_field(name="Mod log", value=f"<#{cfg['log_channel']}>" if cfg["log_channel"] else "Off (no channel)", inline=True)
        embed.add_field(name="DM the member", value="Yes" if cfg["dm_users"] else "No", inline=True)
        embed.add_field(name="Reason required", value="Yes" if cfg["require_reason"] else "No", inline=True)
        action = {"none": "Nothing", "timeout": f"Timeout for {cfg['warn_minutes']} minutes", "kick": "Kick", "ban": "Ban"}[cfg["warn_action"]]
        embed.add_field(name="At the warning limit", value=f"{action} (after {cfg['warn_threshold']} warnings)" if cfg["warn_action"] != "none" else "Nothing happens automatically", inline=False)
        return embed

    async def _apply(self, interaction, note, **changes):
        cfg = {**get_modcfg(interaction.guild_id), **{k: v for k, v in changes.items() if v is not None}}
        try:
            cfg = validate_modcfg(interaction.guild, cfg)
        except ValueError as e:
            return await self._say(interaction, f"❌ {e}")
        save_modcfg(interaction.guild_id, cfg)
        await interaction.response.send_message(embed=self._settings_embed(interaction, cfg, note), ephemeral=True)

    @modsettings.command(name="status", description="Show the moderation settings")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def modsettings_status(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=self._settings_embed(interaction, get_modcfg(interaction.guild_id)), ephemeral=True)

    @modsettings.command(name="log", description="Where moderation actions are logged (leave empty to turn the log off)")
    @app_commands.describe(channel="The mod-log channel")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def modsettings_log(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await self._apply(interaction, "The mod log is off." if channel is None else f"Moderation actions are logged in {channel.mention}.", log_channel=str(channel.id) if channel else "")

    @modsettings.command(name="options", description="DM members about actions, and require a reason")
    @app_commands.describe(dm_members="Send members a DM when they are kicked, banned, timed out or warned", require_reason="Refuse kick, ban and timeout without a reason")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def modsettings_options(self, interaction: discord.Interaction, dm_members: bool = None, require_reason: bool = None):
        await self._apply(interaction, "Saved.", dm_users=dm_members, require_reason=require_reason)

    @modsettings.command(name="warnings", description="What happens when a member reaches the warning limit")
    @app_commands.describe(action="What to do automatically", limit="How many warnings (1 to 50)", timeout_minutes="How long, when the action is a timeout")
    @app_commands.choices(action=[app_commands.Choice(name=n, value=n) for n in WARN_ACTIONS])
    @app_commands.checks.has_permissions(manage_guild=True)
    async def modsettings_warnings(self, interaction: discord.Interaction, action: app_commands.Choice[str] = None, limit: int = None, timeout_minutes: int = None):
        await self._apply(interaction, "Saved.", warn_action=action.value if action else None, warn_threshold=limit, warn_minutes=timeout_minutes)


async def setup(bot):
    await bot.add_cog(ModerationCog(bot))
