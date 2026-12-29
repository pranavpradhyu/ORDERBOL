"""Order logic shared by the dashboard (app.py) and the command line (phase1_pipeline.py)."""
import base64                                    # decode the audio Bulbul sends back
import datetime                                  # dates for Tally XML vouchers
import io                                        # build WAV files in memory
import json                                      # read the catalog and the model's JSON
import os                                        # environment variables and file paths
import re                                        # normalise retailer names
import subprocess                                # run ffmpeg
import tempfile                                  # short-lived copy of the uploaded audio
import time                                      # wait between slip-reading status checks
import urllib.request                            # download the slip-reading result
import zipfile                                   # the result arrives as a ZIP
from xml.sax.saxutils import escape as xml_esc   # safe XML text for Tally export
from zoneinfo import ZoneInfo                    # business day in India time, not server UTC

import imageio_ffmpeg                            # ships an ffmpeg program, so nothing to install by hand
import noisereduce as nr                         # spectral noise reduction
import numpy as np                               # audio samples are numpy arrays
import soundfile as sf                           # write WAV data
from dotenv import load_dotenv                   # read the .env file
from sarvamai import SarvamAI                    # Sarvam's official SDK
from scipy.signal import butter, sosfilt         # high-pass filter

load_dotenv()                                    # load .env into the environment

SAMPLE_RATE = 16000                              # 16 kHz mono is enough for speech
MAX_CHUNK_SECONDS = 29                           # REST speech-to-text takes up to 30 s per request
HERE = os.path.dirname(os.path.abspath(__file__))  # folder containing this file


def get_client():
    """Create the Sarvam client, accepting either name for the key."""
    key = os.getenv("SARVAM_API_KEY") or os.getenv("SARVAMAI_API_KEY")
    if not key:
        raise RuntimeError("Set SARVAM_API_KEY in your .env file.")
    return SarvamAI(api_subscription_key=key)


INDUSTRIES = {                                                           # the same engine, three sample catalogs
    "fmcg": "FMCG / Kirana",
    "pharma": "Pharma stockist",
    "hardware": "Hardware & electricals",
}


