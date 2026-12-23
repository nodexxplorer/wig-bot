"""Wig shop WhatsApp bot. Catalogue = images in one Google Drive folder."""
import hashlib, hmac, io, json, os, re, sys, time
from pathlib import Path
from urllib.parse import quote
import requests
from flask import Flask, request

ENV = os.environ.get
app = Flask(__name__)
seen, paused, greeted, cache = set(), {}, {}, {"at": 0, "items": []}
history = {}
DAY = 86400
PAUSE = 7 * 3600  # 7 hours

# ---------- Google Drive catalogue ----------
def drive():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_file(
        ENV("GOOGLE_KEY_FILE", "service-account.json"),
        scopes=["https://www.googleapis.com/auth/drive.readonly"])
    return AuthorizedSession(creds)

def parse(f):
    """Description 'Name: X' / 'Price: 85000' lines, or filename 'X - 85000.jpg'."""
    d = f.get("description") or ""
    name = re.search(r"name\s*:\s*(.+)", d, re.I)
    price = re.search(r"price\s*:\s*[^\d\n]*([\d,]+)", d, re.I)
    stem = Path(f["name"]).stem
    by_file = re.match(r"(.+?)\s*-\s*[^\d]*([\d,]+)$", stem)
    n = name.group(1).strip() if name else (by_file.group(1).strip() if by_file else None)
    p = price.group(1) if price else (by_file.group(2) if by_file else None)
    if not n or not p or not p.replace(",", ""):
        return None  # never guess a price
    return {"id": f["id"], "name": n, "price": int(p.replace(",", "")),
            "mime": f.get("mimeType", "image/jpeg")}

def catalogue():
    if time.time() - cache["at"] < 300:
        return cache["items"]
    s, files, token = drive(), [], None
    while True:
        r = s.get("https://www.googleapis.com/drive/v3/files", params={
            "q": f"'{ENV('DRIVE_FOLDER_ID')}' in parents and trashed=false and mimeType contains 'image/'",
            "fields": "nextPageToken,files(id,name,description,mimeType)",
            "pageToken": token}, timeout=30)
        r.raise_for_status()
        files += r.json()["files"]
        token = r.json().get("nextPageToken")
        if not token:
            break
    cache.update(at=time.time(), items=[x for x in map(parse, files) if x])
    return cache["items"]

def image_bytes(item):
    r = drive().get(f"https://www.googleapis.com/drive/v3/files/{item['id']}?alt=media", timeout=60)
    r.raise_for_status()
    return r.content

def caption(item):
    return f"{item['name']}\n₦{item['price']:,}\n\nReply ORDER to buy."

# ---------- WhatsApp ----------
def graph(path, **kw):
    r = requests.post(
        f"https://graph.facebook.com/{ENV('GRAPH_VERSION')}/{ENV('PHONE_NUMBER_ID')}/{path}",
        headers={"Authorization": f"Bearer {ENV('WHATSAPP_TOKEN')}"}, timeout=60, **kw)
    if not r.ok:
        raise RuntimeError(f"WhatsApp API {r.status_code}: {r.text}")
    return r.json()

def send_text(to, body):
    graph("messages", json={"messaging_product": "whatsapp", "to": to,
                            "type": "text", "text": {"body": body}})

def send_wig(to, item):
    media = graph("media", data={"messaging_product": "whatsapp"},
                  files={"file": ("wig", io.BytesIO(image_bytes(item)), item["mime"])})
    graph("messages", json={"messaging_product": "whatsapp", "to": to, "type": "image",
                            "image": {"id": media["id"], "caption": caption(item)}})

# ---------- Reply rules ----------
def words(s):
    return set(re.findall(r"[a-z0-9]+", s.lower()))

def match(text, items):
    generic = {"wig", "wigs", "hair", "inch", "inches", "the", "a"}
    q = words(text) - generic
    scored = [(len(q & (words(i["name"]) - generic)), i) for i in items]
    best = max((s for s, _ in scored), default=0)
    return [i for s, i in scored if best and s == best][:3]

