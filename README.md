# OrderBol (v4)

Turns retailers' code-mixed voice notes and text messages into catalog-matched order sheets
for distributors, using Saaras v4, Sarvam-105B and Bulbul v4 Flash. The catalog is sample data.

## Run
1. `python -m venv venv`
2. Activate: `venv\Scripts\activate` (Windows) or `source venv/bin/activate` (Mac/Linux)
3. `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and add your key
5. `python test_key.py` should print a Hindi greeting
6. `streamlit run app.py`

Command line: `python phase1_pipeline.py --text "3 box maggi aur 2 bag tata namak"`

## Deploy on Render
- Build: `pip install -r requirements.txt`
- Start: `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
- Environment variable: `SARVAM_API_KEY`

## Files
`app.py` dashboard, `core.py` order logic, `phase1_pipeline.py` command line, `catalog.json` products.

## Not built yet
Photos of handwritten slips (Sarvam Vision).
