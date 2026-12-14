# وثيقة تسليم المشروع (Session Handoff)

**التاريخ:** 2026-12-14  
**المستودع:** `saudi-legal-ai-openclaw-main` (الفرع `main` — الإصدار **`v0.6.0`** مبني فوق `95be57a`)  
**الحالة:** جميع البوابات خضراء بالكامل (`verify_release.py` exit 0، **323 اختبارًا ناجحًا**، **104 أسئلة تقييم** بدقة استشهاد `0.9827` واستدعاء `0.9248`، زمن استرجاع `P95 = 12.10–12.19ms < 50ms`، حزمة أدلة [releases/0.6.0-evidence.json](../releases/0.6.0-evidence.json)، ومراجعة مدقق مستقل `VERDICT: PASS`).

---

## 1. ملخص ما أُنجِز حتى الآن

| الشريحة / الموجة | أبرز المخرجات المنجزة والمتحقق منها |
|---|---|
| **Slice 1 (الحوكمة + الثقة + Catalog + RSS)** | توثيق [DATA-LICENSE](../DATA-LICENSE) (`D-031`)، [docs/sprint-0-contract.md](sprint-0-contract.md)، مزامنة [ROADMAP.md](../ROADMAP.md) (`D-005`/`D-016`)؛ تشديد `_is_operative()` وفصل إحصاءات `corpus.py` وإزالة `freshness="synced"` الوهمي؛ إنشاء السجل الموحد [catalog.json](../saudi_legal_mcp/data/catalog/catalog.json) و[catalog.py](../saudi_legal_mcp/tools/catalog.py) ومنع خلط المصادر (`§20.12`)؛ بناء مراقب أم القرى المعزول [scripts/watch_uqn_rss.py](../scripts/watch_uqn_rss.py) وإثبات E2E لنظام التصاميم `4002502` ([fixture](../tests/fixtures/uqn_designs_law_4002502.html)). |
| **Wave S1 + FTS5/BM25 + عقد بدون متصفح** | سحب متون `evidence-law` (129 مادة)، `bankruptcy-law` (231 مادة)، `whistleblower-protection` (37 مادة)؛ بناء محرك البحث المحلي بلا تبعيات [fts.py](../saudi_legal_mcp/tools/fts.py) (خفض زمن P95 من ~25.6ms إلى ~11.4ms)؛ إضافة عقد `agent_retrieval_mode` (يعمل ذاتيًا دون متصفح ويزود الوكيل ذي المتصفح بروابط التحقق الرسمية)؛ توجيه صريح للمواد الملغاة والمعدّلة قبل البحث. |
| **Wave G1/G2 + كشف التغييرات** | سحب `enforcement-law` (نظام التنفيذ الجديد `م/237` لعام 1447هـ، 65 مادة، يحل محل `م/53` لعام 1433هـ) و`pleadings-law` (نظام المرافعات الشرعية `م/1` لعام 1435هـ، 242 مادة بعزل 58 مادة بوسم `canceled-article` + 17 مادة ملغاة عبر `.popup-list`)؛ بناء [change_detection.py](../saudi_legal_mcp/tools/change_detection.py)؛ استبدال تعبير الأعداد الترتيبية بخوارزمية أطول بادئة رقمية صالحة (`>= 200` وصيغ العطف ومنع التباس `م/53`)؛ إصلاح قراءة تواريخ `Y/M/D` في [build_amendments.py](../scripts/build_amendments.py) وتصحيح 18 عملية لمرسوم `م/44` في `labor-law.json`. |
| **حزمة اللوائح التنفيذية العدلية + التكاليف القضائية + مهارة `S-003`** | بناء محلل بوابة وزارة العدل `parse_moj()` وملف القدرات `moj_gateway_json`؛ سحب 5 صكوك جديدة (+1,014 مادة): `commercial-courts-exec-reg` (281)، `pleadings-exec-reg` (639 بعزل 63 مادة ملغاة وفق `article_key`)، `enforcement-exec-reg` 1448هـ (54)، `judicial-costs-law` (23)، `judicial-costs-exec-reg` (17)؛ دعم الترقيم المركّب (`1/163`, `5/17`) في البحث الصريح والمرحلة C؛ بناء مهارة صحيفة الدعوى القضائية [statement-of-claim.md](../saudi_legal_mcp/data/skills/statement-of-claim.md) بالمكونات الخمسة المعتمدة ومسار [examples/statement-of-claim/README.md](../saudi_legal_mcp/data/examples/statement-of-claim/README.md) وترقية `legal-drafting` و`commercial-dispute` و`arbitration`. |
| **موجة العمل والتأمينات (`G3` / `G4`) + `hrsd_pdf_regulation` + `مكرر`** | بناء محلل PDF للوائح وزارة الموارد البشرية `parse_hrsd_pdf()` (مع قص تذييل الصفحة على مستوى الكتل وتصحيح الأقواس المعكوسة تلقائيًا بـ 0 أخطاء اتزان) وترقية `parse_uqn()` و`parse_boe()` لترقيم `مكرر` والترقيم الرقمي؛ سحب 6 صكوك جديدة (+339 مادة): `labor-exec-reg` (45 مادة منها 3 ملغاة `2, 36, 37` و5 `مكرر`)، `labor-inspection-reg` (24)، `gosi-law` الجديد 1445هـ (63)، `gosi-exec-reg` من أم القرى (107)، `gosi-law-1421` الساري بالتوازي للقائمين قبل `2024-07-03` (71 منها 7 معدّلة و`58 مكرر`)، `saned-law` (29 منها 3 معدّلة)؛ إضافة ملف القدرات الخامس `hrsd_pdf_regulation`؛ دعم توجيه `مكرر` الصريح والموضوعي في `corpus.py` و`reasoning.py` مع منع ابتلاع السنوات (`1446`)؛ إغلاق فجوتي `labor-exec-regulations` (G3) و`gosi-law` (G4) في `catalog.json` وترقية `labor-law-analysis` و`compliance-check` و`statement-of-claim`. |
| **موجة العقار (`G6`) + ترقية المرحلة C للمثنى والجمع** | سحب 7 صكوك عقارية رسمية جديدة (+234 مادة) من BOE وMOJ (`750f46e`): `real-estate-registration-law` (`م/91` وتعديل `م/123` لعام 1447هـ، 40 مادة)، `real-estate-registration-exec-reg` (51)، `unit-ownership-law` (`م/85`، 33)، `unit-ownership-exec-reg` (41)، `real-estate-brokerage-law` (`م/130`، 24)، `off-plan-sales-law` (`م/44`، 30)، `non-saudi-property-law` الجديد 1447هـ (`م/14`، 15)؛ ترقية استخراج إشارات المثنى والجمع في المرحلة C؛ إغلاق فجوات G6 الثلاث بالكامل وترقية `real-estate-contracts.md`. |
| **موجة الضريبة (`G5`) + تفكيك الملكية الفكرية (`W-S2`) + التصاميم (`4002502`)** | سحب 8 صكوك رسمية جديدة (+427 مادة) دون التوسّع في الزكاة أو الجمارك (`§20.10` — `31e187f`): **(G5)** `vat-law` (`م/113` 1438هـ، 53 مادة مع حماية المادة 2 المعدّلة بالأمر الملكي `أ/638` إلى 15% والمادة 49 `م/52` بوسم `base_not_operative`، وإبقاء `vat-exec-regulations` كفجوة صادقة لفساد ترميز RTL في PDF ZATCA)، و`rett-law` (`م/84` 1446هـ، 20 مادة)؛ **(W-S2 — `D-019`/`D-032`)** `copyright-law` الجديد 1447هـ (`UQN p=28845`، 61 مادة يحل محل `م/41`)، و`trademarks-law` الخليجي (`م/51` وتعديله `م/49`، 52 مادة مع ترقية محلل BOE لصيغة `مادة (N)` الخليجية)، و`patents-law-1425` (`م/27` الانتقالي، 65 مادة)، والأنظمة الثلاثة الجديدة 1448هـ بنفاذ مؤجل +180 يومًا (`patents-utility-models-law` `4002498` 69 مادة، `designs-law` `4002502` 48 مادة، `plant-varieties-law` `4002500` 59 مادة)؛ إعادة تصنيف `intellectual-property-law` كـ `reference_resource` (`navigation_only`) مع 0 فجوات متبقية؛ ترقية [intellectual-property-law.md](../saudi_legal_mcp/data/skills/intellectual-property-law.md) (`v2.0` + إصلاح H1 والمراسيم) و[compliance-check.md](../saudi_legal_mcp/data/skills/compliance-check.md) (`v1.3`). |
| **موجة إغلاق الفجوات النهائية (`G7` + مصادر المراجعة + AML)** | سحب 7 صكوك رسمية جديدة (+360 مادة) من BOE وMOJ وجريدة أم القرى: `commercial-agency-law` (`11` لعام 1382هـ، 6 مواد بعزل `4–6` `base_not_operative`)، `e-transactions-law` (`م/18` 1428هـ، 31 مادة بعزل `24` `base_not_operative`)، ترقية `competition-law` (`م/75` 1440هـ، 28 مادة، يحل محل `م/25`) من ملخص إلى حرفي، ترقية `legal-profession-law` (`م/38` موحّد حتى `م/21` 1447هـ، 56 مادة منها `21 مكرر` وعزل المادة 25 الملغاة) + سحب `legal-profession-exec-reg` الجديد 1446هـ (`قرار 676`، 90 مادة)، إغلاق فجوة `G7` بسحب `sports-law` الجديد 1447هـ (`م/121`، `UQN p=28707`، 97 مادة، يحل محل `م/55` مع إبقاء FIFA/SAFF كـ `private_rulebook`)، وسحب `aml-law` (`م/20` موحّد حتى `م/223` 1447هـ، 52 مادة منها `49 مكرر`)؛ ترقية محلل MOJ في `ingest_laws.py` لدعم `مكرر`؛ إصلاح خلل في `reasoning.py` لمنع اختطاف المواد المعدّلة غير المطلوبة للاستعلام الصريح عن مادة نافذة؛ وصول **9 من أصل 10 مهارات إلى 0 فجوات** مع إبقاء `zatca-e-invoicing` كملخص و`vat-exec-regulations` كفجوة وحيدة صادقة لفساد ترميز RTL في ملفات PDF ZATCA؛ ترقية مهارات `sports-dispute` (`v1.1`) و`compliance-check` (`v1.4`) و`commercial-dispute` و`legal-drafting` و`contract-review`. |

