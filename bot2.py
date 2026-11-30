import os, sys, time, asyncio, subprocess

try:
    import aiohttp
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "aiohttp"])
    import aiohttp

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"

TARAMA_ARALIK = 3600    # 1 saatte bir tara
ZAMAN_DILIMI = "4h"
MUM_YUZDE = 10          # açık 4H mum: AL için open->high, SAT için open->low %
BO_LEN = 20             # kırılım referansı: önceki 20 kapanmış mum
MIN_HACIM = 1_000_000   # 24s USDT hacim (0 yaparsan filtre kalkar)
ESZAMANLI = 10          # aynı anda kaç istek

# --- Delta filtresi: kırılımdan ÖNCEKİ son kapanmış 4H mumda ani delta hareketi ---
DELTA_FILTRE = True     # False yaparsan filtre kapanır, bot eskisi gibi çalışır
DELTA_PENCERE = 20      # "normal" delta büyüklüğü: ondan önceki 20 kapanmış mumun ortalama |delta|'sı
DELTA_KAT = 2.0         # önceki mumun deltası, normalin en az kaç katı olsun (ani artış)
                        # AL için delta POZİTİF, SAT için NEGATİF olmalı

gonderildi = set()      # aynı 4H mumda aynı coin/yön tekrar gitmesin
delta_elenen = 0        # bu taramada delta filtresine takılan sinyal sayısı


def delta(x):
    """Bir kline'ın deltası: alıcı hacmi - satıcı hacmi (USDT)."""
    return 2 * float(x[10]) - float(x[7])


async def get(oturum, path, **p):
    for _ in range(3):
        async with oturum.get(BASE + path, params=p) as r:
            if r.status in (418, 429):
                bekle = int(r.headers.get("Retry-After", 60))
                print(f"Rate limit, {bekle} sn bekleniyor")
                await asyncio.sleep(bekle)
                continue
            r.raise_for_status()
            return await r.json()
    raise RuntimeError("Rate limit devam ediyor")


async def telegram(oturum, msg):
    try:
        async with oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                               data={"chat_id": CHAT, "text": msg}) as r:
            await r.read()
    except Exception as e:
        print("telegram hata:", e)


async def kontrol(oturum, sem, t):
    global delta_elenen
    s = t["symbol"]
    async with sem:
        try:
            k = await get(oturum, "/fapi/v1/klines", symbol=s,
                          interval=ZAMAN_DILIMI, limit=max(BO_LEN, DELTA_PENCERE) + 2)
        except Exception as e:
            print(s, e)
            return
    if len(k) < max(BO_LEN, DELTA_PENCERE) + 2:
        return

    acik = k[-1]                      # henüz kapanmamış 4H mum
    onceki = k[-BO_LEN - 1:-1]        # önceki 20 kapanmış mum
    mum_zaman = acik[0]
    o, h, l, fiyat = float(acik[1]), float(acik[2]), float(acik[3]), float(acik[4])
    direnc = max(float(x[2]) for x in onceki)
    destek = min(float(x[3]) for x in onceki)
    kalan_dk = max(0, (acik[6] / 1000 - time.time()) / 60)

    al_yuzde = (h - o) / o * 100
    sat_yuzde = (o - l) / o * 100

    sinyaller = []
    if h > direnc and al_yuzde >= MUM_YUZDE:
        geri = (h - fiyat) / h * 100
        sinyaller.append(("AL", "🚀 4H KIRILIM AL", f"+%{al_yuzde:.1f}", f"Tepeden geri çekilme: %{geri:.1f}"))
    if l < destek and sat_yuzde >= MUM_YUZDE:
        geri = (fiyat - l) / l * 100
        sinyaller.append(("SAT", "🔻 4H KIRILIM SAT", f"-%{sat_yuzde:.1f}", f"Dipten geri dönüş: %{geri:.1f}"))
    if not sinyaller:
        return

    # Kırılımdan ÖNCEKİ son kapanmış 4H mumun deltası, normalin kaç katı?
    onceki_mum = k[-2]
    d_onceki = delta(onceki_mum)
    qv_onceki = float(onceki_mum[7])
    oran = d_onceki / qv_onceki * 100 if qv_onceki > 0 else 0.0
    normal = [abs(delta(x)) for x in k[-2 - DELTA_PENCERE:-2]]
    ort = sum(normal) / len(normal) if normal else 0.0
    kat = d_onceki / ort if ort > 0 else 0.0          # işaretli: + alıcı, - satıcı

    for yon, baslik, yuzde, geri_metin in sinyaller:
        anahtar = f"{s}|{yon}|{mum_zaman}"
        if anahtar in gonderildi:
            continue
        if DELTA_FILTRE:
            gecti = kat >= DELTA_KAT if yon == "AL" else kat <= -DELTA_KAT
            if not gecti:
                delta_elenen += 1
                continue                    # takılan sinyal gonderildi sayilmaz: sonraki taramada tekrar denenir
        gonderildi.add(anahtar)
        await telegram(oturum,
            f"{baslik} {s}\n"
            f"4H mum (açık): {yuzde}\n"
            f"Fiyat: {fiyat} | {geri_metin}\n"
            f"Önceki 4H mum deltası: {d_onceki/1e3:+.0f}K (hacmin %{oran:+.0f}'i) = normalin {kat:+.1f} katı\n"
            f"Mum kapanışına: {kalan_dk:.0f} dk\n"
            f"24s hacim: {float(t['quoteVolume'])/1e6:.1f}M | 24s değişim: %{t['priceChangePercent']}")


async def tara(oturum):
    global delta_elenen
    delta_elenen = 0
    tickerlar = [t for t in await get(oturum, "/fapi/v1/ticker/24hr")
                 if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
                 and float(t["quoteVolume"]) >= MIN_HACIM]
    print(f"{len(tickerlar)} coin taranıyor")
    sem = asyncio.Semaphore(ESZAMANLI)
    await asyncio.gather(*(kontrol(oturum, sem, t) for t in tickerlar))
    if DELTA_FILTRE:
        print(f"Delta filtresine takılan sinyal: {delta_elenen}")


async def main():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as oturum:
        while True:
            try:
                await tara(oturum)
            except Exception as e:
                print("hata:", e)
            await asyncio.sleep(TARAMA_ARALIK)


if __name__ == "__main__":
    asyncio.run(main())
