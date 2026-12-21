# المنظومة القانونية السعودية للذكاء الاصطناعي 🇸🇦 — Saudi Legal AI MCP retrieval server

[![Version](https://img.shields.io/badge/version-0.9.1-blue.svg)](https://github.com/SMSMy/saudi-legal-ai/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-stdio-blue.svg)](https://modelcontextprotocol.io)

> ⚠️ للبحث الأولي فقط — ليس استشارة قانونية. يجب مراجعة مختص قانوني مرخص في المملكة العربية السعودية.
> For preliminary research only — not legal advice. Must be reviewed by a licensed Saudi legal professional.

> **ترقيم الإصدار / Versioning:** رقم semver في `pyproject.toml` هو المرجع الرسمي الوحيد
> (حاليًا `0.9.1`؛ `0.9.0` و`0.8.6` و`0.8.5` و`0.8.4` و`0.8.3` و`0.8.2` و`0.8.1` و`0.8.0` و`0.7.1` و`0.7.0` و`0.6.0` و`0.5.1` و`0.5.0` و`0.4.0` إصدارات سابقة وأدلتها محفوظة في `releases/`).
> أرقام `v0.4.x` في رسائل الـcommits علامات تغيير داخلية، **ليست إصدارات**.

---

## 🔌 سيرفر MCP مستقل | An independent MCP server

هذه نواة **استرجاع محلي** تعمل مع أي وكيل يتكلم MCP: OpenClaw وClaude Desktop
وCursor وCline وCodex وGemini CLI وغيرها. لا تحتاج مفتاح API ولا Docker ولا
اتصالاً خارجياً في مسار الطلب.

> A **local retrieval core** for any MCP-capable agent: OpenClaw, Claude Desktop,
> Cursor, Cline, Codex, Gemini CLI, and others. No API keys, no Docker, no
> network calls in the request path.

**ما يميزها:**
- ✅ **اقتباس رسمي حرفي مع فصل صارم للنفاذ والتعديل**: **46 ملف متن (4,591 مادة رسمية)**: **4,193** مادة نافذة قابلة للاقتباس الآن (تشمل **7** أنظمة بنسخها الرسمية الموحّدة من وزارة العدل وسدايا والموارد البشرية، بعد توحيد `labor-law` حتى المرسوم `م/44` عبر PDF HRSD نوفمبر 2025)، و**176** مادة لثلاثة أنظمة ملكية فكرية منشورة مؤجَّلة النفاذ حتى `2027-05-26` معزولة ببوابة نفاذ، و**21** مادة معدّلة في هيئة الخبراء (`-82.6%` من `121`) تُعرض بسجل تعديلها الرسمي الكامل (موسومًا «ليس نصًا موحّدًا»)، و**201** مادة ملغاة معزولة تمامًا
- ✅ **مصدر حقيقة واحد + سجل موحّد (`catalog.json`) + فهرس إحالات متبادلة (`article_xrefs.json`)**: الأنظمة ذات المتن الرسمي لا تعيد الملخصات اليدوية القديمة في `get_regulation_source` بل بطاقة تعريف وفهرسًا هيكليًا مُولَّدًا من `corpus/`؛ مع اشتقاق `CORPUS_FILES`/`VALID_REGULATIONS` ديناميكيًا من `catalog.json`، وفهرس إحالات ثنائي الاتجاه حتمي (**1,554 مادة / 2,566 رابطًا موجهًا / `broken_xrefs = 0`**) يُعاد في `related_articles[]` المدمج، وقواعد `paired_instruments` و`temporal_routing` و**9 من 10 مهارات بلا فجوات**
- ✅ **بحث محلي فائق السرعة (Dual-Channel Light-Stem FTS5 v4 + BM25)**: قناتان (`exact` + `stem`) مع تجذير عربي خفيف محافظ (`arabic_stem.py`) و`IDF-First` وOkapi BM25 ممزوج بـ Python وبحث عابر للأنظمة (`source_id=None`) وجلب مباشر `O(1)` عبر `get_legal_article` (`< 5ms`)؛ كاش SQLite دائم بمفتاح `content_sha256` (**`single P95 = 7.34ms < 50ms`، `global P95 = 15.68ms < 80ms`**)
- ✅ **تقييم ذهبي صارم محجوب (68 حالة على مسار `search_legal_provision`)**: إجمالي **100% (68/68)** — دقة المادة الصحيحة **100% Top-1 / 100% Top-3** (`24/24`)، إعادة صياغة غير معجمية **92.9% / 100%** (`13/14` | `14/14`)، دقة الامتناع **100%** (`14/14`)، القديم مقابل المعدّل **100%** (`16/16`)، مع **0** تسربات لنصوص معدّلة/ملغاة أو مؤجّلة النفاذ و**100%** صدق استشهاد (انظر [evals/strict/README.md](evals/strict/README.md))
- ✅ **تقييم مزدوج للموجز القانوني (`brief_cases.json` — 26 حالة محجوبة)**: **0/13** تسريب خارج النطاق (`brief_oos_leak_count = 0`)، **0** امتناع خاطئ، **0** انتهاك قيود في الشريحتين ب وج، إصابة المادة الحاكمة **12/12 (100%)** (`governing_article_miss_count = 0`)، وتفكيك `_brief.py` إلى 4 وحدات (`<= 426` سطرًا) + قوالب JSON (`clarifying_templates.json`) بلا `str.replace` مما خفّض متوسط زمن الموجز الدافئ **`56.06ms → 21.75ms` (`-61.2%`)**
- ✅ **مجموعتا Holdout محجوبتان ببوابات أمان وامتناع صلبة (`4.6` و`4.7`)**: `holdout_cases.json` (**47/50 = 94.00%**, `0` تسربات, `100%` امتناع وأمانة إحالات) و`holdout_v2.json` (**31/32 = 96.88%**, `0` تسربات, `100%` امتناع وأمانة إحالات، بعد فتح `hv2-cross-004` خوارزميًا في `v0.9.1`). **توثيق الحالات الأربع الفائتة المتبقية بشفافية (بلا ترقيع أو Overfitting):** `hold-para-011` (`bankruptcy-law/art-13`)، `hold-para-013` (`bankruptcy-law/art-196`)، `hold-para-014` (`bankruptcy-law/art-210`)، `hv2-cross-007` (`civil-transactions-law/art-413`) — انظر `docs/HANDOFF.md`
- ✅ **صقل `v0.9.1` وبوابة تجهيل الصحائف (`2.7`)**: معالجة حالات الاختبار الميداني (`labor-law/53` لفترة التجربة + تقليم ضجيج الاختصاص المكاني و`pdpl`)، معايرة بوابة الاستعلامات الطويلة العابرة للأنظمة، تنظيف `arabic.py` بـ A/B (`SYNONYM_GROUPS 18 → 12`)، أولوية علاقات `xrefs.py`، فحص رسمي لـ PDF اللائحة التنفيذية لـ VAT (`zatca.gov.sa` — أُوقفت بصدق بسبب فشل BiDi/الأقواس)، واجهة `RerankerProtocol` اختيارية (`NoOpReranker` افتراضيًا؛ `[semantic]` معزول خارج `dependencies` دون تحميل من الإنترنت)، وفحص PII آلي لصحائف الدعوى عبر `validate_claim_examples.py`
- ✅ **معمارية `v0.9.0+` الموحّدة**: سطح MCP افتراضي من **7 أدوات مركّزة** (`+ report_source_issue` اختياريًا عند `ENABLE_LOCAL_REPORTS=true`)، فصل `verbatim_corpus` بالكامل عن `sources/*.md`، ترقية `pdpl-exec-regulations` كـ`source_id` مستقل، وبوابة تطابق رقم الإصدار في `verify_release.py`
- ✅ سيرفر استرجاع خالص لأي عميل MCP — أي نموذج يعمل، بلا Docker وبلا مفاتيح API، وبلا ادعاء بوجود قضاء/أحكام منشورة حتى بناء مسار أحكام موثّق

**What it does:**
- ✅ **Official verbatim quotes with operative/effective-date gates**: **46 corpus files (4,591 official articles)** — **4,193** currently in-force operative articles (including **7** MOJ/SDAIA/HRSD officially consolidated statutes with HRSD M/44 `labor-law`), **176** published-but-not-yet-effective IP articles gated until `2027-05-26`, **21** BOE amended articles (`-82.6%` from `121`) surfacing full non-consolidated amendment records, and **201** canceled articles isolated fail-closed
- ✅ **Single source of truth, unified catalog & deterministic xrefs (`article_xrefs.json`)**: `CORPUS_FILES`/`VALID_REGULATIONS` derived from `catalog.json`; verbatim retrieval fully decoupled from `sources/*.md`; bidirectional `article_xrefs.json` (**1,554 articles / 2,566 directed edges / `broken_xrefs = 0`**, relation-priority sorted in `v0.9.1`) surfaced as compact `related_articles[]`; **9 of 10 domains at zero gaps** (ZATCA `vat-exec-regulations` re-probed in `v0.9.1` and honestly kept gapped due to PDF BiDi/paren corruption)
- ✅ **Fast Dual-Channel Light-Stem FTS5 v4 + BM25 + Optional `RerankerProtocol` (`v0.9.1`)**: `exact` + `stem` channels (`arabic_stem.py`), `IDF-First` + blended Okapi BM25, cross-law search (`source_id=None`), O(1) `get_legal_article` (`< 5ms`), pure-stdlib `RerankerProtocol` (`NoOpReranker` default; optional `[semantic]` offline ONNX + hardened RRF `k=60`), persistent SQLite cache (**`single P95 = 7.34ms < 50ms`, `global P95 = 15.68ms < 80ms`**)
- ✅ **Strict held-out golden evaluation (68 cases on `search_legal_provision`)**: overall **100% (68/68)** — exact `article_id` **100% Top-1 / 100% Top-3** (`24/24`), non-lexical paraphrase **92.9% / 100%**, mandatory abstention **100%** (`14/14`), old-vs-amended **100%** (`16/16`), **0** stale/deferred leaks, **100%** citation honesty (see [evals/strict/README.md](evals/strict/README.md))
- ✅ **Dual brief evaluation (26 cases) & decomposed `_brief.py`**: **0/13** OOS leaks, **0** false abstentions, **0** Slice B/C failures, **12/12 (100%)** governing-article hits, 4 focused modules (`<= 426` lines each) + JSON `clarifying_templates.json` with zero `str.replace` and real score preservation, cutting warm brief avg latency **`56.06ms → 21.75ms` (`-61.2%`)**
- ✅ **Dual zero-touch holdout safety gates (`4.6` & `4.7`)**: `holdout_cases.json` (**47/50 = 94.00%**, `0` leaks, `100%` abstention/citation honesty) and `holdout_v2.json` (**31/32 = 96.88%**, `0` leaks, `100%` abstention/citation honesty — `hv2-cross-004` unlocked algorithmically in `v0.9.1`). **4 remaining missed non-lexical cases documented transparently (no overfitting):** `hold-para-011`, `hold-para-013`, `hold-para-014` (`bankruptcy-law`), `hv2-cross-007` (`civil-transactions-law/art-413`)
- ✅ **7-tool MCP surface & PII gate (`2.7`)**: streamlined default surface (`+ report_source_issue` opt-in), version-sync release gate across `pyproject.toml`/`__init__.py`/`README.md`/`ROADMAP.md`, and `validate_claim_examples.py` blocking unredacted PII in `examples/statement-of-claim/`

---

## 📦 تركيب سريع | Quick Install

```bash
# 1. Clone + venv
git clone https://github.com/SMSMy/saudi-legal-ai.git
cd saudi-legal-ai
python3 -m venv .venv
.venv/bin/pip install -e .   # Linux/macOS
# Windows (PowerShell): .venv\Scripts\pip install -e .

# 2. Register in OpenClaw
openclaw mcp set saudi-legal \
  '{"command":"'$(pwd)'/.venv/bin/saudi-legal-mcp","args":[]}'
# Windows (PowerShell): '{"command":"'$(Get-Location)'\\.venv\\Scripts\\saudi-legal-mcp.exe","args":[]}'

# 3. Reload
openclaw mcp reload
```

**Done!** Legal tools ready — standard Python package, no env-var hacks needed. 🔓

## ✅ ما لا تحتاجه | What you DON'T need

- 🔑 **لا مفتاح API** — السيرفر استرجاع خالص؛ لا يستدعي أي نموذج لغوي ولا أي خدمة خارجية في مسار الطلب.
- 🐳 **لا Docker** — أمر `pip install -e .` يكفي، وأمر stdio واحد (`saudi-legal-mcp`) يُسجَّل في أي عميل MCP.
- 🌐 **لا اتصال خارجي في مسار الطلب** — كل القراءة من ملفات محلية. اللمسة الشبكية الوحيدة هي سكربتات السحب الصريحة (`scripts/ingest_laws.py` ونحوها) التي يشغّلها إنسان بيده من داخل المملكة، وليست جزءًا من مسار الإجابة.

> OpenClaw هنا **مثال على عميل MCP** فقط. نفس أمر stdio يعمل في Claude Desktop
> وCursor وCline وCodex وGemini CLI وأي عميل MCP آخر.
>
> OpenClaw is **one MCP client example**. The same stdio command works in
> Claude Desktop, Cursor, Cline, Codex, Gemini CLI, and any other MCP client.

> **تلميح:** الحزمة تثبّت `mcp<2.0.0` تلقائياً (مُقيَّدة في pyproject.toml).
> لو ظهر خطأ `ModuleNotFoundError: No module named 'mcp.server.fastmcp'`
> فبيئتك فيها mcp 2.0.0 — أزله ثم أعد التثبيت: `pip uninstall mcp && pip install -e .`

---

## 🛠️ الأدوات | Tools

> **المسار الافتراضي للوكيل:** ابدأ دائمًا بـ `search_legal_provision` للحصول على اقتباسات حرفية نافذة (`quotes[]`) مع `status_banner` و`related_instruments`، واستدعِ `get_legal_skill` عند الحاجة إلى منهجية التحليل المجالي، و`list_legal_domains` لاكتشاف `source_id` الصالحة.

| الأداة | الوصف |
|--------|---------|
| `search_legal_provision` | **الأداة الأساسية (Corpus-first)**: تبحث في المتن الرسمي النافذ أولاً (مصدر واحد عند تمرير `source_id` أو **بحث عابر للأنظمة** عند إغفاله) وتعيد `quotes[]` و`related_articles[]` المدمجة و`status_banner` وقواعد `related_instruments` / `temporal_routing`. تعزل الأنظمة المؤجّلة النفاذ (`require_in_force=True` افتراضيًا) والمواد الملغاة والمعدّلة |
| `get_legal_article` | **جلب مباشر `O(1)` (v0.9.0)**: يجلب النص الرسمي الكامل غير المقتطع لما يصل إلى 10 مواد محددة (أرقام/ترتيبي/مركّب/`مكرر`) مع `related_articles[]` وعزل صارم للملغى (`canceled_notices`) والمعدّل (`amendment_notices`) والمؤجّل والمفقود |
| `get_legal_brief` | مذكرة موحّدة من مهارة + نصوص + مخاطر (≤ 4000 حرف) مع شريط `status_banner` وأسئلة توضيحية برمجية من `clarifying_templates.json` وبوابات الامتناع |
| `get_legal_skill` | استرجاع/تحميل أدلة التفكير المجالية (`text_origin: reasoning_guide` — ليست نصًا نظاميًا ولا تُقتبس كحكم) |
| `get_regulation_source` | **مصدر حقيقة واحد**: بطاقة التعريف والفهرس الهيكلي المُولَّد من `corpus/` مدموجًا مع حالة المصدر وتحذيرات المراجعة/الحداثة |
| `list_legal_domains` | قائمة المجالات والمصادر بوضع مدمج `detail="compact"` (افتراضي) أو تفصيلي `detail="full"` مع `catalog_counts` وتغطية المهارات |
| `search_contract_risks` | بحث ثنائي اللغة (`query` عربي/إنجليزي + `contract_type`) في مخاطر العقود (`saudi-contract-risk-dataset.csv` فقط، بـ 0 علامات `[يحتاج تحقق]`) مع `enforce_evidence` |
| `report_source_issue` | تسجيل تقرير محلي بمشكلة في مصدر (معطَّل افتراضيًا؛ يُسجَّل فقط عند `ENABLE_LOCAL_REPORTS=true`) |

**سياسة الأدلة (evidence policy):** لا ادعاء بلا citation داخل المستودع. أي نتيجة يجب أن تحمل `evidence[]` أو `insufficient_evidence: true`. عند اقتطاع المحتوى الطويل يُعاد `sections_index` (فهرس العناوين) ليكتشف الوكيل الأقسام البعيدة بدل تخمينها.

---

## 🚧 بوابة الإصدار | Release Gate

كل تعديل على المصادر النظامية يمر عبر بوابة برمجية — الحماية **بنيوية** لا تعتمد على انضباط المساهم:

```bash
python scripts/verify_release.py
```

| البوابة | ماذا تمنع |
|---------|-----------|
| `generate_manifests.py --check` | تعديل مصدر بدون تحديث الـmanifest (sha256 غير متطابق → exit 1 برسالة إرشادية دقيقة) |
| `validate_manifests.py` | manifests ناقصة/يتيمة/ذات حقول قانونية بلا مراجعة بشرية |
| `build_xrefs.py --check` + `validate_article_xrefs` (بوابة 2.5) | انحراف `article_xrefs.json` أو وجود إحالات مكسورة أو غير متناظرة (`broken_xrefs == 0`) |
| `version sync` (بوابة 2.6) | انحراف رقم الإصدار بين `pyproject.toml` و`__init__.py` و`README.md` و`ROADMAP.md` |
| `validate_claim_examples.py` (بوابة 2.7 — v0.9.1) | وجود بيانات شخصية غير مجهّلة (هوية/إقامة، سجل تجاري، آيبان حقيقي، جوال، بريد غير `example.com`) تحت `examples/statement-of-claim/` (تمر بـ `[OK]` مع `0 files` إذا كان المجلد فارغًا) |
| `pytest tests/ -q` | اختبارات آلية شاملة — حراسة سطح الأدوات الـ7، `get_legal_article`، مصدر الحقيقة الواحد، بوابة النفاذ المؤجّل، عزل الملغى/المعدّل، كاش FTS5 v4، تفكيك `_brief.py`، `article_xrefs.json`، `RerankerProtocol` وRRF، بوابة تجهيل الصحائف، واختبارات `stdio` وحقن الأوامر |
| `strict_eval_runner.py` (بوابة 4 الصارمة) | التقييم الذهبي الصارم (**68 حالة** في `evals/strict/cases.json`): إجمالي **100% (68/68)** — `expected_article_id` (**100% Top-1 / 100% Top-3**)، صياغة غير معجمية (**92.9% / 100%**)، امتناع (**100%**)، والقديم مقابل المعدّل (**100%**)، مع **0** تسربات و**100%** صدق استشهاد |
| `brief_eval_runner.py` (بوابة 4.5 الصارمة) | التقييم المزدوج للموجز (**26 حالة** في `evals/strict/brief_cases.json`): `brief_oos_leak_count = 0`، `false_abstention_count = 0`، `slice_b_requirement_failure_count = 0`، `slice_c_requirement_failure_count = 0`، `governing_article_miss_count = 0` (**12/12 = 100%**) |
| `holdout_cases.json` (بوابة 4.6) | مجموعة محجوبة صفرية اللمس (**50 حالة**): تفرض 0 تسريب لنصوص معدّلة/ملغاة أو مؤجّلة النفاذ و100% صدق استشهاد وامتناع — دون قفل النجاح الإجمالي (`47/50 = 94.00%`) |
| `holdout_v2.json` (بوابة 4.7 — v0.9.0+) | مجموعة `holdout_v2` مجمّدة (**32 حالة** تتضمن البحث العابر للأنظمة و`get_legal_article`): تفرض 0 تسريب و100% صدق استشهاد وامتناع — دون قفل النجاح الإجمالي (`31/32 = 96.88%`) |
| حالات Phase A الذهبية + تقييم الانحدار القديم (`eval_runner.py`) | حراسة سلوكية لـ`labor-law` الموحّد و`stale-wins` (`vat-law`/`gosi-law-1421`/`commercial-agency-law`) + فحص انحدار ثانوي قديم على **105 أسئلة** بمسار الملخص اليدوي (كلمات مفتاحية فقط) |

**Evidence bundle:** `generate_release_evidence.py` ينتج `releases/<version>-evidence.json` —
مصدر الحقيقة المعلن لأي إصدار، وكل رقم فيه مسحوب من تشغيل فعلي
(git commit، عدّ manifests، pytest حقيقي، eval منفذة، بوابات مُثبتة سلوكياً).

---

## 📚 المحتوى | Content

| المجلد | المحتوى |
|--------|---------|
| `skills/` | **10 مهارات قانونية** (تضم `statement-of-claim` لصحيفة الدعوى القضائية — وتُضاف أمثلة الصحائف المجهّلة في التحديث القادم) — **9 من أصل 10 مهارات بلا فجوات**؛ كل ملف يبدأ بتنبيه أنه **دليل تفكير لا نص نظامي** |
| `catalog/` | سجل موحّد (`catalog.json`) بـ **54 مدخلًا** + قوالب الأسئلة التوضيحية (`clarifying_templates.json`) + فهرس الإحالات المتبادلة الحتمي (`article_xrefs.json`: **1,554 مادة / 2,566 رابطًا موجهًا / `broken_xrefs = 0`**) |
| `corpus/` | **46 ملف متن رسمي (4,591 مادة: 4,193 نافذة + 176 مؤجَّلة النفاذ 2027-05-26 + 21 معدّلة مع سجل BOE الكامل + 201 ملغاة معزولة)** مسحوبة حرفيًا من BOE وMOJ وUQN وHRSD وSDAIA — مع `fetched_at` و`sha256` وفهرس Dual-Channel FTS5 v4 بكاش دائم على القرص |
| `sources/` | **53 ملف مصدر/مرجع مصاحب** (`sources/<id>.md`)؛ منفصلة بالكامل عن مسار `verbatim_corpus` ولا تُقدَّم للأنظمة ذات المتن الرسمي عبر `get_regulation_source` |
| `sources/manifests/` | **54 manifest JSON** (`20 field_tested`، `34 unverified`، و`0 verified` لحين المراجعة المهنية — لا ترقية صامتة) |
| `datasets/` | مجموعة مخاطر العقود التعاقدية [`saudi-contract-risk-dataset.csv`](saudi_legal_mcp/data/datasets/saudi-contract-risk-dataset.csv) (الملف الوحيد المقروء تشغيليًا، بـ 0 `[يحتاج تحقق]`)؛ ملفات المسودات القديمة `datasets/*.md` ومجلدات الأحكام غير المأهولة (`judicial-*`) خارج مسار الأدوات ومستبعدة من حزم التوزيع |
| `examples/` | 14 مثالًا تفاعليًا مع الأدوات + مسار `examples/statement-of-claim/` المجهّز لنماذج صحائف الدعوى في التحديث القادم |
| `prompts/` | نصوص التوجيه (الإجابة الآمنة، الصياغة المقيدة، الكشف عن المخاطر) |
| `scripts/` | `verify_release.py` · `generate_release_evidence.py` · `validate_claim_examples.py` · `bench_semantic_reranker.py` · `build_xrefs.py` · `generate_manifests.py` · `validate_manifests.py` · `ingest_laws.py` (BOE / MOJ / UQN / HRSD PDF / SDAIA PDF) · `build_amendments.py` · `watch_uqn_rss.py` · `check_regulation_updates.py` · `measure_retrieval_perf.py` |
| `tests/` | اختبارات آلية شاملة (بدون API خارجي) — تشمل `get_legal_article`، سطح MCP الـ7، تفكيك `_brief.py`، `article_xrefs.json`، `RerankerProtocol` وRRF، `validate_claim_examples.py`، بوابة تطابق الإصدار، بوابات الصدق والنفاذ المؤجّل، و`tests/adversarial/` (حقن الأوامر ومنع استيراد HTTP/LLM) |
| `evals/` | **التقييم الذهبي الصارم الرئيسي** (`evals/strict/cases.json` — 68 حالة: **100% (68/68)**، دقة المادة **100% Top-1 / 100% Top-3**، إعادة صياغة غير معجمية **92.9% / 100%**، امتناع **100%**، قديم/معدّل **100%**، **0** تسربات) + **التقييم المزدوج للموجز** (`brief_cases.json` — 26 حالة: **12/12** مادة حاكمة) + مجموعتي Holdout (`holdout_cases.json` 50 حالة `47/50` + `holdout_v2.json` 32 حالة `31/32`) + فحص انحدار ثانوي قديم (`eval_runner.py`، 105 أسئلة كلمات مفتاحية بمسار الملخص) |
| `releases/` | evidence bundles (`0.9.1-evidence.json`، `0.9.0-evidence.json`، `0.8.6-evidence.json`، `0.8.5-evidence.json`، `0.8.4-evidence.json`، `0.8.3-evidence.json`، `0.8.2-evidence.json`، `0.8.1-evidence.json`، `0.8.0`، `0.7.1`، `0.7.0`، `0.6.0`، `0.5.1`، `0.5.0`، `0.4.0`) — المصدر المعلن للحقائق لكل إصدار |
| `memory/` | دروس الجلسات الحرجة — ما تعلمه المشروع من اكتشافات الاستخدام الفعلي |

---

## 🧾 الإسناد والاقتباس | Provenance and quotes

| الحالة | ما يعنيه للمستخدم |
|---|---|
| `quotes[]` + `text_origin: official_verbatim` | نص مادة مسحوب حرفياً من صفحة رسمية، ومعه `fetched_at` و`sha256` |
| `law_document_url` | الرابط يفتح وثيقة النظام كاملة، **لا مادة محددة** |
| `direct_article_url` | رابط BOE Viewer يفتح أصل المادة الممسوح — لا مرساة نصية مخترعة |
| `portal` | بوابة عامة؛ ابحث داخلها للوصول للنص الدقيق |
| `corpus_metadata_generated` | بطاقة تعريف وفهرس هيكلي مُولَّد آليًا من المتن الرسمي (`corpus/`) في `get_regulation_source` — بلا ملخصات قديمة ولا أرقام مواد يدوية |
| `hand_written_summary` | ملخص بشري للمصادر التي لا يتوفر لها متن محلي بعد. يُعرض كملخص فقط، ولا يُنسب إلى النظام كاقتباس |

`answer_markdown` يُبنى في الخادم من هذه الحقول: الاقتباس، ثم الرابط، ثم تاريخ
السحب، ثم إخلاء المسؤولية. التفاصيل في [docs/corpus.md](docs/corpus.md) و
[docs/source-coverage-2026-11.md](docs/source-coverage-2026-11.md).

## 🔒 الأمان | Security

- ✅ **بدون أي مفتاح API** — السيرفر لا يتصل بأي خدمة خارجية
- ✅ **بيانات محلية** — كل الملفات نصية مقروءة محلياً، والاقتباس من `corpus/`
- ✅ **مصادر رسمية** — نصوص `corpus/` مسحوبة من `laws.boe.gov.sa` و`laws.moj.gov.sa` و`uqn.gov.sa` و`hrsd.gov.sa` بتاريخ سحب ظاهر و`sha256` لكل مادة
- ✅ **مُثبَت ضد حقن الأوامر** — `tests/adversarial/`: لا SDK نموذج ولا HTTP client في الحزمة (فحص بنيوي)، ونص تعليمات محقون في مصدر يُعاد كنص عادي مع بقاء الـdisclaimer الإلزامي (إثبات سلوكي)
- ⚠️ **ليس استشارة قانونية** — للمراجعة الأولية فقط

---

## 🧱 حدود الضمان | Guarantee Boundaries

**ما يضمنه السيرفر (ويُثبته بالاختبارات):**

- أدواته **لا تختلق** — أي نتيجة تحمل `evidence[]` أو `insufficient_evidence: true`
- `text_origin` صريح: `official_verbatim` للاقتباس من `corpus/`، و`hand_written_summary` للملخص
- كل مادة في `corpus/` تحمل `fetched_at` و`sha256`، والنسخة السابقة تُحفظ عند التغيير
- الروابط تُرجع بنوعها الصريح (`portal` / `law_document_url` / `direct_article_url`)، وغيابها يُعلَن عبر `citation_note` لا يُخفى

**ما لا يضمنه السيرفر — حد بنيوي صريح لا ثغرة قابلة للسد:**

هذا سيرفر **استرجاع خالص** — لا يحلل ولا يملك سلطة على كيفية **صياغة**
الوكيل المستهلك (OpenClaw/GPT/Claude...) لإجابته النهائية. الوكيل قد
يدمج معرفة عامة من ذاته بثقة الأدلة المسترجعة دون تمييز — **لا تستنتج
أن كل إجابة نهائية موثَّقة بالضرورة** لمجرد أن السيرفر يفرض
`enforce_evidence` داخلياً.

**قواعد الصياغة — قنوات الإيصال الفعلية (مُثبَت بفحص كود العميل):**

قواعد الصياغة الأربع (وسم المعرفة العامة، لا رقم بلا citation، نقل
`citation_note`، الامتناع أولى من التكميل) مضمَّنة في:

1. **docstrings الأدوات** — القناة المؤكدة: فحص كود OpenClaw المثبَّت
   أثبت أنه يمرر `tool.description` فقط للنموذج، ولا يقرأ حقل
   `instructions` من MCP handshake إطلاقاً. القواعد الآن في docstrings
   `get_regulation_source` و`search_legal_provision` و`get_legal_brief`
   (محروسة باختبار يفشل عند حذفها).
2. **حقول المخرجات** — `insufficient_evidence` و`citation_note`
   و`verification_status_explanation` و`disclaimer` يراها النموذج في
   كل استجابة JSON.
3. حقل `instructions` — يبقى لعملاء MCP آخرين قد يعرضونه، لكن
   **لا يُعتمد عليه** مع OpenClaw (درس v0.4.15: التوافق مع مواصفة
   البروتوكول لا يضمن استهلاك العميل الفعلي له).

**لا ضمان إنفاذ على أي من هذه القنوات** — الالتزام بها يبقى بيد
النموذج المستهلك، وأي system prompt يكتبه المستخدم يتفوق عليها
طبيعياً. النسخة الكاملة المرجعية:
[`prompts/answer-drafting-discipline.md`](saudi_legal_mcp/data/prompts/answer-drafting-discipline.md)

---

## 🤝 المساهمة | Contributing

> **أثمن مساهمة الآن:** رابط وثيقة رسمية ناقص، أو تشغيل `saudi-legal ingest`
> من داخل المملكة لمصدر لا يصل من CI، أو سؤال تقييم يفشل، أو تصحيح استشهاد
> لا يطابق المادة المسحوبة. المراجعة المهنية تُقبل شارة إضافية على مادة
> محددة، وليست شرطاً لاستخدام الأداة ولا لنشر إصدار.

المنظومة القانونية السعودية مشروع مفتوح المصدر. رحب بمساهماتك: إضافة أنظمة جديدة، تحسين المهارات، بيانات مخاطر، أمثلة تطبيقية.

راجع [CONTRIBUTING.md](CONTRIBUTING.md) للتفاصيل.

This is an open-source project. Contributions welcome: a missing official
document link, an ingest run from inside the Kingdom for a source CI cannot
reach, a failing eval question, or a citation that does not match the fetched
article. Professional review is an optional badge on a specific article, not a
release gate.

---

## 📄 الرخص | License

MIT License ([LICENSE](LICENSE)) للكود والمهارات — للاستخدام الحر مع نسب المصدر والاحتفاظ بإخلاء المسؤولية القانوني. وتخضع متون الأنظمة الرسمية المنقولة من المصادر الحكومية لضوابط [DATA-LICENSE](DATA-LICENSE).

MIT License ([LICENSE](LICENSE)) for code and skills — free to use with attribution and retention of legal disclaimer. Official statutory texts in `corpus/` are governed by [DATA-LICENSE](DATA-LICENSE).

---

## 🔀 الفرق عن الإطار الأصلي | Difference from the original framework

هذا المستودع مشتق من [Samix2026/saudi-legal-ai-framework](https://github.com/Samix2026/saudi-legal-ai-framework):
إطار مهارات يُنسخ محتواها يدويًا في المحادثة، وخادم MCP عبر Docker بثلاث أدوات
(`analyze_contract_clause` / `get_regulation_summary` / `search_contract_risks`).
ما تغيّر هنا:

| | الإطار الأصلي | هذا المستودع |
|---|---|---|
| طريقة الاستخدام | نسخ ملف المهارة ولصقه في Claude/ChatGPT/Gemini | سيرفر MCP محلي (stdio) يعمل مع أي عميل: OpenClaw وClaude Desktop وCursor وغيرها |
| خادم MCP | Docker + 3 أدوات + `.env` | Python مباشر + **7 أدوات افتراضية** (`+ report_source_issue` اختياريًا)، بلا Docker وبلا مفاتيح |
| النص النظامي | ملخصات مرجعية فقط | **46 ملف متن حرفي (4,591 مادة رسمية: 4,193 نافذة + 176 مؤجَّلة النفاذ + 21 معدّلة مع سجل BOE + 201 ملغاة)** في `corpus/` مع فهرس FTS5 v4 بكاش دائم (`single P95 = 7.34ms`, `global P95 = 15.68ms`) |
| الإسناد | روابط عامة | سجل موحّد `catalog.json` + `article_xrefs.json` ثنائي الاتجاه (**1,554 مادة / 2,566 رابطًا / `broken_xrefs = 0`**) + تصنيف صريح: `portal` / `law_document_url` / `direct_article_url` |
| الضمان | — | بوابة إصدار صارمة + بوابة PII (2.7) + تقييم ذهبي صارم (68 حالة: **100% (68/68)**، دقة المادة **100% Top-1 / 100% Top-3**، امتناع **100%**، **0** تسربات، **100%** صدق استشهاد) + `holdout` (`47/50`) + `holdout_v2` (`31/32`) |

إن كنت تريد اللصق اليدوي في المحادثة فالأصلي يكفيك;
وإن كنت تريد استرجاعًا موثّقًا عبر MCP فهذا المستودع.

---

## 🔗 الشكر | Credits

- النسخة الأصلية: [Samix2026/saudi-legal-ai-framework](https://github.com/Samix2026/saudi-legal-ai-framework)
- هذا المستودع: [SMSMy/saudi-legal-ai](https://github.com/SMSMy/saudi-legal-ai) — نواة استرجاع MCP محلية
