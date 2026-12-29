"""OrderBol order desk. Run with: streamlit run app.py"""
import datetime                                    # dates for the order history
import os                                          # file extensions
import re                                          # safe file names

import pandas as pd                                # tables and CSV
import streamlit as st                             # web interface

import core                                        # order logic

st.set_page_config(page_title="OrderBol - Distributor Order Desk", layout="wide")

LANGUAGES = {
    "hi-IN": "Hindi",
    "ta-IN": "Tamil",
    "kn-IN": "Kannada",
    "mr-IN": "Marathi",
    "bn-IN": "Bengali",
    "te-IN": "Telugu",
    "gu-IN": "Gujarati",
    "ml-IN": "Malayalam",
    "pa-IN": "Punjabi",
    "od-IN": "Odia",
    "en-IN": "English",
}
# Sample orders per industry. The same engine (intake -> variant guard -> credit -> GST -> collection)
# runs on each catalog; some lines are deliberately ambiguous to show the pack/variant guard.
SAMPLES = {
    "fmcg": [
        ("Lakshmi Kirana Store", "hi-IN", "Bhaiya 2 peti Parle-G, 5 packet Surf aur 1 tin Fortune oil bhej dena"),
        ("Sri Balaji Traders", "ta-IN", "Anna, 3 box Maggi, 2 bag Tata salt anuppunga"),
        ("Verma General Store", "hi-IN", "1 dozen Colgate aur 2 dozen Dettol sabun chahiye"),
        ("Gupta & Sons", "kn-IN", "Sir, 4 peti Parle 20 mattu 1 tin oil kalisi"),
    ],
    "pharma": [
        ("Lakshmi Kirana Store", "hi-IN", "Dolo 650 ki 3 strip aur 1 box ORS bhej do"),
        ("Sri Balaji Traders", "ta-IN", "Crocin 2 strip, Augmentin 1 strip venum"),   # 'crocin' -> 500 or 650?
        ("Gupta & Sons", "hi-IN", "2 strip Pantocid aur 1 bottle cough syrup chahiye"),
    ],
    "hardware": [
        ("Lakshmi Kirana Store", "hi-IN", "Finolex wire 2 coil aur 1 MCB 32 amp bhej do"),  # 'wire' -> 1.5 or 2.5?
        ("Sri Balaji Traders", "ta-IN", "Astral pipe 5 length, anchor switch 1 dozen venum"),  # 'pipe' -> CPVC or PVC?
        ("Gupta & Sons", "hi-IN", "2 coil Finolex 2.5 aur 1 dozen tape"),
    ],
}

# One spoken sample per industry, each with a detail left out so OrderBol has to ask.
VOICE_SAMPLES = {
    "fmcg": ("Shree Ganesh Stores", "hi-IN", "नमस्ते भैया, दो पेटी Parle-G और एक टिन Fortune oil भेज देना।"),
    "pharma": ("City Medicals", "hi-IN", "नमस्ते, Crocin की दो strip और एक box ORS भेज देना।"),
    "hardware": ("Shakti Electricals", "hi-IN", "नमस्ते भैया, Finolex wire के दो coil और एक MCB भेज देना।"),
}


@st.cache_data(show_spinner=False)
def sample_voice(text, lang):
    """Bulbul speaks the sample once; later visitors reuse the clip instead of spending API credits."""
    return core.speak(core.get_client(), text, lang)


state = st.session_state
industry = state.get("industry", "fmcg")
catalog = core.load_catalog(industry)
by_id = {c["sku_id"]: c for c in catalog}


def add_order(store, source, lang, text=None, data=None, filename=None, sample=False):
    """Put a new, unprocessed order at the top of the feed."""
    state.next_id += 1
    state.orders.insert(0, {
        "id": state.next_id, "store": store, "source": source, "lang": lang,
        "text": text, "data": data, "filename": filename,
        "result": None, "confirmed": False, "flag": False,
        "choices": {}, "quantities": {}, "voice": None,
        "approved_rows": [], "approved_total": 0, "sample": sample,
    })
    state.active = state.next_id


def seed_industry(ind):
    """(Re)seed the feed and ledger for an industry — used at startup and when switching modes."""
    state.industry = ind
    state.orders, state.next_id, state.active, state.sim = [], 0, None, 0
    state.retailers = core.load_retailers()
    state.collections = []                             # payments logged today, for the end-of-day summary
    state.reminders = {}
    for store, lang, message in reversed(SAMPLES.get(ind, SAMPLES["fmcg"])):
        add_order(store, "text", lang, text=message)


if "orders" not in state:
    seed_industry(industry)

if state.get("flash"):                                 # show a one-time confirmation that survives st.rerun()
    st.toast(state.pop("flash"))


def retailer_of(order):
    """The ledger record for this order's retailer, or None if they are new."""
    return state.retailers.get(core.normalize_name(order["store"]))