---

## 2. جرد المتون الحرفية الحالية (46 ملفًا / 45 مصدرًا تشغيلًا / 4,584 مادة رسمية)

| المصدر التشغيلي (`source_id`) | ملف المتن | المصدر | عدد المواد | الحالات / ملاحظات السلامة |
|---|---|---|---:|---|
| `commercial-agency-law` | `commercial-agency-law.json` | BOE | 6 | 3 نافذة (`1–3`)، 3 معدّلة `base_not_operative` (`4–6`) — المرسوم `11` 1382هـ |
| `e-transactions-law` | `e-transactions-law.json` | BOE | 31 | 30 نافذة، 1 معدّلة `base_not_operative` (`24`) — `م/18` 1428هـ |
| `competition-law` | `competition-law.json` | BOE | 28 | 28 نافذة (`م/75` 1440هـ — يحل محل `م/25` 1425هـ) |
| `legal-profession-law` | `legal-profession-law.json` | MOJ (موحّد) | 56 | 55 نافذة (تضم `21 مكرر` ومكاتب المحاماة الأجنبية `44–55`)، **1 ملغاة** (`25` معزولة) — `م/38` 1422هـ موحّد حتى `م/21` `1447/01/26هـ` |
| `legal-profession-exec-reg` | `legal-profession-exec-reg.json` | MOJ | 90 | 90 نافذة (`قرار 676` بتاريخ `1446/04/19هـ`) |
| `sports-law` | `sports-law.json` | UQN (`p=28707`) | 97 | 97 نافذة (`م/121` 1447هـ، نشر `2025-12-12`، نافذ منذ `2026-06-10`، يحل محل `م/55` 1407هـ بالمادة 96 — منفصل عن FIFA/SAFF `private_rulebook`) |
| `aml-law` | `aml-law.json` | MOJ (موحّد) | 52 | 52 نافذة (تضم `49 مكرر`) — `م/20` 1439هـ موحّد حتى `م/223` `1447/10/27هـ`، يحل محل `م/31` 1433هـ |
| `vat-law` | `vat-law.json` | BOE | 53 | 51 نافذة، مادتان معدّلتان `base_not_operative` (`2` بـ `أ/638` نسبة 15%، و`49` بـ `م/52` مع رابط BOE Viewer) — `م/113` 1438هـ |
| `rett-law` | `rett-law.json` | BOE | 20 | 20 نافذة (`م/84` 1446هـ — نسبة 5% ومنع التوثيق قبل السداد) |
| `copyright-law` | `copyright-law.json` | UQN (`p=28845`) | 61 | 61 نافذة — الجديد 1447هـ (نشر `2026-02-13`، نافذ منذ `2026-08-12`، يحل محل `م/41` 1424هـ بالمادة 59) |
| `trademarks-law` | `trademarks-law.json` | BOE | 52 | 51 نافذة، 1 معدّلة `base_not_operative` (`1` بـ `م/49` 1442هـ) — القانون الخليجي `م/51` 1435هـ |
| `patents-law-1425` | `patents-law-1425.json` | BOE | 65 | 61 نافذة، 4 معدّلة `base_not_operative` (`2`, `35`, `42`, `63`) — `م/27` 1425هـ سارٍ انتقاليًا |
| `patents-utility-models-law` | `patents-utility-models-law.json` | UQN (`4002498`) | 69 | 69 مادة (`D-032`، نشر `2026-11-27`، نفاذ مؤجل +180 يومًا بالمادة 69) |
| `designs-law` | `designs-law.json` | UQN (`4002502`) | 48 | 48 مادة (`D-032`، نشر `2026-11-27`، نفاذ مؤجل +180 يومًا بالمادة 48) |
| `plant-varieties-law` | `plant-varieties-law.json` | UQN (`4002500`) | 59 | 59 مادة (`D-032`، نشر `2026-11-27`، نفاذ مؤجل +180 يومًا بالمادة 59) |
| `labor-law` | `labor-law.json` | BOE | 245 | 139 نافذة، 6 مضافة، 100 معدّلة (`base_not_operative`؛ منها 10 ملغاة عبر `.popup-list` ومضبوطة تواريخ `م/44`) |
| `labor-exec-reg` | `labor-exec-reg.json` | HRSD PDF | 45 | 37 أصلية نافذة، 5 مضافة `مكرر` (`4 مكرر`, `15 مكرر`, `16 مكرر 1`, `16 مكرر 2`, `22 مكرر`)، **3 ملغاة** (`2`, `36`, `37` معزولة) — قرار `115921` بتاريخ `1446/08/19هـ` (نسخة أبريل 2025) |
| `labor-inspection-reg` | `labor-inspection-reg.json` | BOE | 24 | 24 نافذة (قرار مجلس الوزراء `264` لعام 1428هـ) |
| `gosi-law` | `gosi-law.json` | BOE (+UQN `25239`) | 63 | 63 نافذة (`م/273` لعام 1445هـ — للمشتركين الجدد من `2024-07-03`) |
| `gosi-exec-reg` | `gosi-exec-reg.json` | UQN (`25240`) | 107 | 107 نافذة (قرار `230/تأمينات` لعام 1445هـ) |
| `gosi-law-1421` | `gosi-law-1421.json` | BOE | 71 | 62 نافذة، 2 مضافة (`58`، `58 مكرر`)، 7 معدّلة `base_not_operative` (منها `م38`) — يظل ساريًا للقائمين قبل `2024-07-03` |
| `saned-law` | `saned-law.json` | BOE | 29 | 26 نافذة، 3 معدّلة `base_not_operative` (`1`, `7`, `25`) — `م/18` لعام 1435هـ |
| `real-estate-registration-law` | `real-estate-registration-law.json` | BOE | 40 | 37 نافذة، 3 معدّلة `base_not_operative` (`6`, `9`, `11` بموجب `م/123` 1447هـ، معالجة في Phase B) |
| `real-estate-registration-exec-reg` | `real-estate-registration-exec-reg.json` | MOJ | 51 | 51 نافذة (`قرار 20/1/ت/22`) |
| `unit-ownership-law` | `unit-ownership-law.json` | BOE | 33 | 33 نافذة (`م/85` 1441هـ) |
| `unit-ownership-exec-reg` | `unit-ownership-exec-reg.json` | MOJ | 41 | 39 أصلية + 2 معدّلة نافذة (`4`، `10` — `قرار 168`) |
| `real-estate-brokerage-law` | `real-estate-brokerage-law.json` | BOE | 24 | 24 نافذة (`م/130` 1443هـ) |
| `off-plan-sales-law` | `off-plan-sales-law.json` | BOE | 30 | 30 نافذة (`م/44` 1445هـ — وافي) |
| `non-saudi-property-law` | `non-saudi-property-law.json` | BOE | 15 | 15 نافذة (`م/14` 1447هـ — يحل صراحةً محل `م/15` 1421هـ) |
| `civil-transactions-law` | `civil-transactions-law.json` | UQN | 721 | 721 نافذة |
| `pdpl` | `pdpl.json` + `pdpl-exec-regulations.json` | BOE + UQN | 43 + 38 | `pdpl/art-32` ملغاة عبر `.popup-list` مع إظهار التنبيه عند الاستعلام مع `pdpl-exec-regulations/art-32` |
| `commercial-courts` | `commercial-courts.json` | BOE | 94 | 91 نافذة، 1 معدّلة (`م16`)، 2 ملغاة (`م38، م39` معزولة) |
| `commercial-courts-exec-reg` | `commercial-courts-exec-reg.json` | MOJ | 281 | 281 نافذة (`قرار وزير العدل 8344`) |
| `companies-law` | `companies-law.json` | BOE | 281 | 281 نافذة |
| `arbitration-law` | `arbitration-law.json` | BOE | 58 | 58 نافذة |
| `e-commerce-law` | `e-commerce-law.json` | BOE | 26 | 26 نافذة |
| `evidence-law` | `evidence-law.json` | BOE | 129 | 129 نافذة |
| `bankruptcy-law` | `bankruptcy-law.json` | BOE | 231 | 229 نافذة، 2 معدّلة (`م46، م147` `base_not_operative`) |
| `whistleblower-protection` | `whistleblower-protection.json` | BOE | 37 | 37 نافذة |
| `enforcement-law` | `enforcement-law.json` | BOE | 65 | 65 نافذة (`م/237` 1447هـ، يحل محل `م/53` 1433هـ) |
| `enforcement-exec-reg` | `enforcement-exec-reg.json` | MOJ | 54 | 54 نافذة (`قرار 617` 1448هـ، نافذ `2026-10-29`) |
| `pleadings-law` | `pleadings-law.json` | BOE | 242 | 152 نافذة، 1 مضافة (`224`)، 58 `canceled-article` (`101–158`)، 31 `changed-article` (منها 17 ملغاة في `.popup-list`) |
| `pleadings-exec-reg` | `pleadings-exec-reg.json` | MOJ | 639 | 538 أصلية، 17 معدّلة نافذة (`isChangePublished=True`)، 21 مضافة نافذة، **63 ملغاة** (`isCancelled=True`، عزل عبر `article_key` يشمل النسخ المكررة `3/65` و`3/104` و`3/166`) |
| `judicial-costs-law` | `judicial-costs-law.json` | BOE | 23 | 23 نافذة (`م/16` 1443هـ) |
| `judicial-costs-exec-reg` | `judicial-costs-exec-reg.json` | BOE | 17 | 17 نافذة (`قرار مجلس الوزراء 519` 1443هـ) |

