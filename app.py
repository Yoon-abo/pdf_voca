import io
import re
import base64
import fitz  # PyMuPDF
import requests
import streamlit as st
from PIL import Image

st.set_page_config(page_title="우리집 영어 단어장 생성기", page_icon="📚", layout="wide")

# Streamlit Secrets에서 Apps Script URL과 가족 비밀번호 로드
APPS_SCRIPT_URL = st.secrets.get("APPS_SCRIPT_URL", "")
APP_PASSWORD = st.secrets.get("APP_PASSWORD", "")

NOISE_KOR = {"단어", "뜻", "예문", "발음", "체크", "학습", "확인", "정답"}
NOISE_ENG = {"DAY", "LEARN", "PRACTICE", "HINT", "PLUS", "QR", "REVIEW", "TEST", "UNIT"}


def parse_page_range(range_str: str, max_page: int):
    pages = set()
    for part in range_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            try:
                s, e = map(int, part.split("-"))
                for p in range(max(1, s), min(max_page, e) + 1):
                    pages.add(p)
            except ValueError:
                pass
        else:
            try:
                p = int(part)
                if 1 <= p <= max_page:
                    pages.add(p)
            except ValueError:
                pass
    return sorted(pages)


def crop_to_data_url(page, rect, max_dim=180):
    pix = page.get_pixmap(clip=rect, dpi=150)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    img.thumbnail((max_dim, max_dim))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


def extract_text_near_image(page, bbox, W, H):
    x0, y0, x1, y1 = bbox
    iw, ih = x1 - x0, y1 - y0

    # 교재 레이아웃별로 탐색 우선순위 지정: 1) 오른쪽 2) 아래쪽 3) 위쪽
    zones = [
        fitz.Rect(x1 - 2, max(0, y0 - 8), min(W, x1 + max(iw * 2.2, W * 0.14)), min(H, y1 + 8)),
        fitz.Rect(max(0, x0 - 15), y1 - 2, min(W, x1 + 15), min(H, y1 + max(ih * 0.9, 55))),
        fitz.Rect(max(0, x0 - 15), max(0, y0 - max(ih * 0.7, 45)), min(W, x1 + 15), y0 + 2),
    ]

    for rect in zones:
        raw = page.get_text("text", clip=rect)
        lines = [l.strip() for l in raw.splitlines() if l.strip()]
        if not lines:
            continue

        eng_candidates = []
        kor_candidates = []
        for l in lines:
            clean_eng = re.sub(r"[^A-Za-z\s'-]", "", l).strip()
            if clean_eng and len(clean_eng) >= 2 and clean_eng.upper() not in NOISE_ENG and not re.search(r"[가-힣]", l):
                eng_candidates.append(clean_eng)
            elif re.search(r"[가-힣]", l) and l not in NOISE_KOR:
                kor_candidates.append(l)

        if eng_candidates:
            return eng_candidates[0], " ".join(kor_candidates)

    return "", ""


def extract_vocab_from_pdf(pdf_bytes, selected_pages):
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    results = []

    for p_num in selected_pages:
        page = doc[p_num - 1]
        W, H = page.rect.width, page.rect.height
        raw_imgs = page.get_image_info(xrefs=True)

        # 너무 작거나(선/점) 너무 큰(배경) 이미지 및 중복 좌표 필터링
        valid_boxes = []
        for info in raw_imgs:
            x0, y0, x1, y1 = info["bbox"]
            w, h = x1 - x0, y1 - y0
            if w < 28 or h < 28 or w > W * 0.42 or h > H * 0.42:
                continue
            if y0 < H * 0.05 or y1 > H * 0.95:
                continue

            # 거의 같은 위치에 겹친 이미지 레이어 제거
            is_dup = False
            for vx0, vy0, vx1, vy1 in valid_boxes:
                if abs(x0 - vx0) < 8 and abs(y0 - vy0) < 8:
                    is_dup = True
                    break
            if not is_dup:
                valid_boxes.append((x0, y0, x1, y1))

        # 2쪽 펼침면(가로형)이면 왼쪽 페이지 → 오른쪽 페이지 순, 세로형이면 위→아래 순 정렬
        if W > H * 1.15:
            left = sorted([b for b in valid_boxes if (b[0] + b[2]) / 2 < W / 2], key=lambda b: (round(b[1] / 25), b[0]))
            right = sorted([b for b in valid_boxes if (b[0] + b[2]) / 2 >= W / 2], key=lambda b: (round(b[1] / 25), b[0]))
            ordered_boxes = left + right
        else:
            ordered_boxes = sorted(valid_boxes, key=lambda b: (round(b[1] / 25), b[0]))

        for bbox in ordered_boxes:
            word, meaning = extract_text_near_image(page, bbox, W, H)
            img_url = crop_to_data_url(page, fitz.Rect(bbox))
            results.append({
                "포함": bool(word),  # 단어가 잡힌 그림은 기본 체크, 장식용 그림은 기본 해제
                "페이지": p_num,
                "단어": word,
                "뜻": meaning,
                "그림": img_url,
            })

    doc.close()
    return results


