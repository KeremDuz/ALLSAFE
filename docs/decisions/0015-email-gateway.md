# ADR 0015: E-posta güvenlik geçidinin ilk laboratuvar uygulaması

- Durum: Kabul edildi (laboratuvar); 6 Aralık 2026'da Docker laboratuvarında uçtan uca denendi
- Tarih: 6 Aralık 2026

## Bağlam

[E-posta güvenlik geçidi planı](../email-gateway-plan.md), kurum postasının teslimden önce taranmasını, şüpheli postanın alıcı bazında karantinaya alınmasını ve yöneticinin gerekçeli onayıyla teslimini öngörüyordu. Plan, kendi SMTP sunucumuzu yazmayı değil, olgun bileşenleri birleştirmeyi önerdi.

## Karar

- **SMTP kabulü ve kuyruk:** Postfix bu işi üstlenir. Her posta, `content_filter` ile ALLSAFE tarama servisine (`allsafe_api.email_security.worker`, aiosmtpd) iletilir. Taranan veya onaylanan posta, Postfix'in filtresiz ve yalnız tarama servisine açık 10026 portundan Mailpit'e teslim edilir.
- **Kabul kuralı:** Tarama servisi postayı içerik özetiyle diske fsync ile yazmadan ve veritabanına kaydetmeden 250 vermez. Hata olursa 451 döner ve posta Postfix kuyruğunda kalır. Postfix tarama servisine sabit adresle bağlanır ve laboratuvarda `soft_bounce` açıktır; servis kapalıyken posta kaybolmaz, kuyrukta bekler.
- **Karar politikası (`email-policy-v1`):** Rspamd (spam ve SPF/DKIM/DMARC), ClamAV (INSTREAM ile bütün ileti), PhishCatch (linkler) ve statik ek kuralları bulgu üretir. Öncelik sırası zararlı > eksik inceleme > şüpheli > temiz. Yalnız temiz posta otomatik teslim edilir. Motorlardan biri çalışmazsa sonuç eksik incelemedir, temiz değildir.
- **Durumlar:** Teslim durumu her alıcı için ayrı tutulur. Gönderim sırasında kesilen teslim `delivery_uncertain` olarak işaretlenir ve kendiliğinden yeniden gönderilmez; tekrar teslim yerine teslimin belirsiz kalması seçildi.
- **Teslim onayı:** Panelde onay; insan oturumu, CSRF koruması, `email:release` yetkisi, en az 10 karakterlik gerekçe ve incelenen içerikle aynı SHA-256 özeti ister. Onay atomik bir koşullu güncellemedir ve işlem geçmişine yazılır.
- **Veri ayrımı:** Veritabanında yalnız metaveri ve bulgular tutulur. Ham ileti içerik adresli depoda kalır; panel gövdeyi veya ekleri açmaz.

## Sonuçlar

- PhishCatch'in URL/HTML modelleri postadaki linkler için yeniden kullanılır. Ekler için ayrı bir zararlı yazılım modeli eklenmedi.
- Yeni bağımlılık `aiosmtpd` eklendi. Rspamd, ClamAV, Postfix ve Mailpit yalnız `compose.email-lab.yaml` laboratuvar ortamında çalışır. Proje sunucusuna dağıtılmadı; gerçek DNS/MX veya sağlayıcı değişikliği yapılmadı.
- Dinamik dosya analizi (korumalı ortamda çalıştırma), saklama süresi ve sağlayıcı connector'ları ayrı kararlardır.
