import os, time, csv, requests
from datetime import datetime
from zoneinfo import ZoneInfo

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"
TZ = ZoneInfo("Europe/London")

TARAMA_ARALIK = 180     # 3 dakika
MIN_HACIM = 1_000_000   # 24s USDT hacim
COOLDOWN = 3600         # aynı coin, aynı yön tekrar sinyal bekleme (1 saat)
RAPOR_SAATI = 20        # Londra saati
ZAMAN_DILIMI = "15m"

MUM_YUZDE = 7           # açık mum boyu: AL için open->high, SAT için open->low %
SMA_LEN = 100
SMA_YAKIN = 2.0         # SMA100'e en fazla %2 uzaklık (veya mum SMA'ya değmiş olmalı)

BO_LEN = 20
BO_TAMPON = 0.5
HACIM_CARPAN = 2.0
RSI_LEN = 14
RSI_AL = 60
RSI_SAT = 40

DOSYA = "sinyaller.csv"
ALANLAR = ["zaman", "tarih", "tip", "sembol", "fiyat"]

oturum = requests.Session()
son = {}
kayitlar = []
son_rapor_gun = None
son_tarama = 0


def get(path, **p):
    for _ in range(2):
        r = oturum.get(BASE + path, params=p, timeout=15)
        if r.status_code in (418, 429):
            bekle = int(r.headers.get("Retry-After", 120))
            print(f"Rate limit, {bekle} sn bekleniyor")
            time.sleep(bekle)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Rate limit devam ediyor")


def telegram(msg):
    try:
        oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    data={"chat_id": CHAT, "text": msg}, timeout=15)
    except Exception as e:
        print("telegram hata:", e)


def csv_ekle(kayit):
    yeni = not os.path.exists(DOSYA)
    with open(DOSYA, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ALANLAR)
        if yeni:
            w.writeheader()
        w.writerow(kayit)


def csv_yukle():
    if not os.path.exists(DOSYA):
        return
    with open(DOSYA, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r["zaman"] = float(r["zaman"])
            r["fiyat"] = float(r["fiyat"])
            kayitlar.append(r)
            anahtar = f"{r['sembol']}|{r['tip']}"
            son[anahtar] = max(son.get(anahtar, 0), r["zaman"])


def ema(vals, n):
    k = 2 / (n + 1)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def rsi(vals, n):
    d = [vals[i] - vals[i - 1] for i in range(1, len(vals))]
    kazanc = [max(x, 0) for x in d]
    kayip = [max(-x, 0) for x in d]
    ort_k = sum(kazanc[:n]) / n
    ort_y = sum(kayip[:n]) / n
    for i in range(n, len(d)):
        ort_k = (ort_k * (n - 1) + kazanc[i]) / n
        ort_y = (ort_y * (n - 1) + kayip[i]) / n
    return 100.0 if ort_y == 0 else 100 - 100 / (1 + ort_k / ort_y)


def sma4h_bilgi(s, fiyat):
    """Sadece bilgi amaçlı. Hata verirse None döner, sinyali etkilemez."""
    try:
        k = get("/fapi/v1/klines", symbol=s, interval="4h", limit=101)[:-1]
        c = [float(x[4]) for x in k]
        if len(c) < 100:
            return None
        sma = sum(c[-100:]) / 100
        return sma, (fiyat - sma) / sma * 100
    except Exception as e:
        print("4h hata", s, e)
        return None


def hesapla(s):
    """Son (AÇIK) 15m mumda sinyal var mı?"""
    k = get("/fapi/v1/klines", symbol=s, interval=ZAMAN_DILIMI, limit=300)
    if len(k) < 120:
        return None
    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]

    macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    sinyal = ema(macd, 9)
    ml, sl = macd[-1], sinyal[-1]
    hist = ml - sl
    rsi_v = rsi(c, RSI_LEN)

    vol_sma = sum(v[-20:]) / 20
    hacim_ok = v[-1] > vol_sma * HACIM_CARPAN

    direnc = max(h[-BO_LEN - 1:-1])
    destek = min(l[-BO_LEN - 1:-1])
    kirilim_yukari = c[-1] > direnc * (1 + BO_TAMPON / 100) and c[-2] <= direnc
    kirilim_asagi = c[-1] < destek * (1 - BO_TAMPON / 100) and c[-2] >= destek

    mom_al = rsi_v > RSI_AL and hist > 0 and ml > sl
    mom_sat = rsi_v < RSI_SAT and hist < 0 and ml < sl

    mum_al = (h[-1] - o[-1]) / o[-1] * 100
    mum_sat = (o[-1] - l[-1]) / o[-1] * 100

    sma = sum(c[-SMA_LEN:]) / SMA_LEN
    uzaklik = (c[-1] - sma) / sma * 100
    sma_ok = abs(uzaklik) <= SMA_YAKIN or l[-1] <= sma <= h[-1]

    return {
        "al": kirilim_yukari and hacim_ok and mom_al and mum_al >= MUM_YUZDE and sma_ok,
        "sat": kirilim_asagi and hacim_ok and mom_sat and mum_sat >= MUM_YUZDE and sma_ok,
        "mum_al": mum_al, "mum_sat": mum_sat,
        "hacim_x": v[-1] / vol_sma if vol_sma else 0,
        "rsi": rsi_v, "sma_uzaklik": uzaklik}


