# RateWatch AI - Proactive Currency Rate Agent with AI Analyst (Telegram Bot)
# Team: Muhammad Muneeb Ur Rehman (INFT-231102050) & Muhammad Naseer (INFT-231102014)
# Course: Virtual Systems & Services-Lab (INFT-4223)
# Architecture: Telegram polling frontend + Python service + Gemini LLM backend,
#               packaged as a multi-stage Docker image, deployed on AWS EC2.

import io
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests
import telebot


def load_env():
    if os.path.exists(".env"):
        with open(".env") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
if not TOKEN:
    raise SystemExit("BOT_TOKEN missing. Put it in a .env file:  BOT_TOKEN=<your token>")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-flash-lite-latest:generateContent"
)

bot = telebot.TeleBot(TOKEN)

API_URL = "https://open.er-api.com/v6/latest/USD"
METALS_URL = "https://api.gold-api.com/price/"
PETROL_URL = "https://www.investify.pk/petrol-price-in-pakistan"
TARGETS_FILE = "targets.json"
PORTFOLIO_FILE = "portfolio.json"
USERS_FILE = "users.json"
NEWS_SEEN_FILE = "news_seen.json"
CHECK_SECONDS = 60
NEWS_CHECK_SECONDS = 3600
JUMP_THRESHOLD_PERCENT = 0.5
BRIEFING_FILE = "briefing.json"
BRIEFING_HOURS = (8, 12, 16, 20, 0)
NEWS_QUERIES = [
    "USD to PKR exchange rate",
    "petrol price Pakistan",
    "gold price Pakistan",
]
CURRENCIES = ("USD", "SAR", "AED", "KWD")
CURRENCY_NAMES = {
    "USD": "USD (Dollar)",
    "SAR": "SAR (Riyal)",
    "AED": "AED (Dirham)",
    "KWD": "KWD (Dinar)",
}
TOLA_GRAMS = 11.6638
TROY_OUNCE_GRAMS = 31.1035