def reply(to, text):
    now = time.time()
    if paused.get(to, 0) > now:
        return  # she is handling this chat herself
    w, items = words(text), catalogue()
    found = match(text, items)
    if w & {"order", "pay", "payment", "delivery"}:
        send_text(to, "Thank you so much! 😊 The owner will reply here shortly to confirm your order.")
        paused[to] = now + PAUSE
    elif ai_reply(to, text, items):
        return
    elif found:
        for item in found:
            send_wig(to, item)
    elif w & {"price", "prices", "catalogue", "catalog", "wigs", "wig", "available", "list", "buy"} \
            or now - greeted.get(to, 0) > DAY:
        greeted[to] = now
        if items:
            lines = "\n".join(f"• {i['name']} — ₦{i['price']:,}" for i in items[:25])
            send_text(to, f"Hi! 😊 Welcome! Here are the wigs we currently have available:\n\n{lines}\n\nWhich one would you like to pick or see a picture of?")
        else:
            send_text(to, "Hi! 😊 The owner will reply to you shortly to help you out.")
    else:
        send_text(to, "Thanks for reaching out! 😊 The owner will reply to you shortly.")
        paused[to] = now + PAUSE

# ---------- AI replies (Gemini) ----------
RULES = """You answer WhatsApp messages for a wig shop.
Always reply in clear, warm, friendly, natural English — NEVER use Pidgin.
Keep your tone welcoming, helpful, and conversational (never stiff or robotic).
Use only the catalogue below for wig names and prices, and format prices nicely like ₦30,000.
When a customer says they want to buy a wig, browse, or ask what you have without picking a specific wig, list the available wigs with their prices and warmly ask which one they would like to pick or see a picture of.
Never offer discounts or promise delivery, payment details, stock or anything not listed.
If you cannot answer from the catalogue, or they are unhappy or want a person, set handoff true.
Return JSON: {"reply": string, "photos": [exact wig names to send a picture of], "handoff": boolean}"""

def prices_ok(text, items):
    real = {i["price"] for i in items}
    for num, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*([kK]\b)?", text):
        value = float(num.replace(",", "")) * (1000 if k else 1)
        if value >= 1000 and value not in real:
            return False
    return True

def ask_ai(to, text, items):
    stock = "\n".join(f"- {i['name']}: {i['price']} naira" for i in items)
    turns = history.get(to, [])[-6:] + [{"role": "user", "parts": [{"text": text[:1000]}]}]
    r = requests.post(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{ENV('GEMINI_MODEL', 'gemini-3.5-flash-lite')}:generateContent",
        headers={"x-goog-api-key": ENV("GEMINI_API_KEY")}, timeout=30,
        json={"systemInstruction": {"parts": [{"text": f"{RULES}\n\nCatalogue:\n{stock}"}]},
              "contents": turns, "generationConfig": {"responseMimeType": "application/json"}})
    r.raise_for_status()
    raw = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    out = json.loads(raw)
    if not prices_ok(out.get("reply", ""), items):
        raise ValueError("AI gave a price that is not in the catalogue")
    history[to] = turns + [{"role": "model", "parts": [{"text": raw}]}]
    return out

def ai_reply(to, text, items):
    """Returns False if the AI is off or failed, so the fixed rules take over."""
    if not ENV("GEMINI_API_KEY") or not items or not text:
        return False
    try:
        out = ask_ai(to, text, items)
    except Exception as e:
        app.logger.error("AI failed: %s", e)
        return False
    if out.get("handoff"):
        send_text(to, "The owner will reply to you shortly.")
        paused[to] = time.time() + PAUSE
        return True
    if out.get("reply"):
        send_text(to, out["reply"])
    for item in [i for i in items if i["name"] in out.get("photos", [])][:3]:
        send_wig(to, item)
    return True

# ---------- Webhook ----------
@app.get("/webhook")
def verify():
    a = request.args
    if a.get("hub.verify_token") == ENV("VERIFY_TOKEN"):
        return a.get("hub.challenge", ""), 200
    return "no", 403

