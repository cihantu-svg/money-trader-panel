import os, time, requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"

MUM_YUZDE = 7          # 15m mum boyu (open -> anlık fiyat, %)
PIVOT = 5              # 4H pivot uzunluğu (indikatördeki minorLen)
MIN_HACIM = 1_000_000  # 24s USDT hacim
TARAMA_ARALIK = 180    # sn (3 dakika)

oturum = requests.Session()
gonderilen = set()     # aynı mum için tekrar mesaj atma

def get(path, **p):
    for _ in range(2):
        r = oturum.get(BASE + path, params=p, timeout=15)
        if r.status_code in (418, 429):
            time.sleep(int(r.headers.get("Retry-After", 60)))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Rate limit")

def telegram(msg):
    try:
        oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    data={"chat_id": CHAT, "text": msg}, timeout=15)
    except Exception as e:
        print("telegram hata:", e)

def beyaz_cizgi(s):
    """4H'ta son 2 pivot tepeden geçen alçalan çizgi: (p1, t1, egim) ya da None"""
    k = get("/fapi/v1/klines", symbol=s, interval="4h", limit=300)[:-1]
    t = [x[0] for x in k]
    h = [float(x[2]) for x in k]
    piv = [(t[i], h[i]) for i in range(PIVOT, len(h) - PIVOT)
           if h[i] == max(h[i - PIVOT:i + PIVOT + 1])]
    if len(piv) < 2:
        return None
    (t1, p1), (t2, p2) = piv[-2], piv[-1]
    if p2 >= p1:
        return None                      # alçalan tepe yok -> çizgi geçersiz
    return p1, t1, (p2 - p1) / (t2 - t1)

def tara():
    liste = [t for t in get("/fapi/v1/ticker/24hr")
             if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
             and float(t["quoteVolume"]) >= MIN_HACIM]
    print(f"{len(liste)} coin taranıyor")
    for t in liste:
        s = t["symbol"]
        try:
            k = get("/fapi/v1/klines", symbol=s, interval="15m", limit=3)
            # k[-1] = AÇIK mum (anlık), k[-2] = son kapanmış mum
            o, c, c_once = float(k[-1][1]), float(k[-1][4]), float(k[-2][4])
            yuzde = (c - o) / o * 100
            if yuzde < MUM_YUZDE:
                time.sleep(0.05)
                continue
            anahtar = f"{s}|{k[-1][0]}"
            if anahtar in gonderilen:
                continue
            cz = beyaz_cizgi(s)          # 4H sadece %7 mumda çekilir
            if not cz:
                continue
            p1, t1, egim = cz
            cizgi = p1 + egim * (int(time.time() * 1000) - t1)
            if c > cizgi and c_once <= cizgi:
                gonderilen.add(anahtar)
                telegram(f"📈 4H TREND KIRILIMI {s}\n"
                         f"15m mum (açık): +%{yuzde:.1f}\n"
                         f"Fiyat: {c}\n"
                         f"4H beyaz çizgi: {cizgi:.6g}\n"
                         f"24s hacim: {float(t['quoteVolume'])/1e6:.1f}M | "
                         f"24s değişim: %{t['priceChangePercent']}")
        except Exception as e:
            print(s, e)
        time.sleep(0.05)

while True:
    try:
        tara()
    except Exception as e:
        print("hata:", e)
    time.sleep(TARAMA_ARALIK)
