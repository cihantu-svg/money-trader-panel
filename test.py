import time, requests
from collections import defaultdict

BASE = "https://fapi.binance.com"
GUN = 30
MIN_HACIM = 1_000_000
BO_LEN = 20
BO_TAMPON = 0.5
HACIM_CARPAN = 2.0
ATR_LEN = 14
ATR_CARPAN = 1.5
MUM_YUZDE = 5
ARALIKLAR = ["5m", "15m"]
ILERI = {"5m": 288, "15m": 96}      # 24 saat = kaç mum
COOLDOWN = {"5m": 12, "15m": 4}     # 1 saat = kaç mum

oturum = requests.Session()
kayit = defaultdict(list)


def get(path, **p):
    for _ in range(3):
        r = oturum.get(BASE + path, params=p, timeout=15)
        if r.status_code in (418, 429):
            bekle = int(r.headers.get("Retry-After", 60))
            print(f"Rate limit, {bekle} sn bekleniyor")
            time.sleep(bekle)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Rate limit devam ediyor")


def mumlar(sembol, aralik):
    bas = int((time.time() - GUN * 86400) * 1000)
    out = []
    while True:
        k = get("/fapi/v1/klines", symbol=sembol, interval=aralik, startTime=bas, limit=1500)
        if not k:
            break
        out += k
        bas = k[-1][0] + 1
        if len(k) < 1500:
            break
        time.sleep(0.2)
    return out[:-1]


def analiz(k, tf):
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]
    n = len(o)
    ileri = ILERI[tf]
    if n < ileri + 60:
        return
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, n)]
    son = {}
    for i in range(max(BO_LEN, ATR_LEN, 20) + 1, n - ileri):
        vol_sma = sum(v[i - 19:i + 1]) / 20
        if v[i] <= vol_sma * HACIM_CARPAN:
            continue
        direnc = max(h[i - BO_LEN:i])
        destek = min(l[i - BO_LEN:i])
        al = c[i] > direnc * (1 + BO_TAMPON / 100) and c[i - 1] <= direnc
        sat = c[i] < destek * (1 - BO_TAMPON / 100) and c[i - 1] >= destek
        if not (al or sat):
            continue
        atr = sum(tr[i - ATR_LEN:i]) / ATR_LEN
        atr_ok = (h[i] - l[i]) >= atr * ATR_CARPAN
        for yon, var in (("AL", al), ("SAT", sat)):
            if not var:
                continue
            mum = (h[i] - o[i]) / o[i] * 100 if yon == "AL" else (o[i] - l[i]) / o[i] * 100
            for ad, ok in (("ATR", atr_ok), ("MUM5", mum >= MUM_YUZDE)):
                if not ok:
                    continue
                if i - son.get((ad, yon), -10**9) < COOLDOWN[tf]:
                    continue
                son[(ad, yon)] = i
                f0 = c[i]
                hh = max(h[i + 1:i + 1 + ileri])
                ll = min(l[i + 1:i + 1 + ileri])
                ce = c[i + ileri]
                if yon == "AL":
                    s = (ce - f0) / f0 * 100
                    fav = (hh - f0) / f0 * 100
                    adv = (ll - f0) / f0 * 100
                else:
                    s = (f0 - ce) / f0 * 100
                    fav = (f0 - ll) / f0 * 100
                    adv = (f0 - hh) / f0 * 100
                kayit[(tf, ad, yon)].append((s, fav, adv))


tickerlar = [t["symbol"] for t in get("/fapi/v1/ticker/24hr")
             if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
             and float(t["quoteVolume"]) >= MIN_HACIM]
print(f"{len(tickerlar)} coin, {GUN} gün, {ARALIKLAR} test ediliyor")

for idx, s in enumerate(tickerlar, 1):
    for tf in ARALIKLAR:
        try:
            analiz(mumlar(s, tf), tf)
        except Exception as e:
            print(s, tf, e)
        time.sleep(0.1)
    if idx % 25 == 0:
        print(f"{idx}/{len(tickerlar)} bitti")

print("\n===== SONUÇ (24 saat sonrası, sinyal yönüne göre) =====")
for tf in ARALIKLAR:
    for ad in ("ATR", "MUM5"):
        for yon in ("AL", "SAT"):
            r = kayit[(tf, ad, yon)]
            if not r:
                print(f"{tf} | {ad} | {yon} | sinyal: 0")
                continue
            n = len(r)
            basari = sum(1 for x in r if x[0] > 0) / n * 100
            ort_s = sum(x[0] for x in r) / n
            ort_f = sum(x[1] for x in r) / n
            ort_a = sum(x[2] for x in r) / n
            print(f"{tf} | {ad} | {yon} | sinyal: {n} | başarı: %{basari:.0f} | "
                  f"ort 24s: %{ort_s:.2f} | ort max lehine: %{ort_f:.2f} | ort max aleyhine: %{ort_a:.2f}")