def load_json(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def load_targets():
    return load_json(TARGETS_FILE, {})


def save_targets(data):
    save_json(TARGETS_FILE, data)


targets = load_targets()


def load_portfolio():
    return load_json(PORTFOLIO_FILE, {})


def save_portfolio(data):
    save_json(PORTFOLIO_FILE, data)


portfolio = load_portfolio()

users = set(load_json(USERS_FILE, []))


user_names = {}


def remember_user(message):
    chat_id = str(message.chat.id)
    if chat_id not in users:
        users.add(chat_id)
        save_json(USERS_FILE, list(users))
    try:
        name = message.from_user.first_name
        if name:
            user_names[chat_id] = name
    except Exception:
        pass


def get_rates():
    response = requests.get(API_URL, timeout=15)
    data = response.json()
    rates = data["rates"]
    pkr_per_usd = rates["PKR"]
    return {
        "USD": pkr_per_usd,
        "SAR": pkr_per_usd / rates["SAR"],
        "AED": pkr_per_usd / rates["AED"],
        "KWD": pkr_per_usd / rates["KWD"],
    }


def format_rate_block(code, rates):
    """One currency's value in PKR, plus the same unit converted into
    each of the other tracked currencies."""
    lines = [f"1 {CURRENCY_NAMES[code]} = {rates[code]:.2f} PKR"]
    for other in CURRENCIES:
        if other != code:
            lines.append(f"≈ {fmt_cross(rates[code] / rates[other])} {other}")
    return lines


def format_rates_full(rates):
    """Every tracked currency, each one shown in all the others."""
    lines = ["Live rates - every currency in PKR, USD, SAR, AED and KWD:"]
    for code in CURRENCIES:
        lines += format_rate_block(code, rates)
    return "\n".join(lines)


def fmt_cross(value):
    """Format a converted amount: 4 decimals for values below 1
    (e.g. 1 USD expressed in KWD), otherwise 2 decimals with
    thousands separators."""
    if value < 1:
        return f"{value:.4f}"
    return f"{value:,.2f}"


def format_metal_block(name, price_pkr, rates):
    """One metal's per-tola price in PKR, plus the same price converted
    into USD, SAR, AED and KWD at the live rates. The rates dict maps
    each currency code to PKR per one unit of it."""
    lines = [f"{name}: {price_pkr:,.0f} PKR per tola"]
    for code in CURRENCIES:
        lines.append(f"≈ {fmt_cross(price_pkr / rates[code])} {code} per tola")
    return lines


def pkt_now():
    """Current time in Pakistan. The server clock runs on UTC, and
    Pakistan stays on UTC+5 all year (no daylight saving), so a fixed
    offset always gives the exact Pakistan time."""
    return datetime.now(timezone.utc) + timedelta(hours=5)


def briefing_due(now, sent):
    """Return the slot key (e.g. '2026-12-08-08') if a scheduled
    briefing is due at this Pakistan time and has not been sent yet,
    otherwise None."""
    if now.hour not in BRIEFING_HOURS:
        return None
    key = f"{now:%Y-%m-%d}-{now.hour:02d}"
    return None if key in sent else key


def get_metal_prices():
    """Gold and silver in PKR per tola, converted from the international
    spot price (USD per troy ounce) at the live USD/PKR rate."""
    usd_pkr = get_rates()["USD"]
    prices = {}
    for symbol, name in (("XAU", "GOLD"), ("XAG", "SILVER")):
        response = requests.get(METALS_URL + symbol, timeout=15)
        usd_per_ounce = response.json()["price"]
        prices[name] = usd_per_ounce * usd_pkr * TOLA_GRAMS / TROY_OUNCE_GRAMS
    return prices


def get_petrol_prices():
    """Latest OGRA-notified fuel prices (PKR per litre), read from a public
    price page that tracks the official notifications."""
    response = requests.get(
        PETROL_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=20
    )
    text = response.text
    prices = {}
    petrol = re.search(r"Petrol[^<]{0,80}?Rs\.?\s*([\d,]+\.\d{2})", text)
    if petrol:
        prices["PETROL"] = float(petrol.group(1).replace(",", ""))
    diesel = re.search(r"High [Ss]peed [Dd]iesel[^0-9]{0,120}?([\d,]+\.\d{2})", text)
    if diesel:
        prices["DIESEL"] = float(diesel.group(1).replace(",", ""))
    return prices


def build_briefing():
    """The full rate status in one message: every asset the bot tracks.
    A section whose data cannot be fetched is simply left out; returns
    None only if nothing could be fetched at all."""
    lines = [
        "RateWatch AI - Rate Briefing",
        pkt_now().strftime("%A, %d %B %Y - %I:%M %p (PKT)"),
        "",
    ]
    sections = 0
    rates = None
    try:
        rates = get_rates()
        lines.append(format_rates_full(rates))
        sections += 1
    except Exception:
        pass
    try:
        prices = get_metal_prices()
        lines.append("")
        if rates:
            lines += format_metal_block("Gold", prices["GOLD"], rates)
            lines += format_metal_block("Silver", prices["SILVER"], rates)
        else:
            lines.append(f"Gold: {prices['GOLD']:,.0f} PKR per tola")
            lines.append(f"Silver: {prices['SILVER']:,.0f} PKR per tola")
        sections += 1
    except Exception:
        pass
    try:
        fuel = get_petrol_prices()
        if fuel:
            lines.append("")
            lines.append("Fuel prices (OGRA notified):")
            if "PETROL" in fuel:
                lines.append(f"Petrol: {fuel['PETROL']:.2f} PKR per litre")
            if "DIESEL" in fuel:
                lines.append(f"Diesel (HSD): {fuel['DIESEL']:.2f} PKR per litre")
            sections += 1
    except Exception:
        pass
    if not sections:
        return None
    return "\n".join(lines)


def ask_gemini(question):
    """Send the user's question to the Gemini LLM with live rates as context."""
    if not GEMINI_API_KEY:
        return None
    try:
        rates = get_rates()
        rates_text = ", ".join(
            f"1 {currency} = {value:.2f} PKR" for currency, value in rates.items()
        )
    except Exception:
        rates_text = "live rates are unavailable right now"
    prompt = (
        "You are RateWatch AI, a helpful currency-rate analyst for users in Pakistan. "
        f"Live exchange rates right now: {rates_text}. "
        "Answer the user's question briefly (maximum 120 words) in simple English, "
        "using only the live rates given above when a rate is needed - never invent a rate. "
        "You only answer questions about currency exchange rates and related money topics; "
        "for anything else, politely say you are a currency rate agent and can only help with rates.\n\n"
        f"User question: {question}"
    )
    try:
        response = requests.post(
            GEMINI_URL,
            params={"key": GEMINI_API_KEY},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=30,
        )
        data = response.json()
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return None


def ai_answer(message, question):
    bot.send_chat_action(message.chat.id, "typing")
    answer = ask_gemini(question)
    if answer is None:
        bot.reply_to(
            message,
            "The AI analyst is not available right now. Try /rates for live rates.",
        )
    else:
        bot.reply_to(message, answer[:4000])


def fetch_news():
    """Latest rate-related headlines from Google News RSS (free, no key needed)."""
    items = []
    for query in NEWS_QUERIES:
        try:
            response = requests.get(
                "https://news.google.com/rss/search",
                params={"q": query, "hl": "en-PK", "gl": "PK", "ceid": "PK:en"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=20,
            )
            root = ET.fromstring(response.content)
            for item in root.findall("./channel/item")[:5]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                if title and link:
                    items.append({"title": title, "link": link})
        except Exception:
            continue
    unique = []
    seen_links = set()
    for item in items:
        if item["link"] not in seen_links:
            seen_links.add(item["link"])
            unique.append(item)
    return unique


def news_key_point(title):
    """One-line key point of a headline, written by Gemini using ONLY the
    numbers that appear in the headline itself. Returns None when the
    headline carries no figures or Gemini is unavailable."""
    if not GEMINI_API_KEY:
        return None
    prompt = (
        "Here is a money-news headline from Pakistan: "
        f'"{title}"\n'
        "In ONE short line (maximum 22 words), state the key point: how much "
        "the price or rate increased or decreased, and the new total price or "
        "rate, using ONLY the numbers written in the headline. Never guess, "
        "calculate or invent any number. If the headline contains no numbers, "
        "reply with exactly: NONE"
    )
    try:
        response = requests.post(
            GEMINI_URL,
            params={"key": GEMINI_API_KEY},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=30,
        )
        data = response.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return None
    if not text or text.upper().startswith("NONE"):
        return None
    return text.strip().strip('"')[:220]


def news_live_line(title):
    """Current figure for the headline's topic from our own live sources,
    so the update always carries the latest total as well."""
    text = title.lower()
    try:
        if "petrol" in text or "diesel" in text or "fuel" in text:
            prices = get_petrol_prices()
            parts = []
            if "PETROL" in prices:
                parts.append(f"Petrol Rs {prices['PETROL']:,.2f}/litre")
            if "DIESEL" in prices:
                parts.append(f"Diesel Rs {prices['DIESEL']:,.2f}/litre")
            if parts:
                return "Live now: " + ", ".join(parts)
        if "gold" in text:
            return f"Live now: Gold Rs {get_metal_prices()['GOLD']:,.0f} per tola"
        if "silver" in text:
            return f"Live now: Silver Rs {get_metal_prices()['SILVER']:,.0f} per tola"
        if any(
            word in text
            for word in ("dollar", "usd", "rupee", "exchange", "forex", "currency")
        ):
            return f"Live now: 1 USD = {get_rates()['USD']:,.2f} PKR"
    except Exception:
        return None
    return None


_UNSET = object()


def format_news_update(item, key_point=_UNSET, live_line=_UNSET):
    """Proactive news message: headline, the key point (change and new
    total), our live figure for the same topic, then the link. Callers that
    already computed the key point and live line pass them in, so Gemini is
    only called once per headline."""
    lines = ["Rate News Update", item["title"]]
    if key_point is _UNSET:
        key_point = news_key_point(item["title"])
    if key_point:
        lines.append(f"Key point: {key_point}")
    if live_line is _UNSET:
        live_line = news_live_line(item["title"])
    if live_line:
        lines.append(live_line)
    lines.append(item["link"])
    return "\n".join(lines)


NEWS_UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}


def fetch_news_image(item):
    """The news story's own photo. Google News links are wrapped, so the
    link is first decoded to the publisher's article (the same batchexecute
    call the Google News page itself makes), then the article's og:image
    is downloaded. Returns the image bytes, or None when any step fails -
    the caller then sends the detail message on its own."""
    try:
        link = item["link"]
        article_id = link.split("/articles/")[1].split("?")[0]
        session = requests.Session()
        session.headers.update(NEWS_UA)
        page = session.get(link, timeout=25)
        sg = re.search(r'data-n-a-sg="([^"]+)"', page.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page.text)
        if not sg or not ts:
            return None
        inner = [
            "garturlreq",
            [
                [
                    "en-US",
                    "US",
                    ["FINANCE_TOP_INDICES", "WEB_TEST_1_0_0"],
                    None,
                    None,
                    1,
                    1,
                    "US:en",
                    None,
                    180,
                    None,
                    None,
                    None,
                    None,
                    None,
                    0,
                    None,
                    None,
                    [1608992183, 723341000],
                ],
                "en-US",
                "US",
                1,
                [2, 3, 4, 8],
                1,
                0,
                "655000234",
                0,
                0,
                None,
                0,
            ],
            article_id,
            int(ts.group(1)),
            sg.group(1),
        ]
        payload = [[["Fbv4je", json.dumps(inner), None, "generic"]]]
        resp = session.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            params={"rpcids": "Fbv4je"},
            data={"f.req": json.dumps(payload)},
            timeout=25,
        )
        urls = [
            url.replace("\\/", "/")
            for url in re.findall(r'https?://[^"\\\s]+', resp.text)
            if "google" not in url and "gstatic" not in url
        ]
        if not urls:
            return None
        article = session.get(urls[0], timeout=25)
        match = re.search(
            r'property=["\']og:image["\'][^>]*content=["\']([^"\']+)', article.text
        ) or re.search(
            r'content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']',
            article.text,
        )
        if not match:
            return None
        image = session.get(match.group(1), timeout=25)
        if (
            image.status_code == 200
            and "image" in image.headers.get("Content-Type", "")
            and len(image.content) > 8000
        ):
            return image.content
    except Exception:
        return None
    return None


