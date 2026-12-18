import time, requests

BASE = "https://fapi.binance.com"
GUN = 30
ISINMA = 200
MIN_HACIM = 1_000_000
ILERI = 96              # 15m x 96 = 24 saat
COOLDOWN = 4            # 1 saat

MUM_YUZDE = 7
SMA_LEN = 100
SMA_YAKIN = 2.0
BO_LEN = 20
BO_TAMPON = 0.5
HACIM_CARPAN = 2.0
RSI_AL = 60
RSI_SAT = 40

RSI_LEN = 14
Q_PENCERE = 20
Q_YUMUSAT = 3
Z_ESIK = 1.5
MIN_HACIM_X = 1.05
MIN_ORAN = 0.10

oturum = requests.Session()
kayit = {}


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


def mumlar(sembol):
    bas = int((time.time() - (GUN + 5) * 86400) * 1000)
    out = []
    while True:
        k = get("/fapi/v1/klines", symbol=sembol, interval="15m", startTime=bas, limit=1500)
        if not k:
            break
        out += k
        bas = k[-1][0] + 1
        if len(k) < 1500:
            break
        time.sleep(0.2)
    return out[:-1]


def ema(v, n):
    k = 2 / (n + 1)
    out = [v[0]]
    for x in v[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def rsi_seri(c, n):
    out = [50.0] * len(c)
    if len(c) <= n:
        return out
    d = [0.0] + [c[i] - c[i - 1] for i in range(1, len(c))]
    g = [max(x, 0) for x in d]
    l = [max(-x, 0) for x in d]
    ag = sum(g[1:n + 1]) / n
    al = sum(l[1:n + 1]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + l[i]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def degisim(v):
    return [0.0] + [v[i] - v[i - 1] for i in range(1, len(v))]


def zskor(v, n):
    out = [0.0] * len(v)
    for i in range(n - 1, len(v)):
        w = v[i - n + 1:i + 1]
        m = sum(w) / n
        sd = (sum((x - m) ** 2 for x in w) / n) ** 0.5
        out[i] = (v[i] - m) / sd if sd > 0 else 0.0
    return out


def quantum(o, h, l, c, v, rsi):
    n = len(c)
    vel = degisim(rsi)
    acc = degisim(vel)
    rsi_z = zskor(ema([a + 0.5 * b for a, b in zip(vel, acc)], Q_YUMUSAT), Q_PENCERE)

    aralik = [max(h[i] - l[i], 1e-12) for i in range(n)]
    govde = [abs(c[i] - o[i]) / aralik[i] for i in range(n)]
    buy = []
    for i in range(n):
        pos = (c[i] - l[i]) / aralik[i]
        w = 0.5 + 0.5 * pos if c[i] >= o[i] else 0.5 * pos
        buy.append(min(max(w, 0.0), 1.0))
    sell = [1 - b for b in buy]
    net = [b - s for b, s in zip(buy, sell)]
    ort = ema(net, Q_PENCERE)
    sok = ema([a - b for a, b in zip(net, ort)], Q_YUMUSAT)
    oran_z = zskor(sok, Q_PENCERE)

    vmult = []
    for i in range(n):
        w = v[max(0, i - Q_PENCERE + 1):i + 1]
        s = sum(w) / len(w)
        vmult.append(v[i] / s if s > 0 else 1.0)
    vol_z = zskor(ema(degisim(vmult), Q_YUMUSAT), Q_PENCERE)

    enerji = [0.40 * rsi_z[i] + 0.35 * oran_z[i] + 0.25 * vol_z[i] * (1.0 if net[i] >= 0 else -1.0)
              for i in range(n)]
    duz = ema(enerji, Q_YUMUSAT)
    al = [False] * n
    sat = [False] * n
    for i in range(1, n):
        imp = enerji[i] - duz[i - 1]
        parazit = govde[i] < 0.20 and vmult[i] < 1.0
        hacim_ok = vmult[i] >= MIN_HACIM_X and vol_z[i] > 0.25
        al_dom = buy[i] >= 0.5 + MIN_ORAN and sok[i] > 0
        sat_dom = sell[i] >= 0.5 + MIN_ORAN and sok[i] < 0
        al[i] = (not parazit and hacim_ok and al_dom and enerji[i] >= Z_ESIK
                 and imp > 0.25 and rsi[i] < 88.0)
        sat[i] = (not parazit and hacim_ok and sat_dom and enerji[i] <= -Z_ESIK
                  and imp < -0.25 and rsi[i] > 10.0)
    return al, sat


def analiz(s):
    k = mumlar(s)
    n = len(k)
    if n < ISINMA + ILERI + 50:
        return
    t = [x[0] for x in k]
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]
    rsi = rsi_seri(c, RSI_LEN)
    macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    sig = ema(macd, 9)
    qal, qsat = quantum(o, h, l, c, v, rsi)
    baslangic = (time.time() - GUN * 86400) * 1000
    son = {}

    for i in range(max(ISINMA, SMA_LEN + 1), n - ILERI):
        if t[i] < baslangic:
            continue
        vol_sma = sum(v[i - 19:i + 1]) / 20
        if v[i] <= vol_sma * HACIM_CARPAN:
            continue
        direnc = max(h[i - BO_LEN:i])
        destek = min(l[i - BO_LEN:i])
        sma = sum(c[i - SMA_LEN + 1:i + 1]) / SMA_LEN
        uz = (c[i] - sma) / sma * 100
        sma_ok = abs(uz) <= SMA_YAKIN or l[i] <= sma <= h[i]
        if not sma_ok:
            continue
        hist = macd[i] - sig[i]

        al = ((h[i] - o[i]) / o[i] * 100 >= MUM_YUZDE
              and c[i] > direnc * (1 + BO_TAMPON / 100) and c[i - 1] <= direnc
              and rsi[i] > RSI_AL and hist > 0 and macd[i] > sig[i])
        sat = ((o[i] - l[i]) / o[i] * 100 >= MUM_YUZDE
               and c[i] < destek * (1 - BO_TAMPON / 100) and c[i - 1] >= destek
               and rsi[i] < RSI_SAT and hist < 0 and macd[i] < sig[i])

        for yon, var, q in (("AL", al, qal[i]), ("SAT", sat, qsat[i])):
            if not var or i - son.get(yon, -10**9) < COOLDOWN:
                continue
            son[yon] = i
            f0 = c[i]
            hh = max(h[i + 1:i + 1 + ILERI])
            ll = min(l[i + 1:i + 1 + ILERI])
            ce = c[i + ILERI]
            if yon == "AL":
                sn = (ce - f0) / f0 * 100
                fav = (hh - f0) / f0 * 100
                adv = (ll - f0) / f0 * 100
            else:
                sn = (f0 - ce) / f0 * 100
                fav = (f0 - ll) / f0 * 100
                adv = (f0 - hh) / f0 * 100
            r = (sn, fav, adv)
            kayit.setdefault((yon, "TÜMÜ (bot sinyali)"), []).append(r)
            grup = "QUANTUM GEÇEN" if q else "QUANTUM ELENEN"
            kayit.setdefault((yon, grup), []).append(r)


tickerlar = [x["symbol"] for x in get("/fapi/v1/ticker/24hr")
             if x["symbol"].endswith("USDT") and "_" not in x["symbol"]
             and float(x["quoteVolume"]) >= MIN_HACIM]
print(f"{len(tickerlar)} coin, {GUN} gün test ediliyor")

for idx, s in enumerate(tickerlar, 1):
    try:
        analiz(s)
    except Exception as e:
        print(s, e)
    time.sleep(0.1)
    if idx % 25 == 0:
        print(f"{idx}/{len(tickerlar)} bitti")

print("\n===== SONUÇ (24 saat sonrası, sinyal yönüne göre) =====")
for yon in ("AL", "SAT"):
    for grup in ("TÜMÜ (bot sinyali)", "QUANTUM GEÇEN", "QUANTUM ELENEN"):
        r = kayit.get((yon, grup), [])
        if not r:
            print(f"{yon} | {grup} | sinyal: 0")
            continue
        m = len(r)
        sn = sorted(x[0] for x in r)
        medyan = sn[m // 2] if m % 2 else (sn[m // 2 - 1] + sn[m // 2]) / 2
        buyuk = sum(1 for x in r if x[1] >= 15)
        print(f"{yon} | {grup} | sinyal: {m} | başarı: %{sum(1 for x in sn if x > 0) / m * 100:.0f} | "
              f"ort 24s: %{sum(sn) / m:.2f} | medyan 24s: %{medyan:.2f} | "
              f"ort max lehine: %{sum(x[1] for x in r) / m:.2f} | "
              f"ort max aleyhine: %{sum(x[2] for x in r) / m:.2f} | büyük(>=%15): {buyuk}")