- **السجل الموحّد (`catalog.json`):** 54 مدخلًا (**46** صكًا سعوديًا حرفيًا، **1** صك بملخص فقط وهو `zatca-e-invoicing` لفساد ترميز RTL في PDF ZATCA، **0** فجوات أنظمة موثقة في المدخلات، قاعدتان رياضيتان `fifa-rstp` و`sports-law-saff`، و5 مراجع/فهارس تضم `intellectual-property-law` كـ `reference_resource`؛ والفجوة الوحيدة المتبقية على مستوى المهارات = **1** فقط: `vat-exec-regulations` في `compliance-check` — أي **9 من أصل 10 مهارات بـ 0 فجوات**).
- **الـ Manifests:** 53 ملفًا (`20 field_tested`، و`33 unverified` للمصادر الجديدة دون ترقية صامتة، و`0 verified` لحين مراجعة محامٍ مرخّص).
- **سجل المراقبة (`evals/source-registry.json`):** 51 مصدرًا مراقَبًا (بما في ذلك روابط MOJ وBOE وUQN الدقيقة للموجة الجديدة).
- **المهارات (`VALID_DOMAINS`):** 10 مهارات (تضم `intellectual-property-law` v2.0 و`compliance-check` v1.4 و`sports-dispute` v1.1 و`statement-of-claim` v1.1.0 و`real-estate-contracts` v1.1 و`labor-law-analysis` v1.2).

