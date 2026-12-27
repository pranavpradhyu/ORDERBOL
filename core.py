"""Order logic shared by the dashboard (app.py) and the command line (phase1_pipeline.py)."""
import base64                                    # decode the audio Bulbul sends back
import io                                        # build WAV files in memory
import json                                      # read the catalog and the model's JSON
import os                                        # environment variables and file paths
import re                                        # normalise retailer names
import subprocess                                # run ffmpeg
import tempfile                                  # short-lived copy of the uploaded audio
import time                                      # wait between slip-reading status checks
import urllib.request                            # download the slip-reading result
import zipfile                                   # the result arrives as a ZIP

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
    key = os.getenv("SARVAM_API_KEY") or os.getenv("SARVAMAI_API_KEY")   # either variable works
    if not key:                                                          # nothing set
        raise RuntimeError("Set SARVAM_API_KEY in your .env file.")
    return SarvamAI(api_subscription_key=key)


def load_catalog():
    """Read catalog.json from the project folder."""
    with open(os.path.join(HERE, "catalog.json"), encoding="utf-8") as f:
        return json.load(f)                                              # list of product dicts


def keyterms(catalog):
    """Product words that help speech recognition (the API accepts at most 50)."""
    terms = [c["brand"] for c in catalog]                                # brands first
    terms += [a for c in catalog for a in c["aliases"]]                  # then every alias
    return list(dict.fromkeys(terms))[:50]                               # drop repeats, keep order


# ---------- Retailers and credit (Phase 3) ----------
def normalize_name(name):
    """A retailer key that ignores case and extra spaces, so 'Gupta & Sons ' matches 'gupta & sons'."""
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def load_retailers():
    """Read retailers.json and key each retailer by its normalised name."""
    with open(os.path.join(HERE, "retailers.json"), encoding="utf-8") as f:
        data = json.load(f)                                               # list of retailer dicts
    return {normalize_name(r["name"]): r for r in data}                   # keyed for fast lookup


def priced_total(rows):
    """Sum the estimated line totals, ignoring lines we could not price."""
    return sum(r["Est. Total (Rs)"] or 0 for r in rows)                   # None (unpriced) counts as 0


def credit_status(retailer, amount):
    """Judge whether an order of this amount fits the retailer's remaining credit."""
    if retailer is None:                                                  # never ordered before
        return {"level": "new", "message": "New retailer - no credit history",
                "limit": 0, "outstanding": 0, "available": 0,
                "amount": amount, "new_balance": amount}
    limit = retailer.get("credit_limit", 0)                              # agreed credit ceiling
    outstanding = retailer.get("outstanding", 0)                         # unpaid balance so far
    available = limit - outstanding                                      # room left before this order
    new_balance = outstanding + amount                                   # balance if this order is approved
    if new_balance > limit:                                              # would cross the ceiling
        level, message = "block", f"Over credit limit by Rs {new_balance - limit:,.0f}"
    elif limit and new_balance > 0.9 * limit:                           # inside the last 10%
        level, message = "warn", "Near credit limit (over 90% used)"
    else:
        level, message = "ok", "Within credit limit"
    return {"level": level, "message": message, "limit": limit,
            "outstanding": outstanding, "available": available,
            "amount": amount, "new_balance": new_balance}


# ---------- Audio ----------
def decode_audio(data, suffix):
    """Turn any phone format (m4a, ogg, opus, mp3, wav) into 16 kHz mono samples."""
    with tempfile.TemporaryDirectory() as folder:                        # deleted automatically
        path = os.path.join(folder, "input" + suffix)                    # keep the extension
        with open(path, "wb") as f:
            f.write(data)                                                # save the upload
        run = subprocess.run(                                            # ask ffmpeg for raw samples
            [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", path,
             "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"],
            capture_output=True)
    if run.returncode != 0 or not run.stdout:                            # unreadable or empty
        raise ValueError("Could not read this audio file.")
    return np.frombuffer(run.stdout, dtype=np.float32)                   # bytes -> numbers


