import os, time, csv, requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"
TZ = ZoneInfo("Europe/London")

TARAMA_ARALIK = 120     # 2 dakika
PARALEL = 8             # aynı anda çekilen coin sayısı
MIN_HACIM = 1_000_000   # 24s USDT hacim
COOLDOWN = 3600         # aynı coin, aynı yön tekrar sinyal bekleme (1 saat)
RAPOR_SAATI = 20        # Londra saati
ZAMAN_DILIMI = "15m"
TAKIP_SURE = 24 * 3600  # sinyal sonrası takip süresi

MUM_YUZDE = 5           # açık mum boyu: AL için open->high, SAT için open->low %
SMA_LEN = 100
SMA_YAKIN = 5.0         # SMA100'e en fazla %5 uzaklık (veya mum SMA'ya değmiş olmalı)
TREND_MUM = 10          # 4H SMA eğimi için kaç 4H mum geriye bakılır

BO_LEN = 20
BO_TAMPON = 0.5
HACIM_CARPAN = 2.0
RSI_LEN = 14
RSI_AL = 60
RSI_SAT = 40

# --- sadece etiket (AL ve SAT), sinyali etkilemez ---
SIKISMA_MUM = 24        # sinyalden önceki 6 saat
SIKISMA_BANT = 3.0      # kapanış bandı en fazla %
SIKISMA_GOVDE = 0.5     # ort. gövde, önceki 96 mumun en fazla bu katı
GIRIS_HACIM = 3.0       # ilk para girişi: hacim katı
GIRIS_MUM = 4.0         # ilk para girişi: open->high %

DOSYA = "sinyaller.csv"
ALANLAR = ["zaman", "tarih", "tip", "sembol", "fiyat", "mum_yuzde", "hacim_x", "hacim24_m",
           "rsi", "sma15_uzaklik", "sma4h_uzaklik", "sma4h_egim", "mum4h_yuzde",
           "max_kar", "max_zarar", "sonuc24", "durum", "etiket", "bant_6s", "govde_orani"]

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


def csv_yaz():
    with open(DOSYA, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ALANLAR, extrasaction="ignore", restval="")
        w.writeheader()
        for r in kayitlar:
            w.writerow(r)


def csv_yukle():
    if not os.path.exists(DOSYA):
        return
    with open(DOSYA, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r["zaman"] = float(r["zaman"])
            r["fiyat"] = float(r["fiyat"])
            if not r.get("durum"):
                r["durum"] = "eski"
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


def bilgi4h(s, fiyat):
    """Sadece bilgi amaçlı. Hata verirse None döner, sinyali etkilemez."""
    try:
        k = get("/fapi/v1/klines", symbol=s, interval="4h", limit=SMA_LEN + TREND_MUM + 2)
        acik = k[-1]
        c = [float(x[4]) for x in k[:-1]]
        if len(c) < SMA_LEN + TREND_MUM:
            return None
        sma = sum(c[-SMA_LEN:]) / SMA_LEN
        sma_p = sum(c[-SMA_LEN - TREND_MUM:-TREND_MUM]) / SMA_LEN
        o4 = float(acik[1])
        return {"sma": sma,
                "uzaklik": (fiyat - sma) / sma * 100,
                "egim": (sma - sma_p) / sma_p * 100,
                "mum": (fiyat - o4) / o4 * 100}
    except Exception as e:
        print("4h hata", s, e)
        return None


def etiket_bilgi(o, h, l, c, v):
    """Son (sinyal) mumdan önceki mumlara bakar."""
    n = SIKISMA_MUM
    onceki = c[-n - 1:-1]
    bant = (max(onceki) - min(onceki)) / min(onceki) * 100
    govde = [abs(c[i] - o[i]) / o[i] for i in range(len(c))]
    eski = govde[-n - 97:-n - 1]
    eski_ort = sum(eski) / len(eski)
    oran = sum(govde[-n - 1:-1]) / n / eski_ort if eski_ort else 1.0
    temel = []
    if bant <= SIKISMA_BANT and oran < SIKISMA_GOVDE:
        temel.append("SIKIŞMA")
    son_i = len(c) - 1
    sonuc = {}
    for tip in ("KIRILIM_AL", "KIRILIM_SAT"):
        etiket = list(temel)
        for i in range(max(20, son_i - 96), son_i - 11):     # 3-24 saat önce
            ort = sum(v[i - 19:i + 1]) / 20
            if not ort or v[i] < GIRIS_HACIM * ort:
                continue
            if tip == "KIRILIM_AL":
                uygun = ((h[i] - o[i]) / o[i] * 100 >= GIRIS_MUM
                         and min(c[i + 1:son_i]) >= l[i] * 0.99)
            else:
                uygun = ((o[i] - l[i]) / o[i] * 100 >= GIRIS_MUM
                         and max(c[i + 1:son_i]) <= h[i] * 1.01)
            if uygun:
                etiket.append("2. PATLAMA")
                break
        sonuc[tip] = " + ".join(etiket)
    return sonuc, bant, oran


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
        "rsi": rsi_v, "sma_uzaklik": uzaklik, "fiyat": c[-1],
        "etiket": etiket_bilgi(o, h, l, c, v)}


