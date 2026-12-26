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
6. Reads the confirmed order back to the retailer as audio
7. Exports the approved order as a CSV order sheet

## Sarvam AI products used

| Product | Role in OrderBol |
|---|---|
| **Saaras v4** | Speech-to-text for code-mixed voice notes (`codemix` mode) |
| **Sarvam-105B** | Order extraction, catalog matching and clarification questions |
| **Document AI** (Sarvam Vision) | Reading photos of handwritten order slips |
| **Bulbul v4 Flash** | Voice read-back of the order for confirmation |

## Languages

Handles orders in Hindi, Tamil, Kannada, Marathi and English, including code-mixed speech
(Hinglish, Tanglish). The order desk can be filtered by language.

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
| `app.py` | Streamlit order desk (feed, workspace, actions) |
| `core.py` | Order logic: audio, transcription, extraction, read-back, slip reading |
| `phase1_pipeline.py` | Command-line pipeline for quick tests |
| `catalog.json` | Sample distributor catalog |

## Known limitations

- The catalog and the four sample orders are synthetic test data.
- Orders are held only for the browser session; there is no database yet.
- Tally/ERP export is a CSV download; the read-back plays on screen rather than calling the retailer.
- On Render's free tier the service sleeps after inactivity and takes about a minute to wake.

## Roadmap

WhatsApp Business intake, direct Tally/Busy export, saved order history, and a per-retailer
alias memory so the catalog match sharpens with every order processed.
