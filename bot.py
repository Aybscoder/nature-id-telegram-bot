"""
NatureID Telegram Bot
Full-featured species identification and search bot.
Users can identify species by photo, search by name/location,
browse checklists, log sightings, and more — entirely via Telegram.
"""

import os
import logging
import httpx
from io import BytesIO
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, ContextTypes, filters
)
from telegram.constants import ParseMode, ChatAction

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ── CONFIG ────────────────────────────────────────────────────────────────────
BOT_TOKEN      = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
INAT_API       = "https://api.inaturalist.org/v1"
WIKI_API       = "https://en.wikipedia.org/api/rest_v1/page/summary"
NATUREID_URL   = os.getenv("NATUREID_URL", "https://your-natureid-site.com")

# Conversation states
AWAITING_LOCATION = 1
AWAITING_SIGHTING_PHOTO = 2
AWAITING_SIGHTING_NOTES = 3

# In-memory sightings store (replace with DB in production)
user_sightings: dict[int, list] = {}
user_sessions:  dict[int, dict] = {}  # temp state per user

# ── KEYBOARDS ─────────────────────────────────────────────────────────────────
MAIN_MENU_KB = ReplyKeyboardMarkup(
    [
        ["📷 Identify Species",  "🔍 Search by Name"],
        ["📍 Nearby Species",    "📋 My Sightings"],
        ["🦋 Butterflies",       "🌿 Plants"],
        ["🐦 Birds",             "ℹ️ Help"],
    ],
    resize_keyboard=True,
    input_field_placeholder="Choose an option or type a species name…"
)

def back_kb(prefix=""):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("« Back to menu", callback_data=f"{prefix}menu")
    ]])

def species_actions_kb(inat_id, species_name):
    encoded = species_name.replace(" ", "_")
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔎 More on iNaturalist",
                url=f"https://www.inaturalist.org/taxa/{inat_id}"),
            InlineKeyboardButton("📖 Wikipedia",
                url=f"https://en.wikipedia.org/wiki/{encoded}"),
        ],
        [
            InlineKeyboardButton("📸 Log a sighting", callback_data=f"log_{inat_id}_{encoded}"),
            InlineKeyboardButton("🗺 See on map",     callback_data=f"map_{inat_id}"),
        ],
        [InlineKeyboardButton("« Main menu", callback_data="menu")],
    ])

# ── HELPERS ───────────────────────────────────────────────────────────────────
async def inat_search_text(query: str, per_page=5) -> list[dict]:
    """Search iNaturalist taxa by text."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"{INAT_API}/taxa", params={
                "q": query, "per_page": per_page,
                "rank": "species,subspecies", "locale": "en"
            })
            r.raise_for_status()
            return r.json().get("results", [])
    except Exception as e:
        logger.warning(f"iNat text search failed: {e}")
        return []

async def inat_identify_photo(photo_bytes: bytes) -> list[dict]:
    """Send photo bytes to iNaturalist computer vision."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                f"{INAT_API}/computervision/score_image",
                files={"image": ("photo.jpg", photo_bytes, "image/jpeg")},
                headers={"Accept": "application/json"}
            )
            r.raise_for_status()
            return r.json().get("results", [])[:5]
    except Exception as e:
        logger.warning(f"iNat vision failed: {e}")
        return []

async def inat_nearby(lat: float, lng: float, taxon_name: str = "", per_page=8) -> list[dict]:
    """Get nearby observations from iNaturalist."""
    try:
        params = {
            "lat": lat, "lng": lng, "radius": 30,
            "per_page": per_page, "order_by": "observed_on",
            "quality_grade": "research", "photos": True,
        }
        if taxon_name:
            params["taxon_name"] = taxon_name
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"{INAT_API}/observations", params=params)
            r.raise_for_status()
            return r.json().get("results", [])
    except Exception as e:
        logger.warning(f"iNat nearby failed: {e}")
        return []

