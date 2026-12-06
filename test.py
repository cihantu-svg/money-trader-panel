cat > test_duk.py << 'EOF'
import sys, time, csv, requests
from datetime import datetime, timezone

BASE = "https://fapi.binance.com"
GUN = int(sys.argv[1]) if len(sys.argv) > 1 else 30
TOP_N = int(sys.argv[2]) if len(sys.argv) > 2 else 150

PIVOT = 5             # indikatördeki minorLen
MUM_YUZDE = 5         # DÜK AL için min mum boyu (open -> close, %)
SONUC_MUM = 96        # 24 saat = 96 adet 15m mum
COOLDOWN_MUM = 4      # aynı coinde 1 saat tekrar sinyal yok
TP, SL = 3.0, 3.0
BASLA = 100

oturum = requests.Session()

def get(path, **p):
    for _ in range(3):
        r = oturum.get(BASE + path, params=p, timeout=20)
        if r.status_code in (418, 429):
            time.sleep(int(r.headers.get("Retry-After", 30)))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Rate limit")

def mumlar(s):
    bitis = int(time.time() * 1000)
    t = bitis - GUN * 86400 * 1000
    tum = []
    while t < bitis:
        k = get("/fapi/v1/klines", symbol=s, interval="15m", startTime=t, limit=1500)
        if not k:
            break
        tum += k
        t = k[-1][0] + 900_000
        if len(k) < 1500:
            break
        time.sleep(0.15)
    return tum[:-1]

def rsi_serisi(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    kz = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    ky = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ak = sum(kz[:n]) / n
    ay = sum(ky[:n]) / n
    out[n] = 100.0 if ay == 0 else 100 - 100 / (1 + ak / ay)
    for i in range(n + 1, len(c)):
        ak = (ak * (n - 1) + kz[i - 1]) / n
        ay = (ay * (n - 1) + ky[i - 1]) / n
        out[i] = 100.0 if ay == 0 else 100 - 100 / (1 + ak / ay)
    return out

def sinyaller(s, k):
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]
    n = len(k)
    rsi = rsi_serisi(c)
    pivot = [False] * n
    for i in range(PIVOT, n - PIVOT):
        if h[i] == max(h[i - PIVOT:i + PIVOT + 1]):
            pivot[i] = True
    lsh = None
    out = []
    son_j = -999
    for j in range(n - SONUC_MUM):
        if j >= PIVOT and pivot[j - PIVOT]:      # pivot 5 mum sonra onaylanır
            lsh = h[j - PIVOT]
        if j < BASLA or lsh is None:
            continue
        if not (c[j] > lsh and c[j - 1] <= lsh and c[j] > o[j]):
            continue
        govde = c[j] - o[j]
        if (h[j] - c[j]) > govde * 2 or (o[j] - l[j]) > govde * 2:   # fitil filtresi
            continue
        pct = govde / o[j] * 100
        if pct < MUM_YUZDE:
            continue
        sma = sum(v[j - 19:j + 1]) / 20
        if v[j] < sma * 0.8:
            continue
        if rsi[j] is None or not (40 < rsi[j] < 75):
            continue
        if j - son_j < COOLDOWN_MUM:
            continue
        son_j = j
        giris = o[j + 1]
        gh = h[j + 1:j + 1 + SONUC_MUM]
        gl = l[j + 1:j + 1 + SONUC_MUM]
        tpsl = "YOK"
        for hh, ll in zip(gh, gl):
            if (ll - giris) / giris * 100 <= -SL:
                tpsl = "SL"
                break
            if (hh - giris) / giris * 100 >= TP:
                tpsl = "TP"
                break
        out.append({
            "s": s, "pct": pct, "vx": v[j] / sma if sma else 0, "rsi": rsi[j], "tepe": lsh,
            "tarih": datetime.fromtimestamp(k[j][0] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "giris": giris,
            "sonuc": (c[j + SONUC_MUM] - giris) / giris * 100,
            "yuksek": (max(gh) - giris) / giris * 100,
            "dusuk": (min(gl) - giris) / giris * 100,
            "tpsl": tpsl})
    return out

tickerlar = [t for t in get("/fapi/v1/ticker/24hr")
             if t["symbol"].endswith("USDT") and "_" not in t["symbol"]]
tickerlar.sort(key=lambda t: float(t["quoteVolume"]), reverse=True)
semboller = [t["symbol"] for t in tickerlar[:TOP_N]]

hepsi = []
for i, s in enumerate(semboller, 1):
    try:
        k = mumlar(s)
        if len(k) > BASLA + SONUC_MUM + 5:
            hepsi += sinyaller(s, k)
    except Exception as e:
        print(f"\n{s} hata: {e}")
    print(f"\rVeri çekiliyor: {i}/{len(semboller)}", end="", flush=True)
    time.sleep(0.1)

hepsi.sort(key=lambda a: a["tarih"])
n = len(hepsi)
print(f"\n\nDÜK AL (BOS) testi | {GUN} gün | {len(semboller)} coin | mum >= %{MUM_YUZDE} | giriş: sonraki mum açılışı")
print(f"TP/SL: +%{TP:.0f} hedef, -%{SL:.0f} stop (hangisine önce değdi)\n")
if n == 0:
    print("Sinyal yok")
else:
    sonuc = sorted(a["sonuc"] for a in hepsi)
    print(f"{'sinyal':>7} {'24s+':>6} {'ort24s':>8} {'medyan':>8} {'ort↑':>7} {'ort↓':>7} {'TP':>5} {'SL':>5}")
    print(f"{n:>7} {sum(1 for a in hepsi if a['sonuc'] > 0)/n*100:>5.0f}% {sum(sonuc)/n:>7.2f}% {sonuc[n//2]:>7.2f}% "
          f"{sum(a['yuksek'] for a in hepsi)/n:>6.1f}% {sum(a['dusuk'] for a in hepsi)/n:>6.1f}% "
          f"{sum(1 for a in hepsi if a['tpsl']=='TP')/n*100:>4.0f}% {sum(1 for a in hepsi if a['tpsl']=='SL')/n*100:>4.0f}%")

with open("test_duk_sinyaller.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["tarih", "sembol", "giris", "mum_yuzde", "hacim_x", "rsi", "swing_tepe", "sonuc_24s", "en_yuksek", "en_dusuk", "tp_sl"])
    for a in hepsi:
        w.writerow([a["tarih"], a["s"], a["giris"], f"{a['pct']:.2f}", f"{a['vx']:.1f}", f"{a['rsi']:.0f}",
                    f"{a['tepe']:.6g}", f"{a['sonuc']:.2f}", f"{a['yuksek']:.2f}", f"{a['dusuk']:.2f}", a["tpsl"]])
print(f"\n{n} sinyal -> test_duk_sinyaller.csv")
EOF

python3 test_duk.py