@bot.message_handler(commands=["start"])
def cmd_start(message):
    remember_user(message)
    bot.reply_to(
        message,
        "Welcome to RateWatch AI!\n\n"
        "I watch currency rates for you and alert you myself when your "
        "target is hit - you do not need to keep asking.\n"
        "I also send you important rate news myself when it breaks.\n"
        "Five times a day I also send you a full briefing of every rate.\n"
        "You can ask me questions in plain words, for example: "
        "Should I buy dollars now?\n\n"
        "Commands:\n"
        "/rates - live Dollar, Riyal, Dirham and Dinar rates\n"
        "/rate USD - rate of one currency\n"
        "/gold - gold price per tola\n"
        "/silver - silver price per tola\n"
        "/metals - gold and silver prices per tola\n"
        "/petrol - petrol and diesel prices per litre\n"
        "/briefing - the full rate briefing, all rates in one list\n"
        "/target USD 285 - set an alert target\n"
        "/mytargets - see your targets\n"
        "/cleartarget USD - remove a target\n"
        "/buy USD 100 280 - record a purchase (amount, price per unit)\n"
        "/sell USD 50 - sell at the live rate\n"
        "/portfolio - your holdings with profit/loss\n"
        "/news - latest rate news\n"
        "/ask <question> - ask the AI analyst\n"
        "/cancel - stop the current guided step",
    )


@bot.message_handler(commands=["rates"])
def cmd_rates(message):
    remember_user(message)
    try:
        bot.reply_to(message, format_rates_full(get_rates()))
    except Exception:
        bot.reply_to(message, "Rates could not be fetched right now. Please try again.")


@bot.message_handler(commands=["rate"])
def cmd_rate(message):
    parts = message.text.split()
    if len(parts) < 2:
        start_flow(message, "rate")
        return
    currency = parts[1].upper()
    if currency not in CURRENCIES:
        bot.reply_to(message, "Supported currencies: USD, SAR, AED, KWD")
        return
    try:
        rates = get_rates()
    except Exception:
        bot.reply_to(message, "Rates could not be fetched right now. Please try again.")
        return
    bot.reply_to(message, "\n".join(format_rate_block(currency, rates)))


@bot.message_handler(commands=["gold"])
def cmd_gold(message):
    remember_user(message)
    try:
        rates = get_rates()
        prices = get_metal_prices()
        lines = format_metal_block("Gold", prices["GOLD"], rates)
        lines.append("(international spot rate converted at the live dollar rate)")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "Gold price could not be fetched right now. Please try again.")


