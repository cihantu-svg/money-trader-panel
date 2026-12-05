import sys, time, csv, requests
from datetime import datetime, timezone

BASE = "https://fapi.binance.com"
GUN = int(sys.argv[1]) if len(sys.argv) > 1 else 30      # kaç günlük veri
TOP_N = int(sys.argv[2]) if len(sys.argv) > 2 else 150   # en hacimli kaç coin

FIBO_LEN = 100        # indikatördeki fiboLen
SONUC_MUM = 96        # 24 saat = 96 adet 15m mum
COOLDOWN_MUM = 4      # aynı coinde 1 saat (4 mum) tekrar sinyal yok
TP, SL = 3.0, 3.0     # hedef ve stop (%), girişe göre
MUM_LISTE = (3, 5, 7)
HACIM_LISTE = (1.5, 2.0, 3.0)
ANA = (5, 2.0)        # CSV'ye yazılacak ana senaryo (mum %, hacim x)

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
    """Son GUN günün kapanmış 15m mumları"""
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
    return tum[:-1]   # son (açık) mumu at

def adaylar(s, k):
    """Tüm FIBO kırılımı adayları (en gevşek eşiklerle), sonuçlarıyla birlikte"""
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]
    out = []
    for i in range(FIBO_LEN, len(k) - SONUC_MUM):
        if c[i] <= o[i]:
            continue
        pct = (c[i] - o[i]) / o[i] * 100
        if pct < min(MUM_LISTE):
            continue
        sma = sum(v[i - 20:i]) / 20
        if sma == 0 or v[i] / sma < min(HACIM_LISTE):
            continue
        hi = max(h[i - FIBO_LEN:i])          # sinyal mumundan önceki 100 mum
        lo = min(l[i - FIBO_LEN:i])
        fib = hi - (hi - lo) * 0.618
        if not (c[i] > fib and c[i - 1] <= fib):
            continue
        giris = o[i + 1]                      # bir sonraki mumun açılışı
        gh = h[i + 1:i + 1 + SONUC_MUM]
        gl = l[i + 1:i + 1 + SONUC_MUM]
        tpsl = "YOK"
        for hh, ll in zip(gh, gl):
            if (ll - giris) / giris * 100 <= -SL:   # aynı mumda ikisi de olursa SL say
                tpsl = "SL"
                break
            if (hh - giris) / giris * 100 >= TP:
                tpsl = "TP"
                break
        out.append({
            "s": s, "i": i, "pct": pct, "vx": v[i] / sma, "fib": fib,
            "tarih": datetime.fromtimestamp(k[i][0] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "giris": giris,
            "sonuc": (c[i + SONUC_MUM] - giris) / giris * 100,
            "yuksek": (max(gh) - giris) / giris * 100,
            "dusuk": (min(gl) - giris) / giris * 100,
            "tpsl": tpsl})
    return out

def sec(tum, mum, hacim):
    secilen = []
    for liste in tum.values():
        son_i = -999
        for a in liste:
            if a["pct"] >= mum and a["vx"] >= hacim and a["i"] - son_i >= COOLDOWN_MUM:
                secilen.append(a)
                son_i = a["i"]
    return secilen

def satir(mum, hacim, x):
    n = len(x)
    if n == 0:
        return f"{mum:>5} {hacim:>6} {0:>7}   (sinyal yok)"
    sonuc = sorted(a["sonuc"] for a in x)
    pozitif = sum(1 for a in x if a["sonuc"] > 0) / n * 100
    return (f"{mum:>5} {hacim:>6} {n:>7} {pozitif:>6.0f}% {sum(sonuc)/n:>7.2f}% {sonuc[n//2]:>7.2f}% "
            f"{sum(a['yuksek'] for a in x)/n:>6.1f}% {sum(a['dusuk'] for a in x)/n:>6.1f}% "
            f"{sum(1 for a in x if a['tpsl']=='TP')/n*100:>5.0f}% {sum(1 for a in x if a['tpsl']=='SL')/n*100:>5.0f}%")

# ---------- çalıştır ----------
tickerlar = [t for t in get("/fapi/v1/ticker/24hr")
             if t["symbol"].endswith("USDT") and "_" not in t["symbol"]]
tickerlar.sort(key=lambda t: float(t["quoteVolume"]), reverse=True)
semboller = [t["symbol"] for t in tickerlar[:TOP_N]]

tum = {}
for n, s in enumerate(semboller, 1):
    try:
        k = mumlar(s)
        if len(k) > FIBO_LEN + SONUC_MUM + 5:
            tum[s] = adaylar(s, k)
    except Exception as e:
        print(f"\n{s} hata: {e}")
    print(f"\rVeri çekiliyor: {n}/{len(semboller)}", end="", flush=True)
    time.sleep(0.1)

print(f"\n\nFIBO 0.618 kırılımı testi | {GUN} gün | {len(tum)} coin | 24s sonuç, giriş: sonraki mum açılışı")
print(f"TP/SL: +%{TP:.0f} hedef, -%{SL:.0f} stop (hangisine önce değdi)\n")
print(f"{'mum%':>5} {'hacim':>6} {'sinyal':>7} {'24s+':>7} {'ort24s':>8} {'medyan':>8} {'ort↑':>7} {'ort↓':>7} {'TP':>6} {'SL':>6}")
for mum in MUM_LISTE:
    for hacim in HACIM_LISTE:
        print(satir(mum, hacim, sec(tum, mum, hacim)))

ana = sorted(sec(tum, *ANA), key=lambda a: a["tarih"])
with open("test_fibo_sinyaller.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["tarih", "sembol", "giris", "mum_yuzde", "hacim_x", "fibo", "sonuc_24s", "en_yuksek", "en_dusuk", "tp_sl"])
    for a in ana:
        w.writerow([a["tarih"], a["s"], a["giris"], f"{a['pct']:.2f}", f"{a['vx']:.1f}", f"{a['fib']:.6g}",
                    f"{a['sonuc']:.2f}", f"{a['yuksek']:.2f}", f"{a['dusuk']:.2f}", a["tpsl"]])
print(f"\nAna senaryo ({ANA[0]}% mum, {ANA[1]}x hacim): {len(ana)} sinyal -> test_fibo_sinyaller.csv")