def sinyal_ekle(tip, s, fiyat, mum_yuzde, d, hac24):
    simdi = time.time()
    son[f"{s}|{tip}"] = simdi
    b4 = bilgi4h(s, fiyat)
    kayit = {"zaman": simdi,
             "tarih": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
             "tip": tip, "sembol": s, "fiyat": fiyat,
             "mum_yuzde": round(mum_yuzde, 2),
             "hacim_x": round(d["hacim_x"], 1),
             "hacim24_m": round(hac24 / 1e6, 2),
             "rsi": round(d["rsi"]),
             "sma15_uzaklik": round(d["sma_uzaklik"], 2),
             "sma4h_uzaklik": round(b4["uzaklik"], 2) if b4 else "",
             "sma4h_egim": round(b4["egim"], 2) if b4 else "",
             "mum4h_yuzde": round(b4["mum"], 2) if b4 else "",
             "max_kar": "", "max_zarar": "", "sonuc24": "", "durum": "acik",
             "etiket": d["etiket"][0][tip],
             "bant_6s": round(d["etiket"][1], 2),
             "govde_orani": round(d["etiket"][2], 2)}
    kayitlar.append(kayit)
    csv_yaz()

    yon = "🚀 KIRILIM AL" if tip == "KIRILIM_AL" else "🔻 KIRILIM SAT"
    isaret = "+" if tip == "KIRILIM_AL" else "-"
    if b4:
        satir4 = f"4H SMA100: {b4['sma']:.6g} | uzaklık: %{b4['uzaklik']:+.2f} (sadece bilgi)"
    else:
        satir4 = "4H SMA100: alınamadı (sadece bilgi)"
    telegram(f"{yon} {s}\n{ZAMAN_DILIMI} açık mum: {isaret}%{mum_yuzde:.1f}\n"
             f"Hacim: {d['hacim_x']:.1f}x | RSI: {d['rsi']:.0f}\n"
             f"Fiyat: {fiyat}\n"
             f"15m SMA100 uzaklık: %{d['sma_uzaklik']:+.2f}\n"
             f"{satir4}"
             + (f"\n🏷 {kayit['etiket']}" if kayit["etiket"] else ""))


def takip_guncelle():
    degisti = False
    for r in kayitlar:
        if r.get("durum") != "acik" or time.time() - r["zaman"] < TAKIP_SURE + 900:
            continue
        try:
            k = get("/fapi/v1/klines", symbol=r["sembol"], interval=ZAMAN_DILIMI,
                    startTime=int(r["zaman"] * 1000), limit=96)
            if len(k) < 96:
                if time.time() - r["zaman"] > 3 * 86400:
                    r["durum"] = "yok"
                    degisti = True
                continue
            f0 = r["fiyat"]
            hh = max(float(x[2]) for x in k)
            ll = min(float(x[3]) for x in k)
            ce = float(k[-1][4])
            if r["tip"] == "KIRILIM_AL":
                kar, zarar, sn = (hh - f0) / f0 * 100, (ll - f0) / f0 * 100, (ce - f0) / f0 * 100
            else:
                kar, zarar, sn = (f0 - ll) / f0 * 100, (f0 - hh) / f0 * 100, (f0 - ce) / f0 * 100
            r["max_kar"] = round(kar, 2)
            r["max_zarar"] = round(zarar, 2)
            r["sonuc24"] = round(sn, 2)
            r["durum"] = "bitti"
            degisti = True
        except Exception as e:
            print("takip hata", r["sembol"], e)
        time.sleep(0.1)
    if degisti:
        csv_yaz()