def order_amount(order):
    """GST-inclusive payable for this order — the single figure credit, receivables and
    collection all use (0 until it is processed)."""
    if order["confirmed"]:
        return order.get("approved_total", 0)
    if not order["result"]:
        return 0
    # The feed is drawn before the workspace, so pick up this run's dropdown/quantity edits here.
    for i in range(len(order["result"].get("items", []))):
        for store, key in ((order["choices"], f"sku_{order['id']}_{i}"),
                           (order["quantities"], f"qty_{order['id']}_{i}")):
            if key in state:
                store[i] = state[key]
    rows = core.review(order["result"], catalog, order["choices"], order["quantities"])[1]
    return core.invoice_breakup(rows, by_id)[3]            # grand total incl. GST


def credit_of(order):
    """Credit assessment: the snapshot saved at approval, or a live check before that."""
    if order.get("credit_snapshot"):
        return order["credit_snapshot"]
    return core.credit_status(retailer_of(order), order_amount(order))


def status_of(order):
    """Label shown in the feed."""
    if order["confirmed"]:
        return "CONFIRMED"
    return "NEEDS CHECK" if order["result"] else "NEW"


def open_questions(order):
    """True when a processed order still has something to ask."""
    if not order["result"]:
        return False
    return bool(core.review(order["result"], catalog, order["choices"], order["quantities"])[2])


def voice_label(lang, spoken):
    """Say which language the audio is really in."""
    name = core.TRANSLATE_LANGUAGES[lang]
    if spoken == lang:
        return f"Spoken in {name} by Sarvam Bulbul."
    return (f"Bulbul has no {name} voice yet, so this audio is the same message in "
            f"{core.TRANSLATE_LANGUAGES[spoken]}. The text above is in {name}.")


def process(order, use_denoise):
    """Run speech or slip reading, then match products using retailer preferences."""
    client = core.get_client()
    notes = []
    if order["source"] == "voice":
        suffix = os.path.splitext(order["filename"])[1].lower() or ".wav"
        samples = core.decode_audio(order["data"], suffix)
        if use_denoise:
            samples = core.denoise(samples)
        order["seconds"] = len(samples) / core.SAMPLE_RATE
        text = core.transcribe(client, samples, catalog)
    elif order["source"] == "slip":
        text, notes = core.clean_slip(core.read_slip(client, order["data"], order["filename"], order["lang"]))
        if not text:
            raise ValueError("Every line on this slip looks crossed out.")
    else:
        text = order["text"]
    retailer = retailer_of(order)
    prefs = retailer.get("preferences") if retailer else None
    order["result"] = core.extract_order(client, text, catalog, retailer_prefs=prefs, industry=industry)
    order["result"]["notes"] = notes


# ---------- Header ----------
title, ind_col, controls = st.columns([2.2, 1.3, 1])
title.title("OrderBol")
title.markdown("Takes retailer orders by voice, text or slip photo, checks their credit, and helps you collect dues.")
inds = list(core.INDUSTRIES)
chosen_ind = ind_col.selectbox("Industry", inds, index=inds.index(industry),
                               format_func=core.INDUSTRIES.get, key="industry_pick")
if chosen_ind != industry:                         # switching mode reseeds the feed with that catalog's samples
    seed_industry(chosen_ind)
    st.rerun()
language = controls.selectbox("Show orders in", ["All"] + list(LANGUAGES.values()))
samples_now = SAMPLES.get(industry, SAMPLES["fmcg"])
if controls.button("+ Simulate order", width="stretch"):
    store, lang, message = samples_now[state.sim % len(samples_now)]
    state.sim += 1
    add_order(store, "text", lang, text=message)

st.caption(f"Mode: **{core.INDUSTRIES[industry]}** — same engine, {len(catalog)} sample SKUs. "
           f"The retailer ledger is shared sample data across modes.")
with st.container(border=True):
    guide, go = st.columns([3, 1.2], vertical_alignment="center")
    guide.markdown("**New here? Try it in a minute:** add the sample voice note, press **Process order**, "
                   "answer the question it asks, then **Approve order**.")
    if go.button("🎙️ Add sample voice note", type="primary", width="stretch", key="voice_sample"):
        s_store, s_lang, s_text = VOICE_SAMPLES[industry]
        try:
            with st.spinner("Preparing the voice note..."):
                clip = sample_voice(s_text, s_lang)
            add_order(s_store, "voice", s_lang, data=clip, filename="sample.wav", sample=True)
        except Exception as e:
            st.error(f"Could not prepare the sample voice note: {e}")
counts = st.columns(6)                             # filled in at the end, after any changes

