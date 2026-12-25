"""Order logic shared by the dashboard (app.py) and the command line (phase1_pipeline.py)."""
import base64                                    # decode the audio Bulbul sends back
import io                                        # build WAV files in memory
import json                                      # read the catalog and the model's JSON
import os                                        # environment variables and file paths
import subprocess                                # run ffmpeg
import tempfile                                  # short-lived copy of the uploaded audio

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
        "Match each ordered product to the catalog.\n"
        "Exactly one SKU fits: status 'matched' and its sku_id.\n"
        "Several SKUs fit: status 'needs_clarification', sku_id '', list them in candidates, "
        "ask a short Hinglish question. Never guess a pack size.\n"
        "Not in the catalog: status 'unmatched' with a short question.\n"
        "Use qty 0 if no quantity was said. Write unit in lowercase English letters, "
        "or '' if none was said.\n\nCATALOG:\n" + json.dumps(catalog, ensure_ascii=False))
    resp = client.chat.completions(
        model="sarvam-105b",
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": text}],
        temperature=0.0,                                                 # consistent output
        max_tokens=2048,
        reasoning_effort=None,                                         # no thinking tokens
        response_format={"type": "json_schema", "json_schema": {
            "name": "order", "strict": True, "schema": SCHEMA}})
    choice = resp.choices[0]
    content = choice.message.content
    if not content:                                                      # the crash seen in v3
        raise ValueError(f"The model returned nothing ({choice.finish_reason}). Try again.")
    try:
        result = json.loads(content)
    except json.JSONDecodeError:                                         # cut-off or malformed reply
        raise ValueError("The model's reply was not valid JSON. Try again.")
    result["raw_input"] = text                                           # our copy, not the model's
    known = {c["sku_id"] for c in catalog}                               # real SKU ids
    for item in result.get("items", []):
        item["candidates"] = [s for s in item.get("candidates", []) if s in known]
        if item.get("status") == "matched" and item.get("sku_id") not in known:
            item["status"] = "needs_clarification"                       # never trust an invented id
            item["clarification_question"] = "Kaunsa product chahiye?"
    return result


# ---------- Amounts and read-back ----------
def estimate(qty, unit, product):
    """Price a line only when the spoken unit matches the catalog's priced unit."""
    spoken = (unit or "").lower().rstrip("s")                            # "packets" -> "packet"
    if spoken and spoken != product["unit"]:
        return None                                                      # e.g. packet vs box price
    return qty * product["price_per_unit"]


def readback_script(rows, questions):
    """Hinglish confirmation that lists only confirmed lines."""
    parts = []
    if rows:
        parts.append("Aapka order: " + ", ".join(
            f"{r['Qty']:g} {r['Unit']} {r['Product']}" for r in rows) + ".")
    if questions:
        parts.append("Kuch sawaal hain: " + " ".join(questions))
    elif rows:
        parts.append("Kya yeh order confirm kar dein? Haan ya na batayein.")
    return " ".join(parts)


def speak(client, script):
    """Turn the script into WAV audio with Bulbul."""
    resp = client.text_to_speech.convert(
        text=script[:2500],                                              # REST character limit
        language_code="hi-IN",
        model="bulbul:v4-flash",
        speaker="shubh_hi_customer")                                     # v4 needs a persona id
    return base64.b64decode(resp.audios[0])                              # text -> audio bytes