@bot.message_handler(commands=["silver"])
def cmd_silver(message):
    remember_user(message)
    try:
        rates = get_rates()
        prices = get_metal_prices()
        lines = format_metal_block("Silver", prices["SILVER"], rates)
        lines.append("(international spot rate converted at the live dollar rate)")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "Silver price could not be fetched right now. Please try again.")


@bot.message_handler(commands=["metals"])
def cmd_metals(message):
    remember_user(message)
    try:
        rates = get_rates()
        prices = get_metal_prices()
        lines = format_metal_block("Gold", prices["GOLD"], rates)
        lines += format_metal_block("Silver", prices["SILVER"], rates)
        lines.append("(international spot rates converted at the live dollar rate)")
        bot.reply_to(message, "\n".join(lines))
    except Exception:
        bot.reply_to(message, "Metal prices could not be fetched right now. Please try again.")


@bot.message_handler(commands=["petrol"])
def cmd_petrol(message):
    remember_user(message)
    try:
        prices = get_petrol_prices()
    except Exception:
        prices = {}
    if not prices:
        bot.reply_to(message, "Fuel prices could not be fetched right now. Please try again.")
        return
    lines = ["Fuel prices (OGRA notified):"]
    if "PETROL" in prices:
        lines.append(f"Petrol: {prices['PETROL']:.2f} PKR per litre")
    if "DIESEL" in prices:
        lines.append(f"Diesel (HSD): {prices['DIESEL']:.2f} PKR per litre")
    bot.reply_to(message, "\n".join(lines))


@bot.message_handler(commands=["briefing"])
def cmd_briefing(message):
    remember_user(message)
    text = build_briefing()
    if text:
        bot.reply_to(message, text)
    else:
        bot.reply_to(message, "Rates could not be fetched right now. Please try again.")


@bot.message_handler(commands=["target"])
def cmd_target(message):
    remember_user(message)
    parts = message.text.split()
    if len(parts) >= 2 and parts[1].upper() not in CURRENCIES:
        bot.reply_to(message, "Supported currencies: USD, SAR, AED, KWD")
        return
    if len(parts) < 3:
        preset = {}
        if len(parts) >= 2:
            preset["currency"] = parts[1].upper()
        start_flow(message, "target", preset)
        return
    currency = parts[1].upper()
    try:
        value = float(parts[2])
    except ValueError:
        bot.reply_to(message, "Target must be a number. Example: /target USD 285")
        return
    bot.reply_to(message, do_set_target(str(message.chat.id), currency, value))


@bot.message_handler(commands=["mytargets"])
def cmd_mytargets(message):
    chat_id = str(message.chat.id)
    mine = targets.get(chat_id, {})
    if not mine:
        bot.reply_to(message, "You have no targets set. Example: /target USD 285")
        return
    lines = ["Your targets:"]
    for currency, value in mine.items():
        lines.append(f"{currency} = {value:.2f} PKR")
    bot.reply_to(message, "\n".join(lines))


@bot.message_handler(commands=["cleartarget"])
def cmd_cleartarget(message):
    parts = message.text.split()
    if len(parts) < 2:
        start_flow(message, "cleartarget")
        return
    currency = parts[1].upper()
    if currency not in CURRENCIES:
        bot.reply_to(message, "Supported currencies: USD, SAR, AED, KWD")
        return
    bot.reply_to(message, do_cleartarget(str(message.chat.id), currency))


# ---------------------------------------------------------------------------
# Guided flows: Telegram sends a bare command the moment it is tapped in
# the command menu, before the user can type its values. So when a command
# that needs values arrives incomplete, the bot asks for them step by step
# (currency buttons first, then plain numbers) instead of only printing a
# usage line. A flow lives in memory only; a restart simply cancels it.
# ---------------------------------------------------------------------------

flows = {}

FLOW_CURRENCY_QUESTION = {
    "buy": "Which currency did you buy? Tap one:",
    "sell": "Which currency do you want to sell? Tap one:",
    "target": "For which currency do you want to set a target? Tap one:",
    "rate": "Which currency do you want the rate for? Tap one:",
    "cleartarget": "Remove the target for which currency? Tap one:",
}


def do_buy(chat_id, currency, amount, price):
    portfolio.setdefault(chat_id, []).append(
        {"currency": currency, "amount": amount, "buy_price": price}
    )
    save_portfolio(portfolio)
    return (
        f"Purchase recorded: {amount:g} {currency} at {price:.2f} PKR each "
        f"(total {amount * price:,.2f} PKR).\n"
        "I will keep an eye on its profit and loss for you."
    )


def do_sell(chat_id, currency, amount):
    lots = portfolio.get(chat_id, [])
    held = sum(lot["amount"] for lot in lots if lot["currency"] == currency)
    if held < amount:
        return f"You hold only {held:g} {currency}."
    try:
        current = get_rates()[currency]
    except Exception:
        return "The live rate could not be fetched. Please try again."
    remaining = amount
    realized = 0.0
    new_lots = []
    for lot in lots:
        if lot["currency"] != currency or remaining <= 0:
            new_lots.append(lot)
            continue
        take = min(lot["amount"], remaining)
        realized += (current - lot["buy_price"]) * take
        remaining -= take
        if lot["amount"] > take:
            new_lots.append(
                {
                    "currency": currency,
                    "amount": lot["amount"] - take,
                    "buy_price": lot["buy_price"],
                }
            )
    portfolio[chat_id] = new_lots
    save_portfolio(portfolio)
    return (
        f"Sold {amount:g} {currency} at the live rate {current:.2f} PKR.\n"
        f"Realized profit/loss: {realized:+,.2f} PKR"
    )