def load_catalog(industry="fmcg"):
    """Read the catalog for an industry (fmcg -> catalog.json, else catalog_<industry>.json)."""
    fname = "catalog.json" if industry == "fmcg" else f"catalog_{industry}.json"
    path = os.path.join(HERE, fname)
    if not os.path.exists(path):                                         # unknown industry: fall back to FMCG
        path = os.path.join(HERE, "catalog.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def catalog_summary(catalog):
    """Short human-readable list of available products for first-time users."""
    return [f"{c['name']} (Rs {c['price_per_unit']:,}/{c['unit']})" for c in catalog]


def keyterms(catalog):
    """Product words that help speech recognition (the API accepts at most 50)."""
    terms = [c["brand"] for c in catalog]
    terms += [a for c in catalog for a in c["aliases"]]
    seen, out = set(), []
    for t in terms:                                                      # dedupe case-insensitively
        key = t.lower()                                                  # so 'Parle-G' and 'parle-g' do not both take a slot
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out[:50]                                                      # keep every phonetic typo inside the 50-term limit


# ---------- Retailers, credit & alias memory (Phase 3 + Phase 4) ----------
def normalize_name(name):
    """A retailer key that ignores case and extra spaces, so 'Gupta & Sons ' matches 'gupta & sons'."""
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def load_retailers():
    """Read retailers.json and key each retailer by its normalised name."""
    with open(os.path.join(HERE, "retailers.json"), encoding="utf-8") as f:
        data = json.load(f)
    for r in data:
        r.setdefault("preferences", {})
        r.setdefault("history", [])
        r.setdefault("reorder", "")
        r.setdefault("open_invoices", [])                                # dated unpaid lots, for aging
    return {normalize_name(r["name"]): r for r in data}


def priced_total(rows):
    """Sum the estimated line totals, ignoring lines we could not price."""
    return sum(r["Est. Total (Rs)"] or 0 for r in rows)


def credit_status(retailer, amount):
    """Judge whether an order of this amount fits the retailer's remaining credit."""
    if retailer is None:
        return {
            "level": "new",
            "message": "New retailer - no credit history",
            "limit": 0,
            "outstanding": 0,
            "available": 0,
            "amount": amount,
            "new_balance": amount,
            "over_by": 0,
        }
    limit = retailer.get("credit_limit", 0)
    outstanding = retailer.get("outstanding", 0)
    available = limit - outstanding
    new_balance = outstanding + amount
    over_by = max(0, new_balance - limit)
    if new_balance > limit:
        level, message = "block", f"Over credit limit by Rs {over_by:,.0f}"
    elif limit and new_balance > 0.9 * limit:
        level, message = "warn", "Near credit limit (over 90% used)"
    else:
        level, message = "ok", "Within credit limit"
    return {
        "level": level,
        "message": message,
        "limit": limit,
        "outstanding": outstanding,
        "available": available,
        "amount": amount,
        "new_balance": new_balance,
        "over_by": over_by,
    }


def record_payment(retailer, amount):
    """Log an incoming payment (UPI/Cash), clearing the oldest unpaid invoices first (FIFO)."""
    paid = max(0, float(amount or 0))
    if not retailer or paid <= 0:
        return 0
    applied = min(paid, retailer.get("outstanding", 0))
    lots = sorted(retailer.get("open_invoices", []), key=lambda l: l.get("date", ""))  # oldest first
    remaining = paid
    for lot in lots:                                                     # knock down the oldest udhaar first
        if remaining <= 0:
            break
        take = min(remaining, lot.get("amount", 0))
        lot["amount"] = round(lot.get("amount", 0) - take, 2)
        remaining -= take
    retailer["open_invoices"] = [l for l in lots if l.get("amount", 0) > 0.009]
    retailer["outstanding"] = round(max(0, retailer.get("outstanding", 0) - paid), 2)
    return applied


def add_invoice(retailer, amount, date):
    """Record a newly approved order as a dated open invoice (feeds credit and aging)."""
    retailer.setdefault("open_invoices", []).append({"date": date, "amount": round(amount, 2)})


def _days_old(date_str, today):
    try:
        return (today - datetime.date.fromisoformat(date_str)).days
    except (TypeError, ValueError):
        return 0


def today_ist():
    """Business date in India (Asia/Kolkata), so aging and the day's totals don't flip on UTC server time."""
    try:
        return datetime.datetime.now(ZoneInfo("Asia/Kolkata")).date()
    except Exception:
        return datetime.date.today()


def oldest_overdue_days(retailer, today=None):
    """Age in days of the retailer's oldest unpaid invoice lot, or None if there are no dated lots."""
    today = today or today_ist()
    ages = [_days_old(l.get("date"), today)
            for l in (retailer or {}).get("open_invoices") or [] if l.get("amount", 0) > 0.009]
    return max(ages) if ages else None


def aging_buckets(retailer, today=None):
    """Split a retailer's outstanding udhaar into 0-30 / 31-60 / 60+ day buckets."""
    today = today or today_ist()
    buckets = {"0-30": 0.0, "31-60": 0.0, "60+": 0.0}
    lots = (retailer or {}).get("open_invoices") or []
    if not lots:                                                         # no dated lots: treat all as current
        buckets["0-30"] = (retailer or {}).get("outstanding", 0)
        return buckets
    for lot in lots:
        days, amt = _days_old(lot.get("date"), today), lot.get("amount", 0)
        key = "0-30" if days <= 30 else "31-60" if days <= 60 else "60+"
        buckets[key] += amt
    return {k: round(v, 2) for k, v in buckets.items()}


def suggest_addons(retailer, current_skus, catalog, limit=3):
    """Basket-lift: brands this retailer usually buys whose brand is not already in the current order."""
    by_id = {c["sku_id"]: c for c in catalog}
    seen_brands = {by_id[s]["brand"] for s in current_skus if s in by_id}  # a brand in the cart is covered
    out = []
    for h in (retailer or {}).get("history", []):                        # newest history first
        for s in h.get("skus", []):
            if s in by_id and by_id[s]["brand"] not in seen_brands:
                seen_brands.add(by_id[s]["brand"])                       # one suggestion per brand
                out.append(by_id[s]["name"])
    return out[:limit]


# ---------- Audio ----------
def decode_audio(data, suffix):
    """Turn any phone format (m4a, ogg, opus, mp3, wav) into 16 kHz mono samples."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "input" + suffix)
        with open(path, "wb") as f:
            f.write(data)
        run = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", path,
             "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"],
            capture_output=True)
    if run.returncode != 0 or not run.stdout:
        raise ValueError("Could not read this audio file.")
    return np.frombuffer(run.stdout, dtype=np.float32)


def denoise(samples):
    """Remove low rumble below 80 Hz, then reduce background noise."""
    sos = butter(4, 80, btype="highpass", fs=SAMPLE_RATE, output="sos")
    filtered = sosfilt(sos, samples)
    return nr.reduce_noise(y=filtered, sr=SAMPLE_RATE, prop_decrease=0.85, stationary=False)


def to_wav(samples):
    """Pack samples into WAV bytes."""
    buf = io.BytesIO()
    sf.write(buf, samples, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def split_audio(samples):
    """Cut long audio into pieces under 30 s, cutting at the quietest moment."""
    limit = MAX_CHUNK_SECONDS * SAMPLE_RATE
    window = SAMPLE_RATE // 5
    pieces = []
    while len(samples) > limit:
        search = samples[limit - 5 * SAMPLE_RATE:limit]
        energy = [np.abs(search[i:i + window]).mean()
                  for i in range(0, len(search) - window + 1, window)]
        cut = limit - 5 * SAMPLE_RATE + int(np.argmin(energy)) * window + window // 2
        pieces.append(samples[:cut])
        samples = samples[cut:]
    pieces.append(samples)
    return pieces


def transcribe(client, samples, catalog):
    """Send each piece to Saaras and join the text."""
    texts = []
    for piece in split_audio(samples):
        resp = client.speech_to_text.transcribe(
            file=("note.wav", to_wav(piece), "audio/wav"),
            model="saaras:v4",
            mode="codemix",
            keyterms=keyterms(catalog))
        texts.append((resp.transcript or "").strip())
    text = " ".join(t for t in texts if t)
    if not text:
        raise ValueError("No speech was detected in this audio.")
    return text


# ---------- Order extraction ----------
def _obj(props):
    """Shorthand for a strict JSON-schema object where every field is required."""
    return {"type": "object", "properties": props,
            "required": list(props), "additionalProperties": False}


STRING = {"type": "string"}
SCHEMA = _obj({
    "clean_context": STRING,
    "english_translation": STRING,
    "ignored_noise": {"type": "array", "items": STRING},
    "items": {"type": "array", "items": _obj({
        "spoken_text": STRING,
        "qty": {"type": "number"},
        "unit": STRING,
        "status": {"type": "string", "enum": ["matched", "needs_clarification", "unmatched"]},
        "sku_id": STRING,
        "candidates": {"type": "array", "items": STRING},
        "clarification_question": STRING})},
})


# Per-industry wording for the extraction prompt (the pipeline is otherwise identical).
_INDUSTRY_HINTS = {
    "fmcg": ("an Indian FMCG distributor", "e.g. Parle-G Rs 5 vs Rs 20",
             "'srf excel', 'partune oail', 'biscoth', 'detol shabun'"),
    "pharma": ("an Indian pharma distributor / medical stockist", "e.g. Crocin 500mg vs 650mg",
               "'crosin', 'augmentin', 'pantop', 'dollo'"),
    "hardware": ("an Indian hardware & electricals distributor", "e.g. 1.5 sqmm vs 2.5 sqmm wire, or CPVC vs PVC pipe",
                 "'finolex taar', 'anchor switch', 'cpvc pipe'"),
}


def extract_order(client, text, catalog, retailer_prefs=None, industry="fmcg"):
    """Ask Sarvam-105B for the order lines, tolerating phonetic typos and respecting retailer memory."""
    who, pack_eg, typo_eg = _INDUSTRY_HINTS.get(industry, _INDUSTRY_HINTS["fmcg"])
    pref_note = ""
    if retailer_prefs:
        pref_note = (
            "\nRETAILER USUAL PREFERENCES (use only when the retailer did not specify a pack size):\n"
            + json.dumps(retailer_prefs, ensure_ascii=False)
        )
    system = (
        f"You take orders for {who}. Ignore greetings, chatter and filler. "
        f"Retailers often type or speak with heavy phonetic misspellings (e.g. {typo_eg}). "
        "Match phonetic/close misspellings to the right brand in the catalog. "
        "Also give an English translation of the message.\n"
        "Exactly one SKU fits: status 'matched' and its sku_id.\n"
        f"Several SKUs fit ({pack_eg}) and no retailer preference applies: "
        "status 'needs_clarification', sku_id '', list them in candidates, ask a short Hinglish question. "
        "Never guess a pack size or variant.\n"
        "The unit never decides the match: '4 packet colgate' still matches a Colgate sold by the dozen.\n"
        "Not in the catalog: status 'unmatched' with a short question.\n"
        "Use qty 0 if no quantity was said. Write unit in lowercase English letters, "
        "or '' if none was said.\n\nCATALOG:\n"
        + json.dumps(catalog, ensure_ascii=False)
        + pref_note
    )
    pref_skus = set(retailer_prefs.values()) if retailer_prefs else set()  # packs this retailer already settled
    problem = ""
    for attempt in range(3):                                             # a bad reply is often a one-off
        resp = client.chat.completions(
            model="sarvam-105b",
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": text}],
            temperature=0.0 if attempt == 0 else 0.2,                    # vary slightly on a retry
            max_tokens=4096,                                             # room so the JSON is not cut off
            reasoning_effort=None,                                       # no thinking tokens
            response_format={"type": "json_schema", "json_schema": {
                "name": "order", "strict": True, "schema": SCHEMA}})
        choice = resp.choices[0]
        content = choice.message.content or ""
        try:                                                             # ignore anything around the {...}
            result = json.loads(content[content.index("{"):content.rindex("}") + 1])
            break                                                        # good reply
        except ValueError:                                               # empty, cut-off or malformed
            problem = choice.finish_reason
    else:                                                                # all three attempts failed
        raise ValueError(f"The model did not return a readable order ({problem}). Try again.")
    result["raw_input"] = text                                           # our copy, not the model's
    known = {c["sku_id"] for c in catalog}                               # real SKU ids
    for item in result.get("items", []):
        item["candidates"] = [s for s in item.get("candidates", []) if s in known]
        if item.get("status") == "matched" and item.get("sku_id") not in known:
            item["status"] = "needs_clarification"                       # never trust an invented id
            item["clarification_question"] = "Kaunsa product chahiye?"
    rescue_unmatched(result, catalog)                                    # stocked items the model called 'not in catalog'
    return enforce_pack_sizes(result, catalog, pref_skus)                # deterministic pack-size guard


def _tokens(text):
    """Lowercase word tokens, keeping decimals and fractions intact ('2.5', '3/4', '1.5 sqmm')."""
    return set(re.findall(r"[a-z0-9]+(?:[./][0-9]+)*", (text or "").lower()))


def _pack_marks(catalog):
    """Per brand its SKUs, and per SKU the tokens that set it apart from its siblings."""
    by_brand = {}
    for c in catalog:
        by_brand.setdefault(c["brand"], []).append(c)                    # group packs of a brand
    marks = {}
    for skus in by_brand.values():
        if len(skus) < 2:
            continue                                                     # one pack: nothing to tell apart
        own = {c["sku_id"]: _tokens(" ".join(c["aliases"]) + " " + c["pack_size"]) for c in skus}
        for c in skus:                                                   # tokens unique to this pack
            others = set().union(*(own[d["sku_id"]] for d in skus if d is not c))
            marks[c["sku_id"]] = own[c["sku_id"]] - others
    return by_brand, marks


def _said_specs(item):
    """Spoken tokens with the order quantity removed, so the retailer's quantity ('2 coil')
    can't be mistaken for a pack/variant spec ('2.5 sqmm'). Only ONE quantity occurrence is
    dropped — a same-valued pack spec elsewhere ('5 peti Parle 5') is kept."""
    seq = re.findall(r"[a-z0-9]+(?:[./][0-9]+)*", (item.get("spoken_text") or "").lower())
    unit_toks = _tokens(item.get("unit"))
    qstrs = set()
    qty = item.get("qty")
    if qty is not None:
        try:
            q = float(qty)
            qstrs = {str(qty), str(int(q)) if q.is_integer() else str(q)}
        except (TypeError, ValueError):
            qstrs = {str(qty)}
    out, removed = [], False
    for i, t in enumerate(seq):
        nxt = seq[i + 1] if i + 1 < len(seq) else None
        # a quantity sits at the start or right before a unit word ('5 peti', 'pipe 1 length')
        if not removed and t in qstrs and (i == 0 or nxt in _UNIT_WORDS or nxt in unit_toks):
            removed = True
            continue
        out.append(t)
    return set(out) - _UNIT_WORDS - unit_toks


def rescue_unmatched(result, catalog):
    """Match a stocked product the model reported as 'not in catalog' (e.g. '4 packet colgate', sold by the dozen).

    Only a full match counts: every word must belong to that product, and every number must be one of its
    sizes. So 'colgate brush', 'tata tea' or a strength we do not stock stays unmatched."""
    def number(token):
        found = re.match(r"\d+(?:[./]\d+)*", token)
        return found.group() if found else ""

    for item in result.get("items", []):
        if item.get("status") != "unmatched":
            continue
        if not item.get("qty"):                                          # quantity left out for unmatched items: read it
            lead = re.match(r"\s*(\d+)\s+([a-z]+)", (item.get("spoken_text") or "").lower())
            if lead and lead.group(2) in _UNIT_WORDS:
                item["qty"], item["unit"] = int(lead.group(1)), item.get("unit") or lead.group(2)
        said = _said_specs(item)
        words = {t for t in said if not number(t)}
        numbers = {number(t) for t in said} - {""}
        if not words:
            continue
        hits = []
        for c in catalog:
            aliases = [_tokens(x) for x in c["aliases"]]
            own = set().union(_tokens(c["name"]), _tokens(c["brand"]), _tokens(c["pack_size"]), *aliases)
            named = words in aliases or _tokens(c["brand"]) - _UNIT_WORDS <= words
            if named and words <= own and numbers <= {number(t) for t in own}:
                hits.append(c)
        if hits and len({c["brand"] for c in hits}) == 1:                # one brand: the pack guard settles the size
            item["status"], item["sku_id"] = "matched", hits[0]["sku_id"]
            item["candidates"], item["clarification_question"] = [], ""
    return result


def enforce_pack_sizes(result, catalog, pref_skus=None):
    """Resolve pack size deterministically: a pack the retailer actually named always wins;
    a saved preference only fills the gap when no pack was named; otherwise ask."""
    pref_skus = pref_skus or set()                                       # SKUs this retailer has chosen before
    by_id = {c["sku_id"]: c for c in catalog}
    by_brand, marks = _pack_marks(catalog)

    def clarify(item, siblings):
        item["status"] = "needs_clarification"
        item["sku_id"] = ""
        item["candidates"] = [c["sku_id"] for c in siblings]
        packs = " ya ".join(c["pack_size"] for c in siblings)
        item["clarification_question"] = f"{siblings[0]['brand']} ka kaunsa pack chahiye: {packs}?"

    for item in result.get("items", []):
        said = _said_specs(item)
        status, sku = item.get("status"), item.get("sku_id")
        if status == "matched" and sku in by_id:
            siblings = by_brand.get(by_id[sku]["brand"], [])
            if len(siblings) > 1:                                        # a multi-pack brand (e.g. Parle-G)
                named = [c["sku_id"] for c in siblings if said & marks.get(c["sku_id"], set())]
                if len(named) == 1:                                      # retailer named exactly one pack: it wins
                    item["sku_id"] = named[0]
                elif len(named) > 1:                                     # contradictory pack words: ask
                    clarify(item, siblings)
                else:                                                    # no pack named
                    pref = next((c["sku_id"] for c in siblings if c["sku_id"] in pref_skus), None)
                    if pref:                                             # fall back to the saved preference
                        item["sku_id"] = pref
                    else:                                                # nothing to go on: never guess, ask
                        clarify(item, siblings)
        elif status == "needs_clarification":
            cands = [s for s in item.get("candidates", []) if s in by_id]
            if len(cands) == 1:
                resolved = cands[0]                                      # only one real option
            else:
                named = [s for s in cands if said & marks.get(s, set())]
                if len(named) == 1:                                      # retailer named a pack: it wins over any preference
                    resolved = named[0]
                elif len(named) > 1:                                     # contradictory pack words: keep asking
                    resolved = None
                else:                                                    # no pack named: let the saved preference settle it
                    resolved = next((s for s in cands if s in pref_skus), None)
            if resolved:
                item["status"], item["sku_id"] = "matched", resolved
                item["candidates"], item["clarification_question"] = [], ""
    return result


_UNIT_WORDS = {"peti", "packet", "packets", "pkt", "pack", "packs", "tin", "tins", "box", "boxes",
               "bag", "bags", "dozen", "dozens", "kg", "kgs", "g", "gram", "grams", "l", "ltr",
               "litre", "liter", "ml", "pcs", "piece", "pieces", "nos", "no", "case", "cases",
               "carton", "cartons", "rupee", "rupees", "rs",
               # units used by the pharma / hardware catalogs
               "strip", "strips", "bottle", "bottles", "sachet", "sachets",
               "coil", "coils", "length", "lengths", "roll", "rolls",
               # spoken number words (Hindi/English) that precede a product
               "ek", "do", "teen", "char", "paanch", "panch", "chhe", "che", "saat", "aath",
               "nau", "das", "one", "two", "three", "four", "five", "six", "ten",
               # filler words that are not part of the product name
               "wala", "vala", "wale", "chahiye", "chaiye"}


def preference_key(spoken_text):
    """A stable preference key: the product words only, dropping quantities, units, symbols and filler,
    so 'parle-g' and not '2 peti parle-g ₹20' becomes the learned key."""
    toks = [t for t in re.split(r"[\s,.;:!?()]+", (spoken_text or "").lower())
            if any(ch.isalpha() for ch in t) and t not in _UNIT_WORDS]  # keep only word tokens with letters
    return " ".join(toks).strip()


# ---------- Phase 2: the retailer answers the question ----------
ANSWERS = _obj({"answers": {"type": "array", "items": _obj({
    "line": {"type": "integer"},
    "sku_id": STRING,
    "qty": {"type": "number"}})}})


def open_lines(result, choices, quantities):
    """List the order lines that still miss a product or a quantity."""
    pending = []
    for i, item in enumerate(result.get("items", [])):
        if item["status"] == "unmatched":
            continue
        sku = item["sku_id"] if item["status"] == "matched" else choices.get(i)
        qty = item.get("qty") or quantities.get(i)
        if not sku or not qty:
            pending.append({"line": i, "spoken": item["spoken_text"],
                            "sku_id": sku or "", "candidates": item.get("candidates", []),
                            "question": item.get("clarification_question", "")})
    return pending


def resolve_reply(client, reply, pending, catalog):
    """Read the retailer's reply and return only answers that pass the checks."""
    by_id = {c["sku_id"]: c for c in catalog}
    options = [{**p, "candidates": [{"sku_id": s, "name": by_id[s]["name"]}
                                    for s in (p["candidates"] or by_id)]} for p in pending]
    system = (
        "A retailer in India is answering questions about an order. The reply may mix languages.\n"
        "For each line the reply clearly answers, return its line number, the sku_id chosen "
        "from that line's candidates ('' if not said) and qty (0 if not said).\n"
        "Leave out lines the reply does not answer. Never guess.\n\nOPEN LINES:\n"
        + json.dumps(options, ensure_ascii=False))
    resp = client.chat.completions(
        model="sarvam-105b",
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": reply}],
        temperature=0.0, max_tokens=1024, reasoning_effort=None,
        response_format={"type": "json_schema", "json_schema": {
            "name": "answers", "strict": True, "schema": ANSWERS}})
    try:
        answers = json.loads(resp.choices[0].message.content)["answers"]
    except (TypeError, KeyError, json.JSONDecodeError):
        raise ValueError("Could not understand the reply. Choose on screen instead.")
    lines = {p["line"]: p for p in pending}
    checked = []
    for a in answers:
        p = lines.get(a.get("line"))
        if p is None:
            continue
        allowed = p["candidates"] or list(by_id)
        sku = a.get("sku_id") if not p["sku_id"] and a.get("sku_id") in allowed else ""
        qty = a.get("qty") or 0
        qty = int(qty) if qty >= 1 and qty == int(qty) else 0
        if sku or qty:
            checked.append({"line": p["line"], "sku_id": sku, "qty": qty})
    return checked


# ---------- Amounts, read-back & WhatsApp reply (Phase 3 + Phase 4) ----------
_PIECE_WORDS = {"pc", "pcs", "piece", "no", "nos", "tube", "bar"}


def estimate(qty, unit, product):
    """Price a line when the spoken unit is the catalog's unit, or pieces against dozens. Otherwise None."""
    spoken = (unit or "").lower()
    spoken = spoken if spoken in _PIECE_WORDS else {"boxes": "box"}.get(spoken, spoken.rstrip("s"))
    sold_by, price = product["unit"], product["price_per_unit"]
    pieces = _PIECE_WORDS | set(product.get("piece_units", []))           # e.g. one packet of Colgate is one piece
    if not spoken or spoken == sold_by:
        return qty * price
    if sold_by == "dozen" and spoken in pieces:
        return round(qty * price / 12, 2)
    if spoken == "dozen" and sold_by in ("packet", "piece"):
        return qty * 12 * price
    return None


READBACK_TEMPLATES = {
    "hi-IN": {
        "order": "Aapka order: {items}.",
        "questions": "Kuch sawaal hain: {qs}",
        "confirm": "Kya yeh order confirm kar dein? Haan ya na batayein.",
        "hold": "Yeh order aapki udhaar limit se Rs {over} zyada hai, isliye confirm karne se pehle payment karna hoga.",
        "speaker": "shubh_hi_customer",
    },
    "en-IN": {
        "order": "We have noted your order: {items}.",
        "questions": "Quick clarification needed: {qs}",
        "confirm": "Please say yes or no to confirm this order.",
        "hold": "This order exceeds your credit limit by Rs {over}, so a payment is needed before we can dispatch it.",
        "speaker": "simran_en_customer",
    },
    "ta-IN": {
        "order": "Ungal order: {items}.",
        "questions": "Oru chinna kelvi: {qs}",
        "confirm": "Indha order confirm pannalama? Aam illai endru sollunga.",
        "hold": "Indha order ungal credit limit-ai Rs {over} thaandugirathu, confirm pannaradhukku munnaadi payment pannunga.",
        "speaker": "nila_ta_customer",
    },
    "kn-IN": {
        "order": "Nimma order: {items}.",
        "questions": "Ondu sanna prashne: {qs}",
        "confirm": "Ee order confirm madona? Howdu athava illa heli.",
        "hold": "Ee order nimma credit limit Rs {over} miri ide, confirm maaduva munna payment madabeku.",
        "speaker": "sahana_kn_customer",
    },
    "mr-IN": {
        "order": "Tumchi order: {items}.",
        "questions": "Ek chhota prashna aahe: {qs}",
        "confirm": "Hi order confirm karaychi ka? Ho kinva nahi sanga.",
        "hold": "Hi order tumchya credit limit peksha Rs {over} jaasta aahe, confirm karnyaaadhi payment karaava laagel.",
        "speaker": "ishita_mr_conversational",
    },
}


def readback_script(rows, questions, lang="hi-IN", credit_level="ok", over_by=0):
    """Confirmation in the retailer's own language; asks for payment when over the credit limit."""
    tpl = READBACK_TEMPLATES.get(lang, READBACK_TEMPLATES["hi-IN"])
    parts = []
    if rows:
        summary = ", ".join(f"{r['Qty']:g} {r['Unit']} {r['Product']}" for r in rows)
        parts.append(tpl["order"].format(items=summary))
    if questions:
        parts.append(tpl["questions"].format(qs=" ".join(questions)))
    elif credit_level == "block":
        parts.append(tpl["hold"].format(over=f"{over_by:,.0f}"))
    elif rows:
        parts.append(tpl["confirm"])
    return " ".join(parts)


CONFIRM_TEMPLATES = {                                                    # WhatsApp text, per order language
    "hi-IN": {"confirmed": "Namaste {store}! Aapka order confirm ho gaya hai:\n{items}\nTotal: Rs {total:,.0f}. Aaj dispatch hoga. Dhanyavaad.",
              "payment": "Namaste {store}! Aapka order Rs {total:,.0f} ka hai. Credit limit Rs {limit:,.0f}, baki Rs {outstanding:,.0f}. Kripya Rs {due:,.0f} jama karein taaki order dispatch ho sake."},
    "en-IN": {"confirmed": "Hello {store}! Your order is confirmed:\n{items}\nTotal: Rs {total:,.0f}. Dispatching today. Thank you.",
              "payment": "Hello {store}! Your order is Rs {total:,.0f}. Credit limit Rs {limit:,.0f}, outstanding Rs {outstanding:,.0f}. Please pay Rs {due:,.0f} so we can dispatch it."},
    "ta-IN": {"confirmed": "Vanakkam {store}! Ungal order confirm aagiduchu:\n{items}\nTotal: Rs {total:,.0f}. Innaiku dispatch pannuvom. Nandri.",
              "payment": "Vanakkam {store}! Ungal order Rs {total:,.0f}. Credit limit Rs {limit:,.0f}, baki Rs {outstanding:,.0f}. Dayavu seidhu Rs {due:,.0f} kattunga, order dispatch panna."},
    "kn-IN": {"confirmed": "Namaskara {store}! Nimma order confirm aagide:\n{items}\nTotal: Rs {total:,.0f}. Ivatthu dispatch maaduttheve. Dhanyavaada.",
              "payment": "Namaskara {store}! Nimma order Rs {total:,.0f}. Credit limit Rs {limit:,.0f}, baki Rs {outstanding:,.0f}. Dayavittu Rs {due:,.0f} pavathisi, order dispatch maaduva haage."},
    "mr-IN": {"confirmed": "Namaskar {store}! Tumchi order confirm zali aahe:\n{items}\nTotal: Rs {total:,.0f}. Aaj dispatch hoil. Dhanyavaad.",
              "payment": "Namaskar {store}! Tumchi order Rs {total:,.0f} chi aahe. Credit limit Rs {limit:,.0f}, baki Rs {outstanding:,.0f}. Krupaya Rs {due:,.0f} bhara mhanje order dispatch karu."},
}


def whatsapp_reply(store, rows, cred, lang="hi-IN"):
    """Ready-to-paste WhatsApp message in the retailer's own language: confirmation, or a payment request if over limit."""
    tpl = CONFIRM_TEMPLATES.get(lang, CONFIRM_TEMPLATES["hi-IN"])         # fall back to Hindi
    total = (cred or {}).get("amount") or priced_total(rows)             # the GST-inclusive payable the retailer owes
    if cred and cred.get("level") == "block":                            # over limit: ask for payment first
        due = cred.get("over_by") or max(0, cred.get("new_balance", 0) - cred.get("limit", 0))
        return tpl["payment"].format(store=store, total=total, limit=cred.get("limit", 0),
                                     outstanding=cred.get("outstanding", 0), due=due)
    items = "\n".join(f"- {r['Qty']:g} {r['Unit']} {r['Product']}" for r in rows)
    return tpl["confirmed"].format(store=store, items=items, total=total)


# ---------- Sarvam Translate: written reach beyond the voice languages ----------
# Uses the sarvam-translate:v1 model, which covers all 22 scheduled Indian languages + English
# (Mayura / mayura:v1 covers only the 10 core languages + English, so it is the wrong model here).
TRANSLATE_LANGUAGES = {                                                   # Sarvam Translate targets: 22 Indian + English
    "en-IN": "English", "hi-IN": "Hindi", "bn-IN": "Bengali", "ta-IN": "Tamil", "te-IN": "Telugu",
    "kn-IN": "Kannada", "ml-IN": "Malayalam", "mr-IN": "Marathi", "gu-IN": "Gujarati", "pa-IN": "Punjabi",
    "od-IN": "Odia", "as-IN": "Assamese", "ur-IN": "Urdu", "sd-IN": "Sindhi", "kok-IN": "Konkani",
    "ne-IN": "Nepali", "sa-IN": "Sanskrit", "mai-IN": "Maithili", "doi-IN": "Dogri", "brx-IN": "Bodo",
    "mni-IN": "Manipuri", "sat-IN": "Santali", "ks-IN": "Kashmiri",
}


def translate_message(client, text, target_lang, source_lang="en-IN"):
    """Translate a staff-facing English message into any of the 22 Indian languages via sarvam-translate:v1."""
    if target_lang == source_lang:
        return text
    kwargs = dict(
        input=text[:1900],                                               # under the 2000-char formal-mode cap
        source_language_code=source_lang,
        target_language_code=target_lang,
        model="sarvam-translate:v1")                                     # all 22 languages (Mayura covers only 10)
    try:
        resp = client.text.translate(**kwargs)
    except TypeError:                                                    # older SDK without an explicit model kwarg
        kwargs.pop("model", None)
        resp = client.text.translate(**kwargs)
    translated = resp.translated_text
    if target_lang == "sat-IN" and "Rs" in text:                         # Santali came back as "dollar 3,266" in a live test
        translated = translated.replace("ᱰᱚᱞᱟᱨ", "₹")
    return translated


def collection_reminder(store, aging, outstanding, biz="your distributor", oldest_days=None):
    """Build a courteous English udhaar-collection reminder from a retailer's aging buckets.

    This is the 'get paid' counterpart to the order confirmation: translate it with
    Sarvam Translate and voice it with Bulbul to nudge overdue retailers in their own language.
    """
    overdue = round((aging or {}).get("31-60", 0) + (aging or {}).get("60+", 0))
    out = round(outstanding or 0)
    # Keep the source plain English (no transliterated Hindi) so the translator yields
    # natural greetings/closings in each regional language rather than leftover "Namaste".
    lines = [f"Hello {store},"]
    if overdue > 0:
        age_note = f" (oldest {oldest_days} days)" if oldest_days else ""
        lines.append(
            f"A gentle reminder from {biz}: your outstanding balance is Rs {out:,}, "
            f"of which Rs {overdue:,} is overdue{age_note}.")
        lines.append("Please arrange payment at your convenience so we can keep your supplies moving.")
        lines.append("Thank you.")
    else:
        lines.append(
            f"A gentle note from {biz}: your current balance is Rs {out:,}, all within terms. "
            f"Thank you for the timely payments.")
    return " ".join(lines)


DEMO_VPA = "orderbol@demoupi"


def valid_upi_id(text):
    """Shape check only (name@handle). It cannot tell whether the ID exists or who owns it."""
    return bool(re.fullmatch(r"[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9.-]+", text or ""))


def upi_link(amount, payee_name, vpa="orderbol@demoupi", note="OrderBol dues", tr=None):
    """Build a standard UPI deep link (upi://pay). The VPA here is a demo placeholder;
    a real deployment uses the distributor's own verified VPA. Scanning it pre-fills the
    exact amount in GPay/PhonePe/Paytm — the 1-tap replacement for the retired P2P collect request.
    `tr` adds a unique transaction reference, which helps reconcile the payment back to the invoice."""
    from urllib.parse import quote
    amt = f"{round(amount or 0, 2):.2f}"
    link = (f"upi://pay?pa={quote(vpa, safe='@')}&pn={quote(payee_name or 'Distributor')}"
            f"&am={amt}&cu=INR&tn={quote(note)}")
    if tr:
        link += f"&tr={quote(str(tr))}"
    return link


def whatsapp_link(message):
    """Open WhatsApp with this message typed in. No number: the sender picks the chat, and nothing goes out by itself."""
    from urllib.parse import quote
    return "https://wa.me/?text=" + quote(message, safe="")


def upi_qr_png(link):
    """Render a UPI link as a scannable PNG QR code (bytes)."""
    import io
    import qrcode
    buf = io.BytesIO()
    qrcode.make(link).save(buf, format="PNG")
    return buf.getvalue()


def dispatch_note(store, rows, total, date, credit=None):
    """A plain-text picking slip for the warehouse."""
    out = ["ORDERBOL DISPATCH NOTE", f"Date: {date}", f"Retailer: {store}", "-" * 44]
    for r in rows:
        tag = "" if r.get("Est. Total (Rs)") is not None else "  (unpriced)"
        out.append(f"{r['Qty']:g} {r['Unit']:<6} {r['Product']}  [{r['SKU']}]{tag}")
    out += ["-" * 44, f"Total: Rs {total:,.0f}"]
    if credit and credit.get("level") == "block":                        # warehouse must collect first
        due = credit.get("over_by") or max(0, credit.get("new_balance", 0) - credit.get("limit", 0))
        out.append(f"** PAYMENT PENDING: collect Rs {due:,.0f} before dispatch **")
    return "\n".join(out)


# ---------- GST proforma invoice & distributor margin (Phase 4 business) ----------
def invoice_breakup(rows, by_id):
    """Per-line GST breakup for priced lines, plus taxable / GST / grand totals."""
    lines, taxable_total, gst_total = [], 0.0, 0.0
    for r in rows:
        taxable = r["Est. Total (Rs)"]
        if taxable is None:                                              # a unit we could not price
            continue
        rate = by_id.get(r["SKU"], {}).get("gst_rate", 0)
        gst = taxable * rate / 100.0
        lines.append({"SKU": r["SKU"], "Product": r["Product"],
                      "Qty": f"{r['Qty']:g} {r['Unit']}", "Taxable (Rs)": round(taxable, 2),
                      "GST %": rate, "GST (Rs)": round(gst, 2),
                      "Line total (Rs)": round(taxable + gst, 2)})
        taxable_total += taxable
        gst_total += gst
    return lines, round(taxable_total, 2), round(gst_total, 2), round(taxable_total + gst_total, 2)


def order_margin(rows, by_id):
    """Distributor gross margin (sell minus cost) over priced lines, in Rs and %."""
    sell = cost = 0.0
    for r in rows:
        taxable = r["Est. Total (Rs)"]
        if taxable is None:
            continue
        sell += taxable
        product = by_id.get(r["SKU"], {})
        if product.get("price_per_unit"):                                # scale by value, so 4 of a dozen costs 4/12
            cost += taxable * product.get("cost_per_unit", 0) / product["price_per_unit"]
    margin = sell - cost
    pct = (margin / sell * 100.0) if sell else 0.0
    return round(margin, 2), round(pct, 1)


def proforma_invoice(store, rows, date, by_id, order_id=None, payee=None, vpa="orderbol@demoupi"):
    """A GST proforma invoice (text) the distributor can hand or send to the retailer."""
    lines, taxable_total, gst_total, grand = invoice_breakup(rows, by_id)
    num = f"OB-{order_id}" if order_id is not None else "OB"
    out = ["ORDERBOL PROFORMA INVOICE", f"Invoice #: {num}", f"Date: {date}",
           f"Billed to: {store}", "=" * 62,
           f"{'Product':<34}{'Qty':>8}{'Taxable':>10}{'GST':>6}", "-" * 62]
    for ln in lines:
        out.append(f"{ln['Product'][:33]:<34}{ln['Qty']:>8}"
                   f"{ln['Taxable (Rs)']:>10,.0f}{ln['GST %']:>5}%")
    out += ["-" * 62,
            f"{'Taxable value':<34}{'':>8}{taxable_total:>10,.2f}",
            f"{'GST':<34}{'':>8}{gst_total:>10,.2f}",
            f"{'GRAND TOTAL (Rs)':<34}{'':>8}{grand:>10,.2f}",
            "=" * 62]
    if grand > 0 and vpa:                                               # 1-tap UPI pay link for the exact total
        ref = re.sub(r"[^A-Za-z0-9]", "", num)
        out.append(f"Pay Rs {grand:,.0f}: {upi_link(grand, payee or 'Distributor', vpa, note=num, tr=ref)}")
    out.append("Proforma only - not a tax invoice. GST shown SKU-wise.")
    return "\n".join(out)


# ---------- Six more languages, written in their own script (brand names stay in English) ----------
# (order, questions, confirm, hold, voice, WhatsApp confirmed, WhatsApp payment, ask product, ask pack, ask quantity)
_NATIVE = {
    "bn-IN": ("আপনার অর্ডার: {items}।", "একটি প্রশ্ন আছে: {qs}", "অর্ডারটি কি কনফার্ম করব? হ্যাঁ বা না বলুন।",
              "এই অর্ডার আপনার ক্রেডিট লিমিটের থেকে Rs {over} বেশি, তাই পাঠানোর আগে পেমেন্ট করতে হবে।", "roopa_bn_conversational",
              "নমস্কার {store}! আপনার অর্ডার কনফার্ম হয়েছে:\n{items}\nমোট: Rs {total:,.0f}। আজ পাঠানো হবে। ধন্যবাদ।",
              "নমস্কার {store}! আপনার অর্ডার Rs {total:,.0f}। ক্রেডিট লিমিট Rs {limit:,.0f}, বাকি Rs {outstanding:,.0f}। অর্ডার পাঠাতে অনুগ্রহ করে Rs {due:,.0f} জমা দিন।",
              "{x}: কোন জিনিসটা চাই?", "{x}: কোন প্যাক চাই: {packs}?", "{x}: কতটা চাই?"),
    "te-IN": ("మీ ఆర్డర్: {items}.", "ఒక ప్రశ్న ఉంది: {qs}", "ఈ ఆర్డర్ కన్ఫర్మ్ చేయమంటారా? అవును లేదా కాదు అని చెప్పండి.",
              "ఈ ఆర్డర్ మీ క్రెడిట్ లిమిట్ కంటే Rs {over} ఎక్కువ, కాబట్టి పంపే ముందు పేమెంట్ చేయాలి.", "bindu_te_customer",
              "నమస్కారం {store}! మీ ఆర్డర్ కన్ఫర్మ్ అయింది:\n{items}\nమొత్తం: Rs {total:,.0f}. ఈరోజు పంపిస్తాము. ధన్యవాదాలు.",
              "నమస్కారం {store}! మీ ఆర్డర్ Rs {total:,.0f}. క్రెడిట్ లిమిట్ Rs {limit:,.0f}, బాకీ Rs {outstanding:,.0f}. ఆర్డర్ పంపడానికి దయచేసి Rs {due:,.0f} చెల్లించండి.",
              "{x}: ఏ వస్తువు కావాలి?", "{x}: ఏ ప్యాక్ కావాలి: {packs}?", "{x}: ఎంత కావాలి?"),
    "gu-IN": ("તમારો ઓર્ડર: {items}.", "એક સવાલ છે: {qs}", "આ ઓર્ડર કન્ફર્મ કરીએ? હા કે ના કહો.",
              "આ ઓર્ડર તમારી ક્રેડિટ લિમિટ કરતાં Rs {over} વધારે છે, તેથી મોકલતા પહેલાં પેમેન્ટ કરવું પડશે.", "pooja_gu_customer",
              "નમસ્તે {store}! તમારો ઓર્ડર કન્ફર્મ થયો છે:\n{items}\nકુલ: Rs {total:,.0f}. આજે મોકલીશું. આભાર.",
              "નમસ્તે {store}! તમારો ઓર્ડર Rs {total:,.0f} નો છે. ક્રેડિટ લિમિટ Rs {limit:,.0f}, બાકી Rs {outstanding:,.0f}. ઓર્ડર મોકલવા માટે કૃપા કરીને Rs {due:,.0f} જમા કરો.",
              "{x}: કઈ વસ્તુ જોઈએ?", "{x}: કયું પેક જોઈએ: {packs}?", "{x}: કેટલું જોઈએ?"),
    "ml-IN": ("നിങ്ങളുടെ ഓർഡർ: {items}.", "ഒരു ചോദ്യമുണ്ട്: {qs}", "ഈ ഓർഡർ കൺഫേം ചെയ്യട്ടെ? അതെ അല്ലെങ്കിൽ അല്ല എന്ന് പറയൂ.",
              "ഈ ഓർഡർ നിങ്ങളുടെ ക്രെഡിറ്റ് ലിമിറ്റിനേക്കാൾ Rs {over} കൂടുതലാണ്, അതിനാൽ അയയ്ക്കുന്നതിന് മുമ്പ് പേയ്മെന്റ് ചെയ്യണം.", "sreejith_ml_customer",
              "നമസ്കാരം {store}! നിങ്ങളുടെ ഓർഡർ കൺഫേം ആയി:\n{items}\nആകെ: Rs {total:,.0f}. ഇന്ന് അയയ്ക്കും. നന്ദി.",
              "നമസ്കാരം {store}! നിങ്ങളുടെ ഓർഡർ Rs {total:,.0f}. ക്രെഡിറ്റ് ലിമിറ്റ് Rs {limit:,.0f}, ബാക്കി Rs {outstanding:,.0f}. ഓർഡർ അയയ്ക്കാൻ ദയവായി Rs {due:,.0f} അടയ്ക്കൂ.",
              "{x}: ഏത് സാധനമാണ് വേണ്ടത്?", "{x}: ഏത് പാക്ക് വേണം: {packs}?", "{x}: എത്ര വേണം?"),
    "pa-IN": ("ਤੁਹਾਡਾ ਆਰਡਰ: {items}।", "ਇੱਕ ਸਵਾਲ ਹੈ: {qs}", "ਕੀ ਇਹ ਆਰਡਰ ਕਨਫਰਮ ਕਰੀਏ? ਹਾਂ ਜਾਂ ਨਾਂਹ ਦੱਸੋ।",
              "ਇਹ ਆਰਡਰ ਤੁਹਾਡੀ ਕ੍ਰੈਡਿਟ ਲਿਮਿਟ ਤੋਂ Rs {over} ਵੱਧ ਹੈ, ਇਸ ਲਈ ਭੇਜਣ ਤੋਂ ਪਹਿਲਾਂ ਪੇਮੈਂਟ ਕਰਨੀ ਪਵੇਗੀ।", "anand_pa_customer",
              "ਸਤ ਸ੍ਰੀ ਅਕਾਲ {store}! ਤੁਹਾਡਾ ਆਰਡਰ ਕਨਫਰਮ ਹੋ ਗਿਆ ਹੈ:\n{items}\nਕੁੱਲ: Rs {total:,.0f}। ਅੱਜ ਭੇਜਾਂਗੇ। ਧੰਨਵਾਦ।",
              "ਸਤ ਸ੍ਰੀ ਅਕਾਲ {store}! ਤੁਹਾਡਾ ਆਰਡਰ Rs {total:,.0f} ਦਾ ਹੈ। ਕ੍ਰੈਡਿਟ ਲਿਮਿਟ Rs {limit:,.0f}, ਬਕਾਇਆ Rs {outstanding:,.0f}। ਆਰਡਰ ਭੇਜਣ ਲਈ ਕਿਰਪਾ ਕਰਕੇ Rs {due:,.0f} ਜਮ੍ਹਾਂ ਕਰੋ।",
              "{x}: ਕਿਹੜੀ ਚੀਜ਼ ਚਾਹੀਦੀ ਹੈ?", "{x}: ਕਿਹੜਾ ਪੈਕ ਚਾਹੀਦਾ ਹੈ: {packs}?", "{x}: ਕਿੰਨਾ ਚਾਹੀਦਾ ਹੈ?"),
    "od-IN": ("ଆପଣଙ୍କ ଅର୍ଡର: {items}।", "ଗୋଟିଏ ପ୍ରଶ୍ନ ଅଛି: {qs}", "ଏହି ଅର୍ଡର କନଫର୍ମ କରିବୁ କି? ହଁ କିମ୍ବା ନା କୁହନ୍ତୁ।",
              "ଏହି ଅର୍ଡର ଆପଣଙ୍କ କ୍ରେଡିଟ୍ ଲିମିଟ୍‌ଠାରୁ Rs {over} ଅଧିକ, ତେଣୁ ପଠାଇବା ପୂର୍ବରୁ ପେମେଣ୍ଟ କରିବାକୁ ହେବ।", "ipsita_or_customer",
              "ନମସ୍କାର {store}! ଆପଣଙ୍କ ଅର୍ଡର କନଫର୍ମ ହୋଇଛି:\n{items}\nମୋଟ: Rs {total:,.0f}। ଆଜି ପଠାଯିବ। ଧନ୍ୟବାଦ।",
              "ନମସ୍କାର {store}! ଆପଣଙ୍କ ଅର୍ଡର Rs {total:,.0f}। କ୍ରେଡିଟ୍ ଲିମିଟ୍ Rs {limit:,.0f}, ବାକି Rs {outstanding:,.0f}। ଅର୍ଡର ପଠାଇବା ପାଇଁ ଦୟାକରି Rs {due:,.0f} ଜମା କରନ୍ତୁ।",
              "{x}: କେଉଁ ଜିନିଷ ଦରକାର?", "{x}: କେଉଁ ପ୍ୟାକ୍ ଦରକାର: {packs}?", "{x}: କେତେ ଦରକାର?"),
}

# Spoken questions for the first five languages: (ask product, ask pack, ask quantity)
_ASK = {
    "hi-IN": ("{x}: kaunsa chahiye?", "{x} ka kaunsa pack chahiye: {packs}?", "{x}: kitna chahiye?"),
    "en-IN": ("Which product did you mean by {x}?", "Which {x} pack: {packs}?", "How much {x}?"),
    "ta-IN": ("{x}: edhu venum?", "{x}: endha pack venum: {packs}?", "{x}: evvalavu venum?"),
    "kn-IN": ("{x}: yaavudu beku?", "{x}: yaava pack beku: {packs}?", "{x}: eshtu beku?"),
    "mr-IN": ("{x}: konta pahije?", "{x} cha konta pack pahije: {packs}?", "{x}: kiti pahije?"),
}

for _code, _t in _NATIVE.items():
    READBACK_TEMPLATES[_code] = dict(zip(("order", "questions", "confirm", "hold", "speaker"), _t[:5]))
    CONFIRM_TEMPLATES[_code] = {"confirmed": _t[5], "payment": _t[6]}
    _ASK[_code] = _t[7:]


def local_question(lang, item, by_id, missing_quantity=False):
    """The clarification question in the retailer's language, built from the order line."""
    ask_product, ask_pack, ask_qty = _ASK.get(lang, _ASK["hi-IN"])
    spoken = item["spoken_text"]
    if missing_quantity:
        return ask_qty.format(x=spoken)
    cands = [by_id[s] for s in item.get("candidates", []) if s in by_id]
    if len(cands) > 1 and len({c["brand"] for c in cands}) == 1:
        return ask_pack.format(x=cands[0]["brand"], packs=", ".join(c["pack_size"] for c in cands))
    return ask_product.format(x=spoken)


DEFAULT_SPEAKER = "shubh_enhi_ads"                                        # the documented always-available persona


def speak(client, script, lang="hi-IN"):
    """Turn the script into WAV audio with Bulbul, in the given language."""
    lang_code = lang if lang in READBACK_TEMPLATES else "hi-IN"
    persona = READBACK_TEMPLATES[lang_code]["speaker"]

    def convert(model, speaker):                                         # handle old SDKs on every attempt
        kwargs = dict(text=script[:2500], language_code=lang_code,
                      model=model, speaker=speaker, enable_preprocessing=True)
        try:
            return client.text_to_speech.convert(**kwargs)
        except TypeError:                                                # older SDK without enable_preprocessing
            kwargs.pop("enable_preprocessing", None)
            return client.text_to_speech.convert(**kwargs)

    # The regional v4 Flash voice first. If Sarvam rejects that voice, use v3's Shubh, which speaks all 11
    # languages, so a Tamil message is never read out by a Hindi/English voice while a better one exists.
    attempts = [("bulbul:v4-flash", persona), ("bulbul:v3", "shubh"), ("bulbul:v4-flash", DEFAULT_SPEAKER)]
    for n, (model, speaker) in enumerate(attempts):
        try:
            return base64.b64decode(convert(model, speaker).audios[0])
        except Exception as e:
            voice_issue = any(w in str(e).lower() for w in ("speaker", "voice", "persona", "language", "model"))
            # Key, network or credit errors would only fail again, so show them straight away.
            if n == len(attempts) - 1 or not voice_issue:
                raise


def speakable(text):
    """The same message without list dashes, line breaks and the word Rs, so it is read out naturally."""
    lines = [re.sub(r"^\s*[-•*]\s*", "", ln).strip() for ln in (text or "").splitlines()]
    joined = " ".join(ln if ln[-1] in ".:!?।॥,;" else ln + "," for ln in lines if ln)
    return re.sub(r"\bRs\.?\s*(?=\d)", "₹", joined.rstrip(","))


def voice_message(client, english, lang, text):
    """Audio for a translated message. Returns (audio, language actually spoken).

    Bulbul speaks 10 Indian languages and English. For the other 12 the written message stays in the
    retailer's language and the audio is the same message in Hindi; the screen must say so."""
    if lang in READBACK_TEMPLATES:
        return speak(client, speakable(text), lang), lang
    return speak(client, speakable(translate_message(client, english, "hi-IN")), "hi-IN"), "hi-IN"


# ---------- TallyPrime Sales Order XML Export (Phase 4) ----------
def to_tally_xml(approved_orders):
    """Build a TallyPrime-compatible XML import envelope for approved sales orders."""
    today = today_ist().strftime("%Y%m%d")                               # IST business date, not server UTC
    vouchers = []
    for order in approved_orders:
        store = xml_esc(order["store"])
        total = order["total"]                                           # GST-inclusive payable
        taxable_sum = sum((r["Est. Total (Rs)"] or 0) for r in order["rows"])
        gst_amt = round(total - taxable_sum, 2)                          # tax portion = payable minus taxable value
        inv_entries = []
        for r in order["rows"]:
            if r["Est. Total (Rs)"] is None:                             # unit we could not price: not billable
                continue
            amt = r["Est. Total (Rs)"] or 0
            prod = xml_esc(r["Product"])
            qty_str = f"{r['Qty']:g} {xml_esc(r['Unit'])}"
            rate = (amt / r["Qty"]) if r.get("Qty") else 0               # per-unit rate for the inventory line
            inv_entries.append(
                f"""          <ALLINVENTORYENTRIES.LIST>
            <STOCKITEMNAME>{prod}</STOCKITEMNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <RATE>{rate:.2f}/{xml_esc(r['Unit'])}</RATE>
            <ACTUALQTY>{qty_str}</ACTUALQTY>
            <BILLEDQTY>{qty_str}</BILLEDQTY>
            <AMOUNT>{amt:.2f}</AMOUNT>
          </ALLINVENTORYENTRIES.LIST>"""
            )
        inv_block = "\n".join(inv_entries)
        gst_entry = ""
        if gst_amt > 0.009:                                              # add an Output GST ledger so the voucher balances
            gst_entry = f"""
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Output GST</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <AMOUNT>{gst_amt:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>"""
        vouchers.append(
            f"""        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <VOUCHER VCHTYPE="Sales Order" ACTION="Create">
            <DATE>{today}</DATE>
            <VOUCHERTYPENAME>Sales Order</VOUCHERTYPENAME>
            <PARTYLEDGERNAME>{store}</PARTYLEDGERNAME>
            <NARRATION>OrderBol #{order['id']} ({xml_esc(order['lang'])})</NARRATION>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>{store}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>-{total:.2f}</AMOUNT>
            </ALLLEDGERENTRIES.LIST>{gst_entry}
{inv_block}
          </VOUCHER>
        </TALLYMESSAGE>"""
        )
    body = "\n".join(vouchers)
    return f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Vouchers</REPORTNAME>
      </REQUESTDESC>
      <REQUESTDATA>
{body}
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>
"""


# ---------- Handwritten slips (Sarvam Vision through Document AI) ----------
def read_slip(client, data, filename, language):
    """Read a photo of an order slip and return its text."""
    mime = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
    job = client.doc_ai.parse(
        file=[(filename, data, mime)], language=language,
        output_format="md", content_type="handwritten")
    deadline = time.time() + 180
    while True:
        status = client.doc_ai.get_status(job_id=job.job_id).status
        if status in ("completed", "partially_completed"):
            break
        if status in ("failed", "rejected"):
            raise ValueError("Sarvam could not read this slip.")
        if time.time() > deadline:
            raise ValueError("Reading the slip took too long. Try again.")
        time.sleep(3)
    link = client.doc_ai.get_download_url(job_id=job.job_id)
    with urllib.request.urlopen(link.url, timeout=60) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    text = "\n".join(archive.read(n).decode("utf-8")
                     for n in archive.namelist() if n.endswith(".md")).strip()
    if not text:
        raise ValueError("No text was found on this slip.")
    return text


def clean_slip(text):
    """Leave out crossed-out lines and count a line written twice only once. Returns (text, notes for the screen)."""
    notes, kept, seen = [], [], set()
    struck = re.findall(r"~~(.+?)~~|<(?:del|s|strike)>(.+?)</(?:del|s|strike)>", text, flags=re.I)
    struck = [(a or b).strip() for a, b in struck if (a or b).strip()]
    if struck:
        text = re.sub(r"~~.+?~~|<(del|s|strike)>.+?</\1>", "", text, flags=re.I)
        notes.append("Crossed out on the slip, so left out: " + ", ".join(struck))
    twice = []
    for line in text.splitlines():
        key = " ".join(re.findall(r"\w+", line.lower()))
        if key and re.search(r"\d", key) and key in seen:                # an order line: same item, same quantity
            twice.append(" ".join(re.findall(r"[^\s|*#]+", line)))
            continue
        seen.add(key)
        kept.append(line)
    if twice:
        notes.append("Read twice on the slip, counted once: " + ", ".join(twice)
                     + ". One may be crossed out, so check the photo.")
    return "\n".join(kept).strip(), notes


# ---------- Turn a model result plus the user's answers into an order ----------
def review(result, catalog, choices, quantities, lang=None):
    """Return (table lines, confirmed rows, open questions, items not in the catalog)."""
    by_id = {c["sku_id"]: c for c in catalog}
    lines, rows, questions, unmatched = [], [], [], []
    for i, item in enumerate(result.get("items", [])):
        spoken, status = item["spoken_text"], item["status"]
        if status == "unmatched":
            unmatched.append(spoken)
            lines.append({"Item": spoken, "Qty": "-", "Status": "Not in catalog"})
            continue
        sku = item["sku_id"] if status == "matched" else choices.get(i)
        qty = item.get("qty") or 0
        if qty <= 0:
            qty = quantities.get(i)
        product = by_id.get(sku)
        unit = item.get("unit") or (product["unit"] if product else "")
        if product is None:
            q = local_question(lang, item, by_id) if lang else (
                item.get("clarification_question") or f"{spoken}: kaunsa chahiye?")
            state_text = "Clarify: " + q                                 # same localized text as the question list
            questions.append(q)
        elif not qty:
            state_text = "Quantity needed"
            questions.append(local_question(lang, item, by_id, True) if lang else f"{spoken}: kitna chahiye?")
        else:
            state_text = "Matched"
            rows.append({"SKU": sku, "Product": product["name"], "Qty": qty, "Unit": unit,
                         "Est. Total (Rs)": estimate(qty, item.get("unit"), product)})
        lines.append({"Item": product["name"] if product else spoken,
                      "Qty": f"{qty:g} {unit}".strip() if qty else "?", "Status": state_text})
    return lines, rows, questions, unmatched
