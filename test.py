import sys, time, csv, requests
from datetime import datetime, timezone

BASE = "https://fapi.binance.com"
GUN = int(sys.argv[1]) if len(sys.argv) > 1 else 30
TOP_N = int(sys.argv[2]) if len(sys.argv) > 2 else 150

SPAN_LEN = 52         # indikatördeki Span B periyodu
MUM_YUZDE = 5         # min mum boyu (open -> close, %)
SONUC_MUM = 96        # 24 saat = 96 adet 15m mum
COOLDOWN_MUM = 4      # aynı coinde, aynı yönde 1 saat tekrar sinyal yok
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

def sinyaller(s, k):
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    n = len(k)
    sb = [None] * n
    for j in range(SPAN_LEN - 1, n):
        sb[j] = (max(h[j - SPAN_LEN + 1:j + 1]) + min(l[j - SPAN_LEN + 1:j + 1])) / 2
    out = []
    son_j = {"AL": -999, "SAT": -999}
    for j in range(BASLA, n - SONUC_MUM):
        pct = abs(c[j] - o[j]) / o[j] * 100
        if pct < MUM_YUZDE:
            continue
        if not (l[j] <= sb[j] <= h[j]):        # mum Span B'ye temas etmeli
            continue
        yon = "AL" if c[j] > o[j] else "SAT"
        if j - son_j[yon] < COOLDOWN_MUM:
            continue
        son_j[yon] = j
        giris = o[j + 1]
        gh = h[j + 1:j + 1 + SONUC_MUM]
        gl = l[j + 1:j + 1 + SONUC_MUM]
        c24 = c[j + SONUC_MUM]
        tpsl = "YOK"
        if yon == "AL":
            sonuc = (c24 - giris) / giris * 100
            lehine = (max(gh) - giris) / giris * 100
            aleyhine = (min(gl) - giris) / giris * 100
            for hh, ll in zip(gh, gl):
                if (ll - giris) / giris * 100 <= -SL:
                    tpsl = "SL"
                    break
                if (hh - giris) / giris * 100 >= TP:
                    tpsl = "TP"
                    break
        else:
            sonuc = (giris - c24) / giris * 100
            lehine = (giris - min(gl)) / giris * 100
            aleyhine = (giris - max(gh)) / giris * 100
            for hh, ll in zip(gh, gl):
                if (hh - giris) / giris * 100 >= SL:
                    tpsl = "SL"
                    break
                if (giris - ll) / giris * 100 >= TP:
                    tpsl = "TP"
                    break
        out.append({
            "s": s, "yon": yon, "pct": pct, "spanb": sb[j],
            "tarih": datetime.fromtimestamp(k[j][0] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "giris": giris, "sonuc": sonuc, "lehine": lehine, "aleyhine": aleyhine, "tpsl": tpsl})
    return out

def satir(etiket, x):
    n = len(x)
    if n == 0:
        return f"{etiket:>12} {0:>7}   (sinyal yok)"
    sonuc = sorted(a["sonuc"] for a in x)
    return (f"{etiket:>12} {n:>7} {sum(1 for a in x if a['sonuc'] > 0)/n*100:>5.0f}% {sum(sonuc)/n:>7.2f}% {sonuc[n//2]:>7.2f}% "
            f"{sum(a['lehine'] for a in x)/n:>7.1f}% {sum(a['aleyhine'] for a in x)/n:>8.1f}% "
            f"{sum(1 for a in x if a['tpsl']=='TP')/n*100:>4.0f}% {sum(1 for a in x if a['tpsl']=='SL')/n*100:>4.0f}%")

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
print(f"\n\nSPAN B teması testi | {GUN} gün | {len(semboller)} coin | mum >= %{MUM_YUZDE} | giriş: sonraki mum açılışı")
print(f"TP/SL: +%{TP:.0f} hedef, -%{SL:.0f} stop (sinyal yönünde, hangisine önce değdi)\n")
print(f"{'yön':>12} {'sinyal':>7} {'24s+':>6} {'ort24s':>8} {'medyan':>8} {'lehine':>8} {'aleyhine':>9} {'TP':>5} {'SL':>5}")
print(satir("AL (yeşil)", [a for a in hepsi if a["yon"] == "AL"]))
print(satir("SAT (kırmızı)", [a for a in hepsi if a["yon"] == "SAT"]))

with open("test_spanb_sinyaller.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["tarih", "sembol", "yon", "giris", "mum_yuzde", "spanb", "sonuc_24s", "lehine", "aleyhine", "tp_sl"])
    for a in hepsi:
        w.writerow([a["tarih"], a["s"], a["yon"], a["giris"], f"{a['pct']:.2f}", f"{a['spanb']:.6g}",
                    f"{a['sonuc']:.2f}", f"{a['lehine']:.2f}", f"{a['aleyhine']:.2f}", a["tpsl"]])
print(f"\n{len(hepsi)} sinyal -> test_spanb_sinyaller.csv")