def sinyal_ekle(tip, s, fiyat, mum_yuzde, d):
    simdi = time.time()
    son[f"{s}|{tip}"] = simdi
    kayit = {"zaman": simdi,
             "tarih": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
             "tip": tip, "sembol": s, "fiyat": fiyat}
    kayitlar.append(kayit)
    csv_ekle(kayit)

    yon = "🚀 KIRILIM AL" if tip == "KIRILIM_AL" else "🔻 KIRILIM SAT"
    isaret = "+" if tip == "KIRILIM_AL" else "-"
    b4 = sma4h_bilgi(s, fiyat)
    if b4:
        satir4 = f"4H SMA100: {b4[0]:.6g} | uzaklık: %{b4[1]:+.2f} (sadece bilgi)"
    else:
        satir4 = "4H SMA100: alınamadı (sadece bilgi)"
    telegram(f"{yon} {s}\n{ZAMAN_DILIMI} açık mum: {isaret}%{mum_yuzde:.1f}\n"
             f"Hacim: {d['hacim_x']:.1f}x | RSI: {d['rsi']:.0f}\n"
             f"Fiyat: {fiyat}\n"
             f"15m SMA100 uzaklık: %{d['sma_uzaklik']:+.2f}\n"
             f"{satir4}")


def gunluk_rapor():
    simdi = datetime.now(TZ)
    gun_basi = simdi.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    bugun = [r for r in kayitlar if r["zaman"] >= gun_basi]
    al = [r for r in bugun if r["tip"] == "KIRILIM_AL"]
    sat = [r for r in bugun if r["tip"] == "KIRILIM_SAT"]

    fiyatlar = {}
    try:
        fiyatlar = {x["symbol"]: float(x["price"]) for x in get("/fapi/v1/ticker/price")}
    except Exception as e:
        print("fiyat hata:", e)

    satirlar = []
    toplam = []
    for r in bugun:
        simdiki = fiyatlar.get(r["sembol"])
        if not simdiki:
            continue
        degisim = (simdiki - r["fiyat"]) / r["fiyat"] * 100
        if r["tip"] == "KIRILIM_SAT":
            degisim = -degisim
        toplam.append(degisim)
        yon = "AL" if r["tip"] == "KIRILIM_AL" else "SAT"
        satirlar.append(f"{yon} {r['sembol']} {r['fiyat']} → %{degisim:+.2f}")

    ort = sum(toplam) / len(toplam) if toplam else 0
    ust = (f"📅 Günlük rapor ({simdi.strftime('%Y-%m-%d')})\n"
           f"Bugün sinyal: {len(bugun)} (AL: {len(al)} | SAT: {len(sat)})\n"
           f"Şu an ort. lehine hareket: %{ort:+.2f}\n")
    metin = ust + "\n" + "\n".join(satirlar)
    for i in range(0, len(metin), 3500):
        telegram(metin[i:i + 3500])


def tara():
    tickerlar = [t for t in get("/fapi/v1/ticker/24hr")
                 if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
                 and float(t["quoteVolume"]) >= MIN_HACIM]
    print(f"{len(tickerlar)} coin taranıyor")
    for t in tickerlar:
        s = t["symbol"]
        try:
            d = hesapla(s)
            if not d:
                continue
            fiyat = float(t["lastPrice"])
            simdi = time.time()
            if d["al"] and simdi - son.get(f"{s}|KIRILIM_AL", 0) >= COOLDOWN:
                sinyal_ekle("KIRILIM_AL", s, fiyat, d["mum_al"], d)
            if d["sat"] and simdi - son.get(f"{s}|KIRILIM_SAT", 0) >= COOLDOWN:
                sinyal_ekle("KIRILIM_SAT", s, fiyat, d["mum_sat"], d)
        except Exception as e:
            print(s, e)
        time.sleep(0.1)


csv_yukle()
while True:
    try:
        if time.time() - son_tarama >= TARAMA_ARALIK:
            son_tarama = time.time()
            tara()
        simdi = datetime.now(TZ)
        if simdi.hour >= RAPOR_SAATI and son_rapor_gun != simdi.date():
            gunluk_rapor()
            son_rapor_gun = simdi.date()
    except Exception as e:
        print("hata:", e)
    time.sleep(5)
