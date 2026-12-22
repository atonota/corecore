# HRMS TR sürüm notları

Bu dosya HRMS TR uygulamasının sürüm notlarını tutar.
Sürüm numarası `apps/hrms_tr/hrms_tr/__init__.py` dosyasındadır.
Yeni sürüm bu dosyanın başına yazılır.
Yayın adımları [yayın belgesindedir](docs/release-steps.md).

## 0.0.1

Bu sürüm henüz hiçbir sunucuya kurulmadı.

### Eklenenler

- Çeviri dosyası `hrms_tr/locale/tr.po` eklendi. Eski `hrms_tr/translations/tr.csv` dosyası yerinde durur.
- Aktarım süzgeçleri `hrms_tr/hooks.py` dosyasına yazıldı. Süzgeç, kiracının kendi kayıtlarını aktarıma almaz.
- Masaüstü menüsü kaydı eklendi. Kayıt `hrms_tr/hrms_tr/sidebar/hrms_tr/hrms_tr.json` dosyasındadır.
- “HRT Leave Decision” bildirimi eklendi. Bildirim, izin kararını talep sahibine iletir.
- Bildirim metinlerinin Türkçesi eklendi.
- Yayın adımları belgesi ve deneme sunucusu devir notu eklendi.

### Değişenler

- Erişim kuralı dosyasının adı `03_plt_access_rule.json` oldu. Eski ad `03_access_rule.json` idi. Kayıtlar değişmedi.
