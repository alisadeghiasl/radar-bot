#!/usr/bin/env python3
"""Radar bot: RSS -> Bale channel, plus owner-forwarded posts -> Bale channel. Stdlib only."""
import os, re, json, html, hashlib, difflib, urllib.request, xml.etree.ElementTree as ET

BASE = "https://tapi.bale.ai/bot%s/"
TOKEN = os.environ.get("BALE_TOKEN", "")
CHANNEL = os.environ.get("BALE_CHANNEL", "")
OWNERS = {x.strip() for x in os.environ.get("OWNER_IDS", "").split(",") if x.strip()}
MAX_POSTS = int(os.environ.get("MAX_POSTS", "5"))
POST_ON_FIRST_RUN = os.environ.get("POST_ON_FIRST_RUN", "0") == "1"
FOOTER = os.environ.get("FOOTER", "رادار")
STATE_FILE, FEEDS_FILE = "state.json", "feeds.txt"
UA = {"User-Agent": "Mozilla/5.0 (compatible; RadarBot/1.0)"}


def http(url, data=None, headers=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def api(method, **params):
    body = json.dumps(params).encode()
    raw = http(BASE % TOKEN + method, data=body, headers={"Content-Type": "application/json"})
    res = json.loads(raw)
    if not res.get("ok"):
        raise RuntimeError("Bale error in %s: %s" % (method, res.get("description")))
    return res.get("result")


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"https?://\S+|\b(?:t\.me|ble\.ir|eitaa\.com|rubika\.ir)/\S+", "", s)
    s = re.sub(r"@\w+|#\S+", "", s)
    s = re.sub(r"[ \t\u200c]*\n[ \t]*", "\n", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def cut(s, n):
    if len(s) <= n:
        return s
    return s[:n].rsplit(" ", 1)[0].rstrip("،,.:;") + "…"


def fmt(title, summary, source, link=None):
    parts = ["🔴 " + title]
    if summary:
        parts.append(summary)
    parts.append("منبع: " + source + (" | " + link if link else ""))
    parts.append("— " + FOOTER)
    return "\n\n".join(parts)[:4000]


def tag(el):
    return el.tag.rsplit("}", 1)[-1]


def parse_feed(xml_bytes):
    root = ET.fromstring(xml_bytes)
    items = []
    for it in root.iter():
        if tag(it) not in ("item", "entry"):
            continue
        d = {}
        for ch in it:
            t = tag(ch)
            if t == "link":
                d["link"] = (ch.get("href") or ch.text or "").strip()
            elif t in ("title", "description", "summary", "content", "guid", "id"):
                d.setdefault(t, (ch.text or "").strip())
        if d.get("title"):
            items.append({"title": d["title"], "link": d.get("link", ""),
                          "desc": d.get("description") or d.get("summary") or d.get("content") or "",
                          "id": d.get("guid") or d.get("id") or d.get("link") or d["title"]})
    return items


def fetch_items(url):
    body = http(url)
    head = body[:600].lower()
    if b"<rss" in head or b"<feed" in head or b"<?xml" in head:
        return parse_feed(body)
    page = body.decode("utf-8", "ignore")  # a normal web page: look for its RSS link
    for m in re.finditer(r"<link[^>]+>", page, re.I):
        t = m.group(0)
        if re.search(r"application/(rss|atom)\+xml", t, re.I):
            h = re.search(r'href=["\']([^"\']+)', t)
            if h:
                return parse_feed(http(urllib.request.urljoin(url, h.group(1))))
    raise RuntimeError("no RSS found at " + url)


def load_state():
    try:
        return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        return {"seen": [], "titles": [], "offset": 0, "init": False}


def save_state(st):
    st["seen"], st["titles"] = st["seen"][-4000:], st["titles"][-300:]
    json.dump(st, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)


def key(s):
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def is_dup(title, st):
    return any(difflib.SequenceMatcher(None, title, t).ratio() > 0.78 for t in st["titles"])


def run_feeds(st):
    posted, first = 0, not st.get("init")
    for line in open(FEEDS_FILE, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, url = line.partition("|")
        try:
            items = fetch_items(url.strip())
        except Exception as e:
            print("feed failed:", name, e)
            continue
        for it in reversed(items[:30]):  # oldest first
            k = key(it["id"])
            if k in st["seen"]:
                continue
            title = cut(clean(it["title"]), 200)
            if first and not POST_ON_FIRST_RUN or is_dup(title, st):
                st["seen"].append(k)
                continue
            if posted >= MAX_POSTS:
                continue  # stays unseen, goes out next run
            try:
                api("sendMessage", chat_id=CHANNEL,
                    text=fmt(title, cut(clean(it["desc"]), 240), name.strip() or "منبع", it["link"]))
            except Exception as e:
                print("send failed:", e)
                continue
            st["seen"].append(k)
            st["titles"].append(title)
            posted += 1
    st["init"] = True
    print("feed posts:", posted)


def run_updates(st):
    try:
        ups = api("getUpdates", offset=st.get("offset", 0), timeout=0) or []
    except Exception as e:
        print("getUpdates failed:", e)
        return
    for u in ups:
        st["offset"] = u["update_id"] + 1
        m = u.get("message")
        if not m or m.get("chat", {}).get("type") not in (None, "private"):
            continue
        cid, uid = m["chat"]["id"], str(m.get("from", {}).get("id", ""))
        try:
            if not OWNERS or uid not in OWNERS:
                api("sendMessage", chat_id=cid, text="شناسه‌ی شما: %s\nاین شناسه را به مدیر ربات بدهید تا اجازه‌ی ارسال بگیرید." % uid)
                continue
            raw = m.get("text") or m.get("caption") or ""
            if raw.startswith("/start"):
                api("sendMessage", chat_id=cid, text="خبر یا پست هر کانال را برای من فوروارد کنید تا ویرایش و در رادار منتشر شود.")
                continue
            src = (m.get("forward_from_chat") or {}).get("title") or (m.get("forward_from") or {}).get("first_name")
            text = clean(raw)
            body = "🔴 " + text + ("\n\nمنبع: " + src if src else "") + "\n\n— " + FOOTER
            if m.get("photo"):
                try:
                    api("sendPhoto", chat_id=CHANNEL, photo=m["photo"][-1]["file_id"], caption=body[:1000])
                except Exception:
                    api("sendMessage", chat_id=CHANNEL, text=body[:4000])
            elif text:
                api("sendMessage", chat_id=CHANNEL, text=body[:4000])
            else:
                api("sendMessage", chat_id=cid, text="متنی برای انتشار پیدا نشد.")
                continue
            st["titles"].append(text[:120])
            api("sendMessage", chat_id=cid, text="در رادار منتشر شد.")
        except Exception as e:
            print("update failed:", e)


def main():
    if not TOKEN or not CHANNEL:
        raise SystemExit("BALE_TOKEN and BALE_CHANNEL are required")
    st = load_state()
    run_updates(st)
    run_feeds(st)
    save_state(st)


if __name__ == "__main__":
    main()