def en_iyi_fiyat(r):
    """Sinyalden sonraki en yüksek (SAT için en düşük) fiyat, 1 dakikalık mumlardan."""
    try:
        k = get("/fapi/v1/klines", symbol=r["sembol"], interval="1m",
                startTime=int(r["zaman"] * 1000), limit=1500)
        if r["tip"] == "KIRILIM_AL":
            return max([float(x[2]) for x in k] + [r["fiyat"]])
        return min([float(x[3]) for x in k] + [r["fiyat"]])
    except Exception as e:
        print("en iyi fiyat hata", r["sembol"], e)
        return None


def gunluk_rapor():
    simdi = datetime.now(TZ)
    gun_basi = (simdi - timedelta(days=1)).replace(
        hour=RAPOR_SAATI, minute=0, second=0, microsecond=0).timestamp()   # dün 20:00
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
    zirveler = []
    for r in bugun:
        simdiki = fiyatlar.get(r["sembol"])
        zirve = en_iyi_fiyat(r)
        if not simdiki or zirve is None:
            continue
        yon_k = 1 if r["tip"] == "KIRILIM_AL" else -1
        degisim = (simdiki - r["fiyat"]) / r["fiyat"] * 100 * yon_k
        en_iyi = (zirve - r["fiyat"]) / r["fiyat"] * 100 * yon_k
        toplam.append(degisim)
        zirveler.append(en_iyi)
        yon = "AL" if r["tip"] == "KIRILIM_AL" else "SAT"
        ad = "en yüksek" if yon == "AL" else "en düşük"
        etiket = f" [{r['etiket']}]" if r.get("etiket") else ""
        satirlar.append(f"{yon} {r['sembol']}{etiket}\n  giriş {r['fiyat']} | {ad} {zirve} "
                        f"(%{en_iyi:+.2f}) | şimdi %{degisim:+.2f}")

    ort = sum(toplam) / len(toplam) if toplam else 0
    ort_z = sum(zirveler) / len(zirveler) if zirveler else 0
    ust = (f"📅 Günlük rapor ({simdi.strftime('%Y-%m-%d')})\n"
           f"Dün {RAPOR_SAATI}:00'den beri sinyal: {len(bugun)} (AL: {len(al)} | SAT: {len(sat)})\n"
           f"Ort. lehine en uç hareket: %{ort_z:+.2f}\n"
           f"Şu an ort. lehine hareket: %{ort:+.2f}\n")
    metin = ust + "\n" + "\n".join(satirlar)
    for i in range(0, len(metin), 3500):
        telegram(metin[i:i + 3500])


def guvenli_hesapla(t):
    try:
        return t, hesapla(t["symbol"])
    except Exception as e:
        print(t["symbol"], e)
        return t, None


def tara():
    basla = time.time()
    tickerlar = [t for t in get("/fapi/v1/ticker/24hr")
                 if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
                 and float(t["quoteVolume"]) >= MIN_HACIM]
    print(f"{len(tickerlar)} coin taranıyor")
    with ThreadPoolExecutor(max_workers=PARALEL) as havuz:
        for t, d in havuz.map(guvenli_hesapla, tickerlar):
            if not d:
                continue
            s = t["symbol"]
            hac24 = float(t["quoteVolume"])
            simdi = time.time()
            if d["al"] and simdi - son.get(f"{s}|KIRILIM_AL", 0) >= COOLDOWN:
                sinyal_ekle("KIRILIM_AL", s, d["fiyat"], d["mum_al"], d, hac24)
            if d["sat"] and simdi - son.get(f"{s}|KIRILIM_SAT", 0) >= COOLDOWN:
                sinyal_ekle("KIRILIM_SAT", s, d["fiyat"], d["mum_sat"], d, hac24)
    print(f"Tarama süresi: {time.time() - basla:.0f} sn")


csv_yukle()
while True:
    try:
        if time.time() - son_tarama >= TARAMA_ARALIK:
            son_tarama = time.time()
            tara()
            takip_guncelle()
        simdi = datetime.now(TZ)
        if simdi.hour >= RAPOR_SAATI and son_rapor_gun != simdi.date():
            gunluk_rapor()
            son_rapor_gun = simdi.date()
    except Exception as e:
        print("hata:", e)
    time.sleep(5)