with st.expander("Add a retailer order"):
    brands = ", ".join(dict.fromkeys(c["brand"] for c in catalog))
    st.caption(f"Stocked catalog brands: {brands}")
    store = st.text_input("Retailer name", "New retailer")
    kind = st.radio("Input", ["Record", "Upload audio", "Slip photo", "Text"], horizontal=True)
    lang = st.selectbox("Language of the order", list(LANGUAGES), format_func=LANGUAGES.get)
    recorded = uploaded = photo = None
    message = ""
    if kind == "Record":
        recorded = st.audio_input("Speak the order")
    elif kind == "Upload audio":
        uploaded = st.file_uploader("Voice note", type=["wav", "mp3", "m4a", "ogg", "opus", "aac"])
    elif kind == "Slip photo":
        photo = st.file_uploader("Photo of the slip", type=["jpg", "jpeg", "png"])
    else:
        message = st.text_area("Message", placeholder=f"e.g. {samples_now[0][2]}")
    if st.button("Add to feed", type="primary"):
        audio = recorded or uploaded
        if audio:
            add_order(store, "voice", lang, data=audio.getvalue(), filename=audio.name or "rec.wav")
        elif photo:
            add_order(store, "slip", lang, data=photo.getvalue(), filename=photo.name)
        elif message.strip():
            add_order(store, "text", lang, text=message.strip())
        else:
            st.warning("Record, upload or type an order first.")

# ---------- Retailer credit ledger & live payment collection ----------
with st.expander("Your business name & UPI ID (used on invoices and pay QRs)"):
    st.text_input("Business name", value="OrderBol Distributors", key="biz_name")
    typed = st.text_input("Your UPI ID", key="biz_upi", placeholder="yourname@bank").strip()
    if not typed:
        st.caption("Blank: pay QRs use a demo ID. Don't send money to it.")
    elif not core.valid_upi_id(typed):
        st.error("That doesn't look like a UPI ID (name@bank). No pay QR will be made until it is fixed.")
    else:
        st.caption(f"Pay QRs will pay **{typed}**. Scan one and check the name your UPI app shows before sharing.")
vpa = typed or core.DEMO_VPA
if not core.valid_upi_id(vpa):
    vpa = None
pays_to = f"Pays to {vpa}." if typed else "Demo UPI ID - don't pay."

with st.expander("Retailer credit ledger & udhaar collection"):
    ledger = []
    overdue_total = 0
    overdue_book = {}                                      # key -> (retailer, aging, oldest-bucket days) for the collection desk
    for key, r in state.retailers.items():
        limit, out = r["credit_limit"], r["outstanding"]
        ag = core.aging_buckets(r)
        overdue_total += ag["31-60"] + ag["60+"]
        if ag["31-60"] + ag["60+"] > 0:
            overdue_book[key] = (r, ag, core.oldest_overdue_days(r))   # exact age of the oldest unpaid lot
        ledger.append({
            "Retailer": r["name"],
            "Credit limit (Rs)": limit,
            "Outstanding (Rs)": out,
            "Available (Rs)": limit - out,
            "Used %": round(100 * out / limit) if limit else 0,
            "0-30 (Rs)": ag["0-30"],
            "31-60 (Rs)": ag["31-60"],
            "60+ overdue (Rs)": ag["60+"],
            "Learned prefs": len(r.get("preferences", {})),
        })
    st.dataframe(pd.DataFrame(ledger), hide_index=True, width="stretch")
    st.caption(
        f"Approving an order adds its total to the retailer's balance; payments clear the oldest udhaar first. "
        f"**Overdue (31+ days): Rs {overdue_total:,.0f}** across all retailers."
    )

    p1, p2, p3 = st.columns([2, 1.5, 1])
    pay_key = p1.selectbox(
        "Record payment for",
        list(state.retailers.keys()),
        format_func=lambda k: f"{state.retailers[k]['name']} (Due: Rs {state.retailers[k]['outstanding']:,.0f})",
    )
    pay_amt = p2.number_input("Payment received (Rs)", min_value=100, step=500, value=5000)
    p3.write("")
    if p3.button("Record payment", width="stretch"):
        ret = state.retailers[pay_key]
        applied = core.record_payment(ret, pay_amt)      # amount that actually cleared dues (<= outstanding)
        state.collections.append({"date": core.today_ist().isoformat(),
                                  "retailer": ret["name"], "amount": applied})
        state.flash = f"Recorded Rs {applied:,.0f} from {ret['name']}. New balance: Rs {ret['outstanding']:,.0f}"
        st.rerun()

    # ----- Collection desk: vernacular udhaar reminders (ageing -> Translate -> Bulbul -> WhatsApp) -----
    st.markdown("---")
    st.markdown("**Collection desk — spoken udhaar reminders in the retailer's language**")
    if not overdue_book:
        st.caption("No retailer is overdue (31+ days). Reminders appear here once udhaar ages past 30 days.")
    else:
        biz = state.get("biz_name", "OrderBol Distributors")
        rc1, rc2, rc3 = st.columns([2, 1.5, 1])
        rem_key = rc1.selectbox(
            "Remind retailer", list(overdue_book),
            format_func=lambda k: (f"{overdue_book[k][0]['name']} — Rs "
                                   f"{overdue_book[k][1]['31-60'] + overdue_book[k][1]['60+']:,.0f} overdue"),
            key="rem_sel")
        tl = list(core.TRANSLATE_LANGUAGES)
        rem_lang = rc2.selectbox("Language", tl, index=tl.index("hi-IN"),
                                 format_func=core.TRANSLATE_LANGUAGES.get, key="rem_lang")
        rc3.write("")
        if rc3.button("Generate reminder", width="stretch", key="rem_gen"):
            r, ag, oldest = overdue_book[rem_key]
            eng = core.collection_reminder(r["name"], ag, r["outstanding"], biz=biz, oldest_days=oldest)
            rec = {"lang": rem_lang, "english": eng, "text": eng, "audio": None,
                   "due": round(r["outstanding"]), "biz": biz, "warnings": []}
            translated_ok = rem_lang == "en-IN"
            with st.spinner("Translating and voicing via Sarvam..."):
                if rem_lang != "en-IN":                                 # translate the English draft
                    try:
                        rec["text"] = core.translate_message(core.get_client(), eng, rem_lang)
                        translated_ok = True
                    except Exception as e:
                        rec["warnings"].append(f"Translation failed — showing the English reminder: {e}")
                if translated_ok:                                       # never read an English fallback in a regional voice
                    try:
                        rec["audio"], rec["spoken"] = core.voice_message(core.get_client(), eng, rem_lang, rec["text"])
                    except Exception as e:
                        rec["warnings"].append(f"Voice generation failed — the text reminder is still ready: {e}")
            state.setdefault("reminders", {})[rem_key] = rec
            st.rerun()

        rec = state.get("reminders", {}).get(rem_key)
        if rec:
            st.caption(f"Reminder → {core.TRANSLATE_LANGUAGES.get(rec['lang'], rec['lang'])} "
                       f"(WhatsApp-ready; paste or forward to the retailer)")
            st.code(rec["text"], language=None)
            st.link_button("Open in WhatsApp", core.whatsapp_link(rec["text"]))
            for w in rec.get("warnings", []):                            # shown here, so st.rerun() can't wipe them
                st.warning(w)
            if rec.get("audio"):
                st.audio(rec["audio"], format="audio/wav")
                st.caption(voice_label(rec["lang"], rec["spoken"]))
            if rec.get("due") and vpa:                                   # 1-tap UPI pay QR for the full balance
                ref = re.sub(r"[^a-z0-9]", "", core.normalize_name(rem_key))[:12]   # alphanumeric tr, UPI-safe
                link = core.upi_link(rec["due"], rec.get("biz", "Distributor"), vpa=vpa, note="OrderBol dues",
                                     tr=f"OB{ref}")
                qcol, tcol = st.columns([1, 3])
                qcol.image(core.upi_qr_png(link), width=150)
                tcol.caption(f"Scan to pay **full balance Rs {rec['due']:,}** (GPay / PhonePe / Paytm). "
                             f"{pays_to}")
                tcol.code(link, language=None)