def do_set_target(chat_id, currency, value):
    targets.setdefault(chat_id, {})[currency] = value
    save_targets(targets)
    return (
        f"Target set: 1 {currency} = {value:.2f} PKR.\n"
        "I will check the rate every minute and send you an alert myself "
        "when it reaches your target."
    )


def do_cleartarget(chat_id, currency):
    if currency in targets.get(chat_id, {}):
        del targets[chat_id][currency]
        save_targets(targets)
        return f"Target for {currency} removed."
    return f"No target set for {currency}."


def currency_keyboard(flow_name):
    markup = telebot.types.InlineKeyboardMarkup()
    markup.row(
        *[
            telebot.types.InlineKeyboardButton(
                code, callback_data=f"flow:{flow_name}:{code}"
            )
            for code in CURRENCIES
        ]
    )
    return markup


def start_flow(message, flow_name, preset=None):
    """Begin (or restart) a guided flow. Values already given in the
    command are kept; the bot asks only for what is still missing."""
    chat_id = str(message.chat.id)
    state = {"flow": flow_name}
    if preset:
        state.update(preset)
    flows[chat_id] = state
    if "currency" not in state:
        bot.send_message(
            message.chat.id,
            FLOW_CURRENCY_QUESTION[flow_name] + "\nSend /cancel to stop.",
            reply_markup=currency_keyboard(flow_name),
        )
    else:
        advance_flow(message.chat.id, state)


def advance_flow(chat_id, state):
    """Ask the next missing question, or finish the flow."""
    flow = state["flow"]
    currency = state.get("currency")
    if flow == "rate":
        flows.pop(str(chat_id), None)
        try:
            rates = get_rates()
            bot.send_message(chat_id, "\n".join(format_rate_block(currency, rates)))
        except Exception:
            bot.send_message(
                chat_id, "Rates could not be fetched right now. Please try again."
            )
        return
    if flow == "cleartarget":
        flows.pop(str(chat_id), None)
        bot.send_message(chat_id, do_cleartarget(str(chat_id), currency))
        return
    if flow in ("buy", "sell") and "amount" not in state:
        verb = "buy" if flow == "buy" else "sell"
        bot.send_message(
            chat_id,
            f"How much {currency} do you want to {verb}? "
            "Send just the number, or /cancel to stop.",
        )
        return
    if flow == "buy" and "price" not in state:
        bot.send_message(
            chat_id,
            f"At what price per unit (PKR) did you buy the {currency}? "
            "Send just the number, or /cancel to stop.",
        )
        return
    if flow == "target" and "value" not in state:
        bot.send_message(
            chat_id,
            f"What target rate (PKR) should I watch for {currency}? "
            "Send just the number, or /cancel to stop.",
        )
        return
    finish_flow(chat_id, state)


def finish_flow(chat_id, state):
    flows.pop(str(chat_id), None)
    flow = state["flow"]
    if flow == "buy":
        text = do_buy(str(chat_id), state["currency"], state["amount"], state["price"])
    elif flow == "sell":
        text = do_sell(str(chat_id), state["currency"], state["amount"])
    else:  # target
        text = do_set_target(str(chat_id), state["currency"], state["value"])
    bot.send_message(chat_id, text)
    if flow in ("buy", "sell"):
        # Show the updated portfolio right away, card included.
        try:
            show_portfolio(chat_id)
        except Exception:
            pass


@bot.callback_query_handler(
    func=lambda call: bool(call.data) and call.data.startswith("flow:")
)
def handle_flow_button(call):
    parts = call.data.split(":")
    if len(parts) != 3:
        return
    _, flow_name, code = parts
    bot.answer_callback_query(call.id)
    try:
        name = call.from_user.first_name
        if name:
            user_names[str(call.message.chat.id)] = name
    except Exception:
        pass
    if flow_name == "start" and code in ("buy", "sell"):
        start_flow(call.message, code)
        return
    chat_id = str(call.message.chat.id)
    state = flows.get(chat_id)
    if not state or state.get("flow") != flow_name or code not in CURRENCIES:
        return  # a button from an old, already finished flow
    state["currency"] = code
    advance_flow(call.message.chat.id, state)


def consume_flow_text(message):
    """If a guided flow is waiting for a number from this chat, take the
    message as that number. Returns True when the message was consumed."""
    chat_id = str(message.chat.id)
    state = flows.get(chat_id)
    if not state:
        return False
    flow = state["flow"]
    if flow in ("buy", "sell") and "amount" not in state:
        field = "amount"
    elif flow == "buy" and "price" not in state:
        field = "price"
    elif flow == "target" and "value" not in state:
        field = "value"
    else:
        return False
    try:
        number = float(message.text.replace(",", "").strip())
        if number <= 0:
            raise ValueError
    except (ValueError, AttributeError):
        bot.reply_to(
            message,
            "That is not a valid number. Send just the number, or /cancel to stop.",
        )
        return True
    state[field] = number
    advance_flow(message.chat.id, state)
    return True


@bot.message_handler(commands=["cancel"])
def cmd_cancel(message):
    chat_id = str(message.chat.id)
    if flows.pop(chat_id, None):
        bot.reply_to(message, "Cancelled. Nothing was recorded.")
    else:
        bot.reply_to(message, "Nothing to cancel right now.")