def denoise(samples):
    """Remove low rumble below 80 Hz, then reduce background noise."""
    sos = butter(4, 80, btype="highpass", fs=SAMPLE_RATE, output="sos")  # design the filter
    filtered = sosfilt(sos, samples)                                     # apply it
    return nr.reduce_noise(y=filtered, sr=SAMPLE_RATE, prop_decrease=0.85, stationary=False)


def to_wav(samples):
    """Pack samples into WAV bytes."""
    buf = io.BytesIO()                                                   # file held in memory
    sf.write(buf, samples, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def split_audio(samples):
    """Cut long audio into pieces under 30 s, cutting at the quietest moment."""
    limit = MAX_CHUNK_SECONDS * SAMPLE_RATE                              # longest piece, in samples
    window = SAMPLE_RATE // 5                                            # 0.2 s blocks to compare loudness
    pieces = []
    while len(samples) > limit:                                          # still too long
        search = samples[limit - 5 * SAMPLE_RATE:limit]                  # look in the last 5 seconds
        energy = [np.abs(search[i:i + window]).mean()                    # loudness of each block
                  for i in range(0, len(search) - window + 1, window)]
        cut = limit - 5 * SAMPLE_RATE + int(np.argmin(energy)) * window + window // 2
        pieces.append(samples[:cut])                                     # keep the first part
        samples = samples[cut:]                                          # continue with the rest
    pieces.append(samples)                                               # the final piece
    return pieces


def transcribe(client, samples, catalog):
    """Send each piece to Saaras and join the text."""
    texts = []
    for piece in split_audio(samples):
        resp = client.speech_to_text.transcribe(
            file=("note.wav", to_wav(piece), "audio/wav"),               # name, bytes, type
            model="saaras:v4",
            mode="codemix",                                              # English stays in English letters
            keyterms=keyterms(catalog))
        texts.append((resp.transcript or "").strip())
    text = " ".join(t for t in texts if t)                               # skip silent pieces
    if not text:
        raise ValueError("No speech was detected in this audio.")
    return text


# ---------- Order extraction ----------
def _obj(props):
    """Shorthand for a strict JSON-schema object where every field is required."""
    return {"type": "object", "properties": props,
            "required": list(props), "additionalProperties": False}


STRING = {"type": "string"}                                              # reused schema types
SCHEMA = _obj({
    "clean_context": STRING,                                             # order text without chatter
    "english_translation": STRING,                                       # for staff who read English
    "ignored_noise": {"type": "array", "items": STRING},                 # what was skipped
    "items": {"type": "array", "items": _obj({
        "spoken_text": STRING,                                           # the retailer's words
        "qty": {"type": "number"},                                       # 0 means not said
        "unit": STRING,                                                  # peti, packet, tin...
        "status": {"type": "string", "enum": ["matched", "needs_clarification", "unmatched"]},
        "sku_id": STRING,                                                # "" if not matched
        "candidates": {"type": "array", "items": STRING},                # possible SKU ids
        "clarification_question": STRING})},                             # "" if matched
})


def extract_order(client, text, catalog):
    """Ask Sarvam-105B for the order lines, then check the answer."""
    system = (
        "You take orders for an Indian FMCG distributor. Ignore greetings, chatter and filler. "
        "Match each ordered product to the catalog. Also give an English translation of the message.\n"
        "Exactly one SKU fits: status 'matched' and its sku_id.\n"
        "Several SKUs fit: status 'needs_clarification', sku_id '', list them in candidates, "
        "ask a short Hinglish question. Never guess a pack size.\n"
        "Not in the catalog: status 'unmatched' with a short question.\n"
        "Use qty 0 if no quantity was said. Write unit in lowercase English letters, "
        "or '' if none was said.\n\nCATALOG:\n" + json.dumps(catalog, ensure_ascii=False))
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
    return result


# ---------- Phase 2: the retailer answers the question ----------
ANSWERS = _obj({"answers": {"type": "array", "items": _obj({
    "line": {"type": "integer"},                                         # which order line
    "sku_id": STRING,                                                    # chosen product, "" if not said
    "qty": {"type": "number"}})}})                                       # quantity, 0 if not said


def open_lines(result, choices, quantities):
    """List the order lines that still miss a product or a quantity."""
    pending = []
    for i, item in enumerate(result.get("items", [])):
        if item["status"] == "unmatched":                                # nothing to ask about
            continue
        sku = item["sku_id"] if item["status"] == "matched" else choices.get(i)
        qty = item.get("qty") or quantities.get(i)
        if not sku or not qty:                                           # something is missing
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
    except (TypeError, KeyError, json.JSONDecodeError):                  # empty or broken reply
        raise ValueError("Could not understand the reply. Choose on screen instead.")
    lines = {p["line"]: p for p in pending}
    checked = []
    for a in answers:
        p = lines.get(a.get("line"))
        if p is None:                                                    # not an open line
            continue
        allowed = p["candidates"] or list(by_id)
        sku = a.get("sku_id") if not p["sku_id"] and a.get("sku_id") in allowed else ""
        qty = a.get("qty") or 0
        qty = int(qty) if qty >= 1 and qty == int(qty) else 0            # whole numbers only
        if sku or qty:
            checked.append({"line": p["line"], "sku_id": sku, "qty": qty})
    return checked


# ---------- Amounts and read-back (Phase 3: multilingual + credit-aware) ----------
def estimate(qty, unit, product):
    """Price a line only when the spoken unit matches the catalog's priced unit."""
    spoken = (unit or "").lower().rstrip("s")                            # "packets" -> "packet"
    if spoken and spoken != product["unit"]:
        return None                                                      # e.g. packet vs box price
    return qty * product["price_per_unit"]


READBACK_TEMPLATES = {                                                   # one voice per order language
    "hi-IN": {"order": "Aapka order: {items}.",
              "questions": "Kuch sawaal hain: {qs}",
              "confirm": "Kya yeh order confirm kar dein? Haan ya na batayein.",
              "hold": "Yeh order aapki udhaar limit se zyada hai, isliye confirm karne se pehle payment karna hoga.",
              "speaker": "shubh_hi_customer"},
    "en-IN": {"order": "We have noted your order: {items}.",
              "questions": "Quick clarification needed: {qs}",
              "confirm": "Please say yes or no to confirm this order.",
              "hold": "This order is above your credit limit, so a payment is needed before we can confirm it.",
              "speaker": "simran_en_customer"},
    "ta-IN": {"order": "Ungal order: {items}.",
              "questions": "Oru chinna kelvi: {qs}",
              "confirm": "Indha order confirm pannalama? Aam illai endru sollunga.",
              "hold": "Indha order ungal credit limit-ai thaandugirathu, confirm pannaradhukku munnaadi payment pannunga.",
              "speaker": "shubh_enhi_ads"},
    "kn-IN": {"order": "Nimma order: {items}.",
              "questions": "Ondu sanna prashne: {qs}",
              "confirm": "Ee order confirm madona? Howdu athava illa heli.",
              "hold": "Ee order nimma credit limit miri ide, confirm maaduva munna payment madabeku.",
              "speaker": "shubh_enhi_ads"},
    "mr-IN": {"order": "Tumchi order: {items}.",
              "questions": "Ek chhota prashna aahe: {qs}",
              "confirm": "Hi order confirm karaychi ka? Ho kinva nahi sanga.",
              "hold": "Hi order tumchya credit limit baher aahe, confirm karnyaaadhi payment karaava laagel.",
              "speaker": "shubh_hi_customer"},
}


def readback_script(rows, questions, lang="hi-IN", credit_level="ok"):
    """Confirmation in the retailer's own language; asks for payment when the order is over the credit limit."""
    tpl = READBACK_TEMPLATES.get(lang, READBACK_TEMPLATES["hi-IN"])       # fall back to Hindi
    parts = []
    if rows:
        summary = ", ".join(f"{r['Qty']:g} {r['Unit']} {r['Product']}" for r in rows)
        parts.append(tpl["order"].format(items=summary))                 # read back the confirmed lines
    if questions:
        parts.append(tpl["questions"].format(qs=" ".join(questions)))    # something still unclear
    elif credit_level == "block":
        parts.append(tpl["hold"])                                        # over limit: ask for payment first
    elif rows:
        parts.append(tpl["confirm"])                                     # clear: ask to confirm
    return " ".join(parts)


def speak(client, script, lang="hi-IN"):
    """Turn the script into WAV audio with Bulbul v4 Flash, in the order's language."""
    tpl = READBACK_TEMPLATES.get(lang, READBACK_TEMPLATES["hi-IN"])       # matching persona voice
    resp = client.text_to_speech.convert(
        text=script[:2500],                                              # REST character limit
        language_code=lang if lang in READBACK_TEMPLATES else "hi-IN",   # drives text normalisation
        model="bulbul:v4-flash",
        speaker=tpl["speaker"])                                          # v4 needs a persona id
    return base64.b64decode(resp.audios[0])                              # text -> audio bytes


# ---------- Handwritten slips (Sarvam Vision through Document AI) ----------
def read_slip(client, data, filename, language):
    """Read a photo of an order slip and return its text."""
    mime = "image/png" if filename.lower().endswith(".png") else "image/jpeg"   # file type
    job = client.doc_ai.parse(                                           # start a reading job
        file=[(filename, data, mime)], language=language,
        output_format="md", content_type="handwritten")
    deadline = time.time() + 180                                         # give up after 3 minutes
    while True:
        status = client.doc_ai.get_status(job_id=job.job_id).status      # ask how it is going
        if status in ("completed", "partially_completed"):
            break                                                        # finished
        if status in ("failed", "rejected"):
            raise ValueError("Sarvam could not read this slip.")
        if time.time() > deadline:
            raise ValueError("Reading the slip took too long. Try again.")
        time.sleep(3)                                                    # wait, then check again
    link = client.doc_ai.get_download_url(job_id=job.job_id)             # temporary download link
    with urllib.request.urlopen(link.url, timeout=60) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))           # open the ZIP in memory
    text = "\n".join(archive.read(n).decode("utf-8")                     # join the Markdown files
                     for n in archive.namelist() if n.endswith(".md")).strip()
    if not text:
        raise ValueError("No text was found on this slip.")
    return text