async def wiki_summary(sci_name: str) -> str:
    """Fetch Wikipedia summary for a species."""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(f"{WIKI_API}/{sci_name.replace(' ', '_')}")
            if r.status_code == 200:
                data = r.json()
                return data.get("extract", "")[:300] + "…"
    except Exception:
        pass
    return ""

def taxon_emoji(iconic: str) -> str:
    return {
        "Insecta": "🪲", "Lepidoptera": "🦋", "Aves": "🐦",
        "Plantae": "🌿", "Mammalia": "🦊", "Reptilia": "🦎",
        "Amphibia": "🐸", "Arachnida": "🕷", "Actinopterygii": "🐟",
        "Fungi": "🍄",
    }.get(iconic, "🌍")

def confidence_bar(pct: int) -> str:
    filled = round(pct / 10)
    return "█" * filled + "░" * (10 - filled) + f" {pct}%"

def format_species_card(taxon: dict, score: int = 0) -> str:
    icon  = taxon_emoji(taxon.get("iconic_taxon_name", ""))
    name  = taxon.get("preferred_common_name") or taxon.get("name", "Unknown")
    sci   = taxon.get("name", "")
    rank  = taxon.get("rank", "species").capitalize()
    lines = [
        f"{icon} *{name}*",
        f"_{sci}_ · {rank}",
    ]
    if score:
        lines.append(f"Confidence: `{confidence_bar(score)}`")
    if taxon.get("wikipedia_url"):
        lines.append(f"[Wikipedia]({taxon['wikipedia_url']})")
    return "\n".join(lines)

# ── COMMAND HANDLERS ──────────────────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(
        f"🦋 *Welcome to NatureID, {user.first_name}!*\n\n"
        "I can help you *identify* butterflies, birds, plants and more "
        "from the Western Ghats and beyond.\n\n"
        "📷 *Send me a photo* to identify any species instantly.\n"
        "🔍 *Type a name* to search.\n"
        "📍 *Share your location* to see what's nearby.\n\n"
        "_Powered by iNaturalist · Built for Kerala's biodiversity_",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_MENU_KB
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 *NatureID Bot — Quick Guide*\n\n"
        "📷 *Identify* — send any photo, get species name + details\n"
        "🔍 *Search* — type any common or scientific name\n"
        "📍 *Nearby* — share location to see species around you\n"
        "🦋 *Butterflies* — browse Kerala butterfly list\n"
        "🌿 *Plants* — browse endemic plants\n"
        "🐦 *Birds* — browse bird checklist\n"
        "📋 *My Sightings* — your personal sighting log\n\n"
        "*Commands:*\n"
        "/start — main menu\n"
        "/search `<name>` — quick search\n"
        "/nearby — species near you\n"
        "/sightings — your log\n"
        "/donate — support NatureID\n"
        "/about — about this project\n\n"
        "_Tip: Just send a photo at any time!_",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_MENU_KB
    )

async def cmd_about(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🌿 *About NatureID*\n\n"
        "NatureID is a citizen science platform for identifying and "
        "documenting species in Kerala, the Western Ghats, and beyond.\n\n"
        "Built by nature enthusiasts, for nature enthusiasts.\n"
        "Like Wikipedia — free, community-driven, open forever.\n\n"
        f"🌐 Website: {NATUREID_URL}\n"
        "📊 Data: iNaturalist · GBIF · Wikipedia\n"
        "🔬 Focus: Butterflies, Birds, Plants\n\n"
        "_Every sighting you log helps build a richer picture "
        "of biodiversity in your region._",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🌐 Open Website", url=NATUREID_URL),
            InlineKeyboardButton("❤️ Donate", callback_data="donate"),
        ]])
    )