@bot.message_handler(commands=["buy"])
def cmd_buy(message):
    remember_user(message)
    parts = message.text.split()
    if len(parts) >= 2 and parts[1].upper() not in CURRENCIES:
        bot.reply_to(message, "Supported currencies: USD, SAR, AED, KWD")
        return
    if len(parts) < 4:
        preset = {}
        if len(parts) >= 2:
            preset["currency"] = parts[1].upper()
        if len(parts) >= 3:
            try:
                amount = float(parts[2])
                if amount <= 0:
                    raise ValueError
                preset["amount"] = amount
            except ValueError:
                bot.reply_to(
                    message,
                    "Amount and price must be numbers. Example: /buy USD 100 280",
                )
                return
        start_flow(message, "buy", preset)
        return
    currency = parts[1].upper()
    try:
        amount = float(parts[2])
        price = float(parts[3])
    except ValueError:
        bot.reply_to(message, "Amount and price must be numbers. Example: /buy USD 100 280")
        return
    if amount <= 0 or price <= 0:
        bot.reply_to(message, "Amount and price must be positive.")
        return
    bot.reply_to(message, do_buy(str(message.chat.id), currency, amount, price))


@bot.message_handler(commands=["sell"])
def cmd_sell(message):
    parts = message.text.split()
    if len(parts) >= 2 and parts[1].upper() not in CURRENCIES:
        bot.reply_to(message, "Supported currencies: USD, SAR, AED, KWD")
        return
    if len(parts) < 3:
        preset = {}
        if len(parts) >= 2:
            preset["currency"] = parts[1].upper()
        start_flow(message, "sell", preset)
        return
    currency = parts[1].upper()
    try:
        amount = float(parts[2])
    except ValueError:
        bot.reply_to(message, "Amount must be a number. Example: /sell USD 50")
        return
    if amount <= 0:
        bot.reply_to(message, "Amount must be positive.")
        return
    bot.reply_to(message, do_sell(str(message.chat.id), currency, amount))


CARD_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
CARD_FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def build_portfolio_card(display_name, rows, total_cost, total_value):
    """Render the portfolio as a PNG card (an in-memory file): every
    holding with its buy-vs-live bars and profit/loss, plus the totals -
    the same figures the text reply shows. Pillow is imported lazily, so
    a missing library or font can never stop the bot from starting; the
    caller falls back to the text reply alone."""
    from PIL import Image, ImageDraw, ImageFont

    def font(bold, size):
        return ImageFont.truetype(CARD_FONT_BOLD if bold else CARD_FONT, size)

    BG = (15, 27, 45)
    WHITE = (240, 244, 248)
    GRAY = (150, 163, 178)
    FAINT = (95, 113, 133)
    GREEN = (47, 180, 87)
    RED = (224, 82, 82)
    GOLD = (240, 185, 11)
    BARBASE = (70, 88, 110)

    W, PAD = 1040, 48
    H = 148 + 44 + len(rows) * 168 + 158 + 56
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    d.text((PAD, 36), "RateWatch AI — My Portfolio", font=font(True, 36), fill=WHITE)
    stamp = pkt_now().strftime("%d %b %Y, %I:%M %p (PKT)")
    d.text((PAD, 88), f"{display_name}  •  {stamp}", font=font(False, 23), fill=GRAY)
    d.line([(PAD, 132), (W - PAD, 132)], fill=GOLD, width=3)

    y = 148
    d.text((PAD, y), "HOLDING", font=font(True, 20), fill=FAINT)
    d.text((W - PAD, y), "PROFIT / LOSS", font=font(True, 20), fill=FAINT, anchor="ra")
    y += 44

    bar_w = 560
    for row in rows:
        pl = row["value"] - row["cost"]
        col = GREEN if pl >= 0 else RED
        if float(row["amount"]).is_integer():
            qty = f"{row['amount']:,.0f}"
        else:
            qty = f"{row['amount']:g}"
        d.text((PAD, y), f"{row['name']} — {qty} units", font=font(True, 28), fill=WHITE)
        d.text((W - PAD, y + 2), f"{pl:+,.0f} PKR ({row['pct']:+.2f}%)",
               font=font(True, 27), fill=col, anchor="ra")
        d.text((PAD, y + 44),
               f"Buy {row['avg_buy']:,.2f}  →  Live {row['live']:,.2f} PKR",
               font=font(False, 23), fill=GRAY)
        scale = bar_w / max(row["cost"], row["value"])
        d.rounded_rectangle([PAD, y + 84, PAD + row["cost"] * scale, y + 102], 6, fill=BARBASE)
        d.rounded_rectangle([PAD, y + 110, PAD + row["value"] * scale, y + 128], 6, fill=col)
        d.text((PAD + bar_w + 24, y + 80), f"Invested {row['cost']:,.0f}",
               font=font(False, 21), fill=GRAY)
        d.text((PAD + bar_w + 24, y + 106), f"Now {row['value']:,.0f}",
               font=font(True, 21), fill=col)
        y += 168

    total_pl = total_value - total_cost
    total_pct = (total_pl / total_cost * 100) if total_cost else 0.0
    d.line([(PAD, y), (W - PAD, y)], fill=FAINT, width=1)
    y += 22
    d.text((PAD, y),
           f"Total invested: {total_cost:,.0f} PKR      Current value: {total_value:,.0f} PKR",
           font=font(False, 24), fill=GRAY)
    label = "Total Profit" if total_pl >= 0 else "Total Loss"
    d.text((PAD, y + 46), f"{label}: {total_pl:+,.0f} PKR ({total_pct:+.2f}%)",
           font=font(True, 33), fill=GREEN if total_pl >= 0 else RED)
    d.text((PAD, H - 44), "Live rates by RateWatch AI", font=font(False, 19), fill=FAINT)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    buf.name = "portfolio.png"
    return buf


def portfolio_buttons():
    markup = telebot.types.InlineKeyboardMarkup()
    markup.row(
        telebot.types.InlineKeyboardButton(
            "Record a buy", callback_data="flow:start:buy"
        ),
        telebot.types.InlineKeyboardButton(
            "Record a sell", callback_data="flow:start:sell"
        ),
    )
    return markup


