# عقد التنفيذ — الشريحة الأولى (Sprint-0 / Slice 1)

> **الغرض:** ملخص تنفيذي قصير يحسم ما يُبنى **الآن** وما يُؤجل، مشتق من [docs/master-plan.md](master-plan.md) (v1.5) ومراجعة [docs/الرد على master-plan.md](الرد%20على%20master-plan.md). عند أي تعارض بين الأقسام المبكرة في `master-plan.md` وسجل القرارات §16–§18، **المرجع هو سجل القرارات وهذا العقد**.

---

## نطاق الشريحة الأولى (يُنفّذ الآن)

1. **مزامنة وتوحيد الدستور (M0 — الوثائق والترخيص):**
   - مزامنة [ROADMAP.md](../ROADMAP.md) مع `D-005` (المراجعة المهنية شارة مستقلة بنطاق وليست شرط نشر) و`D-016` (إلغاء عدّ «20 مصدرًا» كعدد أنظمة).
   - فصل ترخيص المتن الرسمي عن MIT عبر [DATA-LICENSE](../DATA-LICENSE) (`D-031`).
2. **إصلاحات الثقة المحلية (M0 — الكود):**
   - تشديد `_is_operative()` في `saudi_legal_mcp/tools/corpus.py` ليرفض أي مادة `status=="canceled"` حتى لو حملت `text_status=="operative"` (دفاع متعدد الطبقات؛ المادتان 38 و39 في المحاكم التجارية).
   - فصل إحصاءات `corpus_file_stats` و`corpus_stats`: `in_force_count`، `amended_count`، `added_count`، `canceled_count`، `active_count`، `operative_count` بدل إخفاء الملغى والمعدّل داخل رقم واحد.
   - منع إرجاع `freshness="synced"` لمجرد وجود اقتباس.
   - إضافة `article_key` ثابت (D-027) وإصلاح `text_status="canceled"` داخل `scripts/ingest_laws.py`.
3. **توحيد السجل قبل التوسع (M-1 — Catalog):**
   - إنشاء `saudi_legal_mcp/data/catalog/catalog.json` بالأبعاد المستقلة (`authority_type`، `content_status`، `quote_policy`، `link_type`، `monitoring_strength`، `skill_links`) للمداخل القائمة (23 سجلًا منطقيًا) مع `schema_version`.
   - إصلاح `commercial_agency_law` و`e_transactions_law` كفجوات موثقة (`known_gap: true`) بلا `source_file` يشير إلى `data/skills/`.
   - اشتقاق `catalog_counts` و`domain_coverage` في `list_legal_domains` مع اختبارات تمنع عودة الخلط (`§20.12`).
4. **مراقب RSS في عزل + إثبات من طرف إلى طرف (D-030 / D-032):**
   - `scripts/watch_uqn_rss.py` يقرأ `/rssFeed/21` ويكتب في عزل فقط، يتتبع `highest_seen_id` وينبّه على فجوات التسلسل (>50 عنصرًا)، مع اختبارات fixtures دون شبكة.
   - إثبات صك واحد (نظام التصاميم من أم القرى 4002502) عبر محلل أم القرى الجديد + بوابة السلامة + انقلاب سؤال تقييم من `insufficient_evidence` إلى اقتباس مسند.

---

## خارج الشريحة الأولى (لا يُبنى الآن)

- Cloudflare R2 / CDN (تُؤجل حتى وجود تكلفة خروج فعلية — `D-002`).
- التوقيع الثلاثي TUF المصغّر وقناة Stable (مع ثاني تحديث حقيقي يحتاج وصولًا دون `git pull` — `D-004`).
- العامل الإقليمي المؤتمت لسحب BOE (عند أول حاجة سحب BOE مجدولة).
- مراقب NCAR (SPA هش — يُؤجل لـM5) ومراقب استطلاع SCBC (M5).
- الاستعلام التاريخي `as_of` (`M4`) وHosted MCP (`D-008` مؤجل بقرار).
- طبقة الكتب الفقهية (`S-004` تحت النقاش).

---

## بوابة القبول للشريحة الأولى

- `python scripts/verify_release.py` أخضر كاملًا (manifests، validation، pytest، golden cases، eval baseline).
- اختبارات منع الخلط (§20.12) خضراء.
- اختبارات عزل الملغى و`article_key` وفجوات RSS خضراء.
- قياس زمن الاسترجاع (`scripts/measure_retrieval_perf.py`) ضمن الميزانية (`P95 < 50ms`).
