"""Fill a local database with sample listings to see the design:  python -m peshqadam.demo data/demo.db"""
import sys

from . import board, db

SAMPLES = [
    ("Chorsu Non", "instagram.com/chorsunon", "Samarqand noni, Toshkent bo'ylab yetkazib beramiz", "dokon", 4_250_000),
    ("Kamalak Kids", "t.me/kamalakkids", "Bolalar kiyimlari, Nukus va Urganch", "dokon", 3_900_000),
    ("Rayhon Osh Markazi", "rayhon.uz", "Har kuni 11:00 dan to'y oshi", "kafe", 2_400_000),
    ("Kod Bozor", "t.me/kodbozor", "Dasturchilar uchun ish va loyihalar kanali", "kanal", 1_750_000),
    ("Atlas Studio", "instagram.com/atlas.studio", "Atlas va adras matosidan zamonaviy liboslar", "dokon", 960_000),
    ("Turkiya Talaba", "t.me/turkiyatalaba", "Turkiyada o'qish va iqomat bo'yicha yordam", "talim", 540_000),
    ("Qahva Uyi Nukus", "instagram.com/qahvauyi", "Berdaq ko'chasidagi kichik qahvaxona", "kafe", 210_000),
    ("Ipak Yo'li Tur", "ipakyolitur.uz", "Xiva, Buxoro, Samarqand: 3 kunlik turlar", "xizmat", 85_000),
    ("Mobi Ustasi", "t.me/mobiustasi", "Telefon ta'miri 1 soatda", "xizmat", 20_000),
]

if __name__ == "__main__":
    conn = db.connect(sys.argv[1] if len(sys.argv) > 1 else "data/demo.db")
    for title, url, tag, cat, amount in SAMPLES[3:] + SAMPLES[:3]:
        o = board.create_new(conn, {"title": title, "url": url, "tagline": tag, "category": cat, "amount": str(amount)})
        board.mark_paid(conn, o["id"], "demo")
    db.bump(conn, "visits", 18_342)
    print("demo listings:", len(SAMPLES))