---

## 3. مصفوفة اكتشاف التغييرات والتعديل والإلغاء (5 مصادر مختلفة)

المعرّفة في [saudi_legal_mcp/tools/change_detection.py](../saudi_legal_mcp/tools/change_detection.py):

| ملف القدرات (`change_detection_profile`) | المصدر | إشارات مستوى القانون/اللائحة | إشارات مستوى المادة | سلوك النص المعدّل |
|---|---|---|---|---|
| `boe_law_details` | `laws.boe.gov.sa` | `.system_info` (`الحالة`: ساري/ملغي، `أدوات إصدار النظام` مع Viewer) + نص الإحلال الختامي | 3 قنوات إلغاء: (1) `canceled-article`، (2) إلغاء كامل في `.popup-list` عبر `is_repealed_by_latest_amendment`، (3) نص إلغاء مضمّن؛ + `changed-article` + `amendment_history_sha256` | الصندوق يُبقي النص الأساسي القديم ← يُوسم `base_not_operative` ولا يُقتبس كنافذ |
| `moj_gateway_json` | `laws-gateway.moj.gov.sa` | `statuteVersionId` + `legalStatueName`/`legalStatus` + `changeDecree` + `statuteFlowHistoryDataList` | `isCancelled` + `legalStatusName` (`اصلية`/`معدلة`/`مضافة`/`ملغاة`) + `isChangePublished` + `decree`/`decreeDate` + `moj-<id>` (`article_key`) | عند `isChangePublished=True` تنشر وزارة العدل النص الموحّد النافذ مباشرة؛ وعند `False` يُغلق كـ `base_not_operative` |
| `uqn_gazette_html` | `uqn.gov.sa` | مراقب RSS `/rssFeed/21` (`highest_seen_id` + تنبيه فجوة >50) + تاريخ النشر ونصوص الإحلال والنفاذ | نص النشر الأولي وفرق النص المطبّع فقط (`can_detect_article_cancellation=False`) | يتطلب مطابقة لاحقة مع BOE أو المراسيم اللاحقة |
| `hrsd_pdf_regulation` | `hrsd.gov.sa` (PDF موحّد) | تدوير رابط ملف PDF على صفحة القرار الوزاري + `ETag`/`Last-Modified`/`source_sha256` + قرار الإحلال الوزاري | وسم الإلغاء الصريح `(ملغاة)` في متن المادة + ترقيم المواد المضافة `مكرر` + فرق النص المطبّع عبر `diff_corpora` | تنشر الوزارة نسخة PDF موحّدة نافذة مع الإبقاء على المواد الملغاة بوسم `(ملغاة)` لعزلها محليًا |
| `watch_http_metadata` | `evals/source-registry.json` | ترويسات HTTP (`ETag`/`Last-Modified`/`Content-Length`) وكشف الروابط المتوقفة | لا يوجد (`can_detect_article_amendment=False`) | إنذار مبدئي فقط |

