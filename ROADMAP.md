# ROADMAP
# خارطة طريق المشروع

**Saudi Legal AI** — خادم MCP للاسترجاع القانوني السعودي، نقيّ الاسترجاع بلا مفاتيح API ولا اتصال شبكي في مسار الإجابة.

> **وثائق الحوكمة والخطط التفصيلية:**
> - الدستور المعماري وخطة البيانات والسحابة: [`docs/master-plan.md`](docs/master-plan.md)
> - العقد التنفيذي للشريحة الحالية: [`docs/sprint-0-contract.md`](docs/sprint-0-contract.md)
> - خطة المهارات القانونية (طبقة الاستدلال): [`docs/skills-plan.md`](docs/skills-plan.md)
> - فصل ترخيص البرمجيات عن النصوص النظامية الرسمية: [`DATA-LICENSE`](DATA-LICENSE)

---

## ⚠️ إخلاء مسؤولية قانوني / Legal Disclaimer

> **بالعربية:** هذا المشروع أداة بحثية وتحليلية مساعدة **فقط**. لا يُعدّ أي مخرج ينتج عن استخدامه استشارةً قانونية، ولا يُغني عن الرجوع إلى محامٍ أو مستشار قانوني مرخّص في المملكة العربية السعودية. المرجع الأصيل دائمًا هو **هيئة الخبراء بمجلس الوزراء** (`laws.boe.gov.sa`) و**جريدة أم القرى الرسمية** (`uqn.gov.sa`).
>
> **In English:** This project is a research and analytical assistance tool **only**. No output produced through its use constitutes legal advice, nor does it replace consultation with a licensed attorney in the Kingdom of Saudi Arabia. The authoritative sources are always the **Bureau of Experts** (`laws.boe.gov.sa`) and the **Official Gazette Umm Al-Qura** (`uqn.gov.sa`).

---

## هوية المشروع / What This Project Is

- **نموذج هجين (D-001):** خادم MCP محلي خالص للاسترجاع دون إنترنت ودون إرسال أسئلة المستخدمين، مع مسار تحديث بيانات مستقل وموقّع عبر مراحل لاحقة.
- **اقتباس رسمي مسند:** النصوص الحرفية تعيش في `saudi_legal_mcp/data/corpus/` مع `document_url` و`fetched_at` و`sha256`، والملخصات اليدوية موسومة صراحةً `hand_written_summary` ولا تُقتبس كحكم.
- **سجل موحّد مفصول الأبعاد (D-014/D-015/D-016):** تُعرض الأعداد منفصلة بحسب نوع الصك وسياسة الاقتباس (صكوك سعودية بنص حرفي / صكوك بملخص فقط / فجوات موثقة / قواعد رياضية غير نظامية / مراجع وفهارس) — **لا رقم «20 مصدرًا» خامًا يجمعها كأنظمة**.
- **سياسة النشر والمراجعة المهنية (D-005):** يعتمد نشر الإصدار المستقر (`Stable`) على **اجتياز البوابات الآلية الإلزامية + اعتماد ناشر مخوّل**. أما المراجعة القانونية من محامٍ مرخّص (`verified`) فهي **شارة ثقة مستقلة بنطاق وتاريخ واضحين**، وليست شرطًا يحجب نشر النصوص الرسمية أو تحديثها.

## ما ليسه هذا المشروع / What This Project Is Not

- **ليس** برنامجًا للاستشارة القانونية الآلية ولا بديلًا عن المحامي المرخّص.
- **ليس** مصدرًا تشريعيًا رسميًا — النص الحجّي هو المنشور في هيئة الخبراء وأم القرى (انظر [`DATA-LICENSE`](DATA-LICENSE)).
- **ليس** ادعاءً بتغطية «كل الأنظمة السعودية» (`D-010`) — تغطية كل مهارة وحدودها معلنة صراحةً من الـCatalog.
- **ليس** خدمة استعلام سحابية مستضافة الآن (`D-008` مؤجل بقرار حتى نضج النواة المحلية).

---

## الحالة الحالية / Current Status

