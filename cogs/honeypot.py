"""Cog: /honeypot. A trap channel for self-bots and user bots: it holds one embed with a button on it. Real people read it and leave it
alone; an account driven by a script presses the button or posts in the channel, and is banned. Real bots (anything the platform marks
as a bot) are never touched, and neither are the server's admins."""
import sys
import threading
import time

import yapper

m = sys.modules.get("main") or sys.modules["__main__"]   # this bot's main.py: shared helpers, data and the bot itself
bot = m.bot
discord = m.discord
app_commands = m.app_commands
MainURL = m.MainURL
YapperError = m.YapperError

honeypotDB = m.Table("honeypot")        # server id -> {"channel", "message_id", "action": "ban"|"kick", "caught": n, "enabled": bool}
CLICK_ID = "hp:trap"
ACTIONS = ("ban", "kick")
_lock = threading.Lock()


def get_cfg(sid):
    saved = honeypotDB.get(str(sid)) or {}
    return {"channel": "", "message_id": "", "action": "ban", "caught": 0, "enabled": False, **{k: v for k, v in saved.items() if v is not None}}


def _by_channel(channel_id):
    """(server id, settings) of the trap in this channel, or (None, None). Reads the in-memory store, so it is cheap enough per message."""
    channel_id = str(channel_id)
    for sid, cfg in honeypotDB.items().items():
        if isinstance(cfg, dict) and cfg.get("enabled") and str(cfg.get("channel")) == channel_id:
            return str(sid), get_cfg(sid)
    return None, None


def _is_real_bot(uid):
    """True for a bot account. When Yapin' can't tell, the account is treated as a person (a script pretending to be a person is the target)."""
    try:
        return bool(m.YUser(uid, data=m.fetch_user(uid) or {}).is_bot)
    except Exception:
        return False


def _exempt(sid, uid):
    """Never caught: Shapes itself, the server owner, admins and the bot's owners."""
    if str(uid) == str((bot.me or {}).get("id")):
        return True
    try:
        return bool(m.is_admin(sid, uid) or m.is_server_owner(sid, uid))
    except Exception:
        return True          # can't tell who this is: don't ban on a guess


def _trap_embed():
    embed = discord.Embed(title="🍯 Do not press the button", color=discord.Color.red(),
                          description="This channel is a trap for automated accounts.\n\n**Do not press the button below and do not send a message here.** "
                                      "Anyone who does is banned from the server automatically.\n\nIf you can read this, just carry on and leave this channel alone.")
    embed.set_footer(text=f"Honeypot · {MainURL}")
    return embed


def _post_trap(channel):
    sent = bot.send(channel, "", embeds=[_trap_embed().to_dict()], components=[yapper.row(yapper.btn("Do not press", CLICK_ID, "danger"))])
    out = dict(sent or {})
    inner = out.get("message") if isinstance(out.get("message"), dict) else out
    return str(inner.get("id") or inner.get("message_id") or "")


def _log(sid, text):
    channel = m.get_modcfg(sid).get("log_channel")
    if not channel:
        return
    try:
        embed = discord.Embed(title="🍯 Honeypot", description=text, color=discord.Color.red())
        embed.set_footer(text=MainURL)
        bot.send(channel, "", embeds=[embed.to_dict()])
    except Exception as e:
        print(f"[honeypot] couldn't post in the mod log {channel}: {type(e).__name__}: {e}")


def _punish(sid, cfg, uid, how):
    """Ban (or kick) the account. Returns None when it worked, or the reason it didn't."""
    try:
        (bot.kick if cfg["action"] == "kick" else bot.ban)(sid, str(uid))
    except YapperError as e:
        _log(sid, f"<@{uid}> {how} but I couldn't {cfg['action']} them ({e}). I need the **{'Kick' if cfg['action'] == 'kick' else 'Ban'} members** permission and a role above theirs.")
        return str(e)
    with _lock:
        fresh = get_cfg(sid)
        fresh["caught"] = int(fresh.get("caught") or 0) + 1
        honeypotDB.set(str(sid), fresh)
    _log(sid, f"<@{uid}> (`{uid}`) {how} and was **{'kicked' if cfg['action'] == 'kick' else 'banned'}**.")
    return None


def check_message(msg):
    """Called for every server message. True when it was in the trap channel (so nothing else handles it)."""
    channel = msg.get("channel_id")
    sid, cfg = _by_channel(channel)
    if not sid:
        return False
    uid = str(msg.get("author_id") or "")
    if msg.get("author_bot") or not uid or _exempt(sid, uid) or _is_real_bot(uid):
        return True
    try:
        bot.delete(channel, msg.get("id"))
    except Exception:
        pass
    _punish(sid, cfg, uid, "sent a message in the honeypot channel")
    return True


