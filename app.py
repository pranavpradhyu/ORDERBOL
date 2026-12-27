"""OrderBol order desk. Run with: streamlit run app.py"""
import datetime                                    # dates for the order history
import os                                          # file extensions
import re                                          # safe file names

import pandas as pd                                # tables and CSV
import streamlit as st                             # web interface

import core                                        # order logic

st.set_page_config(page_title="OrderBol - Distributor Order Desk", layout="wide")

LANGUAGES = {"hi-IN": "Hindi", "ta-IN": "Tamil", "kn-IN": "Kannada",   # codes to names
             "mr-IN": "Marathi", "en-IN": "English"}
SAMPLES = [                                        # made-up messages for demos
    ("Lakshmi Kirana Store", "hi-IN", "Bhaiya 2 peti Parle-G, 5 packet Surf aur 1 tin Fortune oil bhej dena"),
    ("Sri Balaji Traders", "ta-IN", "Anna, 3 box Maggi, 2 bag Tata salt anuppunga"),
    ("Verma General Store", "hi-IN", "1 dozen Colgate aur 2 dozen Dettol sabun chahiye"),
    ("Gupta & Sons", "kn-IN", "Sir, 4 peti Parle 20 mattu 1 tin oil kalisi"),
]

catalog = core.load_catalog()                      # products
by_id = {c["sku_id"]: c for c in catalog}          # product by id
state = st.session_state                           # survives page reruns


def add_order(store, source, lang, text=None, data=None, filename=None):
    """Put a new, unprocessed order at the top of the feed."""
    state.next_id += 1
    state.orders.insert(0, {
        "id": state.next_id, "store": store, "source": source, "lang": lang,
        "text": text, "data": data, "filename": filename,     # the raw input
        "result": None, "confirmed": False, "flag": False,    # filled in later
        "choices": {}, "quantities": {}, "voice": None})      # user's answers and read-back
    state.active = state.next_id                   # open it straight away


if "orders" not in state:                          # first visit: load the samples
    state.orders, state.next_id, state.active, state.sim = [], 0, None, 0
    state.retailers = core.load_retailers()        # retailer ledger with credit limits
    for store, lang, message in reversed(SAMPLES):
        add_order(store, "text", lang, text=message)


def retailer_of(order):
    """The ledger record for this order's retailer, or None if they are new."""
    return state.retailers.get(core.normalize_name(order["store"]))


def order_amount(order):
    """Priced value of the order as it currently stands (0 until it is processed)."""
    if not order["result"]:
        return 0
    rows = core.review(order["result"], catalog, order["choices"], order["quantities"])[1]
    return core.priced_total(rows)


def credit_of(order):
    """Credit assessment: the snapshot saved at approval, or a live check before that."""
    if order.get("credit_snapshot"):               # frozen once the order is approved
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


def process(order, use_denoise):
    """Run speech or slip reading, then match products."""
    client = core.get_client()
    if order["source"] == "voice":
        suffix = os.path.splitext(order["filename"])[1].lower() or ".wav"
        samples = core.decode_audio(order["data"], suffix)
        if use_denoise:
            samples = core.denoise(samples)
        order["seconds"] = len(samples) / core.SAMPLE_RATE
        text = core.transcribe(client, samples, catalog)
    elif order["source"] == "slip":
        text = core.read_slip(client, order["data"], order["filename"], order["lang"])
    else:
        text = order["text"]
    order["result"] = core.extract_order(client, text, catalog)


# ---------- Header ----------
title, controls = st.columns([3, 1])
title.title("OrderBol - Distributor Order Desk")
language = controls.selectbox("Language", ["All"] + list(LANGUAGES.values()))
if controls.button("+ Simulate order", width="stretch"):
    store, lang, message = SAMPLES[state.sim % len(SAMPLES)]     # take the samples in turn
    state.sim += 1
    add_order(store, "text", lang, text=message)

counts = st.columns(3)                             # filled in at the end, after any changes

with st.expander("Add a retailer order"):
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
        message = st.text_area("Message")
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

with st.expander("Retailer credit ledger"):
    ledger = []
    for r in state.retailers.values():
        limit, out = r["credit_limit"], r["outstanding"]
        ledger.append({"Retailer": r["name"], "Credit limit (Rs)": limit,
                       "Outstanding (Rs)": out, "Available (Rs)": limit - out,
                       "Used %": round(100 * out / limit) if limit else 0})
    st.dataframe(pd.DataFrame(ledger), hide_index=True, width="stretch")
    st.caption("Approving an order adds its total to that retailer's outstanding balance.")

use_denoise = st.checkbox("Reduce background noise in voice notes", value=False)
feed, desk = st.columns([1, 2.6], gap="large")

