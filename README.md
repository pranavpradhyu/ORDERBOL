# OrderBol

**Live demo:** https://orderbol.onrender.com

Order intake and *udhaar* credit copilot for Indian FMCG distributors. Retailers send orders
the way they already do — a code-mixed voice note, a quick text, or a photo of a handwritten
slip — and OrderBol turns each one into a clean, catalog-matched order sheet, checks credit
limits before dispatch, speaks back in the retailer's own language, and exports directly to
CSV or TallyPrime XML.

Built for the Sarvam AI Year-End Hackathon (Dec 2026).

## Try it in one minute

1. Open the live demo (the free server can take about a minute to wake up).
2. Press **Add sample voice note**, then **Process order**.
3. The retailer didn't say which pack, so OrderBol asks. Pick one.
4. Press **Approve order** to get the WhatsApp confirmation, GST proforma invoice and pay QR.

The pay QR uses a demo UPI ID, so please don't pay it. All retailers and balances are sample data.

## The problem

Distributors in FMCG, pharma and hardware take most retailer orders as WhatsApp voice notes,
phone calls and photos of handwritten slips, usually in a mix of Hindi, Tamil, Kannada or
Marathi with English brand names. Someone has to replay each one and retype it into Tally or
Excel. It is slow, ambiguous items cause costly wrong-pack dispatches, and informal credit
(*udhaar*) quietly piles up until month-end.

## What it does

1. Accepts a voice note, a typed message, or a photo of a handwritten slip
2. Transcribes or reads it, keeping mixed-language text intact
3. Extracts ordered items with phonetic typo tolerance (`srf excel`, `partune oail`, `biscoth`) and matches them to the catalog
4. Flags ambiguous items and asks a short clarifying question — a deterministic guard in code refuses to keep any pack-size guess, so it never ships the wrong pack — and shows available catalog items when something is not stocked
5. Learns each retailer's usual pack-size preferences over time so repeat orders skip the clarification (a learned pack is honoured and not re-questioned)
6. Checks the order against the retailer's credit limit and outstanding balance, flagging over-limit orders and letting staff log incoming UPI/cash payments inline to clear holds
7. Reads the order back in the retailer's own language via Bulbul v4 Flash (including an over-limit payment prompt) and generates a copy-ready WhatsApp confirmation — also in the retailer's own language
8. Prices each order with its GST slab, generates a GST proforma invoice and a warehouse dispatch note, and shows the distributor's gross margin on the order
9. Exports single or bulk approved orders as CSV or TallyPrime-compatible Sales Order XML, and tracks total receivables and approved margin across all retailers
10. Ages receivables into 0-30 / 31-60 / 60+ day buckets and clears the oldest udhaar first (FIFO) when a payment is logged, so overdue balances are visible at a glance
11. Suggests basket-lift add-ons — items the retailer usually buys but left out this time — to raise the average order value
12. Rolls up an end-of-day summary: orders booked, order value, GST on the day's orders, and payments collected
13. **Collection desk:** for any retailer whose udhaar is overdue (31+ days), generates a courteous payment reminder, translates it into the retailer's language (Sarvam Translate) and voices it (Bulbul), and attaches a **1-tap UPI pay QR** for the exact dues — the "get paid" counterpart to taking the order
14. **1-tap UPI payment:** both the collection reminder and the GST proforma invoice carry a `upi://pay` QR / link pre-filled with the exact amount, so the retailer pays in GPay/PhonePe/Paytm — the replacement for the retired P2P collect request (enter your own UPI ID under *Your business name & UPI ID*; blank uses a demo ID. The app does not confirm payments, so record them by hand)
15. **Industry mode switcher:** the same engine runs on three sample catalogs — FMCG / Kirana, Pharma stockist (Crocin 500 vs 650 strength guard), and Hardware & electricals (Finolex 1.5 vs 2.5 sqmm wire, CPVC vs PVC pipe guard) — showing it is a horizontal order-and-collection engine, not a single-catalog kirana demo
16. **One-tap WhatsApp:** confirmations, payment requests and reminders open in WhatsApp with the text already typed. Staff choose the chat and press send; nothing is sent automatically
17. **Translate and hear:** any confirmation, payment request or reminder can be written in 22 Indian languages and played aloud. Bulbul speaks 10 of them (and English) natively; for the other 12, the text is in the retailer's language and the audio is the same message in Hindi, labelled as such on screen

