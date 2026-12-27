# OrderBol

**Live demo:** https://orderbol.onrender.com

Order intake for Indian distributors. Retailers send orders the way they already do — a
code-mixed voice note, a quick text, or a photo of a handwritten slip — and OrderBol turns
each one into a clean, catalog-matched order sheet, asking for clarification instead of
guessing when a product or quantity is unclear.

Built for the Sarvam AI Year-End Hackathon (Dec 2026).

## The problem

Distributors in FMCG, pharma and hardware take most retailer orders as WhatsApp voice notes,
phone calls and photos of handwritten slips, usually in a mix of Hindi, Tamil, Kannada or
Marathi with English brand names. Someone has to replay each one and retype it into Tally or
Excel. It is slow, and ambiguous items — which pack size, how many — cause costly errors.

## What it does

1. Accepts a voice note, a typed message, or a photo of a handwritten slip
2. Transcribes or reads it, keeping mixed-language text intact
3. Extracts the ordered items and matches each to the distributor's catalog
4. Flags anything ambiguous and asks a short clarifying question — it never guesses a pack size
5. Takes the retailer's spoken or typed answer and updates the order
6. Checks the order against the retailer's credit limit and outstanding balance, flagging any that would cross it
7. Reads the order back to the retailer in their own language — and when the order is over the credit limit, the read-back asks for payment before confirming
8. Exports the approved order as a CSV order sheet, and posts its value to the retailer's running balance

## Sarvam AI products used

| Product | Role in OrderBol |
|---|---|
| **Saaras v4** | Speech-to-text for code-mixed voice notes (`codemix` mode) |
| **Sarvam-105B** | Order extraction, catalog matching and clarification questions |
| **Document AI** (Sarvam Vision) | Reading photos of handwritten order slips |
| **Bulbul v4 Flash** | Voice read-back in the retailer's own language (Hindi, English, Tamil, Kannada, Marathi), including a credit-hold payment prompt |

## Retailer credit ledger

Each retailer carries a credit limit and an outstanding balance. Before an order is approved,
OrderBol shows the limit, the current balance and what it would become, and flags any order
that would push the retailer over their limit for owner review. Approving an order posts its
value to the balance and records it in the retailer's order history, so repeat orders and
credit exposure build up over time. Credit discipline is the number-one working-capital
problem for Indian distributors, who extend informal credit (*udhaar*) to every retailer.

The ledger and the voice read-back work together: when an order would cross the limit, the
Bulbul read-back automatically tells the retailer — in their own language — that a payment is
needed before the order can ship. That turns a routine confirmation call into automated,
multilingual credit collection.

## Why this matters (business case)

Indian FMCG distribution runs on two things that software rarely handles together: orders in
many spoken languages, and a web of informal credit. A single distributor serves hundreds of
retailers, takes orders by voice and paper, and carries lakhs of rupees in *udhaar* at any
time. Order-entry errors cost margin; over-extended credit ties up the cash the business runs
on.

OrderBol is a distributor copilot that attacks both at once:

- **Faster, cleaner order capture** — voice, text and handwritten slips in five languages become catalog-matched order sheets, with clarification instead of guesswork.
- **Credit control at the point of order** — every order is checked against the retailer's limit before it ships, so exposure is managed as it is created, not discovered at month-end.
- **Automated, multilingual collection** — the retailer hears a payment request in their own language whenever an order is over limit, without the distributor making a call.

The wedge is a small catalog and a handful of retailers; with a database (next on the roadmap), the
moat will be the order and credit history built up per retailer. The same loop extends to
pharma, agri-inputs and hardware distribution, each with the same language-plus-credit problem.

## Languages

Handles orders in Hindi, Tamil, Kannada, Marathi and English, including code-mixed speech
(Hinglish, Tanglish). The order desk can be filtered by language, and the Bulbul read-back is
generated in the retailer's own language with a matching persona voice, so the confirmation
the retailer hears is in the language they ordered in.

## Tech stack

Python, Streamlit, and the Sarvam AI Python SDK. Audio is decoded and cleaned with ffmpeg,
noisereduce and scipy. Deployed on Render.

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
python test_key.py             # prints a Hindi greeting if the key works
streamlit run app.py
```

Open http://localhost:8501.

A command-line version is available for quick tests:

```bash
python phase1_pipeline.py --text "3 box maggi aur 2 bag tata namak"
```

## How to use the desk

Open a sample order and press **Process order**, or add your own via **Add a retailer order**
(record, upload audio, slip photo, or text). Answer any clarification prompts, play the voice
read-back, approve the order, then download the CSV.

## Project layout

| File | Purpose |
|---|---|
| `app.py` | Streamlit order desk (feed, workspace, credit panel, actions) |
| `core.py` | Order logic: audio, transcription, extraction, credit check, read-back, slip reading |
| `phase1_pipeline.py` | Command-line pipeline for quick tests |
| `catalog.json` | Sample distributor catalog |
| `retailers.json` | Sample retailer ledger: credit limits, balances and order history |

## Known limitations

- The catalog, the four sample orders and the retailer ledger are synthetic test data.
- Orders and the ledger are held only for the browser session; there is no database yet, so balances reset when the service restarts.
- Tally/ERP export is a CSV download; the read-back plays on screen rather than calling the retailer.
- On Render's free tier the service sleeps after inactivity and takes about a minute to wake.

## Roadmap

A database behind the ledger, WhatsApp Business intake, direct Tally/Busy export, and a
per-retailer alias memory so the catalog match sharpens with every order processed.