async def cmd_donate(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "❤️ *Support NatureID*\n\n"
        "NatureID is free and open — like Wikipedia.\n"
        "Your donation keeps the servers running and "
        "helps us document more species.\n\n"
        "Every rupee goes directly to:\n"
        "• Hosting and infrastructure\n"
        "• Field data collection\n"
        "• Species database expansion\n\n"
        "Thank you for supporting biodiversity! 🙏",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("💳 Donate via Website", url=f"{NATUREID_URL}/#donate"),
        ], [
            InlineKeyboardButton("« Back", callback_data="menu")
        ]])
    )

async def cmd_sightings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    sightings = user_sightings.get(uid, [])
    if not sightings:
        await update.message.reply_text(
            "📋 *Your Sightings Log*\n\n"
            "You haven't logged any sightings yet!\n\n"
            "After identifying a species, tap *📸 Log a sighting* "
            "to add it to your personal list.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=MAIN_MENU_KB
        )
        return
    lines = ["📋 *Your Sightings*\n"]
    for i, s in enumerate(sightings[-10:], 1):
        icon = taxon_emoji(s.get("iconic", ""))
        lines.append(
            f"{i}. {icon} *{s['name']}* — _{s['sci']}_\n"
            f"   📅 {s['date']}  {('📍 ' + s['location']) if s.get('location') else ''}"
        )
    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=MAIN_MENU_KB
    )

# ── PHOTO IDENTIFICATION ───────────────────────────────────────────────────────
async def handle_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_chat_action(ChatAction.TYPING)
    msg = await update.message.reply_text(
        "🔍 Analysing your photo… this takes a few seconds.",
        reply_markup=None
    )
    # Download highest-res photo
    photo = update.message.photo[-1]
    file  = await ctx.bot.get_file(photo.file_id)
    buf   = BytesIO()
    await file.download_to_memory(buf)
    photo_bytes = buf.getvalue()

    results = await inat_identify_photo(photo_bytes)
    if not results:
        await msg.edit_text(
            "😕 Couldn't identify the species from this photo.\n\n"
            "Try a clearer image with good lighting, or use "
            "*🔍 Search by Name* instead.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=back_kb()
        )
        return

    top = results[0]
    taxon = top.get("taxon", {})
    score = min(round((top.get("combined_score") or top.get("vision_score", 0)) * 100), 99)

    card = format_species_card(taxon, score)
    desc = taxon.get("wikipedia_summary") or await wiki_summary(taxon.get("name", ""))

    text = f"✅ *Species Identified!*\n\n{card}"
    if desc:
        text += f"\n\n📖 _{desc[:250]}…_"

    # Show top 3 alternatives if score is low
    alts_text = ""
    if score < 70 and len(results) > 1:
        alts_text = "\n\n*Other possibilities:*"
        for r in results[1:3]:
            t = r.get("taxon", {})
            s = min(round((r.get("combined_score") or r.get("vision_score", 0)) * 100), 99)
            alts_text += f"\n• {taxon_emoji(t.get('iconic_taxon_name',''))} {t.get('preferred_common_name') or t.get('name','')} ({s}%)"

    inat_id = taxon.get("id", "")
    sci_name = taxon.get("name", "")

    await msg.edit_text(
        text + alts_text,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=species_actions_kb(inat_id, sci_name),
        disable_web_page_preview=True
    )

