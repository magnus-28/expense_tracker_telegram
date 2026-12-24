import csv
import html
import io
import os
import re
from datetime import datetime, timedelta, timezone

import psycopg
from fastapi import FastAPI, Header, HTTPException, Query, Request
from telegram import BotCommand, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
APP_URL = os.getenv("APP_URL", "")  # Optional: e.g. https://your-bot.vercel.app

IST = timezone(timedelta(hours=5, minutes=30))

app = FastAPI()

# --- Auto-Categorization Rules ---
CATEGORY_KEYWORDS = {
    "Food": [
        "lunch", "dinner", "breakfast", "snack", "snacks", "food", "chai", "tea",
        "coffee", "zomato", "swiggy", "pizza", "burger", "momos", "biryani",
        "canteen", "cafe", "restaurant", "juice", "ice cream", "maggi", "samosa"
    ],
    "Groceries": [
        "grocery", "groceries", "milk", "bread", "eggs", "fruits", "veggies",
        "vegetables", "blinkit", "zepto", "instamart", "bigbasket", "ration", "water"
    ],
    "Travel": [
        "auto", "cab", "uber", "ola", "rapido", "metro", "bus", "train", "irctc",
        "flight", "petrol", "diesel", "fuel", "ticket", "toll", "parking", "fare"
    ],
    "Bills & Recharge": [
        "rent", "electricity", "bill", "wifi", "broadband", "recharge", "jio",
        "airtel", "vi", "gas", "cylinder", "emi", "maintenance", "phone"
    ],
    "Shopping": [
        "amazon", "flipkart", "myntra", "clothes", "shirt", "shoes", "jeans",
        "watch", "bag", "headphones", "electronics", "gadget", "gift", "shopping"
    ],
    "Entertainment": [
        "movie", "cinema", "netflix", "spotify", "prime", "youtube", "game",
        "gaming", "concert", "party", "outing", "bowling", "turf"
    ],
    "Health & Fitness": [
        "gym", "protein", "whey", "medicine", "pharmacy", "doctor", "hospital",
        "test", "clinic", "health", "creatine", "supplement", "salon", "haircut"
    ],
    "Education": [
        "book", "books", "course", "udemy", "fees", "fee", "exam", "form",
        "stationery", "pen", "notebook", "print", "printing", "xerox", "photocopy"
    ],
}


def now_ist() -> datetime:
    return datetime.now(IST)


def detect_category(item: str) -> str:
    text = item.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in keywords):
            return category
    return "Other"