# ---------- Approved orders & bulk ERP / Tally export ----------
approved_list = [o for o in state.orders if o["confirmed"]]
with st.expander(f"Approved orders & Tally/ERP export ({len(approved_list)})"):
    if not approved_list:
        st.caption("No orders approved yet. Approve an order below to export bulk CSV or TallyPrime XML.")
    else:
        summary_rows = []
        flat_rows = []
        tally_payload = []
        for o in approved_list:
            summary_rows.append({
                "Order #": o["id"],
                "Retailer": o["store"],
                "Language": LANGUAGES.get(o["lang"], o["lang"]),
                "Lines": len(o["approved_rows"]),
                "Total (Rs)": o["approved_total"],
            })
            tally_payload.append({
                "id": o["id"],
                "store": o["store"],
                "lang": LANGUAGES.get(o["lang"], o["lang"]),
                "total": o["approved_total"],
                "rows": o["approved_rows"],
            })
            for r in o["approved_rows"]:
                flat_rows.append({"Order #": o["id"], "Retailer": o["store"], **r})
        st.dataframe(pd.DataFrame(summary_rows), hide_index=True, width="stretch")
        ex1, ex2 = st.columns(2)
        ex1.download_button(
            "Download all approved orders (CSV)",
            pd.DataFrame(flat_rows).to_csv(index=False).encode("utf-8"),
            f"orderbol_approved_{core.today_ist().isoformat()}.csv",
            "text/csv",
            width="stretch",
        )
        ex2.download_button(
            "Download TallyPrime Sales Orders (XML)",
            core.to_tally_xml(tally_payload).encode("utf-8"),
            f"orderbol_tally_{core.today_ist().isoformat()}.xml",
            "application/xml",
            width="stretch",
        )