# ── TEXT MESSAGE ROUTER ────────────────────────────────────────────────────────
async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    if text == "📷 Identify Species":
        await update.message.reply_text(
            "📷 *Send me a photo!*\n\n"
            "Take or upload a clear photo of the butterfly, bird, "
            "plant, or any species you want to identify.\n\n"
            "_Tip: Good lighting and a clear view of the wings/leaves "
            "gives the best results._",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=MAIN_MENU_KB
        )

    elif text == "🔍 Search by Name":
        await update.message.reply_text(
            "🔍 *Search Species*\n\nType the common or scientific name "
            "of any species — e.g. _Blue Mormon_, _Papilio buddha_, "
            "_Neelakurinji_…",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=MAIN_MENU_KB
        )
        user_sessions[update.effective_user.id] = {"mode": "search"}

    elif text == "📍 Nearby Species":
        await update.message.reply_text(
            "📍 *Nearby Species*\n\n"
            "Share your location and I'll show you species "
            "recently observed nearby.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("📍 Share my location", request_location=True)],
                 ["« Back"]],
                resize_keyboard=True
            )
        )

    elif text == "📋 My Sightings":
        await cmd_sightings(update, ctx)

    elif text == "🦋 Butterflies":
        await show_category(update, ctx, "Lepidoptera", "🦋 Kerala Butterflies")

    elif text == "🌿 Plants":
        await show_category(update, ctx, "Plantae", "🌿 Endemic Plants")

    elif text == "🐦 Birds":
        await show_category(update, ctx, "Aves", "🐦 Kerala Birds")

    elif text in ("ℹ️ Help", "/help"):
        await cmd_help(update, ctx)

    elif text == "« Back":
        await update.message.reply_text(
            "Main menu:", reply_markup=MAIN_MENU_KB
        )

    else:
        # Treat as a species search
        await search_species(update, ctx, text)

# ── LOCATION HANDLER ──────────────────────────────────────────────────────────
async def handle_location(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    loc = update.message.location
    await update.message.reply_chat_action(ChatAction.TYPING)
    msg = await update.message.reply_text(
        f"📍 Searching within 30 km of your location…",
        reply_markup=MAIN_MENU_KB
    )
    observations = await inat_nearby(loc.latitude, loc.longitude)
    if not observations:
        await msg.edit_text(
            "😕 No recent observations found near your location.\n"
            "Try searching by name instead.",
            reply_markup=back_kb()
        )
        return

    seen = {}
    for obs in observations:
        t = obs.get("taxon") or {}
        name = t.get("preferred_common_name") or t.get("name")
        if name and name not in seen:
            seen[name] = t
        if len(seen) >= 6:
            break

    lines = [f"🗺 *Species near you* ({len(seen)} found)\n"]
    for name, taxon in seen.items():
        icon = taxon_emoji(taxon.get("iconic_taxon_name", ""))
        sci  = taxon.get("name", "")
        lines.append(f"{icon} *{name}* — _{sci}_")

    buttons = []
    for name, taxon in list(seen.items())[:4]:
        inat_id = taxon.get("id", "")
        buttons.append([InlineKeyboardButton(
            f"{taxon_emoji(taxon.get('iconic_taxon_name',''))} {name}",
            callback_data=f"taxon_{inat_id}"
        )])
    buttons.append([InlineKeyboardButton("« Main menu", callback_data="menu")])

    await msg.edit_text(
        "\n".join(lines),
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(buttons)
    )

# ── SEARCH SPECIES ─────────────────────────────────────────────────────────────
async def search_species(update: Update, ctx: ContextTypes.DEFAULT_TYPE, query: str):
    await update.message.reply_chat_action(ChatAction.TYPING)
    results = await inat_search_text(query, per_page=5)
    if not results:
        await update.message.reply_text(
            f"😕 No species found for *{query}*.\n\n"
            "Try a different spelling, or use the scientific name.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=MAIN_MENU_KB
        )
        return

    if len(results) == 1 or results[0].get("name","").lower() == query.lower():
        await send_taxon_detail(update, ctx, results[0])
        return

    lines = [f"🔍 *Results for \"{query}\"*\n"]
    buttons = []
    for t in results[:5]:
        icon = taxon_emoji(t.get("iconic_taxon_name", ""))
        name = t.get("preferred_common_name") or t.get("name")
        sci  = t.get("name", "")
        lines.append(f"{icon} *{name}* — _{sci}_")
        buttons.append([InlineKeyboardButton(
            f"{icon} {name}", callback_data=f"taxon_{t['id']}"
        )])
    buttons.append([InlineKeyboardButton("« Main menu", callback_data="menu")])

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(buttons)
    )

