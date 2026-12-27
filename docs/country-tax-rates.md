# Ülkelerin satış vergisi oranları

Bu belge bir araştırma kaydıdır. Ürün bu oranlarla vergi almaz.

Kontrol günü 27 Aralık 2026 Pazar. Bütün satırlar hukuk ve vergi incelemesi bekliyor (`pending_legal_review`).

## Bu oranlar neden tabloda değil

- Ürün vergiyi `sales_tax_rates.json` dosyasındaki Kanada ve Avustralya satırlarıyla hesaplar.
- O dosya her satırda oran ve tarih ister. Boş satır bütün ülkelerde vergi hesabını durdurur.
- Fransa, Almanya ve Birleşik Krallık için ayrı bir KDV kuralı vardır. İkinci satır iki kez vergi alabilir.
- Bir ülke satışa açılırken vergi danışmanı önce o ülkenin satırını onaylar.

## Oranlar

| Ülke | Vergi | Oran | Başlangıç | Not | Kaynak |
| --- | --- | --- | --- | --- | --- |
| ABD (`US`) | Birden çok vergi | Boş | Yazılmadı | Tek oran yoktur. Oran eyalete göre değişir. | [Resmî kaynak](<https://www.irs.gov/taxtopics/tc503>) |
| Almanya (`DE`) | MwSt/USt | Yüzde 19 | 1 Ocak 2021 |  | [Resmî kaynak](<https://www.bundesregierung.de/breg-de/suche/mehrwertsteuer-1764364>) |
| Arjantin (`AR`) | IVA | Yüzde 21 | 18 Ocak 2003 |  | [Resmî kaynak](<https://servicios.infoleg.gob.ar/infolegInternet/anexos/40000-44999/42701/texact.htm>) |
| Birleşik Krallık (`GB`) | VAT | Yüzde 20 | 4 Ocak 2011 |  | [Resmî kaynak](<https://www.legislation.gov.uk/ukpga/2010/31/section/3/notes>) |
| Brezilya (`BR`) | Birden çok vergi | Boş | Yazılmadı | Tek oran yoktur. Vergi sistemi 2026 yılında değişiyor. | [Resmî kaynak](<https://www.gov.br/planalto/pt-br/acompanhe-o-planalto/noticias/2026/04/publicado-decreto-que-regulamenta-a-contribuicao-social-sobre-bens-e-servicos>) |
| Endonezya (`ID`) | PPN (VAT) | Yüzde 11 | 1 Ocak 2025 | Yasal oran yüzde 12. Bu oran fiyatın 12’de 11’ine uygulanır. Başlangıç tarihi ikincil kaynaktandır. | [Resmî kaynak](<https://peraturan.bpk.go.id/Download/411661/2024pmkeuangan024.pdf?embed=True>) |
| Fransa (`FR`) | TVA | Yüzde 20 | 1 Ocak 2014 | Denizaşırı bölgelerde oran farklıdır. | [Resmî kaynak](<https://bofip.impots.gouv.fr/bofip/9226-PGP.html/identifiant=BOI-TVA-LIQ-50-20140721>) |
| Güney Afrika (`ZA`) | VAT | Yüzde 15 | 1 Nisan 2018 |  | [Resmî kaynak](<https://www.sars.gov.za/wp-content/uploads/Ops/Guides/Legal-Pub-Guide-VAT404-VAT-404-Guide-for-Vendors.pdf>) |
| Güney Kore (`KR`) | VAT | Yüzde 10 | 1 Temmuz 1977 |  | [Resmî kaynak](<https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?mi=2275&cntntsId=7696>) |
| Güney Kıbrıs (`CY`) | VAT | Yüzde 19 | 13 Ocak 2014 | Yalnız hükümetin denetimindeki bölgede geçerlidir. | [Resmî kaynak](<https://europa.eu/youreurope/business/finance-and-tax/vat/vat-rules-rates/index_en.htm>) |
| Hindistan (`IN`) | GST/IGST | Yüzde 18 | 1 Temmuz 2017 | Açılan resmî oran metinleri 2017 ile 2019 arasındandır. 2025 açıklaması yüzde 18 oranını korur. | [Resmî kaynak](<https://gstcouncil.gov.in/sites/default/files/2024-02/11-rate_notification-cgst-01.04.2019.pdf>) |
| Japonya (`JP`) | Consumption tax | Yüzde 10 | 1 Ekim 2019 | Bazı mallarda oran yüzde 8. | [Resmî kaynak](<https://www.nta.go.jp/taxes/shiraberu/taxanswer/shohi/6303.htm>) |
| Kuzey Kıbrıs (`QN`) | KDV | Yüzde 16 | 1 Ocak 2025 | Listede olmayan hizmetlerin genel oranıdır. Yazılım için ayrı satır bulunamadı. Kaynak yerel yönetimdir. | [Resmî kaynak](<https://mevzuat.gov.ct.tr/Portals/48/2025%20Yl%20Katma%20Deger%20Vergisi%20Oranlar%20Tuzugu%2029_04_2026.pdf>) |
| Meksika (`MX`) | IVA | Yüzde 16 | 1 Ocak 2010 | Sınır bölgelerinde etkin oran yüzde 8 olabilir. Bu kural 31 Aralık 2026 Perşembe günü biter. | [Resmî kaynak](<https://wwwmat.sat.gob.mx/cs/Satellite?blobcol=urldata&blobkey=id&blobtable=MungoBlobs&blobwhere=1461172451746&ssbinary=true>) |
| Rusya (`RU`) | NDS (VAT) | Yüzde 22 | 1 Ocak 2026 |  | [Resmî kaynak](<https://www.nalog.gov.ru/rn26/news/smi/16596761/>) |
| Suudi Arabistan (`SA`) | VAT | Yüzde 15 | 1 Temmuz 2020 |  | [Resmî kaynak](<https://zatca.gov.sa/en/RulesRegulations/VAT/Pages/About-Vat.aspx>) |
| Türkiye (`TR`) | KDV | Yüzde 20 | 10 Temmuz 2023 | Ürün Türkiye vergisini ayrı bir ayarla hesaplar. | [Resmî kaynak](<https://cdn.gib.gov.tr/api/gibportal-file/file/getFileResources?objectKey=arsiv%2Ffileadmin%2Fmevzuatek%2Fmevzuatbilginotu%2F7346_abn.pdf>) |
| Çin (`CN`) | VAT | Yüzde 6 | 1 Ocak 2026 | Hizmet oranıdır. Mal oranı yüzde 13. SaaS ürününü hizmet saymak bizim yorumumuzdur. Tarih, bugünkü kanunun başlangıcıdır. | [Resmî kaynak](<https://fgk.chinatax.gov.cn/zcfgk/c100009/c5237365/content.html>) |
| İtalya (`IT`) | IVA | Yüzde 22 | 1 Ekim 2013 |  | [Resmî kaynak](<https://www.agenziaentrate.gov.it/portale/web/guest/iva-regole-generali-aliquote-esenzioni-pagamento/norme-generali-e-aliquote>) |

Kanada ve Avustralya oranları zaten `sales_tax_rates.json` dosyasındadır.