# ---------- End-of-day sales & collections summary ----------
today_iso = core.today_ist().isoformat()
with st.expander("End-of-day summary (today)"):
    todays_orders = [o for o in state.orders if o["confirmed"] and o.get("approved_at") == today_iso]
    order_value = sum(o["approved_total"] for o in todays_orders)
    gst_today = sum(o["approved_total"] - core.priced_total(o["approved_rows"]) for o in todays_orders)
    todays_payments = [c for c in state.collections if c["date"] == today_iso]
    cash_in = sum(c["amount"] for c in todays_payments)
    e = st.columns(4)
    e[0].metric("Orders booked", len(todays_orders))
    e[1].metric("Order value (incl GST)", f"Rs {order_value:,.0f}")
    e[2].metric("GST on today's orders", f"Rs {gst_today:,.0f}")
    e[3].metric("Payments collected", f"Rs {cash_in:,.0f}")
    if todays_payments:
        st.caption("Collections today: "
                   + ", ".join(f"{c['retailer']} Rs {c['amount']:,.0f}" for c in todays_payments))
    else:
        st.caption("No payments logged yet today.")

use_denoise = st.checkbox("Reduce background noise in voice notes", value=False)
feed, desk = st.columns([1, 2.6], gap="large")

# ---------- Left: incoming orders ----------
with feed:
    st.subheader("Incoming orders")
    icons = {"voice": "🎙️ voice note", "slip": "📷 handwritten slip", "text": "💬 text message"}
    for order in state.orders:
        name = LANGUAGES[order["lang"]]
        if language != "All" and name != language:
            continue
        with st.container(border=True):
            st.text(order["store"])
            st.caption(f"{icons[order['source']]} · {name}")
            badges = []
            level = credit_of(order)["level"]
            if level == "block":
                badges.append("🚩 OVER LIMIT")
            elif level == "new":
                badges.append("🆕 NEW RETAILER")
            if order["flag"]:
                badges.append("CREDIT FLAG")
            tail = (" · " + " · ".join(badges)) if badges else ""
            st.caption(f"**{status_of(order)}**{tail}")
            if st.button("Open", key=f"open_{order['id']}", width="stretch",
                         type="primary" if order["id"] == state.active else "secondary"):
                state.active = order["id"]
                st.rerun()


def reply_box(order):
    """Phase 2 + Phase 4 UX hint: fill in open questions from the retailer's reply."""
    oid, result = order["id"], order["result"]
    pending = core.open_lines(result, order["choices"], order["quantities"])
    if order.get("note"):
        st.success(order.pop("note"))
    if not pending:
        return
    st.caption("Tip: Record or type the retailer's answer below, or pick directly from the dropdowns.")
    spoken = st.audio_input("Record the retailer's answer", key=f"voice_reply_{oid}")
    eg = {"fmcg": "20 wala", "pharma": "650mg", "hardware": "2.5 sqmm"}.get(industry, "20 wala")
    typed = st.text_input(f"Or type it, for example: {eg}", key=f"text_reply_{oid}")
    if not st.button("Apply answer", key=f"apply_{oid}"):
        return
    if not spoken and not typed.strip():
        st.warning("Record or type an answer first.")
        return
    try:
        with st.spinner("Reading the answer..."):
            client = core.get_client()
            reply = typed.strip() or core.transcribe(
                client, core.decode_audio(spoken.getvalue(), ".wav"), catalog)
            answers = core.resolve_reply(client, reply, pending, catalog)
    except Exception as e:
        st.error(f"Could not apply the answer: {e}")
        return
    if not answers:
        st.warning(f"No clear answer in: {reply}")
        return
    for ans in answers:
        i = ans["line"]
        if ans["sku_id"]:
            order["choices"][i] = state[f"sku_{oid}_{i}"] = ans["sku_id"]
        if ans["qty"]:
            order["quantities"][i] = state[f"qty_{oid}_{i}"] = ans["qty"]
    order["note"] = f"Heard: {reply}. Updated {len(answers)} line(s)."
    st.rerun()