# ================= UI 영역 =================
st.title("📚 우리집 초고속 영어 단어장 생성기")
st.caption("AI 대기 시간 없이 1~2초 만에 PDF에서 단어와 그림을 뽑아 구글 시트로 만들어 드립니다.")

# 1. 가족 비밀번호 확인
if "authed" not in st.session_state:
    st.session_state.authed = False

if not st.session_state.authed:
    pw = st.text_input("가족 비밀번호를 입력하세요", type="password")
    if st.button("입장하기", type="primary"):
        if APP_PASSWORD and pw == APP_PASSWORD:
            st.session_state.authed = True
            st.rerun()
        else:
            st.error("비밀번호가 올바르지 않습니다.")
    st.stop()

# 2. PDF 업로드 및 페이지 선택
uploaded = st.file_uploader("영어 교재 PDF 파일 업로드", type=["pdf"])

if uploaded:
    pdf_bytes = uploaded.getvalue()
    doc_preview = fitz.open(stream=pdf_bytes, filetype="pdf")
    total_pages = len(doc_preview)
    doc_preview.close()

    col1, col2 = st.columns([2, 1])
    with col1:
        range_text = st.text_input(
            f"추출할 페이지 입력 (총 {total_pages}쪽)",
            value="8" if total_pages >= 8 else "1",
            help="예: 8, 10, 12 또는 8-15 (단어장 페이지만 입력하면 깔끔합니다)"
        )
    with col2:
        st.write("")
        st.write("")
        extract_btn = st.button("⚡ 1초 만에 추출하기", type="primary", use_container_width=True)

    if extract_btn:
        pages = parse_page_range(range_text, total_pages)
        if not pages:
            st.warning("올바른 페이지 번호를 입력해 주세요.")
        else:
            with st.spinner("PDF에서 단어와 그림을 추출하는 중..."):
                st.session_state.extracted = extract_vocab_from_pdf(pdf_bytes, pages)
                st.session_state.file_name = uploaded.name

    # 3. 추출 결과 미리보기 & 수정 후 구글 시트 전송
    if "extracted" in st.session_state and st.session_state.extracted:
        st.subheader(f"추출 결과 확인 ({len(st.session_state.extracted)}개 감지)")
        st.info("불필요한 그림(QR코드, 장식 등)은 '포함' 체크를 해제하고, 단어나 뜻이 비어 있으면 바로 수정할 수 있습니다.")

        edited = st.data_editor(
            st.session_state.extracted,
            column_config={
                "포함": st.column_config.CheckboxColumn("포함", width="small"),
                "페이지": st.column_config.NumberColumn("페이지", width="small", disabled=True),
                "단어": st.column_config.TextColumn("단어 (Word)", width="medium"),
                "뜻": st.column_config.TextColumn("뜻 (Meaning)", width="large"),
                "그림": st.column_config.ImageColumn("그림 미리보기", width="small"),
            },
            hide_index=True,
            use_container_width=True,
            height=480,
        )

        selected_rows = [r for r in edited if r["포함"]]
        if st.button(f"🚀 선택한 {len(selected_rows)}개 단어로 구글 시트 만들기", type="primary"):
            if not APPS_SCRIPT_URL:
                st.error("Streamlit Secrets에 APPS_SCRIPT_URL이 설정되지 않았습니다.")
            elif not selected_rows:
                st.warning("시트에 넣을 단어를 1개 이상 선택해 주세요.")
            else:
                progress = st.progress(0, text="새 구글 시트를 만드는 중...")
                raw_res = requests.post(
                    APPS_SCRIPT_URL,
                    json={
                        "action": "create",
                        "password": APP_PASSWORD,
                        "fileName": st.session_state.file_name,
                    },
                    timeout=60,
                )
                try:
                    res = raw_res.json()
                except Exception:
                    st.error(f"Apps Script가 JSON 대신 다른 응답을 보냈습니다 (상태코드: {raw_res.status_code})")
                    st.code(raw_res.text[:500])
                    st.stop()
                if not res.get("ok"):
                    st.error(f"시트 생성 실패: {res.get('error')}")
                    st.stop()

                ss_id = res["spreadsheetId"]
                ss_url = res["url"]

                # 25개씩 묶어서 Apps Script로 고속 전송
                BATCH = 25
                total = len(selected_rows)
                for i in range(0, total, BATCH):
                    chunk = selected_rows[i : i + BATCH]
                    payload_rows = [
                        {
                            "page": r["페이지"],
                            "word": r["단어"],
                            "meaning": r["뜻"],
                            "image": r["그림"],
                        }
                        for r in chunk
                    ]
                    r_append = requests.post(
                        APPS_SCRIPT_URL,
                        json={
                            "action": "append",
                            "password": APP_PASSWORD,
                            "spreadsheetId": ss_id,
                            "rows": payload_rows,
                        },
                        timeout=120,
                    ).json()

                    if not r_append.get("ok"):
                        st.error(f"저장 중 오류 발생: {r_append.get('error')}")
                        st.stop()

                    done = min(i + BATCH, total)
                    progress.progress(done / total, text=f"{done} / {total} 단어 저장 완료...")

                st.success("🎉 구글 시트 단어장이 완성되었습니다!")
                st.link_button("완성된 구글 시트 바로 열기 ↗", ss_url, type="primary")