@app.post("/webhook")
def webhook():
    sig = "sha256=" + hmac.new(ENV("APP_SECRET", "").encode(), request.data, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, request.headers.get("X-Hub-Signature-256", "")):
        return "bad signature", 403
    for entry in request.get_json().get("entry", []):
        for change in entry.get("changes", []):
            v = change.get("value", {})
            for echo in v.get("message_echoes", []):  # she replied from her phone
                paused[echo["to"]] = time.time() + PAUSE
            for m in v.get("messages", []):
                if m["id"] in seen or time.time() - int(m["timestamp"]) > 600:
                    continue
                seen.add(m["id"])
                try:
                    reply(m["from"], m.get("text", {}).get("body", ""))
                except Exception as e:
                    app.logger.error("reply failed: %s", e)
    return "ok", 200

@app.get("/privacy")
def privacy():
    contact = ENV("CONTACT_EMAIL", "the shop owner via WhatsApp")
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Privacy Policy</title></head>
<body style="font-family:sans-serif;max-width:720px;margin:2rem auto;padding:0 1rem;line-height:1.5">
<h1>Privacy Policy</h1>
<p>When you message our WhatsApp business number, we receive your phone number and message text solely to reply with wig availability, prices, and photos, or to connect you with the shop owner.</p>
<p>We do not sell or share your personal information with third parties. Messages are processed through Meta's WhatsApp Business Platform and are not stored in a database by this bot.</p>
<p>To request deletion of your data or ask questions about this policy, please contact {contact}.</p>
</body>
</html>""", 200

# ---------- Facebook Page posts ----------
POSTED = Path(__file__).with_name("posted.json")

def wa_link(item):
    number = re.sub(r"\D", "", ENV("SHOP_WHATSAPP", ""))  # e.g. 2348012345678
    if not number:
        raise SystemExit("Set SHOP_WHATSAPP first")
    return f"https://wa.me/{number}?text=" + quote(f"Hello, I am interested in {item['name']}")

POST_RULES = """Write a short, engaging, warm Facebook post caption for a wig shop in clear,
natural English (NEVER Pidgin). Highlight the wig name, include its exact price formatted like
₦30,000, use a few tasteful emojis, and end with 3-5 relevant hashtags (e.g. #Wigs #HumanHair).
Do not invent discounts, delivery promises, stock counts, phone numbers, or links — the WhatsApp
link will be added automatically below your caption. Return only the caption text."""

def ai_post_caption(item):
    if not ENV("GEMINI_API_KEY"):
        return None
    r = requests.post(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{ENV('GEMINI_MODEL', 'gemini-3.5-flash-lite')}:generateContent",
        headers={"x-goog-api-key": ENV("GEMINI_API_KEY")}, timeout=30,
        json={"systemInstruction": {"parts": [{"text": POST_RULES}]},
              "contents": [{"role": "user", "parts": [{"text": f"Wig: {item['name']}\nPrice: ₦{item['price']:,}"}]}]})
    r.raise_for_status()
    text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if not prices_ok(text, [item]):
        raise ValueError("AI post caption included a wrong price")
    return text

def post_text(item):
    link = wa_link(item)
    try:
        caption = ai_post_caption(item)
    except Exception as e:
        app.logger.error("AI post caption failed: %s", e)
        caption = None
    if not caption:
        caption = f"{item['name']}\n\u20a6{item['price']:,}"
    return f"{caption}\n\n📲 Message us on WhatsApp to order:\n{link}"

def post_next(preview=False):
    """Post one wig that has not been posted yet."""
    done = json.loads(POSTED.read_text()) if POSTED.exists() else []
    item = next((i for i in catalogue() if i["id"] not in done), None)
    if not item:
        print("No new wigs to post")
        return
    if preview:
        print(post_text(item))
        return
    r = requests.post(
        f"https://graph.facebook.com/{ENV('GRAPH_VERSION')}/{ENV('FB_PAGE_ID')}/photos",
        data={"caption": post_text(item), "access_token": ENV("FB_PAGE_TOKEN")},
        files={"source": ("wig", image_bytes(item), item["mime"])}, timeout=120)
    if not r.ok:
        raise SystemExit(f"Facebook refused the post: {r.text}")
    POSTED.write_text(json.dumps(done + [item["id"]]))
    print("Posted", item["name"])

if __name__ == "__main__":
    if sys.argv[1:] in (["post"], ["preview"]):
        post_next(preview=sys.argv[1] == "preview")
    else:
        app.run(port=int(ENV("PORT", "5000")))