def workspace(order):
    """Right-hand side: the four steps for the selected order."""
    oid, result = order["id"], order["result"]
    st.subheader("Active order")
    st.text(order["store"])

    # ----- 1. Raw input and understanding -----
    with st.container(border=True):
        st.markdown("**1. Raw input and AI understanding**")
        if order["source"] == "voice":
            st.audio(order["data"])
            if order.get("sample"):
                st.caption("Sample order, spoken by Sarvam Bulbul. Record your own under **Add a retailer order**.")
        elif order["source"] == "slip":
            st.image(order["data"], width=260)
        else:
            st.text(order["text"])
        if st.button("Process order" if not result else "Process again", key=f"run_{oid}",
                     type="primary" if not result else "secondary",
                     disabled=order["confirmed"]):
            order.update(result=None, choices={}, quantities={}, voice=None, xlate=None)
            for key in [k for k in state if str(k).startswith((f"sku_{oid}_", f"qty_{oid}_"))]:
                del state[key]
            try:
                with st.spinner("Reading and matching..."):
                    process(order, use_denoise)
            except Exception as e:
                st.error(f"Could not process the order: {e}")
            result = order["result"]
        if result:
            a, b = st.columns(2)
            a.caption("What was heard or read")
            a.text(result["raw_input"])
            b.caption("English translation")
            b.text(result.get("english_translation", ""))
            for note in result.get("notes", []):
                st.info(note)
    if not result:
        return

    # ----- 2. Matched order table and ambiguity check -----
    with st.container(border=True):
        st.markdown("**2. Matched order and ambiguity check**")
        table_area = st.empty()
        if not order["confirmed"]:
            reply_box(order)
        for i, item in enumerate(result.get("items", [])):
            if item["status"] == "unmatched":
                continue
            if item["status"] != "matched":
                key = f"sku_{oid}_{i}"
                if key not in state:
                    state[key] = order["choices"].get(i)
                order["choices"][i] = st.selectbox(
                    f"Which product is '{item['spoken_text']}'?",
                    item["candidates"] or list(by_id), index=None, key=key,
                    placeholder="Not chosen yet", disabled=order["confirmed"],
                    format_func=lambda s: by_id[s]["name"])
            if (item.get("qty") or 0) <= 0:
                key = f"qty_{oid}_{i}"
                if key not in state:
                    state[key] = order["quantities"].get(i)
                order["quantities"][i] = st.number_input(
                    f"Quantity for '{item['spoken_text']}'", min_value=1, step=1,
                    value=None, key=key, disabled=order["confirmed"])
        lines, rows, questions, unmatched = core.review(
            result, catalog, order["choices"], order["quantities"], order["lang"])
        # Credit is judged on THIS run's resolved rows, so the figure never lags a selection behind.
        amt_now = core.invoice_breakup(rows, by_id)[3] if rows else 0
        cred = order.get("credit_snapshot") or core.credit_status(retailer_of(order), amt_now)
        if lines:
            table_area.dataframe(pd.DataFrame(lines), hide_index=True, width="stretch")
        else:
            table_area.warning("No products were found.")

        # Stranger Test Fix: show available catalog items whenever anything is unmatched
        if unmatched:
            st.info(
                "**Not in catalog:** " + ", ".join(unmatched)
                + "\n\n**Available in this distributor's catalog:**\n- "
                + "\n- ".join(core.catalog_summary(catalog))
            )

        script = core.readback_script(
            rows, questions, order["lang"], cred["level"], cred.get("over_by", 0)
        )
        st.caption(f"Bulbul voice prompt ({LANGUAGES.get(order['lang'], order['lang'])})")
        st.text(script or "Nothing to read yet.")

    # ----- 3. Retailer and credit -----
    with st.container(border=True):
        st.markdown("**3. Retailer and credit**")
        retailer = retailer_of(order)
        if retailer is None:
            st.warning(f"{order['store']} is a new retailer - no credit history yet.")
            st.caption("Approving opens a credit account with a default Rs 10,000 limit.")
        else:
            m = st.columns(4)
            m[0].metric("Credit limit", f"Rs {cred['limit']:,.0f}")
            m[1].metric("Outstanding", f"Rs {cred['outstanding']:,.0f}")
            m[2].metric("This order", f"Rs {cred['amount']:,.0f}")
            m[3].metric("After approval", f"Rs {cred['new_balance']:,.0f}")
            if cred["level"] == "block":
                st.error("⚠ " + cred["message"] + " — needs payment or owner review before approval.")
                # Quick inline payment collection right where the block happens
                if not order["confirmed"]:
                    needed = max(100, int(cred["over_by"]))
                    q1, q2 = st.columns([2, 1])
                    quick_pay = q1.number_input(
                        "Quick-log payment received (Rs)",
                        min_value=100,
                        step=500,
                        value=needed,
                        key=f"qpay_{oid}",
                    )
                    q2.write("")
                    if q2.button("Log payment", key=f"qpay_btn_{oid}", width="stretch"):
                        applied = core.record_payment(retailer, quick_pay)
                        state.collections.append({"date": core.today_ist().isoformat(),
                                                  "retailer": retailer["name"], "amount": applied})
                        state.flash = (f"Logged Rs {applied:,.0f} from {retailer['name']}. "
                                       f"New balance: Rs {retailer['outstanding']:,.0f}")
                        st.rerun()
            elif cred["level"] == "warn":
                st.warning(cred["message"])
            else:
                st.success(cred["message"])
            if retailer.get("preferences"):
                prefs_txt = ", ".join(
                    f"'{k}' → {by_id[v]['name']}"
                    for k, v in retailer["preferences"].items() if v in by_id
                )
                if prefs_txt:
                    st.caption(f"Learned retailer preferences: {prefs_txt}")
            if retailer.get("history"):
                st.caption("Recent orders")
                for h in retailer["history"][:3]:
                    st.caption(f"{h['date']} · Rs {h['total']:,.0f} · {h['items']}")
            addons = core.suggest_addons(retailer, [r["SKU"] for r in rows], catalog)
            if addons and not order["confirmed"]:
                st.info("💡 **Basket-lift:** usually also orders " + ", ".join(addons)
                        + " — worth suggesting to the retailer.")
            if retailer.get("reorder") and not order["confirmed"]:
                if st.button("Reorder usual items", key=f"reorder_{oid}"):
                    add_order(order["store"], "text", order["lang"], text=retailer["reorder"])
                    st.rerun()

    # ----- 4. Actions and export -----
    with st.container(border=True):
        st.markdown("**4. Actions and export**")
        c1, c2, c3 = st.columns(3)
        if c1.button("Read back via Bulbul", key=f"say_{oid}", disabled=not script, width="stretch"):
            try:
                with st.spinner("Generating audio..."):
                    order["voice"] = (script, core.speak(core.get_client(), script, order["lang"]))
            except Exception as e:
                st.error(f"Read-back failed: {e}")
        approve_label = "Approve (over limit)" if cred["level"] == "block" else "Approve order"
        if c2.button(approve_label, key=f"ok_{oid}", type="primary", width="stretch",
                     disabled=bool(questions) or not rows or order["confirmed"]):
            amt = order_amount(order)
            retailer = retailer_of(order)
            key = core.normalize_name(order["store"])
            if retailer is None:
                retailer = {
                    "name": order["store"],
                    "credit_limit": 10000,
                    "outstanding": 0,
                    "reorder": "",
                    "preferences": {},
                    "history": [],
                }
                state.retailers[key] = retailer
            # Learn retailer's clarified pack-size choices for future orders
            for i, chosen_sku in order["choices"].items():
                if chosen_sku and i < len(result.get("items", [])):
                    spoken_key = core.preference_key(result["items"][i]["spoken_text"])
                    if spoken_key:
                        retailer.setdefault("preferences", {})[spoken_key] = chosen_sku
            today = core.today_ist().isoformat()
            snapshot = core.credit_status(retailer, amt)
            items_text = ", ".join(f"{x['Qty']:g} {x['Unit']} {x['Product']}" for x in rows)
            retailer["outstanding"] = snapshot["new_balance"]
            core.add_invoice(retailer, amt, today)                 # dated open invoice -> feeds aging
            retailer["history"].insert(0, {
                "date": today,
                "total": amt,
                "items": items_text,
                "skus": [x["SKU"] for x in rows],                  # remembered for basket-lift suggestions
            })
            retailer["reorder"] = items_text or retailer.get("reorder", "")
            order["credit_snapshot"] = snapshot
            order["approved_rows"] = rows
            order["approved_total"] = amt
            order["approved_at"] = today
            order["confirmed"] = True
            st.rerun()
        if c3.button("Remove credit flag" if order["flag"] else "Flag credit / review",
                     key=f"flag_{oid}", width="stretch"):
            order["flag"] = not order["flag"]
            st.rerun()

        if order["voice"] and order["voice"][0] == script:
            st.audio(order["voice"][1], format="audio/wav")

        if rows:
            total = core.priced_total(rows)
            _, taxable_total, gst_total, grand = core.invoice_breakup(rows, by_id)
            margin_rs, margin_pct = core.order_margin(rows, by_id)
            mcols = st.columns(3)
            mcols[0].metric("Order value (pre-GST)", f"Rs {total:,.0f}")
            mcols[1].metric("With GST", f"Rs {grand:,.0f}", f"+Rs {gst_total:,.0f} GST")
            mcols[2].metric("Distributor margin", f"Rs {margin_rs:,.0f}", f"{margin_pct:g}%")
            if any(r["Est. Total (Rs)"] is None for r in rows):
                st.caption("Lines in a different unit from the catalog are not priced.")
        if rows and not order["confirmed"] and not questions:
            what = "" if cred["level"] == "block" else "retailer's confirmation, "
            st.caption(f"Approve the order to generate the {what}GST invoice and UPI pay QR.")
        # The retailer's confirmation, invoice and pay QR are generated only once the order
        # is approved — before that it is still a quote under credit review, not a confirmed order.
        # Exception: an over-limit order needs its payment request BEFORE anyone approves it.
        can_message = bool(rows) and (order["confirmed"] or (cred["level"] == "block" and not questions))
        if can_message:
            label = "WhatsApp confirmation" if order["confirmed"] and cred["level"] != "block" else "WhatsApp payment request"
            with st.expander(label):
                wa_text = core.whatsapp_reply(order["store"], rows, cred, order["lang"])
                st.code(wa_text, language=None)
                st.link_button("Open in WhatsApp", core.whatsapp_link(wa_text))
        if rows and order["confirmed"]:
            grand = core.invoice_breakup(rows, by_id)[3]
            payee = state.get("biz_name", "OrderBol Distributors")
            with st.expander("GST proforma invoice"):
                st.code(core.proforma_invoice(order["store"], rows, core.today_ist().isoformat(),
                                              by_id, oid, payee=payee, vpa=vpa), language=None)
                if grand > 0 and vpa:                                    # pay-the-invoice UPI QR
                    pay = core.upi_link(grand, payee, vpa=vpa, note=f"OB-{oid}", tr=f"OB{oid}")
                    qc, tc = st.columns([1, 3])
                    qc.image(core.upi_qr_png(pay), width=150)
                    tc.caption(f"Scan to pay this invoice — **Rs {grand:,.0f}**. {pays_to}")
        if can_message:
            with st.expander("Translate and hear this message (22 Indian languages)"):
                tlangs = list(core.TRANSLATE_LANGUAGES)
                tc1, tc2 = st.columns([2, 1])
                tgt = tc1.selectbox(
                    "Target language (22 Indian languages + English)", tlangs,
                    index=tlangs.index(order["lang"]) if order["lang"] in tlangs else 0,
                    format_func=core.TRANSLATE_LANGUAGES.get, key=f"xlang_{oid}")
                tc2.write("")
                base = core.whatsapp_reply(order["store"], rows, cred, "en-IN")        # English source text
                if tc2.button("Translate & speak", key=f"xbtn_{oid}", width="stretch"):
                    order["xlate"] = None
                    try:
                        with st.spinner("Translating and voicing via Sarvam..."):
                            client = core.get_client()
                            text = core.translate_message(client, base, tgt)
                            order["xlate"] = {"lang": tgt, "source": base, "text": text, "audio": None}
                            order["xlate"]["audio"], order["xlate"]["spoken"] = core.voice_message(
                                client, base, tgt, text)
                    except Exception as e:                                             # keep the text if only the voice failed
                        what = "Voice failed, the text is still ready" if order["xlate"] else "Translation failed"
                        st.error(f"{what}: {e}")
                if order.get("xlate"):
                    x = order["xlate"]
                    if x["source"] != base:                                           # order/credit changed since
                        st.caption("Order changed — translate again for an up-to-date message.")
                    else:
                        st.caption(f"Sarvam Translate → {core.TRANSLATE_LANGUAGES[x['lang']]}")
                        st.code(x["text"], language=None)
                        if x["audio"]:
                            st.audio(x["audio"], format="audio/wav")
                            st.caption(voice_label(x["lang"], x["spoken"]))
                        st.link_button("Open in WhatsApp", core.whatsapp_link(x["text"]))

        if order["confirmed"]:
            safe = re.sub(r"[^A-Za-z0-9]+", "_", order["store"]).strip("_") or "order"
            d1, d2 = st.columns(2)
            d1.download_button(
                "Download order sheet (CSV)",
                pd.DataFrame(rows).to_csv(index=False).encode("utf-8"),
                f"{safe}_{oid}.csv",
                "text/csv",
                key=f"csv_{oid}",
                width="stretch",
            )
            single_tally = core.to_tally_xml([{
                "id": oid,
                "store": order["store"],
                "lang": LANGUAGES.get(order["lang"], order["lang"]),
                "total": order["approved_total"],
                "rows": rows,
            }])
            d2.download_button(
                "Download Tally XML",
                single_tally.encode("utf-8"),
                f"{safe}_{oid}_tally.xml",
                "application/xml",
                key=f"xml_{oid}",
                width="stretch",
            )
            d3, d4 = st.columns(2)
            d3.download_button(
                "Download dispatch note (TXT)",
                core.dispatch_note(order["store"], rows, order["approved_total"],
                                   core.today_ist().isoformat(), cred).encode("utf-8"),
                f"{safe}_{oid}_dispatch.txt",
                "text/plain",
                key=f"disp_{oid}",
                width="stretch",
            )
            d4.download_button(
                "Download GST proforma invoice (TXT)",
                core.proforma_invoice(order["store"], rows, core.today_ist().isoformat(), by_id, oid,
                                      payee=state.get("biz_name", "OrderBol Distributors"),
                                      vpa=vpa).encode("utf-8"),
                f"{safe}_{oid}_invoice.txt",
                "text/plain",
                key=f"inv_{oid}",
                width="stretch",
            )


with desk:
    current = next((o for o in state.orders if o["id"] == state.active), None)
    if current:
        workspace(current)

# ---------- Header counts & business KPIs ----------
pending_cnt = sum(not o["confirmed"] for o in state.orders)
clarify_cnt = sum(open_questions(o) and not o["confirmed"] for o in state.orders)
credit_cnt = sum(o["flag"] or credit_of(o)["level"] == "block" for o in state.orders)
approved_val = sum(o.get("approved_total", 0) for o in state.orders if o["confirmed"])
approved_margin = sum(
    core.order_margin(o["approved_rows"], by_id)[0]
    for o in state.orders if o["confirmed"]
)
receivables = sum(r["outstanding"] for r in state.retailers.values())

counts[0].metric("Pending", pending_cnt)
counts[1].metric("Needs clarification", clarify_cnt)
counts[2].metric("Credit flags", credit_cnt)
counts[3].metric("Approved value", f"Rs {approved_val:,.0f}")
counts[4].metric("Approved margin", f"Rs {approved_margin:,.0f}")
counts[5].metric("Total receivables", f"Rs {receivables:,.0f}")