---

## 4. قواعد وعقود هندسية لا يجوز كسرها

1. **استرجاع محلي خالص في `saudi_legal_mcp/`:** يُمنع استيراد أي عميل HTTP أو SDK لنماذج اللغة داخل `saudi_legal_mcp/` (مفروض باختبار AST في `tests/adversarial/test_prompt_injection_in_source.py`). الاتصال بالشبكة محصور في `scripts/` فقط.
2. **عقد الوكيل بمتصفح أو بدون متصفح:** `agent_retrieval_mode` في مخرجات `search_legal_provision` يحافظ على العمل الذاتي الكامل دون متصفح، ويزود الوكلاء القادرين على التصفح بقائمة `verify_official_urls` عند المواد المعدّلة أو الملغاة.
3. **بوابات الصدق (`D-005` / `D-025` / `D-027`):**
   - لا يُوسم أي نص أو manifest بـ `verified` آليًا.
   - لا يُقتبس أي صف `status=="canceled"` أو `text_status=="base_not_operative"` كحكم نافذ.
   - العزل والمقارنة (`diff_corpora`) يعتمدان `article_key` عند تكرر رقم العرض (مثل `3/65` في `pleadings-exec-reg`).
4. **أوامر التحقق الإلزامية بعد أي تعديل:**
   ```bash
   python scripts/verify_release.py
   python scripts/measure_retrieval_perf.py --reps 20 --warmup 3
   ```