Note: the pharma/hardware catalogs are small samples to prove the engine is catalog-agnostic; batch/expiry tracking, free-goods scheme math and part-number lookup are future per-vertical config, not yet built. Voice cloning (owner-voice reminders) was considered but left out — the Instant Voice Cloning API wasn't verified against a live key, so it isn't wired in.

## Languages

Order replies, clarification questions and voice read-back are available in 10 Indian languages plus English
(the languages Bulbul speaks). Bengali, Telugu, Gujarati, Malayalam, Punjabi and Odia use native
script; Hindi, Tamil, Kannada and Marathi are currently written in English letters. For the **written**
confirmation, Sarvam Translate extends reach to all 22 Indian languages plus English on demand.

| Written and spoken in the same language | Written in the language, spoken in Hindi (no Bulbul voice yet) |
|---|---|
| Hindi, Bengali, Tamil, Telugu, Kannada, Malayalam, Marathi, Gujarati, Punjabi, Odia, English | Assamese, Urdu, Sindhi, Konkani, Nepali, Sanskrit, Maithili, Dogri, Bodo, Manipuri, Santali, Kashmiri |

The hand-written template wording has not yet been reviewed by native speakers, and neither have
the translations. On 29 December 2026 one test message was translated into all 22 Indian languages, and voiced in all 11
Bulbul languages, on the live API without errors. If a v4 Flash voice is rejected, the app uses Bulbul v3's Shubh in the same language, then the default voice.
Receivables aging and the end-of-day totals use India time (Asia/Kolkata), not the server's UTC clock.

## Sarvam AI products used

| Product | Role in OrderBol |
|---|---|
| **Saaras v4** | Speech-to-text for code-mixed voice notes (`codemix` mode) |
| **Sarvam-105B** | Typo-resilient order extraction, catalog matching, clarification & reply resolution |
| **Document AI** (Sarvam Vision) | Reading photos of handwritten order slips |
| **Bulbul v4 Flash** (v3 as backup) | Native-language voice read-back (Hindi, Bengali, Telugu, Marathi, Tamil, Gujarati, Kannada, Malayalam, Punjabi, Odia, English) with `enable_preprocessing=True` and credit-hold payment prompts |
| **Sarvam Translate** (`sarvam-translate:v1`) | On-demand translation of the confirmation/payment message into any of 22 Indian languages + English, so the written reach goes beyond the 10 Indian languages Bulbul can speak |

## What we fixed from the Stranger Test (Day 4)

- **Catalog guidance on unmatched items:** When a first-time tester ordered items outside the catalog (milk, chocolates), the app now lists available catalog SKUs and prices inline, plus shows stocked brands in the order intake form.
- **Phonetic typo resilience:** Added common Indian phonetic spelling aliases (`partune`, `oail`, `srf`, `biscoth`, `shabun`) and tuned the extraction prompt.
- **Clearer clarification UX:** Added an inline hint explaining that users can either speak/type an answer or pick directly from the dropdown.

## Final-day polish (Day 5)

- A spoken sample order and a one-line guide, so a first-time visitor can see the voice flow without a microphone.
- The sample clip is generated by Bulbul once and reused, so repeat visitors don't spend API credits on it.
- The top "Language" filter is now labelled "Show orders in", because it was mistaken for the order's language.
- A real handwritten slip showed "4 packet colgate" as not in the catalog, although Colgate is stocked by the dozen. A code check now matches it, and packets are priced against the dozen. Every word and size must fit, so an unstocked strength or product still isn't matched.
- A crossed-out line on that slip was counted. Struck-out text is now left out when Document AI marks it, and a line read twice is counted once, with a note asking staff to check the photo.
- Translated messages can now be played aloud as well as read.

## Reliability