# --- Database Helpers (Neon Postgres via psycopg 3) ---
def init_db():
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    type TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    detail TEXT NOT NULL,
                    category TEXT DEFAULT 'Other',
                    date TEXT NOT NULL
                )
            """)
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_tx_user_date ON transactions (user_id, date)"
            )


def add_transaction(user_id: int, tx_type: str, amount: float, detail: str, category: str = "Other"):
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO transactions (user_id, type, amount, detail, category, date) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (user_id, tx_type, amount, detail.strip(), category, now_ist().strftime("%Y-%m-%d %H:%M")),
            )


# --- Message Parser ---
PATTERN = re.compile(
    r"^(spend|lend|borrow|received|paid)\s+(?:₹|rs\.?)?\s*(\d+(?:\.\d{1,2})?)\s+(.+)$",
    re.IGNORECASE,
)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    text = update.message.text.strip()
    user_id = update.effective_user.id
    match = PATTERN.match(text)

    if not match:
        await update.message.reply_text(
            "Invalid format. Try:\n"
            "• <code>spend 250 lunch</code>\n"
            "• <code>lend 500 Rahul</code>\n"
            "• <code>borrow 1000 Amit</code>\n"
            "• <code>received 500 Rahul</code>\n"
            "• <code>paid 1000 Amit</code>",
            parse_mode="HTML",
        )
        return

    raw_type = match.group(1).lower()
    amount = float(match.group(2))
    detail = match.group(3).strip()

    type_map = {
        "spend": "spend",
        "lend": "lend",
        "borrow": "borrow",
        "received": "receive",
        "paid": "repay",
    }
    tx_type = type_map[raw_type]
    category = detect_category(detail) if tx_type == "spend" else "Debt"

    add_transaction(user_id, tx_type, amount, detail, category)

    safe_detail = html.escape(detail)
    if tx_type == "spend":
        msg = f"Recorded: <b>Spent ₹{amount:,.2f}</b> on {safe_detail} <i>[{category}]</i>"
    elif tx_type == "lend":
        msg = f"Recorded: <b>Lent ₹{amount:,.2f}</b> to {safe_detail}"
    elif tx_type == "borrow":
        msg = f"Recorded: <b>Borrowed ₹{amount:,.2f}</b> from {safe_detail}"
    elif tx_type == "receive":
        msg = f"Recorded: <b>Received ₹{amount:,.2f}</b> back from {safe_detail}"
    else:
        msg = f"Recorded: <b>Paid ₹{amount:,.2f}</b> back to {safe_detail}"

    await update.message.reply_text(msg, parse_mode="HTML")


# --- Period Report Helper ---
def build_period_report(user_id: int, date_prefix: str | None, title: str) -> str:
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            if date_prefix:
                cur.execute(
                    "SELECT type, SUM(amount) FROM transactions "
                    "WHERE user_id = %s AND date LIKE %s GROUP BY type",
                    (user_id, f"{date_prefix}%"),
                )
                totals = dict(cur.fetchall())
                cur.execute(
                    "SELECT COALESCE(category, 'Other'), SUM(amount) FROM transactions "
                    "WHERE user_id = %s AND type = 'spend' AND date LIKE %s "
                    "GROUP BY COALESCE(category, 'Other') ORDER BY SUM(amount) DESC",
                    (user_id, f"{date_prefix}%"),
                )
            else:
                cur.execute(
                    "SELECT type, SUM(amount) FROM transactions WHERE user_id = %s GROUP BY type",
                    (user_id,),
                )
                totals = dict(cur.fetchall())
                cur.execute(
                    "SELECT COALESCE(category, 'Other'), SUM(amount) FROM transactions "
                    "WHERE user_id = %s AND type = 'spend' "
                    "GROUP BY COALESCE(category, 'Other') ORDER BY SUM(amount) DESC",
                    (user_id,),
                )
            cat_rows = cur.fetchall()

    spent = float(totals.get("spend") or 0.0)
    lent = float(totals.get("lend") or 0.0) - float(totals.get("receive") or 0.0)
    borrowed = float(totals.get("borrow") or 0.0) - float(totals.get("repay") or 0.0)

    lines = [
        f"<b>{html.escape(title)}</b>",
        f"• Total Spent: <b>₹{spent:,.2f}</b>",
        f"• Net Lent (to receive): ₹{max(lent, 0):,.2f}",
        f"• Net Borrowed (to pay): ₹{max(borrowed, 0):,.2f}",
        f"• Net Debt Balance: ₹{(lent - borrowed):,.2f}",
    ]

    if cat_rows:
        lines.append("\n<b>Spending by Category:</b>")
        for cat, amt in cat_rows:
            pct = (amt / spent * 100) if spent > 0 else 0
            lines.append(f"• {html.escape(cat)}: ₹{amt:,.2f} ({pct:.0f}%)")

    return "\n".join(lines)


# --- Bot Commands ---
async def summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        build_period_report(update.effective_user.id, None, "Overall Finance Summary"),
        parse_mode="HTML",
    )


async def monthly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    month_str = context.args[0] if context.args else now_ist().strftime("%Y-%m")
    if not re.match(r"^\d{4}-\d{2}$", month_str):
        await update.message.reply_text("Use format: <code>/monthly 2026-12</code>", parse_mode="HTML")
        return
    await update.message.reply_text(
        build_period_report(update.effective_user.id, month_str, f"Monthly Summary ({month_str})"),
        parse_mode="HTML",
    )


async def yearly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    year_str = context.args[0] if context.args else now_ist().strftime("%Y")
    if not re.match(r"^\d{4}$", year_str):
        await update.message.reply_text("Use format: <code>/yearly 2026</code>", parse_mode="HTML")
        return
    await update.message.reply_text(
        build_period_report(update.effective_user.id, year_str, f"Yearly Summary ({year_str})"),
        parse_mode="HTML",
    )


async def categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(category, 'Other'), COUNT(*), SUM(amount) "
                "FROM transactions WHERE user_id = %s AND type = 'spend' "
                "GROUP BY COALESCE(category, 'Other') ORDER BY SUM(amount) DESC",
                (user_id,),
            )
            rows = cur.fetchall()

    if not rows:
        await update.message.reply_text("No expenses recorded yet.")
        return

    total = sum(r[2] for r in rows)
    lines = ["<b>All-Time Spending by Category:</b>"]
    for cat, count, amt in rows:
        pct = (amt / total * 100) if total > 0 else 0
        lines.append(f"• <b>{html.escape(cat)}</b>: ₹{amt:,.2f} ({pct:.0f}% · {count} items)")
    lines.append(f"\nTotal: <b>₹{total:,.2f}</b>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def debts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT detail, type, amount FROM transactions "
                "WHERE user_id = %s AND type IN ('lend', 'borrow', 'receive', 'repay')",
                (user_id,),
            )
            rows = cur.fetchall()

    if not rows:
        await update.message.reply_text("No lending or borrowing records found.")
        return

    balances: dict[str, float] = {}
    display_names: dict[str, str] = {}
    for person, tx_type, amt in rows:
        key = person.strip().lower()
        display_names.setdefault(key, person.strip())
        if tx_type in ("lend", "repay"):
            balances[key] = balances.get(key, 0.0) + amt
        else:
            balances[key] = balances.get(key, 0.0) - amt

    owes_you = [f"• {html.escape(display_names[k])}: ₹{v:,.2f}" for k, v in balances.items() if v > 0.01]
    you_owe = [f"• {html.escape(display_names[k])}: ₹{abs(v):,.2f}" for k, v in balances.items() if v < -0.01]

    msg = "<b>People Who Owe You:</b>\n" + ("\n".join(owes_you) or "None")
    msg += "\n\n<b>People You Owe:</b>\n" + ("\n".join(you_owe) or "None")
    await update.message.reply_text(msg, parse_mode="HTML")


async def spent_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT date, amount, detail, COALESCE(category, 'Other') FROM transactions "
                "WHERE user_id = %s AND type = 'spend' ORDER BY id DESC LIMIT 15",
                (user_id,),
            )
            rows = cur.fetchall()

    if not rows:
        await update.message.reply_text("No expenses recorded yet.")
        return

    lines = [
        f"• {dt[:10]} — ₹{amt:,.2f} ({html.escape(item)}) <i>[{html.escape(cat)}]</i>"
        for dt, amt, item, cat in rows
    ]
    await update.message.reply_text("<b>Last 15 Expenses:</b>\n" + "\n".join(lines), parse_mode="HTML")


async def all_records(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT date, type, amount, detail, COALESCE(category, 'Other') FROM transactions "
                "WHERE user_id = %s ORDER BY id DESC LIMIT 20",
                (user_id,),
            )
            rows = cur.fetchall()

    if not rows:
        await update.message.reply_text("No records found yet.")
        return

    lines = [
        f"• {dt[:10]} | <b>{t.upper()}</b> ₹{amt:,.2f} — {html.escape(detail)} <i>[{html.escape(cat)}]</i>"
        for dt, t, amt, detail, cat in rows
    ]
    await update.message.reply_text("<b>Last 20 Records (All Types):</b>\n" + "\n".join(lines), parse_mode="HTML")


async def export_csv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, date, type, amount, detail, COALESCE(category, 'Other') "
                "FROM transactions WHERE user_id = %s ORDER BY id ASC",
                (user_id,),
            )
            rows = cur.fetchall()

    if not rows:
        await update.message.reply_text("No records to export yet.")
        return

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Date", "Type", "Amount (INR)", "Detail", "Category"])
    writer.writerows(rows)

    csv_bytes = io.BytesIO(output.getvalue().encode("utf-8"))
    filename = f"expenses_{now_ist().strftime('%Y-%m-%d')}.csv"
    await update.message.reply_document(document=csv_bytes, filename=filename, caption="All recorded transactions.")


async def undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with psycopg.connect(DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, type, amount, detail FROM transactions "
                "WHERE user_id = %s ORDER BY id DESC LIMIT 1",
                (user_id,),
            )
            row = cur.fetchone()
            if row:
                cur.execute("DELETE FROM transactions WHERE id = %s", (row[0],))
    if row:
        await update.message.reply_text(
            f"Deleted last entry: <b>{row[1]}</b> ₹{row[2]:,.2f} ({html.escape(row[3])})",
            parse_mode="HTML",
        )
    else:
        await update.message.reply_text("Nothing to undo.")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>How to log transactions:</b>\n"
        "• <code>spend 250 lunch</code>\n"
        "• <code>spend 80 auto</code>\n"
        "• <code>lend 500 Rahul</code>\n"
        "• <code>borrow 1000 Amit</code>\n"
        "• <code>received 500 Rahul</code>\n"
        "• <code>paid 1000 Amit</code>\n\n"
        "Tap the <b>Menu</b> button on the left for reports and CSV exports.",
        parse_mode="HTML",
    )


def build_ptb_app() -> Application:
    ptb = Application.builder().token(TOKEN).updater(None).build()
    ptb.add_handler(CommandHandler("start", help_cmd))
    ptb.add_handler(CommandHandler("help", help_cmd))
    ptb.add_handler(CommandHandler("summary", summary))
    ptb.add_handler(CommandHandler("monthly", monthly))
    ptb.add_handler(CommandHandler("yearly", yearly))
    ptb.add_handler(CommandHandler("categories", categories))
    ptb.add_handler(CommandHandler("spent", spent_list))
    ptb.add_handler(CommandHandler("debts", debts))
    ptb.add_handler(CommandHandler("all", all_records))
    ptb.add_handler(CommandHandler("export", export_csv))
    ptb.add_handler(CommandHandler("undo", undo))
    ptb.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    return ptb


# --- FastAPI Routes for Vercel ---
@app.get("/")
async def health():
    return {"status": "ok"}


@app.get("/setup")
async def setup(request: Request, secret: str = Query(default="")):
    if WEBHOOK_SECRET and secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Invalid secret")

    init_db()
    base_url = APP_URL.rstrip("/") if APP_URL else f"https://{request.headers.get('host')}"
    webhook_url = f"{base_url}/webhook"

    ptb = build_ptb_app()
    async with ptb:
        await ptb.bot.set_webhook(
            url=webhook_url,
            secret_token=WEBHOOK_SECRET or None,
            allowed_updates=Update.ALL_TYPES,
        )
        await ptb.bot.set_my_commands([
            BotCommand("summary", "Overall summary (spent, lent, borrowed)"),
            BotCommand("monthly", "Monthly summary (e.g. /monthly 2026-12)"),
            BotCommand("yearly", "Yearly summary (e.g. /yearly 2026)"),
            BotCommand("categories", "All-time spending by category"),
            BotCommand("spent", "Last 15 expenses"),
            BotCommand("debts", "Who owes you & whom you owe"),
            BotCommand("all", "Last 20 records of all types"),
            BotCommand("export", "Download all records as CSV"),
            BotCommand("undo", "Delete the last recorded entry"),
            BotCommand("help", "Show message formats & commands"),
        ])

    return {"ok": True, "webhook": webhook_url, "db": "initialized"}


@app.post("/webhook")
async def webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    if WEBHOOK_SECRET and x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")

    data = await request.json()
    ptb = build_ptb_app()
    async with ptb:
        update = Update.de_json(data, ptb.bot)
        if update:
            await ptb.process_update(update)

    return {"ok": True}