def show_portfolio(chat_id):
    """Send the portfolio card image and the text summary, with buttons
    to record a buy or a sell. Used by /portfolio itself, and right after
    a guided buy or sell finishes."""
    chat_id = str(chat_id)
    lots = portfolio.get(chat_id, [])
    if not lots:
        bot.send_message(chat_id, "Your portfolio is now empty.")
        return
    rates = get_rates()
    lines = ["Your portfolio:"]
    rows = []
    total_cost = 0.0
    total_value = 0.0
    for currency in CURRENCIES:
        mine = [lot for lot in lots if lot["currency"] == currency]
        if not mine:
            continue
        amount = sum(lot["amount"] for lot in mine)
        cost = sum(lot["amount"] * lot["buy_price"] for lot in mine)
        value = amount * rates[currency]
        total_cost += cost
        total_value += value
        pl = value - cost
        pct = (pl / cost * 100) if cost else 0.0
        rows.append(
            {
                "name": CURRENCY_NAMES[currency],
                "amount": amount,
                "avg_buy": cost / amount,
                "live": rates[currency],
                "cost": cost,
                "value": value,
                "pct": pct,
            }
        )
        lines.append(
            f"{currency}: {amount:g} units, avg buy {cost / amount:.2f} PKR, "
            f"now {rates[currency]:.2f} PKR\n"
            f"  Value {value:,.2f} PKR | P/L {pl:+,.2f} PKR ({pct:+.1f}%)"
        )
    total_pl = total_value - total_cost
    total_pct = (total_pl / total_cost * 100) if total_cost else 0.0
    lines.append(f"Total P/L: {total_pl:+,.2f} PKR ({total_pct:+.1f}%)")
    try:
        card = build_portfolio_card(
            user_names.get(chat_id, "User"), rows, total_cost, total_value
        )
        bot.send_photo(
            chat_id,
            card,
            caption=f"Your portfolio — Total P/L: {total_pl:+,.0f} PKR ({total_pct:+.1f}%)",
        )
    except Exception:
        pass
    bot.send_message(chat_id, "\n".join(lines), reply_markup=portfolio_buttons())


@bot.message_handler(commands=["portfolio"])
def cmd_portfolio(message):
    remember_user(message)
    chat_id = str(message.chat.id)
    lots = portfolio.get(chat_id, [])
    if not lots:
        bot.reply_to(
            message,
            "Your portfolio is empty. Record a purchase and I will track "
            "its profit and loss for you - tap a button below, or type "
            "the full command, for example /buy USD 100 280.",
            reply_markup=portfolio_buttons(),
        )
        return
    try:
        show_portfolio(message.chat.id)
    except Exception:
        bot.reply_to(message, "Live rates could not be fetched. Please try again.")


@bot.message_handler(commands=["news"])
def cmd_news(message):
    remember_user(message)
    items = fetch_news()
    if not items:
        bot.reply_to(message, "News could not be fetched right now. Please try again.")
        return
    top = items[0]
    key_point = news_key_point(top["title"])
    live_line = news_live_line(top["title"])
    detail = format_news_update(top, key_point, live_line)
    photo = fetch_news_image(top)
    if photo:
        bot.send_photo(message.chat.id, photo)
    bot.send_message(message.chat.id, detail)
    if len(items) > 1:
        lines = ["More headlines:"]
        for item in items[1:5]:
            lines.append(f"\n{item['title']}\n{item['link']}")
        bot.send_message(message.chat.id, "\n".join(lines)[:4000])


@bot.message_handler(commands=["ask"])
def cmd_ask(message):
    remember_user(message)
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "Usage: /ask Should I buy USD now?")
        return
    ai_answer(message, parts[1])


@bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/"))
def handle_text(message):
    remember_user(message)
    if consume_flow_text(message):
        return
    ai_answer(message, message.text)


def portfolio_pl_percent(chat_id, rates):
    lots = portfolio.get(chat_id, [])
    if not lots:
        return None
    cost = sum(lot["amount"] * lot["buy_price"] for lot in lots)
    if cost <= 0:
        return None
    value = sum(lot["amount"] * rates[lot["currency"]] for lot in lots)
    return (value - cost) / cost * 100


def rate_snapshot():
    """One combined snapshot of everything the rate-jump watcher tracks:
    the four currencies, both metals and both fuel prices."""
    snap = {}
    try:
        for currency, value in get_rates().items():
            snap[currency] = (value, f"1 {currency}", 2)
    except Exception:
        pass
    try:
        metals = get_metal_prices()
        snap["GOLD"] = (metals["GOLD"], "Gold per tola", 0)
        snap["SILVER"] = (metals["SILVER"], "Silver per tola", 0)
    except Exception:
        pass
    try:
        fuel = get_petrol_prices()
        if "PETROL" in fuel:
            snap["PETROL"] = (fuel["PETROL"], "Petrol per litre", 2)
        if "DIESEL" in fuel:
            snap["DIESEL"] = (fuel["DIESEL"], "Diesel per litre", 2)
    except Exception:
        pass
    return snap


def check_rate_jumps(baseline):
    """Alert every user when an item has moved at least
    JUMP_THRESHOLD_PERCENT from its baseline level, then move that item's
    baseline to the new level, so a continuing trend re-alerts only after
    another full threshold move. The first snapshot only sets baselines."""
    snap = rate_snapshot()
    for name, (value, label, digits) in snap.items():
        if name not in baseline or baseline[name] <= 0:
            baseline[name] = value
            continue
        base = baseline[name]
        pct = (value - base) / base * 100
        if abs(pct) >= JUMP_THRESHOLD_PERCENT:
            direction = "jumped up" if pct > 0 else "dropped"
            text = (
                "Rate Jump Alert!\n"
                f"{label}: {base:,.{digits}f} -> {value:,.{digits}f} PKR\n"
                f"It has {direction} by {value - base:+,.{digits}f} ({pct:+.2f}%)."
            )
            for chat_id in list(users):
                try:
                    bot.send_message(int(chat_id), text)
                except Exception:
                    pass
            baseline[name] = value
    return baseline