- **Order extraction retries:** The model is asked up to three times for valid JSON (with more output room), so an occasional malformed reply no longer fails an order in front of the user.
- **Deterministic pack-size guard:** Pack-size resolution does not rely on the prompt alone — a code check re-derives, from the catalog, whether the retailer actually named a pack. A pack they named always wins (even over the model's guess); if they named none, a saved preference fills the gap; if there is nothing to go on, it forces a clarification rather than guessing.
- **One figure for money:** Credit exposure, receivables, the approval balance, and every collection message (WhatsApp, voice read-back, dispatch note) use the same GST-inclusive payable, so the amount asked for never under- or over-states what the retailer actually owes.

## Business case & moat

Voice and WhatsApp order intake for Indian distributors is a crowded space, and udhaar reminders are common in ledger apps (OkCredit, Khatabook) and receivables tools (CredFlow). But most WhatsApp order desks stop at Hindi, English and Hinglish, and the heavy brand-side DMS suites are built for manufacturers, not the small distributor. OrderBol's focus is the gap between them: code-mixed intake (voice, text, handwritten slip) *and* spoken payment reminders across regional languages — Tamil, Kannada, Telugu, Malayalam, Bengali, Odia and more — with each order credit-checked before a person approves it, and a deterministic guard that asks about an unclear pack size instead of guessing. The vernacular depth and the human-in-the-loop are the wedge; the lasting moat would come later from two-way Tally/Marg sync, live WhatsApp Business API intake, and compounding per-retailer history.

- **Wedge:** Zero behavior change for kirana stores — they keep sending voice notes, texts, and paper slips in their own language.
- **Get-paid loop:** The collection desk turns the aging ledger into action — a reminder for each overdue retailer, translated and voiced in their language, ready to forward on WhatsApp.
- **Working-capital protection:** Credit checks at the point of order + inline payment logging + automated multilingual payment prompts protect distributor cash flow, with total receivables and 0-30 / 31-60 / 60+ day aging tracked across all retailers and oldest-first (FIFO) payment settlement.
- **Order-value growth:** Basket-lift suggestions surface the items a retailer usually buys but skipped this time, and a one-tap reorder of their usual list, both nudging average order value up.
- **Daily control:** An end-of-day summary gives the distributor orders booked, value, GST, and cash collected in one view.
- **Margin visibility:** Every order shows the distributor's gross margin, so the desk can see profitability per order and in aggregate — not just top-line value.
- **GST-ready billing:** SKU-wise GST slabs (the post-22-September-2025 GST 2.0 rates) produce a proforma invoice out of the box, matching how Indian B2B distribution actually bills.
- **Workflow fit:** Bulk CSV, GST proforma invoices, dispatch notes and TallyPrime Sales Order XML exports plug straight into existing Indian distributor accounting and warehouse setups.
- **Compounding moat:** Per-retailer alias preferences, order history, and credit behavior accrue with every order.

> Notes on the accounting exports:
> - The TallyPrime XML imports as Sales Order vouchers and now carries a per-line rate and a balancing `Output GST` ledger, so the voucher totals tie out. The stock items and ledgers must already exist in the company file (standard Tally import behaviour), and a real filing would split GST into CGST/SGST/IGST.
> - The GST proforma is an order-stage document, not a filed tax invoice. GST rates are the GST 2.0 slabs effective 22 September 2025; the exact slab for a SKU depends on its HSN code, so verify against current CBIC notifications before real-world billing.

## Run locally

```bash
python -m venv venv
venv\Scripts\activate          # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file with your Sarvam key:

```
SARVAM_API_KEY=your_key_here
```

Then verify the key and start the app:

```bash
python test_key.py
streamlit run app.py
```

Open http://localhost:8501.

Command-line quick test:

```bash
python phase1_pipeline.py --text "3 box maggi aur 2 bag tata namak"
```

## Project layout

| File | Purpose |
|---|---|
| `app.py` | Streamlit order desk (feed, workspace, credit ledger + aging, payment collection, basket-lift, GST/margin, end-of-day summary, Tally/CSV/invoice/dispatch export, business KPIs) |
| `core.py` | Order logic: audio, transcription, extraction + retry, pack-size guard, credit check, receivables aging + FIFO payments, upsell, GST invoice & margin, Tally XML, dispatch note, WhatsApp reply, read-back, slip reading |
| `phase1_pipeline.py` | Command-line pipeline for quick tests |
| `test_key.py` | Quick Sarvam API key verification script |
| `catalog.json` | Sample FMCG catalog with phonetic aliases, GST slabs and distributor cost |
| `catalog_pharma.json` / `catalog_hardware.json` | Sample catalogs for the pharma and hardware modes (same schema) |
| `retailers.json` | Sample retailer ledger: credit limits, balances, dated open invoices (aging), preferences, and order history with SKUs |
