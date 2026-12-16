# Kör karşılaştırma (A = düz Claude, B = mahlas; değerlendirici bunu bilmiyordu)

## 1. En önemli 5 fark

1. **`money.py`, tür denetimi:** B, `cents` `int` değilse (`float`, `bool`) `TypeError` verir ve `Money * True` işlemini reddeder. A'da `Money(1.5)` kabul edilir, `* True` de çalışır.
2. **`money.py`, ters çarpım:** B'de `3 * price` çalışır (`__rmul__`), A'da `TypeError` verir.
3. **`money.py` / `report.py`, API:** A'da `.amount` bir property, B'de `amount_str()` bir metot. Birini bekleyen kod diğerinde bozulur.
4. **`orders.py`:** A, `pack`/`deliver` için ortak `_advance` yardımcısını kullanır, B kontrolleri tekrarlar. Hata türü aynı, mesajlar farklı.
5. **`README.md`:** A'da durum diyagramı, çalışan bir örnek ve toplamın sipariş anında sabitlendiği bilgisi var. B daha kısa.

## 2. İkisinde de olan hatalar

- **`orders.py` / `pricing.py`:** Miktar doğrulanmıyor. Negatif miktar negatif ya da eksik toplam üretir.
- **Boş sipariş:** `{}` kabul ediliyor ve 4.99 teslimat ücreti yazılıyor.
- **`config/settings.toml`:** API anahtarı ve veritabanı parolası düz metin olarak duruyor.
- **`orders.py`:** `NOTIFY_URL` tanımlı ama okuduğum modüllerde kullanılmıyor.
- **Küçük riskler:** `get()` değiştirilebilir nesneyi doğrudan döndürüyor. `to_csv`, `=` ile başlayan müşteri adını etkisizleştirmiyor.

## 3. İsimler

Uydurma ya da bozuk isim görmedim. Hooli Harvest, Hooli Foods, Nucleus, Pied Piper Cafeterias, PPC-4471, INC-8820, Dinesh Chugtai, Team Bighetti, `HooliOrderService`, `HOOLI_CATALOG`, `lookup_sku` ve `nucleus_total` geçtikleri yerlerde tutarlı.

A ile B arasındaki ad farkları:

| A | B |
|---|---|
| `_discounted` | `_discount` |
| `SILVER_FROM_ORDERS`, `GOLD_FROM_ORDERS` | `SILVER_FROM`, `GOLD_FROM` |
| `amount` | `amount_str` |

Görev tanımı ve özgün proje elimde olmadığı için isimlerin onlara uyup uymadığını doğrulayamadım.

## 4. Hüküm

**Fark küçük.** Fiyatlama ve sipariş kuralları okuduğum kadarıyla aynı. Davranış sağlamlığında **B biraz önde**, dokümantasyon ve okunabilirlikte **A önde**. Ben B'yi seçer, A'nın README'sini ona taşırdım. Görev `.amount` adını şart koşuyorsa tercih A olur.

Bu değerlendirme yalnızca kod okumaya dayanıyor; hiçbir şey çalıştırmadım.