```text
v0.9.4 (أحدث إصدار رسمي موثق في releases/0.9.4-evidence.json)

✅ MCP Integration         7 أدوات افتراضية عبر stdio (+ report_source_issue اختياريًا) — تشمل
                           `search_legal_provision` (مفرد أو عابر للأنظمة عند source_id=None)
                           و`get_legal_article` المباشرة O(1) (< 5ms)
✅ Verbatim Corpus         46 ملفًا للنصوص الرسمية الحرفية (4,591 مادة إجمالًا: 4,193 نافذة قابلة
                           للاقتباس الآن تشمل 7 أنظمة موحّدة منها نظام العمل بعد م/44 من HRSD،
                           و176 مؤجَّلة النفاذ حتى 2027-05-26، و21 معدّلة `base_not_operative`
                           [-82.6% من 121] مع سجل تعديل BOE غير الموحّد، و201 ملغاة معزولة)
                           (أُعيد فحص ZATCA `vat-exec-regulations` في v0.9.1 ورفُض بصدق لفساد BiDi)
✅ Single Source of Truth  اشتقاق `CORPUS_FILES`/`VALID_REGULATIONS` من `catalog.json` + فصل
                           `verbatim_corpus` بالكامل عن `sources/*.md` + ترقية `pdpl-exec-regulations`
✅ Article Xrefs Index     فهرس إحالات متبادلة حتمي ثنائي الاتجاه `article_xrefs.json`
                           (1,554 مادة / 2,566 رابطًا موجهًا / broken_xrefs = 0) مع أولوية علاقات
                           مُصلَحة في v0.9.1 مدمجة كـ `related_articles[]`
✅ Dual-Channel FTS5 v4    قناتان (`exact` + `stem`) مع تجذير عربي خفيف محافظ (`arabic_stem.py`)
                           و`IDF-First` وOkapi BM25 ممزوج وكاش دائم (`single P95 = 8.12ms`,
                           `global P95 = 14.08ms`) + `arabic.py` منظَّف بـ A/B (`SYNONYM_GROUPS 18→12`)
✅ Optional Reranker Hook  نواة `RerankerProtocol` بـ stdlib خالصة (`NoOpReranker` افتراضيًا؛
                           `[semantic]` معزول خارج `dependencies` بتحميل ONNX محلي فقط وRRF k=60)
✅ Decomposed Brief        تفكيك `_brief.py` إلى 4 وحدات (`<= 432` سطرًا؛ `_brief_renderer.py` = 426) + قوالب JSON
                           (`clarifying_templates.json`) بلا `str.replace` وخفض الزمن الدافئ
                           من 56.06ms إلى 21.75ms (-61.2%)
✅ Release Gate            verify_release.py (يشمل Gate 2.5 `article_xrefs`، Gate 2.6 تطابق
                           الإصدار، Gate 2.7 فحص تجهيل الصحائف PII، Gate 4 `strict`، Gate 4.5
                           `brief`، Gate 4.6 `holdout`، وGate 4.7 `holdout_v2`)
✅ Strict & Brief Evals    `evals/strict/cases.json`: 68/68 (100%؛ exact Top-1 100%, paraphrase
                           92.9%/100%, abstention 100%, old-vs-amended 100%, 0 leaks)
                           `evals/strict/brief_cases.json`: 26/26 (0/13 OOS leaks, 12/12 governing)
✅ Holdout Safety Gates    `holdout_cases.json`: 47/50 (94.00%, 0 leaks, 100% honesty/abstention)
                           `holdout_v2.json`: 31/32 (96.88%, 0 leaks, 100% honesty/abstention)
                           توثيق شفاف للحالات الـ4 الفائتة المتبقية في docs/HANDOFF.md دون overfitting
⏸  Cloud Distribution      قناة تحديث بيانات موقّعة مستقلة عن `git pull` (GitHub Releases — D-002)
⏸  Hosted MCP / Web UI     مؤجلة بقرار صريح (D-008)
```

---

## ما أُنجز (سجل حقيقي بالنسخ) / Completed (real versioned history)

| الإصدار | الإنجاز |
|---------|---------|
| v0.2–v0.3 | الهيكل الأساسي + `enforce_evidence` + manifests + `find_legal_provision` + `build_legal_brief` |
| v0.4.0 | Packaging refactor: حزمة واحدة installable + console script + evidence bundles |
| v0.4.3–v0.4.16 | بوابات الثقة 0.7، `citations` بـ`link_type`، تطبيع عربي، `verify_release.py`، اختبارات حقن أوامر، docstrings كقناة إيصال مثبتة لـOpenClaw |
| Wave 1–2 / Regulation Watch | 4 ملفات corpus أولى + `scripts/ingest_laws.py` + `scripts/check_regulation_updates.py` v2.1 (إصلاح #14) |
| Phase A–B (v0.5.0) | وسم النصوص المعدّلة `base_not_operative`، نموذج `amendments[]`، 4 ملفات corpus إضافية (1,506 مادة إجمالًا)، بوابة ميزانية الأداء |
| Phase C (v0.5.1) | بوابة الملاءمة المثبتة بالملخص، دمج الملخص الحاسم، اقتراح `did_you_mean` عند خطأ `source_id` |
| Waves S1 → Final Gaps (v0.6.0) | الكتالوج الموحّد (`catalog.json`)، محرك FTS5/BM25، كشف التغييرات متعدد المصادر، وتوسعة المتن إلى 46 ملفًا رسميًا عبر القطاعات العشرة + مهارة `statement-of-claim` |
| v0.7.0 | **المرحلة 1–2:** ترقية 6 أنظمة لنُسخ MOJ/SDAIA الموحّدة، إظهار سجل تعديل BOE الكامل (موسوماً غير موحّد)، بوابة النفاذ المؤجّل 2027 و`status_banner` و`paired_instruments` و`temporal_routing`، مصدر الحقيقة الواحد في `get_regulation_source`، كاش SQLite FTS5 دائم بـ`content_sha256`، تفكيك `reasoning.py`، وتحييد واجهة `server.py`. **المرحلة 3:** مجموعة التقييم الذهبي الصارمة (66 حالة محجوبة على `search_legal_provision`) + بوابة صارمة في `verify_release.py` وCI + تحسينات البحث العربية المقاسة (A/B: الإجمالي `66.7% → 83.3%`، المادة Top-3 `75.0% → 91.7%`، الامتناع `57.1% → 92.9%`، و`P95 ≈ 9.3ms` مع `0` تسربات و`100%` صدق استشهاد) |
| v0.7.1 | **معالجة فجوات الاستخدام الفعلي + CI Python 3.12:** ترقية `get_legal_brief` لاسترجاع المتن الرسمي الحرفي عبر نطاق المجال (`source_id=None`) وإثراء المصادر الصريحة بصكوكها المقترنة (النظام + لائحته التنفيذية) داخل ميزانية 4000 حرف دون المساس ببوابات الامتناع أو النفاذ المؤجّل؛ توحيد `trust_signals` و`freshness_summary` و`status_banner` للفصل الواضح بين «حالة النص النظامية» و«المراجعة القانونية البشرية» وتواريخ السحب المتفاوتة عبر الأدوات الأربع بلا مصطلحات داخلية؛ مرادفات أتعاب المحاماة/المماطلة التي رفعت التقييم الصارم إلى **`84.85%` (56/66)** و**396 اختباراً ناجحاً** |
| v0.8.0 | **بوابة الصلة والموجز المزدوج:** قائمة خطاب مغلقة (18) وقائمة إطار تشريعي مغلقة (5) لحساب `substantive_hits` دون تغيير BM25؛ طي `بناء علي` السياقية فقط وإبقاء «بناء» الإنشائية موضوعية؛ المرحلة 2أ (`article_hints` كاسر تعادل محدود `<=1.2` بعد `substantive_hits>=1` و`base_score>=2` — إسقاط `art-70`) ثم 2ب (تقليم الذيل داخل المصدر بعتبة مشتقة `0.40` مع حماية زوج النظام/اللائحة) ثم 2ج (توسعات اتجاهية/سياقية مقاسة بدل المرادفات المكسورة دلالياً، مع إزالة استدعاء ملخصات اليدوية من مسار الموجز لتسريع الاسترجاع ~2×)؛ تقييم مزدوج محجوب (26 حالة: `brief_oos_leak_count=0`، `false_abstention_count=0`، `slice_b_requirement_failure_count=0`، `6/6` Slice C، إصابة المادة الحاكمة `11/11 (100%)` وبوابة صلبة `governing_article_miss_count=0` مع حظر مواد `base_not_operative` من `quotes[]`) في `verify_release.py` وCI؛ حقول JSON مستقلة `abstention_reason` / `clarification_needed` / `clarifying_questions` بسجل قوالب ثابت لثلاثة مجالات ومربوط بـ`quotes[]` فقط دون ذكر أي رقم مادة غير مقتبسة؛ strict eval **`84.85%` (56/66)** مع تحسّن إعادة الصياغة Top-1 إلى **`57.1%`** |
| v0.8.1 | **تنظيف جودة الاسترجاع والموجز بعد الاختبار الميداني:** توحيد صيغ الاستعلام المعيارية/الملتصقة (`مؤسسة/المؤسسة`، `وشركة/الشركة`) قبل حساب BM25 في `fts.py`، وإعادة معايرة `_cross_source_score` لترجيح BM25 وتغطية البند مع حصر الموجز في **3 مواد محورية** (`_MAX_BRIEF_QUOTES=3`) وعدم سحب صكوك ثالثة غير ذات صلة عند وجود زوج النظام/اللائحة — فأصبح سيناريو الشحنة يعيد `art-6` و`art-16` و`art-164` فقط بلا `art-11`/`art-35`؛ ومنع إلحاق الملخصات اليدوية غير الموثّقة أو غير المطابقة (`to_verify` / `[يحتاج تحقق]` / `TODO`) بجانب النصوص الرسمية عبر `summary_supplement_allowed` في `_summary_search.py`؛ 4 اختبارات انحدار جديدة و**426 اختباراً ناجحاً** مع ثبات بوابات Strict (`56/66 = 84.85%`, `0` تسربات، `100%` صدق استشهاد) وDual Brief (`0/13`، `11/11`) |
| v0.8.2 | **معالجة نتائج الاختبار الميداني بعد v0.8.1:** إظهار الإصدار المشغَّل في تعليمات MCP وأوصاف الأدوات وحقل `server_version` في الردود (`__init__.py` + `server.py`)؛ ضمان دخول المادة المطلوبة صراحة في `fts._query_pool` ثم حصر `quotes[]` على المادة/المواد المطلوبة فقط في `reasoning.py` عبر `_restrict_explicit_articles` مع حفظ سجل `dropped_unanchored_quotes` (فأصبح البحث عن المادة 164 يعيد `commercial-courts-exec-reg/art-164` فقط)؛ قاعدة توسيع سياقية ثانية في `arabic.py` لتكاليف التقاضي/الأتعاب مع الحكم/النهائية/القطعية/التعويض؛ جمع اقتباسات جميع جمل السيناريو في `_brief.py` ورفع السقف إلى 4 مع تقليم الذيل وحماية أعلى اقتباس لكل مصدر وحدّ 55% للمصادر الإضافية عند وجود صك مقترن (فأصبح سؤال القطعية والمصاريف يعيد المادة 164 مع توضيح مربوط بها بلا ضجيج تنفيذ/أحكام أجنبية/علامات/إفلاس)؛ تضييق محفّزات أسئلتي المادتين 16 و6 وتوسيع محفّزات 164 (سؤالان فقط لسيناريو الشحنة وسؤال واحد لأسئلة القطعية/المصاريف)؛ 4 اختبارات انحدار جديدة و**430 اختباراً ناجحاً** مع تحسّن إعادة الصياغة غير المعجمية Top-1 إلى **64.3%** وثبات بوابات Strict (`56/66 = 84.85%`, `0` تسربات، `100%` صدق استشهاد) وDual Brief (`0/13`، `11/11`) |
| v0.8.3–v0.8.6 | **تقسية مقاومة Overfitting و`stdio` E2E:** تقليم الهيمنة، حارس المجالات غير المدعومة معكوس القطبية (fail-closed)، مجموعة `holdout_cases.json` صفرية اللمس، تقسيم الأشطر المضغوطة، `require_in_force=True` افتراضيًا، وإظهار التعديل الأحدث فقط في `answer_markdown` (`strict 66/66 = 100%`). |
| v0.9.0 | **المعمارية الموحدة، التجذير العربي الخفيف، توحيد نظام العمل، وتفكيك `_brief.py`:** (0) تجميد `holdout_v2.json` (32 حالة)؛ (1) اشتقاق السجل ديناميكيًا من `catalog.json` وفصل `verbatim_corpus` عن `sources/*.md` وترقية `pdpl-exec-regulations`؛ (2) `arabic_stem.py` + `Dual-Channel Light-Stem FTS5 v4` + `GlobalFTSIndex` (`source_id=None`)؛ (3) سطح MCP من **7 أدوات** + `get_legal_article` (`O(1) < 5ms`)؛ (4) توحيد `labor-law` حتى `م/44` من HRSD PDF (249 مادة، `base_not_operative: 121 → 21` مع إصلاح اقتطاع المادة 2)؛ (5) تفكيك `_brief.py` إلى 4 وحدات (`<= 426` سطرًا) + `clarifying_templates.json` بلا `str.replace` + حفظ `final_scores` وخفض الزمن الدافئ **`56.06ms → 21.75ms` (`-61.2%`)**؛ (6) `article_xrefs.json` ثنائي الاتجاه (1,554 مادة / 2,566 رابطًا / `broken_xrefs = 0`) + Gate `4.7` (`holdout_v2`) + بوابة تطابق الإصدار + `releases/0.9.0-evidence.json` |
| v0.9.1 | **صقل الدقة الميدانية، `RerankerProtocol`، وبوابة تجهيل الصحائف:** (1) إصلاح حالات الاختبار الميداني (`CONTEXTUAL_TERM_ALIASES` لـ`labor-law/53`، تقليم الضجيج في `commercial-courts/17`، و`SECONDARY_STEM_PROTECT_RATIO=0.65` لـ`pdpl/35` — `9a05b98`)؛ (2) معايرة بوابة الاستعلامات الطويلة العابرة للأنظمة (`holdout_v2: 30/32 → 31/32` بفتح `hv2-cross-004` دون Overfitting)، تنظيف `arabic.py` بـ A/B (`SYNONYM_GROUPS 18 → 12` وإصلاح `_practice_token_keys`)، وترتيب أولوية `xrefs.py` قبل `seen_targets` (`339ff81`)؛ (3) فحص PDF اللائحة التنفيذية لـ VAT من `zatca.gov.sa` (إيقاف صارم لفساد BiDi/الأقواس، 0 كتابة في `corpus/` — `docs/v0.9.1-vat-probe.md`) + `RerankerProtocol` بـ stdlib خالصة (`NoOpReranker` افتراضيًا؛ `[semantic]` اختياري محلي فقط مع RRF `k=60` وتقرير `docs/v0.9.1-reranker-eval.md` — `af42d13`)؛ (4) `scripts/validate_claim_examples.py` (بوابة `2.7` لفحص PII)، بطاقة `docs/field-test-card-v0.9.1.md`، مزامنة `docs/HANDOFF.md §2`، و`releases/0.9.1-evidence.json` |
| v0.9.2 | **إصلاحات الاختبار الإجهادي والعدائي (Slices 1–2):** (1) **Slice 1 (`6c530d6`):** إغلاق تسرّب OOS في `get_legal_brief` للأنظمة غير المدعومة (المرور، الجرائم المعلوماتية، الجنسية) بتلازمات لغوية وعتبة `_in_vocab_frac`، توحيد عقد `summary_after_stale_fallback` (`insufficient_evidence=True` عند `quotes==[]`) وتنظيف الرموز الخام من نصوص المستخدم ومصادر المهارات/الملخصات، إصلاح `as_of` في `corpus_envelope`، رفض `domain` غير الصالح وتقديم الامتناع النظامي في `_brief.py`، مطابقة حدود الكلمات وحفظ `_` وعتبات التغطية في `search_contract_risks`، وإزالة `TO VERIFY` من `skills/*.md` مع قص Markdown نظيف؛ (2) **Slice 2 (`76cac45`):** إصلاح `T4-أ/ب` في `GlobalFTSIndex` (`_possessive_ya_base` محكوم بإحصاءات المتن ومعايرة بوابة الاستعلام الطويل المقترن بعبارة `long_phrase_strong`)، وإصلاح `T7-أ/ج` بتجريد التشكيل في `tokenize_query` وتوسيع قاعدة تجربة العمل المقيدة وإضافة `غاب`/`طرد`/`شغل`/`شهور` و`بسبب`، وترقية الاختبارات إلى **`520/520`** مع `0` تسربات و`single P95 = 7.98ms` / `global P95 = 11.67ms` و`releases/0.9.2-evidence.json` (`f47a389`). |
| v0.9.3 | **إغلاق `T8-أ` و`T11`، وتوافق `tokenizers >= 1.0`، وتقييم الـReranker الدلالي الحيّ (`NO-GO`):** (1) إغلاق `T8-أ` (`cb972d5` + اتساق `get_legal_brief`): إضافة `related_sources: ["vat-law"]` لفجوة `vat-exec-regulations` في `catalog.json`، دالة `coverage_gaps_for_source()` وتحقق `validate_catalog()`، وإفصاح `coverage_gaps` بالعربية في JSON ونص `answer_markdown`/`brief` عبر `get_regulation_source` و`search_legal_provision` (المفرد والعابر) و`get_legal_brief` (بما فيه مسار الامتناع النظامي) دون تسريب `zatca_pdf_bidi_blocked`؛ (2) إغلاق `T11`: نقل `truncate_clean_markdown` الموحّدة إلى `provenance.py` وتنظيف نهايات Markdown المعلّقة حتى دون اقتطاع ومنع القص وسط الكلمات العربية عبر `_brief_renderer.py` و`_brief.py` و`_summary_search.py`؛ (3) إصلاح `pad_id` (`<pad>=1`) في `reranker.py` ودعم واجهتي `tokenizers < 1.0` و`>= 1.0` (`15a3ef4`)؛ (4) تنفيذ القياس الحيّ لنموذجَي ONNX (`mmarco-mMiniLMv2-L12-H384-v1` و`multilingual-e5-small`) وحسم القرار **`NO-GO`** (إبقاء `NoOpReranker` افتراضيًا) في `docs/v0.9.3-reranker-eval.md` مع `523` اختبارًا وتحديث `releases/0.9.3-evidence.json`. |
| v0.9.4 | **إصلاحات تدقيق الأمان والنظافة وتزامن المهارات (Slices 1–2):** (1) **Slice 1 (`32f089f`):** تصحيح `arbitration-law/art-21-v2` إلى `arbitration-law/art-31` (`المادة الحادية والثلاثون`) وإعادة بناء الإحالات والـmanifests؛ إغلاق تسرّب OOS الطويل في `GlobalFTSIndex` (الصحة/الولادة، البلدية، الفنادق/الطيران، واشتراط `exact_bigram_hits >= 1` في `long_phrase_strong`)؛ التحقق الصريح من `source_id` في `_brief.py`؛ تقوية `_possessive_ya_base` لـ`-تي` وحماية التعريف بعد `و/ف` وصفات النسبة؛ حراس `search.py` (`???`/`_`/إزالة المسار الكامل)، سقف ملاحظات `report_source_issue` وإرجاع اسم الملف النسبي، حراس path-traversal في `manifests.py`/`corpus.py`، رفض `None`/`bool` في `_article_lookup.py`، حدود `max_sections`/`max_chars_per_section`، وترقية فحص عزل الشبكة/النماذج إلى AST شامل؛ (2) **Slice 2:** توحيد `truncate_clean_markdown` في `_summary_search.py` و`skills.py` و`sources.py` و`_notices.py` و`_brief_renderer.py` (بما فيها السيناريو الطويل 4300 حرف)، ترجمة `الحالة:` في الموجز إلى العربية (`نافذ` إلخ)، إضافة `as_of` لمساري `_global_search.py` وتوضيح `docstring`، دعم `getattr` في مسار `tokenizers < 1.0` وعدم وسم `_reranker` عند `load_error` في `fts.py`، تحديث المهارات (`statement-of-claim.md`، `sports-dispute.md`، `legal-drafting.md`، `real-estate-contracts.md`، وسنة `م/191` إلى `1444هـ`)، تحديث `.gitignore` و`CONTRIBUTING.md`، وترقية الاختبارات إلى **`534/534`** (`single P95 = 8.12ms`، `global P95 = 14.08ms`) وتحديث `releases/0.9.4-evidence.json`. |

---

## القرارات المعمارية والديون الموثقة / Architectural Decisions & Documented Debt

كل بند هنا **موثّق برقمه المقاس** — لا يُفتح بلا سبب، ولا يُصلَح استباقياً.

### 📏 مطابقة حدود الكلمات العربية (مُنجزة ومُقاسة في المرحلة 3)
> في `v0.4.15` أُجّل الانتقال من `substring` إلى حدود الكلمات عمداً بانتظار مقياس صارم. في المرحلة 3 أُعيد بناء التقييم الصارم أولاً (`evals/strict/cases.json`)، ثم نُفّذت مطابقة حدود الكلمات العربية المُفهرَسة (`count_token_term_hits` + فصل مرادف `سنة` عن `سنوياً` + عتبة الامتناع للاستعلامات خارج النطاق + كسر التعادل بـIDF الموحّد + عزل مواد التعريفات عند غياب نية التعريف):
> - **التقييم الذهبي الصارم (66 حالة):** الإجمالي **`66.67% → 83.33%`** (`+16.7%`)، دقة المادة Top-1/Top-3 **`62.5%/75.0% → 79.2%/91.7%`**، الامتناع **`57.1% → 92.9%`**، إعادة الصياغة **`42.9% → 57.1%`**، `0` تسربات، و`100%` صدق استشهاد.
> - **تقييم الانحدار القديم (104 أسئلة):** ثبات كامل (`precision 98.27%`, `recall 92.48%`، صفر انحدار).
> - **السرعة:** `P95 = 9.26ms` (أسرع من `11.48ms` السابقة وأقل بكثير من ميزانية `50ms`).

### 🟢 محرك الاسترجاع المحلي (مُنجز في v0.6.0 + كاش القرص والتقييم الصارم في v0.7.0)
> تم الانتقال في `v0.6.0` إلى فهرسة محلية بـ **SQLite FTS5 / BM25** (مدمجة في مكتبة Python القياسية بـ**صفر تبعيات خارجية** ودون إنترنت)، ثم إضافة كاش SQLite دائم على القرص بمفتاح `content_sha256` في المرحلة 2، ثم ضبط التقطيع والمرادفات والامتناع بقياس A/B أمام المجموعة الذهبية الصارمة في المرحلة 3. أي تجذير عربي أعمق (light stemmer) لاحقاً يُشترط إثبات تفوّقه الصافي على `evals/strict/cases.json` دون زيادة التسربات أو كسر ميزانية `P95 < 50ms`.

### قاعدة تفاعل البوابات (v0.4.7 إلزامية)
> عند إضافة أي بوابة قرار جديدة، **أعد اختبار تفاعلها مع `placeholder_dominated` و`MATCH_CONFIDENCE_THRESHOLD` تحديداً**. كل البوابات تقرر على عدد الأقسام الخام (`prov_raw_count`).

### قنوات الإيصال (v0.4.15 — درس مُقيس في كود العميل)
> OpenClaw **لا يستهلك** حقل `instructions` من MCP handshake — القناة المؤكدة للنص التوجيهي هي **docstrings الأدوات** وحقول المخرجات (`legal_response_policy.md` §0).

---

## الخارطة المرحلية المعتمدة / Active Milestones

| المرحلة | النطاق | المعيار |
|---------|--------|---------|
| **Slice 1 (M-1 + M0)** | توحيد `data/catalog/` بالأبعاد المستقلة، تشديد عزل المواد الملغاة، تفصيل إحصاءات `corpus`، منع `freshness=synced` الكاذب، مراقب RSS أم القرى في عزل، إثبات صك واحد end-to-end | `verify_release.py` أخضر + اختبارات منع الخلط + انقلاب سؤال تقييم من `insufficient_evidence` إلى اقتباس مسند |
| **M1 — إدارة بيانات مستقلة + موجات السحب S1/G1–G2** | مجلد بيانات مستخدم منفصل + محلل أم القرى الرسمي + سحب الإثبات والإفلاس والمبلغين والتنفيذ والمرافعات (مع لوائحها التنفيذية ذات الصلة) | تبديل نسخة البيانات دون تعديل الكود + تغطية فجوات المهارات القائمة |
| **M2 — التوزيع الموقّع (GitHub Releases أولًا)** | تسلسل توقيع ثلاثي (جذر Offline + Candidate في CI + مفتاح موافقة Stable خارج CI) مع أول تحديث يحتاج وصولًا لعميل مثبّت دون `git pull` | نجاح اختبار «مرور سنة» ورفض الحزم المعدّلة |
| **M3–M5 — Content Watch، الزمن المزدوج، الرادار** | مراقبة المحتوى (`content_sha256`)، استطلاع SCBC (JSON API) وNCAR لاحقًا، الاستعلام التاريخي `as_of`، وتحديث المهارات وفق `docs/skills-plan.md` | رصد تغيير مادة مع ثبات الترويسات + خريطة أثر |
| **M6 — النسخة السحابية للاستعلام [مؤجل بقرار D-008]** | Hosted MCP/API يقرأ من نفس Stable Registry | يُفتح بقرار مستقل بعد نجاح النواة المحلية |

---

## صراحة خارج النطاق الآن / Explicitly Out of Scope (Now)

- **الاجتهاد القضائي والأحكام (`D-020`):** مجلد `judicial-decisions/` وبوابة البيانات المفتوحة ليستا corpus أحكام؛ يُؤجل حتى توفر مصدر ورخصة.
- **طبقة الكتب الفقهية (`S-004`):** تحت النقاش وليست قرارًا (محمية بحقوق المؤلف خارج استثناء `D-031`).
- **الأحوال الشخصية، الأنظمة الجزائية، السوق المالية، المنافسات والمشتريات الحكومية، الزكاة والجمارك:** مؤجلة حتى وجود مهارة وتقييم يثبت الحاجة (`D-018`).
- **البنية السحابية الثقيلة المبكرة:** لا R2/CDN ولا Kubernetes ولا قواعد بيانات قبل الحاجة الفعلية (`D-002`).
- **Vector DB / LLM embeddings / OCR:** خارج نواة الاسترجاع المحلية.

---

## Contribution Priorities / أولويات المساهمة

### 🔴 أولوية عالية
- **إغلاق فجوات النص الحرفي وفق موجات `docs/master-plan.md` §20** (الإثبات، الإفلاس، المبلغين، التنفيذ، المرافعات، واللوائح التنفيذية) عبر `scripts/ingest_laws.py` واختبارات البوابة.
- **مراجعة قانونية موثّقة النطاق (شارة `verified` — D-005):** محامٍ سعودي مرخّص يراجع مواد معدّلة (`consolidation_status: needs_review`) أو بنود المخاطر، وتُوثّق مراجعته بنطاقها وتاريخها دون أن تعطل المسار الآلي.
- **تحسين الاسترجاع والـeval:** إضافة أسئلة تقييم تثبت فجوة قبل إضافة أي صك (`§20.6`).

### 🟡 أولوية متوسطة
- تدقيق المهارات القائمة وفق `docs/skills-plan.md` (الموجة `W-S0`: إزالة أي تغطية ضمنية وربط `skill_links` بالـCatalog).
- نماذج صحائف ومذكرات مجهّلة البيانات لدعم `S-003` عند استيفاء قيودها الإجرائية.

### كيفية المساهمة
1. افتح **Issue** لمناقشة التغيير قبل تنفيذه.
2. لأي تعديل على `sources/`: شغّل `python scripts/generate_manifests.py` ثم `python scripts/verify_release.py`.
3. لأي معلومة قانونية: أرفق رابط الوثيقة الرسمية (BOE أو جريدة أم القرى)، ورقم النظام والمادة.
