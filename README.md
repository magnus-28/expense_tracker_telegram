# Telegram Expense & Budget Tracker Bot

Tracks spending (with auto-categories), lending, borrowing, and repayments via Telegram webhooks on Vercel + Neon Postgres.

## Environment Variables (set in Vercel)
- `TELEGRAM_BOT_TOKEN`
- `DATABASE_URL`
- `WEBHOOK_SECRET`

## Commands
- `/summary`, `/monthly`, `/yearly`, `/categories`, `/spent`, `/debts`, `/all`, `/export`, `/undo`, `/help`