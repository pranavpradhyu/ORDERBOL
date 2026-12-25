"""OrderBol dashboard. Run with: streamlit run app.py"""
import os                                         # file extension of uploads
import re                                         # safe file name for the CSV

import pandas as pd                               # order table and CSV
import streamlit as st                            # the web interface

import core                                       # our order logic

st.set_page_config(page_title="OrderBol - Distributor Order Desk", layout="wide")

catalog = core.load_catalog()                     # read products
by_id = {c["sku_id"]: c for c in catalog}         # look up a product by id
state = st.session_state                          # values that survive page reruns
state.setdefault("result", None)                  # current order
state.setdefault("order_id", 0)                   # changes per order so old choices don't carry over
state.setdefault("clean_audio", None)             # cleaned audio to play back
state.setdefault("voice", None)                   # (script, audio) of the last read-back


def reset():
    """Forget the previous order before processing a new one."""
    state.result = state.clean_audio = state.voice = None
    state.order_id += 1


st.title("OrderBol - Distributor Order Desk")
st.caption("Voice notes and text orders to catalog-matched order sheets")
left, right = st.columns([1, 1.3], gap="large")   # input on the left, result on the right

with left:
    st.subheader("1. Incoming order")
    mode = st.radio("Input type", ["Voice note", "Text message"], horizontal=True)
    retailer = st.text_input("Retailer name", "Lakshmi Kirana Store")

    if mode == "Voice note":
        upload = st.file_uploader("Upload a voice note",
                                  type=["wav", "mp3", "m4a", "ogg", "opus", "aac"])
        use_denoise = st.checkbox("Reduce background noise", value=False)
        if st.button("Extract order", type="primary", width="stretch"):
            reset()
            if upload is None:
                st.warning("Upload a voice note first.")
            else:
                try:
                    with st.spinner("Listening and matching..."):
                        suffix = os.path.splitext(upload.name)[1].lower()
                        samples = core.decode_audio(upload.getvalue(), suffix)
                        if use_denoise:
                            samples = core.denoise(samples)
                            state.clean_audio = core.to_wav(samples)
                        client = core.get_client()
                        text = core.transcribe(client, samples, catalog)
                        state.result = core.extract_order(client, text, catalog)
                except Exception as e:             # show a message instead of a crash
                    st.error(f"Could not process the order: {e}")
        if state.clean_audio:
            st.audio(state.clean_audio, format="audio/wav")
    else:
        text = st.text_area("Paste the message", height=140, value=(
            "Arre bhaiya good morning. 2 peti Parle-G, 5 packet Surf aur "
            "1 tin Fortune oil bhej dena. Thanks!"))
        if st.button("Extract order", type="primary", width="stretch"):
            reset()
            if not text.strip():
                st.warning("Paste some order text.")
            else:
                try:
                    with st.spinner("Matching products..."):
                        state.result = core.extract_order(core.get_client(), text, catalog)
                except Exception as e:
                    st.error(f"Could not process the order: {e}")

with right:
    st.subheader("2. Check and confirm")
    result = state.result
    if not result:
        st.info("Add an order on the left.")
        st.stop()                                  # nothing more to draw

    with st.expander("What was heard", expanded=True):
        st.text("Input: " + result["raw_input"])
        st.text("Order: " + result.get("clean_context", ""))
        if result.get("ignored_noise"):
            st.text("Ignored: " + ", ".join(result["ignored_noise"]))

    rows, questions, unmatched = [], [], []        # confirmed lines, open questions, unknown items
    if not result.get("items"):
        st.warning("No products were found in this message.")

    for i, item in enumerate(result.get("items", [])):
        key = f"{state.order_id}_{i}"              # unique per order and line
        status, spoken = item["status"], item["spoken_text"]
        question = item.get("clarification_question") or f"{spoken}: kaunsa chahiye?"

        if status == "unmatched":
            unmatched.append(spoken)
            st.error(f"Not in catalog: {spoken}")
            continue

        sku = item["sku_id"] if status == "matched" else None
        if sku is None:                            # ambiguous: the person must choose
            st.warning(f"Clarify '{spoken}': {question}")
            sku = st.selectbox("Choose the product", item["candidates"] or list(by_id),
                               index=None, placeholder="Not chosen yet",
                               format_func=lambda s: by_id[s]["name"], key="sku_" + key)

        qty = item.get("qty") or None
        if not qty or qty < 0:                     # quantity missing: ask, don't assume
            qty = st.number_input(f"Quantity for '{spoken}'", min_value=1, value=None,
                                  step=1, key="qty_" + key)

        if sku is None:
            questions.append(question)
        elif qty is None:
            questions.append(f"{spoken}: kitna chahiye?")
        else:
            product = by_id[sku]
            unit = item.get("unit") or product["unit"]
            rows.append({"SKU": sku, "Product": product["name"], "Qty": qty, "Unit": unit,
                         "Est. Total (Rs)": core.estimate(qty, item.get("unit"), product)})
            st.success(f"{product['name']}: {qty:g} {unit}")

    if rows:
        table = pd.DataFrame(rows)
        st.dataframe(table, hide_index=True, width="stretch")
        priced = table["Est. Total (Rs)"].dropna()
        st.metric("Estimated total", f"Rs {priced.sum():,.0f}")
        if len(priced) < len(table):
            st.caption("Lines whose unit differs from the catalog unit are not priced.")

    if questions:
        st.info(f"{len(questions)} line(s) still need an answer before export.")

    script = core.readback_script(rows, questions)
    col1, col2 = st.columns(2)
    if col1.button("Generate voice read-back", disabled=not script, width="stretch"):
        try:
            with st.spinner("Generating audio..."):
                state.voice = (script, core.speak(core.get_client(), script))
        except Exception as e:
            st.error(f"Read-back failed: {e}")

    safe = re.sub(r"[^A-Za-z0-9]+", "_", retailer).strip("_").lower() or "retailer"
    csv = pd.DataFrame(rows).to_csv(index=False).encode("utf-8")
    col2.download_button("Download order sheet (CSV)", csv, f"{safe}_order.csv", "text/csv",
                         disabled=bool(questions) or not rows, width="stretch")
    if unmatched:
        st.caption("Not included in the sheet: " + ", ".join(unmatched))

    if state.voice and state.voice[0] == script:   # hide audio that no longer matches the order
        st.caption(script)
        st.audio(state.voice[1], format="audio/wav")