async def send_taxon_detail(update: Update, ctx: ContextTypes.DEFAULT_TYPE, taxon: dict):
    card = format_species_card(taxon)
    desc = taxon.get("wikipedia_summary") or await wiki_summary(taxon.get("name", ""))
    text = f"{card}"
    if desc:
        text += f"\n\n📖 _{desc[:300]}_"

    inat_id = taxon.get("id", "")
    sci_name = taxon.get("name", "")
    photo_url = taxon.get("default_photo", {}).get("medium_url")

    kb = species_actions_kb(inat_id, sci_name)

    if photo_url:
        try:
            await update.message.reply_photo(
                photo=photo_url,
                caption=text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb
            )
            return
        except Exception:
            pass

    await update.message.reply_text(
        text, parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb, disable_web_page_preview=True
    )

# ── CATEGORY BROWSE ────────────────────────────────────────────────────────────
async def show_category(update: Update, ctx: ContextTypes.DEFAULT_TYPE,
                         taxon_name: str, title: str):
    await update.message.reply_chat_action(ChatAction.TYPING)
    results = await inat_search_text(taxon_name + " Kerala", per_page=8)

    if not results:
        await update.message.reply_text(
            f"No results found for {title}.", reply_markup=MAIN_MENU_KB
        )
        return

    lines = [f"{title}\n_Tap a species to learn more_\n"]
    buttons = []
    for t in results[:6]:
        icon = taxon_emoji(t.get("iconic_taxon_name", ""))
        name = t.get("preferred_common_name") or t.get("name")
        sci  = t.get("name","")
        lines.append(f"{icon} *{name}* — _{sci}_")
        buttons.append([InlineKeyboardButton(
            f"{icon} {name}", callback_data=f"taxon_{t['id']}"
        )])
    buttons.append([InlineKeyboardButton("« Main menu", callback_data="menu")])

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(buttons)
    )

# ── INLINE QUERY (type @bot <name> anywhere) ───────────────────────────────────
from telegram import InlineQueryResultArticle, InputTextMessageContent
import uuid

