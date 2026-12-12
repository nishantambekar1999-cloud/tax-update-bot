# APAC & Middle East tax update bot (Telegram)

A free bot that checks about 48 tax sources every hour and sends new items to your Telegram:
tax authorities (LHDN, IRD HK, ZATCA, UAE MoF/FTA, Qatar GTA, DJP, RD Thailand, STA China and more),
tax tribunals and courts (SG Tax Boards, LHDN tax cases, GSZTCC, ITAT, Philippine CTA),
OECD and Pillar Two pages and trackers, and keyword-filtered news searches for every country.

- **Cost:** free. It runs on GitHub Actions (a private repo gets 2,000 free minutes a month; this uses about 700).
- **Your time:** about 10 minutes, once.
- 🔴 items are sent one by one straight away (core-five, India and OECD/Pillar Two items).
  Everything else arrives as one grouped message per hour.
- Every Monday you get a source-health message listing sources that have stopped working.
- The first run only memorises what is already published. Alerts start from the second run.

## One-time setup (10 minutes)

1. **Create the bot.** In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username
   ending in `bot`. BotFather replies with a **token**. Keep it private; do not paste it into chats.
2. **Start the bot.** Open your new bot, press **Start** and send it any message (for example `hi`).
3. **Get your chat id.** In a browser, open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` (put your token in place of `<YOUR_TOKEN>`).
   Find `"chat":{"id":` and copy the number after it.
4. **Add two secrets to the GitHub repo.** Repo → **Settings** → **Secrets and variables** → **Actions** →
   **New repository secret**:
   - `TELEGRAM_BOT_TOKEN` = the token from step 1
   - `TELEGRAM_CHAT_ID` = the number from step 3
5. **Test it.** Repo → **Actions** → **Tax update monitor** → **Run workflow**, set mode to `test`, run.
   You should get "Tax update bot is connected" in Telegram.
6. **Turn it on.** Run the workflow once more with mode `normal`. From then on it runs every hour by itself.

## Free extras worth adding directly (no bot needed)

- Join IRAS on Telegram: https://t.me/irassg and Cambodia GDT: https://t.me/gdtcambodianews
- Email alerts: IRAS eAlerts (https://www.iras.gov.sg/subscribe-to-iras-ealerts),
  EY Global Tax News (https://globaltaxnews.ey.com/register), KPMG TaxNewsFlash (https://kpmg.com/us/en/subscription.html)
- Follow on X with notifications: @MOFUAE, @tax_qatar, @Zatca_Care, @IncomeTaxIndia

## Changing what it watches

- `sources.yaml` lists every source. Add a line to watch a new feed or page; delete a line to stop.
  `filter: all` sends every new item, `filter: keywords` sends only items matching `keywords.yaml`.
- `keywords.yaml` holds the topic keywords (WHT, TP, Pillar Two, treaties, SST/GST/VAT, e-invoicing,
  Zakat, RHQ, rulings, case law) and the "urgent" terms that trigger an immediate 🔴 alert.
- To pause: Actions → Tax update monitor → **⋯** → Disable workflow.

## Known limits

- Some government sites block automated visitors or need a full browser (ZATCA, UAE FTA and Bahrain NBR
  did so during research). If a source keeps failing, the Monday health message names it; rely on that
  authority's X account or a Big 4 alert instead.
- Listing-page monitoring sends new **links**. A page that only edits text in place is not caught.
- No AI summaries in this free version; each alert is the headline plus the source link.
  Summaries can be added later with an Anthropic API key (about $1-3 a month).
- Sources outside the core countries were not all link-checked; the health report will show which work.
