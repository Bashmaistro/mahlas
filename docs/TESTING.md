# mahlas'ı denemek: test eden kişiler için

Teşekkürler. mahlas **alfa** aşamasında: geliştiren makinelerde ve sahte projelerde çalışıyor, ama
başka insanların bilgisayarında ve gerçek projelerde henüz denenmedi. Senden istediğimiz tam olarak bu.

**mahlas ne yapar?** Claude Code ile çalışırken, kodun ve mesajların makineden çıkmadan önce şirket,
müşteri, ürün ve kişi adlarını takma adlarla, şifreleri ve kişisel verileri de sahte değerlerle
değiştirir. Claude'un cevabı geri çevrilir, dosyaların gerçek adlarla düzenlenir.

**Önce bunu oku:** mahlas bir uyum (compliance) belgesi değildir. Algoritmaları, kod yapısını,
sayıları, görselleri gizlemez. Neyi koruyup neyi korumadığı: [THREAT_MODEL.md](THREAT_MODEL.md).
**Gerçekten gizli bir kodda kullanmadan önce** aşağıdaki "Ne gitti, bak" adımıyla kendin kontrol et.

---

## 1. Gerekenler

- macOS, Windows ya da Linux
- [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python paket aracı)
- [Claude Code](https://claude.com/claude-code), giriş yapılmış (`claude` komutu çalışıyor olmalı)
- Sadece pencere ile "mahlas" kipi için: [Ollama](https://ollama.com) ve bir yerel model
  (pencere kurulumda yardım eder; birkaç GB disk ister)

Kurulum yok: aşağıdaki komutlar mahlas'ı GitHub'dan çekip çalıştırır.

## 2. Önce kendi kendini test etsin (1 dakika)

```bash
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas doctor --canary
```

Rastgele sahte isimler, şifreler ve kişisel veriler üretip gerçek proxy'den geçirir, hiçbirinin
dışarı çıkmadığını kontrol eder. Ağa çıkmaz. Hepsi `PASS` olmalı. `FAIL` varsa çıktıyı bize gönder
(içinde gerçek veri yok).

## 3. Sahte bir projede dene (10 dakika)

Repo içinde kurgusal bir proje var (`Globex` adlı uydurma bir banka). Önce onunla dene:

```bash
git clone https://github.com/Bashmaistro/mahlas && cd mahlas
cp -r tests/fixtures/repos/globex-loans ~/globex-loans-deneme && cd ~/globex-loans-deneme
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas claude
```

Açılan Claude Code'da gerçek bir iş iste, örneğin:

- "GlobexLoanInterestCalculator'a yıllık faiz hesaplayan bir metod ekle"
- "README'yi oku ve projeyi özetle"
- "KASIRGA_FLAG'in adını değiştir"

Sonra çık ve ne gittiğine bak:

```bash
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas inspect last --diff
```

`local:` satırları senin bilgisayarındaki hal, `sent:` satırları dışarı giden hal. `sent:` tarafında
`Globex`, `Kasırga`, `Işıl`, bir şifre ya da e-posta **görmemelisin**.

## 4. Kendi projende dene (asıl test)

Gizli olmayan ya da riskini bildiğin kendi bir projenle başla.

```bash
cd senin-projen
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas init     # .mahlas/terms.yaml oluşturur
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas scan     # projenin kendi adlarını bulur
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas review   # emin olmadığı kelimeleri sorar
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas claude   # Claude Code mahlas üzerinden
```

- `.mahlas/terms.yaml` dosyasına şirketinin, müşterinin, ürünlerinin adlarını ekleyebilirsin.
- Bir işi yaptırdıktan sonra mutlaka `mahlas inspect last --diff` ile neyin gittiğine bak.
- Uzun bir alias yazmamak için: `alias mahlas="uvx --from git+https://github.com/Bashmaistro/mahlas mahlas"`

### Pencere (isteğe bağlı)

```bash
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas ui senin-projen
```

Claude Code'a benzeyen bir pencere açılır. "mahlas" kipi için yerel model gerekir (Modeller
bölümü Ollama'yı bulur ya da indirme sayfasını açar). "Düz Claude" ve "Proxy" kipleri karşılaştırma
içindir. macOS'ta uygulama olarak kurmak istersen README'deki "macOS: a normal app" bölümüne bak.

## 5. Neye bakıyoruz?

Her biri bizim için değerli:

1. **Sızıntı:** `inspect`'in `sent:` tarafında gizlenmesi gereken gerçek bir ad, şifre ya da kişisel
   veri gördün mü? **En önemlisi bu.** Herkese açık bildirme; aşağıdaki gizli yolu kullan.
2. **Fazla gizleme:** Sıradan kelimeler (değişken adları, Türkçe ya da İngilizce kelimeler) gereksiz
   yere takma ada dönüyor ve Claude'u şaşırtıyor mu?
3. **Kalite:** Claude takma adlarla işi düzgün yaptı mı? Aynı işi mahlas'sız yaptığında fark var mı?
4. **Bozulan şeyler:** Düzenleme dosyaya uygulanmadı mı, hata mesajı mı aldın, bir şey çöktü mü?
   Özellikle `--resume` / `--continue` ile devam eden sohbetlerde "bound to a different conversation"
   hatası görürsen bildir.
5. **Kurulum:** Hangi adımda takıldın? Senin işletim sisteminde neler farklıydı?

## 6. Nasıl bildirirsin?

**Gerçek kodunu, gerçek isimleri, şifreleri asla yapıştırma** (bildirim formlarında da, ekran
görüntülerinde de). Bize sorunu gösteren en küçük, uydurma örnek yeter: "`AcmeBankClient` gibi bir
ad dışarı aynen gitti" gibi.

- **Sızıntı veya güvenlik sorunu:** GitHub'da repo → **Security** → **Report a vulnerability**
  (gizli kalır). Ayrıntı: [SECURITY.md](../SECURITY.md).
- **Diğer her şey:** GitHub'da **Issues → New issue** ve uygun formu seç.

Faydalı bilgiler (gerçek veri içermez):

```bash
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas --version
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas doctor
claude --version
```

## mahlas'ı bırakmak

Hiçbir şey sistemine kurulmaz. Projendeki `.mahlas/` klasörünü silmen yeterli (`terms.yaml`'ı
saklamak istersen onu tut). Pencerenin ayarları: macOS `~/Library/Application Support/mahlas`,
Windows `%APPDATA%\mahlas`, Linux `~/.config/mahlas`.
