import streamlit as st
import json
from pathlib import Path
from PIL import Image

DATASET = Path("captcha_dataset")

unlabelled = [
    p for p in sorted(DATASET.glob("*.json"))
    if json.loads(p.read_text()).get("label") is None
]

st.title("Captcha Labeller")
st.write(f"{len(unlabelled)} images need labelling")

if unlabelled:
    meta_path = unlabelled[0]
    meta = json.loads(meta_path.read_text())
    img_path = DATASET / meta["filename"]
    
    st.image(str(img_path), width=300)
    st.caption(f"OCR guess was: `{meta['guess']}`")
    
    label = st.text_input("Correct label (6 chars):", max_chars=6)
    if st.button("Save") and len(label) == 6:
        meta["label"] = label
        meta_path.write_text(json.dumps(meta))
        st.rerun()