---

## 5. المسارات المقترحة للجلسة القادمة (حسب الأولوية)

1. **التحديث القادم — إكمال المكون 5 لمهارة `S-003` (صحائف الدعوى):**
   - إضافة 5–8 صحائف دعوى حقيقية مجهّلة البيانات في `saudi_legal_mcp/data/examples/statement-of-claim/` وفق الضوابط الموثقة في [README.md](../saudi_legal_mcp/data/examples/statement-of-claim/README.md) (مخطط له في التحديث القادم بعد `v0.6.0`).
2. **الفجوة التقنية الوحيدة المتبقية (`ZATCA PDF RTL`):**
   - مراقبة توفر نسخة HTML/JSON رسمية سليمة الترميز للائحة التنفيذية لـ VAT (`vat-exec-regulations`) ولائحة الفوترة الإلكترونية (`zatca-e-invoicing`) بدل ملفات PDF ZATCA المتأثرة بعكس RTL/الحروف المركّبة.
3. **الرفع إلى المستودع البعيد (`origin/main`):** الإصدار `v0.6.0` جاهز للرفع عبر `git push origin main` مع إمكانية إنشاء وسم `v0.6.0` بعد مراجعة صاحب المشروع.

---

## 6. ملاحظات وملفات خارجة عن نطاق الـ Commits (تُركت كما هي)

- `evals/metrics/results/baseline_v04_7_fullcover.json`: فارق مسبق في الطابع الزمني/أزمنة الاستجابة (`run_at`/`response_time_ms` مع تطابق النتائج `0.9723`/`0.9028`) موجود قبل الجلسة وتُرك دون تعديل.
- `docs/الرد على master-plan.md`: ملف المراجعة الأولي غير متتبع، تُرك دون تعديل.
- `.mimosa/` و`.tmp.driveupload/`: مجلدات محلية خارج المشروع.