async def handle_inline(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.inline_query.query.strip()
    if len(query) < 2:
        return
    results = await inat_search_text(query, per_page=5)
    inline_results = []
    for t in results:
        icon = taxon_emoji(t.get("iconic_taxon_name", ""))
        name = t.get("preferred_common_name") or t.get("name","")
        sci  = t.get("name","")
        desc = t.get("wikipedia_summary","")[:100] if t.get("wikipedia_summary") else sci
        inline_results.append(InlineQueryResultArticle(
            id=str(uuid.uuid4()),
            title=f"{icon} {name}",
            description=desc,
            input_message_content=InputTextMessageContent(
                f"{icon} *{name}* (_{ sci}_)\n\n"
                f"[View on iNaturalist](https://www.inaturalist.org/taxa/{t['id']})",
                parse_mode=ParseMode.MARKDOWN
            ),
            thumbnail_url=t.get("default_photo", {}).get("square_url"),
        ))
    await update.inline_query.answer(inline_results, cache_time=30)

# ── CALLBACK QUERY HANDLER ─────────────────────────────────────────────────────
async def handle_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "menu":
        await query.message.reply_text(
            "Main menu:", reply_markup=MAIN_MENU_KB
        )

    elif data == "donate":
        await query.message.reply_text(
            "❤️ *Support NatureID*\n\n"
            "Your donation keeps this free for everyone.\n"
            f"Donate at: {NATUREID_URL}/#donate",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("💳 Donate", url=f"{NATUREID_URL}/#donate")
            ]])
        )

    elif data.startswith("taxon_"):
        inat_id = data.split("_", 1)[1]
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(f"{INAT_API}/taxa/{inat_id}")
                r.raise_for_status()
                taxon = r.json().get("results", [{}])[0]
            card = format_species_card(taxon)
            desc = taxon.get("wikipedia_summary","")
            if not desc:
                desc = await wiki_summary(taxon.get("name",""))
            text = card
            if desc:
                text += f"\n\n📖 _{desc[:300]}_"
            photo_url = taxon.get("default_photo", {}).get("medium_url")
            kb = species_actions_kb(inat_id, taxon.get("name",""))
            if photo_url:
                try:
                    await query.message.reply_photo(
                        photo_url, caption=text,
                        parse_mode=ParseMode.MARKDOWN, reply_markup=kb
                    )
                    return
                except Exception:
                    pass
            await query.message.reply_text(
                text, parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb, disable_web_page_preview=True
            )
        except Exception as e:
            logger.error(f"taxon lookup failed: {e}")
            await query.message.reply_text("Couldn't load species details. Try again.")

    elif data.startswith("log_"):
        parts = data.split("_", 2)
        inat_id = parts[1] if len(parts) > 1 else ""
        sci_name = parts[2].replace("_", " ") if len(parts) > 2 else "Unknown"
        uid = query.from_user.id
        from datetime import date
        if uid not in user_sightings:
            user_sightings[uid] = []
        user_sightings[uid].append({
            "name": sci_name, "sci": sci_name,
            "iconic": "", "date": str(date.today()), "location": ""
        })
        await query.message.reply_text(
            f"✅ *Sighting logged!*\n\n"
            f"_{sci_name}_ added to your sightings list.\n"
            f"Total sightings: {len(user_sightings[uid])}",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📋 View my sightings", callback_data="view_sightings"),
                InlineKeyboardButton("« Menu", callback_data="menu"),
            ]])
        )

    elif data == "view_sightings":
        uid = query.from_user.id
        sightings = user_sightings.get(uid, [])
        if not sightings:
            await query.message.reply_text("No sightings yet!")
            return
        lines = ["📋 *Your Sightings*\n"]
        for i, s in enumerate(sightings[-10:], 1):
            lines.append(f"{i}. *{s['name']}* — {s['date']}")
        await query.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.MARKDOWN
        )

    elif data.startswith("map_"):
        inat_id = data.split("_", 1)[1]
        await query.message.reply_text(
            f"🗺 View observations on iNaturalist map:\n"
            f"https://www.inaturalist.org/taxa/{inat_id}#map",
            disable_web_page_preview=False
        )

# ── COMMAND: /search <query> ───────────────────────────────────────────────────
async def cmd_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not ctx.args:
        await update.message.reply_text(
            "Usage: /search <species name>\nExample: /search Blue Mormon"
        )
        return
    query = " ".join(ctx.args)
    await search_species(update, ctx, query)

# ── COMMAND: /nearby ───────────────────────────────────────────────────────────
async def cmd_nearby(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📍 Share your location to see what's nearby:",
        reply_markup=ReplyKeyboardMarkup(
            [[KeyboardButton("📍 Share my location", request_location=True)],
             ["« Back"]],
            resize_keyboard=True, one_time_keyboard=True
        )
    )

# ── MAIN ──────────────────────────────────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start",     cmd_start))
    app.add_handler(CommandHandler("help",      cmd_help))
    app.add_handler(CommandHandler("about",     cmd_about))
    app.add_handler(CommandHandler("donate",    cmd_donate))
    app.add_handler(CommandHandler("sightings", cmd_sightings))
    app.add_handler(CommandHandler("search",    cmd_search))
    app.add_handler(CommandHandler("nearby",    cmd_nearby))

    # Photo → auto-identify
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))

    # Location → nearby species
    app.add_handler(MessageHandler(filters.LOCATION, handle_location))

    # Text messages (menu buttons + free-text search)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    # Inline query (@bot <species>) — works in any chat
    from telegram.ext import InlineQueryHandler
    app.add_handler(InlineQueryHandler(handle_inline))

    # Callback buttons
    app.add_handler(CallbackQueryHandler(handle_callback))

    print("🦋 NatureID Bot is running…")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