def checker():
    alerted = {}
    jump_baseline = {}
    while True:
        try:
            if targets or portfolio:
                rates = get_rates()
                for chat_id, mine in list(targets.items()):
                    for currency, target_value in list(mine.items()):
                        key = (chat_id, currency)
                        current = rates[currency]
                        if current >= target_value and not alerted.get(key):
                            bot.send_message(
                                int(chat_id),
                                f"Rate Alert!\n"
                                f"1 {currency} = {current:.2f} PKR\n"
                                f"Your target of {target_value:.2f} PKR has been reached.",
                            )
                            alerted[key] = True
                        elif current < target_value:
                            alerted[key] = False
                for chat_id in list(portfolio.keys()):
                    pct = portfolio_pl_percent(chat_id, rates)
                    if pct is None:
                        continue
                    key = ("pl", chat_id)
                    if pct >= 5 and not alerted.get(key):
                        bot.send_message(
                            int(chat_id),
                            f"Portfolio Alert!\n"
                            f"Your holdings are in profit: {pct:+.1f}%.\n"
                            "Send /portfolio for details.",
                        )
                        alerted[key] = True
                    elif pct <= -5 and not alerted.get(key):
                        bot.send_message(
                            int(chat_id),
                            f"Portfolio Alert!\n"
                            f"Your holdings are in loss: {pct:+.1f}%.\n"
                            "Send /portfolio for details.",
                        )
                        alerted[key] = True
                    elif -5 < pct < 5:
                        alerted[key] = False
            check_rate_jumps(jump_baseline)
        except Exception:
            pass
        time.sleep(CHECK_SECONDS)


def news_checker():
    seen = set(load_json(NEWS_SEEN_FILE, []))
    first_run = True
    while True:
        try:
            items = fetch_news()
            fresh = [item for item in items if item["link"] not in seen]
            for item in items:
                seen.add(item["link"])
            save_json(NEWS_SEEN_FILE, list(seen)[-200:])
            if not first_run:
                for item in fresh[:3]:
                    key_point = news_key_point(item["title"])
                    live_line = news_live_line(item["title"])
                    text = format_news_update(item, key_point, live_line)
                    photo = fetch_news_image(item)
                    for chat_id in list(users):
                        try:
                            if photo:
                                bot.send_photo(int(chat_id), photo)
                        except Exception:
                            pass
                        try:
                            bot.send_message(int(chat_id), text)
                        except Exception:
                            pass
            first_run = False
        except Exception:
            pass
        time.sleep(NEWS_CHECK_SECONDS)


def briefing_checker():
    """Send the full rate briefing to every user at the scheduled
    Pakistan times (BRIEFING_HOURS). Sent slots are remembered in a
    file, so a restart never sends the same briefing twice."""
    sent = load_json(BRIEFING_FILE, [])
    while True:
        try:
            key = briefing_due(pkt_now(), sent)
            if key:
                text = build_briefing()
                if text:
                    for chat_id in list(users):
                        try:
                            bot.send_message(int(chat_id), text)
                        except Exception:
                            pass
                    sent.append(key)
                    save_json(BRIEFING_FILE, sent[-10:])
        except Exception:
            pass
        time.sleep(30)


def register_command_menu():
    """Register the command list with Telegram, so the menu of commands
    pops up whenever a user types / in the message field."""
    try:
        bot.set_my_commands(
            [
                telebot.types.BotCommand("start", "Welcome and help"),
                telebot.types.BotCommand("rates", "Live USD, SAR, AED and KWD rates"),
                telebot.types.BotCommand("rate", "Rate of one currency: /rate USD"),
                telebot.types.BotCommand("gold", "Gold price per tola"),
                telebot.types.BotCommand("silver", "Silver price per tola"),
                telebot.types.BotCommand("metals", "Gold and silver together"),
                telebot.types.BotCommand("petrol", "Petrol and diesel prices"),
                telebot.types.BotCommand(
                    "briefing", "Full rate briefing - all rates in one list"
                ),
                telebot.types.BotCommand(
                    "target", "Set a rate alert: /target USD 285"
                ),
                telebot.types.BotCommand("mytargets", "See your targets"),
                telebot.types.BotCommand(
                    "cleartarget", "Remove a target: /cleartarget USD"
                ),
                telebot.types.BotCommand(
                    "buy", "Record a purchase: /buy USD 100 280"
                ),
                telebot.types.BotCommand(
                    "sell", "Sell at the live rate: /sell USD 50"
                ),
                telebot.types.BotCommand(
                    "portfolio", "Your holdings with profit and loss"
                ),
                telebot.types.BotCommand(
                    "news", "Latest rate news with the story photo"
                ),
                telebot.types.BotCommand(
                    "ask", "Ask the AI analyst: /ask <question>"
                ),
                telebot.types.BotCommand(
                    "cancel", "Cancel the current guided step"
                ),
            ]
        )
    except Exception:
        pass


if __name__ == "__main__":
    register_command_menu()
    threading.Thread(target=checker, daemon=True).start()
    threading.Thread(target=news_checker, daemon=True).start()
    threading.Thread(target=briefing_checker, daemon=True).start()
    print("RateWatch AI is running. Press Ctrl+C to stop.")
    bot.infinity_polling()
