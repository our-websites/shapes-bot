"""The public website: landing page, about, command list and counting leaderboard (templates and assets live in site/)."""
import os
import re

import jinja2
from flask import jsonify, redirect, render_template, request, send_from_directory

HERE = os.path.dirname(os.path.abspath(__file__))
SITE_DIR = os.path.join(HERE, "site")
PAGE = 10

CATEGORIES = [
    ("Moderation", r"^(kick|ban|unban|timeout|untimeout|purge|slowmode|lock|unlock|nick|warn|warnings|clearwarnings|modsettings)\b"),
    ("Welcome & Roles", r"^(welcome|autorole)\b"),
    ("Counting", r"^(counting|countingleaderboard)\b"),
    ("Roblox & Games", r"^(roblox|linkroblox|vortex)\b"),
    ("Lookups & Social", r"^(lastfm|github|instagram|spookpfp|discorduser|discordavatar|discordbanner)\b"),
    ("Utility", r"^(ping|help|invite|status|settings|servercount|userinstalls|server|userinfo|roleinfo|membercount|poll|remind|cmdlog)\b"),
    ("Fun", r"^(roll|coinflip|8ball|choose|calc|cat|dog|fact)\b"),
]
HIDDEN = {"stop", "restart", "getdata", "botlog", "dmlog"}      # bot-owner commands: not for the public list
FEATURES = [
    ("🛡️", "Moderation", "Ban, kick, timeout and warn with automatic escalation, a mod-log channel and optional required reasons.", ["ban", "timeout", "warn", "modsettings"]),
    ("👋", "Welcomes & goodbyes", "Custom welcome cards with your colour, footer and avatar, plus goodbyes. Catches up on joins it missed while offline.", ["welcome"]),
    ("🎭", "Autoroles", "Give new members roles automatically, and re-check on startup so nobody is left out after downtime.", ["autorole"]),
    ("🧩", "Roblox verification", "Link Roblox accounts, auto-verify members and hand out roles, all from the dashboard.", ["roblox"]),
    ("🔢", "Counting game", "Count together in a channel and climb the global leaderboard with your community.", ["counting"]),
    ("🤖", "AI & fun", "Ask questions, play games and keep chat lively with a growing set of fun commands.", ["ai", "8ball"]),
    ("🎵", "Last.fm & profiles", "Show what you are listening to and share profiles right in chat.", ["lastfm"]),
    ("📊", "Web dashboard", "Configure everything from your browser with cards for every setting. No commands needed.", []),
]


def register(m):
    """Attach the routes to m.app. `m` is the main module (bot, counting data, command list)."""
    app, bot = m.app, m.bot
    app.jinja_loader = jinja2.ChoiceLoader([app.jinja_loader, jinja2.FileSystemLoader(os.path.join(SITE_DIR, "templates"))])
    yapin_url = os.environ.get("YAPIN_SITE_URL", "https://shapes-yapper.oriaxen.com").rstrip("/")

    def stats():
        if not m.bot_ready:
            return None, None
        users = sum(int(g.member_count or 0) for g in bot.guilds)
        try:
            users = max(users, int(m.BotInfo.approximate_user_install_count))
        except Exception:
            pass
        return len(bot.guilds), users

    def paged(items):
        pages = max(1, -(-len(items) // PAGE))
        page = min(max(request.args.get("page", 1, type=int), 1), pages)
        return items[(page - 1) * PAGE: page * PAGE], page, pages

    def categorise(name):
        for label, rx in CATEGORIES:
            if re.match(rx, name):
                return label
        return "Other"

    def board():
        return [{"name": r["serverName"], "current": r["currentnumber"], "highest": r["highestnumber"], "icon": r.get("icon")} for r in m.leaderboard_rows()] if m.bot_ready else []

    def command_list():
        out = []
        for c in m.command_entries():
            if c.get("type") == "context_menu_command" or c["name"].split()[0] in HIDDEN or str(c.get("description", "")).lower().startswith("bot owners only"):
                continue
            params = c.get("params") or [{"name": o, "required": True} for o in c.get("options", [])]
            opts = " ".join(f"<{o['name']}>" if o.get("required") else f"[{o['name']}]" for o in params)
            out.append({"name": c["name"], "description": c.get("description", ""), "usage": f"/{c['name']} {opts}".strip(), "cat": categorise(c["name"]), "params": params})
        return sorted(out, key=lambda c: c["name"])

    @app.context_processor
    def _site_ctx():
        return {"yapin_url": yapin_url}

    @app.route("/assets/<path:name>")
    def site_assets(name):
        return send_from_directory(os.path.join(SITE_DIR, "assets"), name, max_age=3600)

    @app.route("/", methods=["GET"])
    def home():
        servers, users = stats()
        return render_template("home.html", users=users, servers=servers, top=board()[:3],
                               command_count=len(command_list()),
                               features=[{"icon": i, "title": t, "text": x, "cmds": c} for i, t, x, c in FEATURES])

    @app.route("/about")
    def about():
        return render_template("about.html")

    @app.route("/add")
    def add_bot():
        """One place to start: add Shapes to a server, or install it to your own account."""
        return render_template("add.html")

    @app.route("/add/server")
    def add_server_install():
        """Our own OAuth2 flow: adds the bot to a server and signs the person in to the dashboard in one go."""
        if m.DISCORD_CLIENT_ID and m.DISCORD_CLIENT_SECRET:
            return m.oauth_start("add")
        default = f"https://discord.com/oauth2/authorize?client_id={m.DISCORD_CLIENT_ID or '1447659383755641045'}&scope=bot+applications.commands&permissions={m.BOT_PERMISSIONS}"
        return redirect(os.environ.get("BOT_INVITE_URL", default), 302)

    @app.route("/add/user")
    def add_user_install():
        """User install: adds Shapes to the person's own account (works in any server, DM or group chat) and signs them in."""
        if m.DISCORD_CLIENT_ID and m.DISCORD_CLIENT_SECRET:
            return m.oauth_start("adduser")
        cid = m.DISCORD_CLIENT_ID or "1447659383755641045"
        return redirect(f"https://discord.com/oauth2/authorize?client_id={cid}&scope=applications.commands&integration_type=1", 302)

    @app.route("/support")
    def support():
        return redirect(os.environ.get("SUPPORT_URL", "https://discord.gg/tXYZJYnpwd"), 302)

    @app.route("/counting/leaderboard/")
    @app.route("/counting")
    @app.route("/leaderboard")
    def leaderboard_page():
        items, page, pages = paged(board())
        return render_template("leaderboard.html", items=items, page=page, pages=pages)

    @app.route("/commands", methods=["GET"])
    def send_commands():
        """A web page for browsers; the JSON the old site read for anything else (so existing callers keep working)."""
        if "text/html" in request.headers.get("Accept", "") and request.args.get("format") != "json":
            items = command_list()
            order = [c for c, _ in CATEGORIES] + ["Other"]
            cats = [c for c in order if any(i["cat"] == c for i in items)]
            return render_template("commands.html", items=items, total=len(items), cats=cats)
        return jsonify(m.commands_payload()), 200