# ---------- Left: incoming orders ----------
with feed:
    st.subheader("Incoming orders")
    icons = {"voice": "🎙️ voice note", "slip": "📷 handwritten slip", "text": "💬 text message"}
    for order in state.orders:
        name = LANGUAGES[order["lang"]]
        if language != "All" and name != language:  # apply the language filter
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
    """Phase 2: fill in open questions from the retailer's spoken or typed reply."""
    oid, result = order["id"], order["result"]
    pending = core.open_lines(result, order["choices"], order["quantities"])
    if order.get("note"):                          # message from the last reply
        st.success(order.pop("note"))
    if not pending:
        return                                     # nothing left to ask
    spoken = st.audio_input("Record the retailer's answer", key=f"voice_reply_{oid}")
    typed = st.text_input("Or type it, for example: 20 wala", key=f"text_reply_{oid}")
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
    for ans in answers:                            # save and show on the widgets
        i = ans["line"]
        if ans["sku_id"]:
            order["choices"][i] = state[f"sku_{oid}_{i}"] = ans["sku_id"]
        if ans["qty"]:
            order["quantities"][i] = state[f"qty_{oid}_{i}"] = ans["qty"]
    order["note"] = f"Heard: {reply}. Updated {len(answers)} line(s)."
    st.rerun()                                     # redraw with the new answers


def workspace(order):
    """Right-hand side: the three steps for the selected order."""
    oid, result = order["id"], order["result"]
    st.subheader("Active order")
    st.text(order["store"])

    # ----- 1. Raw input and understanding -----
    with st.container(border=True):
        st.markdown("**1. Raw input and AI understanding**")
        if order["source"] == "voice":
            st.audio(order["data"])
        elif order["source"] == "slip":
            st.image(order["data"], width=260)
        else:
            st.text(order["text"])
        if st.button("Process order" if not result else "Process again", key=f"run_{oid}",
                     type="primary" if not result else "secondary",
                     disabled=order["confirmed"]):
            order.update(result=None, choices={}, quantities={}, voice=None)
            for key in [k for k in state if str(k).startswith((f"sku_{oid}_", f"qty_{oid}_"))]:
                del state[key]                     # drop answers to the old result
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
    if not result:
        return                                     # nothing else to show yet

    cred = credit_of(order)                         # credit check, used by the read-back and panel below

    # ----- 2. Matched order table and ambiguity check -----
    with st.container(border=True):
        st.markdown("**2. Matched order and ambiguity check**")
        table_area = st.empty()                    # drawn after the answers are read
        if not order["confirmed"]:
            reply_box(order)                       # must run before the dropdowns below
        for i, item in enumerate(result.get("items", [])):
            if item["status"] == "unmatched":
                continue
            if item["status"] != "matched":
                key = f"sku_{oid}_{i}"
                if key not in state:               # restore an earlier answer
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
            result, catalog, order["choices"], order["quantities"])
        if lines:
            table_area.dataframe(pd.DataFrame(lines), hide_index=True, width="stretch")
        else:
            table_area.warning("No products were found.")

        script = core.readback_script(rows, questions, order["lang"], cred["level"])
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
                st.error("⚠ " + cred["message"] + " — needs owner review before approval.")
            elif cred["level"] == "warn":
                st.warning(cred["message"])
            else:
                st.success(cred["message"])
            if retailer.get("history"):
                st.caption("Recent orders")
                for h in retailer["history"][:3]:
                    st.caption(f"{h['date']} · Rs {h['total']:,.0f} · {h['items']}")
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
            amt = order_amount(order)                              # value being committed
            retailer = retailer_of(order)
            key = core.normalize_name(order["store"])
            if retailer is None:                                  # first order from a new retailer
                retailer = {"name": order["store"], "credit_limit": 10000,
                            "outstanding": 0, "reorder": "", "history": []}
                state.retailers[key] = retailer
            snapshot = core.credit_status(retailer, amt)          # record the state at approval
            items_text = ", ".join(f"{x['Qty']:g} {x['Unit']} {x['Product']}" for x in rows)
            retailer["outstanding"] = snapshot["new_balance"]     # add this order to the balance
            retailer["history"].insert(0, {"date": datetime.date.today().isoformat(),
                                           "total": amt, "items": items_text})
            retailer["reorder"] = items_text or retailer.get("reorder", "")
            order["credit_snapshot"] = snapshot                   # freeze the assessment
            order["confirmed"] = True
            st.rerun()
        if c3.button("Remove credit flag" if order["flag"] else "Flag credit / review",
                     key=f"flag_{oid}", width="stretch"):
            order["flag"] = not order["flag"]
            st.rerun()
        if order["voice"] and order["voice"][0] == script:   # only if still up to date
            st.audio(order["voice"][1], format="audio/wav")
        if rows:
            total = sum(r["Est. Total (Rs)"] or 0 for r in rows)
            st.text(f"Estimated total: Rs {total:,.0f}")
            if any(r["Est. Total (Rs)"] is None for r in rows):
                st.caption("Lines in a different unit from the catalog are not priced.")
        if unmatched:
            st.caption("Not included: " + ", ".join(unmatched))
        if order["confirmed"]:
            safe = re.sub(r"[^A-Za-z0-9]+", "_", order["store"]).strip("_") or "order"
            st.download_button("Download order sheet (CSV)",
                               pd.DataFrame(rows).to_csv(index=False).encode("utf-8"),
                               f"{safe}_{oid}.csv", "text/csv", key=f"csv_{oid}")


with desk:
    current = next((o for o in state.orders if o["id"] == state.active), None)
    if current:
        workspace(current)

# ---------- Header counts, drawn last so they are up to date ----------
counts[0].metric("Pending", sum(not o["confirmed"] for o in state.orders))
counts[1].metric("Needs clarification",
                 sum(open_questions(o) and not o["confirmed"] for o in state.orders))
counts[2].metric("Credit flags",
                 sum(o["flag"] or credit_of(o)["level"] == "block" for o in state.orders))