def on_click(i):
    channel = i.channel_id
    sid, cfg = _by_channel(channel)
    uid = str(i.user_id)
    if not sid:
        i.ephemeral("This trap isn't active any more.")
        return
    if _is_real_bot(uid):
        i.ack()
        return
    if _exempt(sid, uid):
        i.ephemeral("You're a server admin, so nothing happened. Anyone else who presses this button is banned.")
        return
    try:
        i.ephemeral("That was the honeypot. You have been removed from the server.")
    except Exception:
        pass
    _punish(sid, cfg, uid, "pressed the honeypot button")


def _click(i):
    threading.Thread(target=_safe_click, args=(i,), daemon=True, name="honeypot-click").start()


def _safe_click(i):
    try:
        on_click(i)
    except Exception as e:
        print(f"[honeypot] {type(e).__name__}: {e}")


bot.button("hp:")(_click)
m.honeypot_message = check_message          # main.py's message handler calls this first


def _status(sid, note=None):
    cfg = get_cfg(sid)
    where = f"<#{cfg['channel']}>" if cfg["channel"] and cfg["enabled"] else "not set up"
    lines = [f"✅ {note}" if note else None, f"**Trap channel:** {where}", f"**Catches get:** {cfg['action']}",
             f"**Caught so far:** {cfg['caught']}", f"**Logged in:** " + (f"<#{m.get_modcfg(sid)['log_channel']}>" if m.get_modcfg(sid).get("log_channel") else "no log channel (set one with /modsettings logchannel)")]
    return discord.Embed(title="🍯 Honeypot", description="\n".join(x for x in lines if x), color=discord.Color.blue())


@bot.tree.command(name="honeypot", description="A trap channel that bans self-bots and user bots: /honeypot setup, status, off, action")
@app_commands.describe(setting="What to do (status shows the current trap)", value="For setup: a channel (leave empty for this one). For action: ban or kick")
@app_commands.choices(setting=[app_commands.Choice(name=n, value=n) for n in ("status", "setup", "off", "action")])
async def honeypot(interaction: discord.Interaction, setting: str = "status", *, value: str = ""):
    async def say(text=None, embed=None):
        await interaction.response.send_message(text, embed=embed, ephemeral=True)

    if interaction.is_dm:
        return await say("❌ This command only works in a server.")
    sid, uid = str(interaction.guild_id), interaction.user.id
    if not m.is_admin(sid, uid):
        return await say("❌ Only server admins can use this command.")
    word, value = setting.lower().strip(), (value or "").strip()
    cfg = get_cfg(sid)
    if word in ("status", ""):
        return await say(embed=_status(sid))
    if word == "off":
        if cfg["message_id"] and cfg["channel"]:
            try:
                bot.delete(cfg["channel"], cfg["message_id"])
            except Exception:
                pass
        cfg.update(enabled=False, message_id="")
        honeypotDB.set(sid, cfg)
        return await say(embed=_status(sid, "The honeypot is off."))
    if word == "action":
        if value.lower() not in ACTIONS:
            return await say("❌ Choose `ban` or `kick`.")
        cfg["action"] = value.lower()
        honeypotDB.set(sid, cfg)
        return await say(embed=_status(sid, f"Anyone caught will be {'banned' if cfg['action'] == 'ban' else 'kicked'}."))
    if word == "setup":
        channel = m.resolve_channel(sid, value) if value else {"id": interaction.channel_id}
        if not channel:
            return await say("❌ I couldn't find that text channel.")
        cid = str(channel.get("id"))
        if cfg["message_id"] and cfg["channel"]:
            try:
                bot.delete(cfg["channel"], cfg["message_id"])
            except Exception:
                pass
        try:
            mid = _post_trap(cid)
        except YapperError as e:
            return await say(f"❌ I couldn't post in that channel ({e}). I need to see it and send messages and embeds there.")
        cfg.update(channel=cid, message_id=mid, enabled=True)
        honeypotDB.set(sid, cfg)
        return await say(embed=_status(sid, "The trap is set. Make sure everyone can see the channel and send messages in it, so a script has something to hit."))
    return await say("❌ Use `status`, `setup`, `off` or `action`.")


class Honeypot(yapper.Cog):
    name = "Honeypot"


def setup(bot):
    bot.add_cog(Honeypot(bot))