# ---------- Turn a model result plus the user's answers into an order ----------
def review(result, catalog, choices, quantities):
    """Return (table lines, confirmed rows, open questions, items not in the catalog)."""
    by_id = {c["sku_id"]: c for c in catalog}                            # look up products
    lines, rows, questions, unmatched = [], [], [], []
    for i, item in enumerate(result.get("items", [])):
        spoken, status = item["spoken_text"], item["status"]
        if status == "unmatched":                                        # not sold by us
            unmatched.append(spoken)
            lines.append({"Item": spoken, "Qty": "-", "Status": "Not in catalog"})
            continue
        sku = item["sku_id"] if status == "matched" else choices.get(i)  # user picks if unsure
        qty = item.get("qty") or 0                                       # 0 means not said
        if qty <= 0:
            qty = quantities.get(i)                                      # quantity typed by user
        product = by_id.get(sku)
        unit = item.get("unit") or (product["unit"] if product else "")
        question = item.get("clarification_question") or f"{spoken}: kaunsa chahiye?"
        if product is None:
            state_text = "Clarify: " + question
            questions.append(question)
        elif not qty:
            state_text = "Quantity needed"
            questions.append(f"{spoken}: kitna chahiye?")
        else:
            state_text = "Matched"
            rows.append({"SKU": sku, "Product": product["name"], "Qty": qty, "Unit": unit,
                         "Est. Total (Rs)": estimate(qty, item.get("unit"), product)})
        lines.append({"Item": product["name"] if product else spoken,
                      "Qty": f"{qty:g} {unit}".strip() if qty else "?", "Status": state_text})
    return lines, rows, questions, unmatched
