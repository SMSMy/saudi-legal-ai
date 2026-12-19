# المنظومة القانونية السعودية للذكاء الاصطناعي 🇸🇦 — Saudi Legal AI MCP retrieval server

[![Version](https://img.shields.io/badge/version-0.8.6-blue.svg)](https://github.com/SMSMy/saudi-legal-ai/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-stdio-blue.svg)](https://modelcontextprotocol.io)

> ⚠️ للبحث الأولي فقط — ليس استشارة قانونية. يجب مراجعة مختص قانوني مرخص في المملكة العربية السعودية.
> For preliminary research only — not legal advice. Must be reviewed by a licensed Saudi legal professional.

> **ترقيم الإصدار / Versioning:** رقم semver في `pyproject.toml` هو المرجع الرسمي الوحيد
> (حاليًا `0.8.6`؛ `0.8.5` و`0.8.4` و`0.8.3` و`0.8.2` و`0.8.1` و`0.8.0` و`0.7.1` و`0.7.0` و`0.6.0` و`0.5.1` و`0.5.0` و`0.4.0` إصدارات سابقة وأدلتها محفوظة في `releases/`).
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
- ✅ **اقتباس رسمي حرفي مع فصل صارم للنفاذ والتعديل**: **46 ملف متن (4,587 مادة رسمية)**: **4,127** مادة نافذة قابلة للاقتباس الآن (تشمل 6 أنظمة بنسخها الرسمية الموحّدة من وزارة العدل وسدايا)، و**176** مادة لثلاثة أنظمة ملكية فكرية منشورة مؤجَّلة النفاذ حتى `2027-05-26` معزولة ببوابة نفاذ، و**121** مادة معدّلة في هيئة الخبراء تُعرض بسجل تعديلها الرسمي الكامل (موسومًا «ليس نصًا موحّدًا»)، و**163** مادة ملغاة معزولة تمامًا
- ✅ **مصدر حقيقة واحد + سجل موحّد (`catalog.json`)**: الأنظمة ذات المتن الرسمي لا تعيد الملخصات اليدوية القديمة في `get_regulation_source` بل بطاقة تعريف وفهرسًا هيكليًا مُولَّدًا من `corpus/`؛ مع فصل واضح بين الصكوك السعودية الحرفية (`46`) والملخص الوحيد (`zatca-e-invoicing`) والقواعد الرياضية (`fifa-rstp` / `sports-law-saff`) والمراجع، وقواعد `paired_instruments` و`temporal_routing` و**9 من 10 مهارات بلا فجوات**
- ✅ **بحث محلي فائق السرعة (FTS5/BM25)** مع كاش SQLite دائم على القرص بمفتاح `content_sha256` (`P95 < 50ms`: نحو 31ms على التقييم الصارم ونحو 20ms على الـ Holdout)، وعقد `agent_retrieval_mode` يعمل ذاتيًا دون متصفح
- ✅ **تقييم ذهبي صارم محجوب (66 حالة على مسار `search_legal_provision`)**: إجمالي **100% (66/66)** — دقة المادة الصحيحة **83.3% Top-1 / 100% Top-3**، إعادة صياغة غير معجمية **92.9% / 100%**، دقة الامتناع **100%**، القديم مقابل المعدّل **100%**، مع **0** تسربات لنصوص معدّلة/ملغاة أو مؤجّلة النفاذ و**100%** صدق استشهاد (انظر [evals/strict/README.md](evals/strict/README.md))
- ✅ **تقييم مزدوج للموجز القانوني (`brief_cases.json` — 26 حالة محجوبة، v0.8.0)**: **0/13** تسريب خارج النطاق (`brief_oos_leak_count = 0`)، **0** امتناع خاطئ للأسئلة القانونية العامية/المشروعة (`false_abstention_count = 0`)، **0** انتهاك قيود في الشريحتين ب وج (`slice_b_requirement_failure_count = slice_c_requirement_failure_count = 0`)، **6/6** حالات الموجز العام المشروعة بلا تجاوز `4000` حرف (استبعاد `art-70` في سيناريو الشحنة التجارية)، إصابة المادة الحاكمة **11/11 (100%)** وبوابة صلبة `governing_article_miss_count = 0`، وحقول JSON مستقلة `abstention_reason` / `clarification_needed` / `clarifying_questions` مربوطة بـ`quotes[]` فقط
- ✅ **جودة الاسترجاع والموجز (v0.8.1)**: توحيد تكرار مصطلحات الاستعلام المعيارية قبل حساب BM25، وحصر مواد الموجز في 3 مواد محورية للسيناريو متعدد الأسئلة (بلا ضجيج إجرائي مثل `art-11`/`art-35`)، ومنع إلحاق الملخصات اليدوية غير الموثّقة (`to_verify` / `[يحتاج تحقق]`) بنتائج المتن الرسمي في `search_legal_provision`
- ✅ **وضوح الإصدار وجودة الاسترجاع بعد الاختبار الميداني (v0.8.2)**: إظهار الإصدار المشغَّل في تعليمات MCP وأوصاف الأدوات وحقل `server_version` في الردود؛ حصر البحث الموجّه بأرقام المواد على المادة المطلوبة فقط بلا مواد مجاورة ضعيفة الصلة مع حفظ سجل `dropped_unanchored_quotes`؛ توسيع سياقي لتكاليف التقاضي والأتعاب مع الحكم يسترجع المادة 164 في أسئلة القطعية والمصاريف ويطلب التوضيح المناسب؛ وتقليم المصادر/الذيل وضبط الأسئلة التوضيحية (سؤالان لسيناريو الشحنة وسؤال واحد لأسئلة القطعية/المصاريف) مع تحسّن إعادة الصياغة غير المعجمية Top-1 إلى **64.3%**
- ✅ **تدقيق مضاد للـ Overfitting وضبط الاسترجاع (v0.8.3)**: تقليم الهيمنة النسبي (تغطية ≥ 0.75 وBM25) يزيل المواد الجانبية رغم كلمات الضجيج؛ تقييد القواعد السياقية بنطاق الأوعية ومانعات القصد (الاختصاص المكاني/الدولي/الاستئناف، عقوبة تسرب البيانات، الأتعاب عبر الأنظمة) وإزالة المفردات الحرفية المفرطة؛ حظر الاسترجاع للاستعلامات الخارجة عن النطاق (أحوال شخصية/جنائي/فواتير منزلية)؛ أدوات الموجز للأرقام المنسقة والأطراف المتعددة والأسئلة المتعددة وتصفية مصادر `quotes_count = 0`؛ مجموعة محجوبة صفرية اللمس (**48 حالة**: 44/48 = 91.7% إجمالي، امتناع 100%، 0 تسربات) واختبارات ثبات اضطراب الضجيج/الأرقام/`PYTHONHASHSEED`
- ✅ **إصلاحات الاختبار الميداني والطبقة الرابعة (v0.8.4)**: تقسيم السيناريوهات المضغوطة متعددة الأسئلة عند أدوات الاستفهام/العطف («وهل»، «وما» الاستفهامية، «، هل») لاستعادة المادتين 16 و164 معًا؛ إزالة أرقام المواد والقيم المالية غير المقتبسة من ملاحظات `paired_instruments`؛ توحيد ملخصات نظام العمل (فترة التجربة 180 يومًا، الإشعار 30/60، الإجازة التعويضية) وإزالة تناقضات 90 يومًا و`TODO`؛ إرفاق `server_version` بجميع الأدوات التسع وإضافة اختبار تكامل `stdio` فعلي (ترميز العربية، نظافة JSON-RPC، الكاش البارد/الدافئ)
- ✅ **إصلاحات مراجعة v0.8.4 (v0.8.5)**: تصحيح مطابقة «متى» بصيغتها المطبَّعة «متي» في تقسيم الأشطر، وتعميم التقسيم على الصياغات الطلبية («أريد معرفة...، وهل...») مع بقاء حماية الأسئلة غير المباشرة، وتغطية «خمسمائة ريال» في كشف المبالغ الصريحة، وتوسيع اختبار `stdio` ليشمل `get_legal_brief` وفحص خلو النصوص الموجّهة للمستخدم من `field_tested`/`unverified`، وتنظيف TODO الإشعار المتبقي في ملخص نظام العمل وتحديث أرقام P95 الموثقة
- ✅ **إصلاحات الاختبار الميداني ومتانة الموجز (v0.8.6)**: عكس قطبية حارس المجالات غير المدعومة ليُفعَّل افتراضيًا عند أي مصطلح أحوال شخصية/جنائي ولا يُعطَّل إلا بمرساة مجال مدعوم صريحة (شركة/تاجر/عقد عمل/عامل/بيانات شخصية/عقار/إفلاس/تحكيم/متجر)؛ استرجاع المادتين 16 و164 معًا في الصياغات الخبرية/المختصرة متعددة المحاور؛ جعل `require_in_force=True` الافتراضي الآمن في أداة MCP مع استنتاج الإشارات الزمنية الحالية («الآن/حاليًا/النافذة/السارية»)؛ عرض التعديل الأحدث فقط في `answer_markdown` وإبقاء السجل التاريخي الكامل في `official_amendment_history`؛ وتوحيد ملاحظات «مئات الريالات» وأفعال «حدد/وضح» الخبرية وأرقام README
- ✅ سيرفر استرجاع خالص لأي عميل MCP — أي نموذج يعمل، بلا Docker وبلا مفاتيح API، وبلا ادعاء بوجود قضاء/أحكام منشورة حتى بناء مسار أحكام موثّق

**What it does:**
- ✅ **Official verbatim quotes with operative/effective-date gates**: **46 corpus files (4,587 official articles)** — **4,127** currently in-force operative articles (including 6 MOJ/SDAIA officially consolidated statutes), **176** published-but-not-yet-effective IP articles gated until `2027-05-26`, **121** BOE amended articles transparently surfacing full non-consolidated amendment records, and **163** canceled articles isolated fail-closed
- ✅ **Single source of truth & unified catalog (`catalog.json`)**: corpus-backed statutes return auto-generated official metadata/overviews in `get_regulation_source` (never stale hand-written summaries); strict separation across Saudi legislation (`46` verbatim, `1` summary-only), private sports rulebooks (`2`), and reference indices (`5`), plus catalog-driven `paired_instruments` and `temporal_routing` rules, with **9 of 10 domains at zero gaps**
- ✅ **Fast local FTS5/BM25 retrieval** with persistent on-disk SQLite caching keyed by `content_sha256` (`P95 < 50ms`: ≈31ms strict / ≈20ms holdout) and offline-first `agent_retrieval_mode`
- ✅ **Strict held-out golden evaluation (66 cases on `search_legal_provision`)**: overall **100% (66/66)** — exact `article_id` **83.3% Top-1 / 100% Top-3**, non-lexical paraphrase **92.9% / 100%**, mandatory abstention **100%**, old-vs-amended **100%**, with **0** stale/canceled or deferred in-force leaks and **100%** citation honesty (see [evals/strict/README.md](evals/strict/README.md))
- ✅ **Dual brief evaluation (26 held-out cases, v0.8.0)**: **0/13** out-of-scope leaks, **0** false abstentions on colloquial/legitimate legal queries, **0** constraint violations in both legal slices (`slice_b_requirement_failure_count = slice_c_requirement_failure_count = 0`), **6/6** generic legal brief cases within the `4000`-char cap (excluding `art-70`), **11/11 (100%)** governing-article hits (`governing_article_miss_count = 0` hard gate), plus quote-bound JSON fields `abstention_reason` / `clarification_needed` / `clarifying_questions` that never name an unquoted article
- ✅ **Retrieval & brief hygiene (v0.8.1)**: normalized/proclitic query-term deduplication before BM25 scoring, focused 3-quote brief selection for multi-question scenarios (dropping procedural noise such as `art-11`/`art-35`), and no unverified `hand_written_summary` sections (`to_verify` / `[يحتاج تحقق]`) attached beside official corpus quotes in `search_legal_provision`
- ✅ **Version visibility & field-test retrieval fixes (v0.8.2)**: running version surfaced in MCP instructions, tool descriptions, and response `server_version`; explicit article-number queries restricted to the requested article(s) without weak neighbours while preserving `dropped_unanchored_quotes`; contextual litigation-costs/judgment expansion retrieves Commercial Courts Implementing Regulation Art 164 with quote-bound clarification for ambiguous finality/costs prompts; paired-scope source floor, tail pruning, and narrowed clarifying cues cut noise and clarification burden, lifting non-lexical paraphrase Top-1 to **64.3%**
- ✅ **Anti-overfitting & retrieval hardening (v0.8.3)**: relative dominance pruning (coverage ≥ 0.75 + BM25) removes incidental tail articles even with appended noise words; contextual rules are corpus-scoped and intent-inhibited (spatial/international/appellate jurisdiction, data-breach penalties, attorney fees across laws) with literal overfit cues removed; FTS/brief out-of-scope practice guard blocks personal-status/criminal/household-utility traps; brief fact helpers handle grouped/Arabic-Indic/SAR amounts, dual/repeated commercial parties, one-sentence multi-questions and negative «ما», and zero-quote source filtering; zero-touch holdout suite (**48 cases**: 44/48 = 91.7% overall, 100% abstention, 0 leaks) plus metamorphic noise/number/`PYTHONHASHSEED` invariance tests
- ✅ **Field-test fixes & Layer-4 stdio integration (v0.8.4)**: splits compressed multi-question prompts at interrogative conjunctions/markers («وهل»، «وما» interrogative, «، هل») so paired Art 16 + Art 164 both survive; paired-instrument `note_ar` metadata carries no unquoted article numbers or fixed monetary thresholds; labor-law summary sections 3/4/6 align Arabic/English M/44 updates (180-day probation cap, 30/60-day notice, compensatory leave) with stale 90-day/TODO residue removed; `server_version` attached to all nine tools plus a real `stdio` JSON-RPC integration test (Arabic transport on Windows, clean stdout, cold/warm cache)
- ✅ **v0.8.4 review fixes (v0.8.5)**: fixes «متى» matching via its normalized «متي» spelling in clause splitting, extends splitting to information-request clauses («أريد معرفة...، وهل...») while keeping embedded indirect questions intact, covers bare word-numeral amounts such as «خمسمائة ريال», expands the real `stdio` e2e test to call `get_legal_brief` and assert user-facing `brief`/`answer_markdown`/`warning` texts never leak raw `field_tested`/`unverified`, removes the stale notice-duration TODO in the labor summary, and aligns README P95 figures with the evidence bundle
- ✅ **Field-test hardening (v0.8.6)**: reverses the out-of-scope practice-area guard to fail closed on any personal-status/criminal term unless an explicit supported-domain anchor appears; declarative/multi-axis brief clauses keep both Commercial Courts Art 16 and Implementing Regulation Art 164 together; MCP `search_legal_provision` defaults to `require_in_force=True` (plus current-time cue inference in reasoning); `answer_markdown` prints only the latest BOE amendment while full history stays in `official_amendment_history`; aligns vague-plural amounts, unvocalized «حدد/وضح» declarative verbs, and README metrics
- ✅ Pure retrieval for any MCP client — any model works; no Docker, no external SDKs or keys, and no fabricated judicial-precedent coverage until an official verified precedent source is added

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
| `search_legal_provision` | **الأداة الأساسية (Corpus-first)**: تبحث في المتن الرسمي النافذ أولاً وتعيد `quotes[]` بـ`text_origin: official_verbatim` مع رابط رسمي وتاريخ سحب وشريط `status_banner` وقواعد `related_instruments` / `temporal_routing`. تعزل الأنظمة المؤجّلة النفاذ (`require_in_force=True` هو الافتراضي الآمن ويمتنع صراحةً؛ يلزم تمرير `require_in_force=False` صراحةً لاستعراض النصوص المنشورة غير النافذة) والمواد الملغاة والمعدّلة (مع إظهار سجل تعديل BOE الكامل موسوماً غير موحّد) |
| `get_legal_skill` | استرجاع/تحميل أدلة التفكير المجالية (`text_origin: reasoning_guide` — ليست نصًا نظاميًا ولا تُقتبس كحكم) |
| `get_regulation_source` | **مصدر حقيقة واحد**: للأنظمة ذات المتن الرسمي، تُرجع الميتاداتا الرسمية والرابط وإحصاءات المتن وفهرسًا هيكليًا مُولَّدًا آليًا (`text_origin: corpus_metadata_generated`) بلا ملخصات يدوية قديمة ولا `[يحتاج تحقق]`. أما المصادر بلا متن محلي فترجع ملخصها اليدوي (`hand_written_summary`) موسوماً صراحةً |
| `list_legal_domains` | قائمة المجالات والمصادر مع `catalog_counts` وتغطية المهارات وتوزيع مستويات الإسناد (لا `verified_count`) |
| `get_legal_brief` | مذكرة موحّدة من مهارة + نصوص + مخاطر مع شريط `status_banner` وبوابات الامتناع عند نقص الدليل أو هيمنة `[يحتاج تحقق]` |
| `get_legal_context` | حزمة ميتاداتا سريعة لمراجعة العقود (مهارة + مصدر + أنماط مخاطر العقد؛ للاقتباس الحرفي اتبعها بـ `search_legal_provision`) |
| `search_contract_risks` | بحث في مخاطر العقود (`saudi-contract-risk-dataset.csv` فقط، بـ 0 علامات `[يحتاج تحقق]`) مع `enforce_evidence` |
| `get_source_status` | حالة المصدر بصياغة عربية واضحة (`verification_status_explanation`) بلا مصطلحات داخلية خام |
| `report_source_issue` | تسجيل تقرير محلي بمشكلة في مصدر (معطَّل افتراضيًا؛ يتطلب `ENABLE_LOCAL_REPORTS=true`) |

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
| `pytest tests/ -q` | اختبارات آلية شاملة — حراسة تسجيل الأدوات، مصدر الحقيقة الواحد، بوابة النفاذ المؤجّل، عزل المواد الملغاة/المعدّلة، كاش FTS5 الدائم، فصل القواعد الخاصة عن التشريع السعودي، وحقن الأوامر |
| `strict_eval_runner.py` (بوابة صارمة إلزامية) | التقييم الذهبي الصارم على مسار المتن الحرفي (**66 حالة محجوبة** في `evals/strict/cases.json`): إجمالي **100% (66/66)** — يقيس `expected_article_id` (**83.3% Top-1 / 100% Top-3**)، صياغة غير معجمية (**92.9% / 100%**)، الامتناع الإلزامي (**100%**)، والقديم مقابل المعدّل (**100%**). يفشل الإصدار فورًا عند أي تسرب لنص معدّل/ملغى (`= 0`) أو مؤجّل النفاذ (`= 0`) أو إخلال بصدق الاستشهاد (`= 100%`) أو تراجع عن خط الأساس |
| `brief_eval_runner.py` (بوابة صارمة إلزامية — v0.8.0) | التقييم المزدوج للموجز القانوني (**26 حالة محجوبة** في `evals/strict/brief_cases.json`: 13 خارج النطاق + 6 عامّي قانوني + 6 مشروع/متعدد الأسئلة + رصد): بوابات صلبة `brief_oos_leak_count = 0` و`false_abstention_count = 0` و`slice_b_requirement_failure_count = 0` و`slice_c_requirement_failure_count = 0` و`governing_article_miss_count = 0` (إصابة المادة الحاكمة **11/11 = 100%**) مع فحص خط الأساس |
| `holdout_cases.json` (بوابة أمان وامتناع — 4.6) | مجموعة محجوبة صفرية اللمس (**48 حالة** في `evals/strict/holdout_cases.json`): تفرض 0 تسريب لنصوص معدّلة/ملغاة أو مؤجّلة النفاذ، و100% صدق استشهاد، و100% دقة امتناع (0 اقتباسات خاطئة) — دون قفل معدل النجاح الإجمالي (`44/48`) |
| حالات Phase A الذهبية + تقييم الانحدار القديم (`eval_runner.py`) | حراسة سلوكية إضافية لـ`stale-wins` + فحص انحدار ثانوي قديم على **104 أسئلة** بمسار الملخص اليدوي (مطابقة كلمات مفتاحية فقط — ليس المقياس الرئيسي ولا يقيس رقم المادة) |

**Evidence bundle:** `generate_release_evidence.py` ينتج `releases/<version>-evidence.json` —
مصدر الحقيقة المعلن لأي إصدار، وكل رقم فيه مسحوب من تشغيل فعلي
(git commit، عدّ manifests، pytest حقيقي، eval منفذة، بوابات مُثبتة سلوكياً).

---

## 📚 المحتوى | Content

| المجلد | المحتوى |
|--------|---------|
| `skills/` | **10 مهارات قانونية** (تضم `statement-of-claim` لصحيفة الدعوى القضائية — وتُضاف أمثلة الصحائف المجهّلة في التحديث القادم) — **9 من أصل 10 مهارات بلا فجوات**؛ كل ملف يبدأ بتنبيه أنه **دليل تفكير لا نص نظامي** |
| `catalog/` | سجل موحّد (`catalog.json`) بـ **54 مدخلًا** يفصل بين الصكوك السعودية الحرفية (`46`)، والملخص الوحيد (`zatca-e-invoicing`)، والقواعد الرياضية (`fifa-rstp`، `sports-law-saff`)، والمراجع (`5`)؛ مع فجوة تقنية وحيدة موثّقة (`vat-exec-regulations` لفساد ترميز RTL في ملفات PDF ZATCA) |
| `corpus/` | **46 ملف متن رسمي (45 مصدرًا تشغيليًا / 4,587 مادة: 4,127 نافذة + 176 مؤجَّلة النفاذ 2027-05-26 + 121 معدّلة مع سجل BOE الكامل + 163 ملغاة معزولة)** مسحوبة حرفيًا من BOE وMOJ وUQN وHRSD وSDAIA — مع `fetched_at` و`sha256` وفهرس محلي FTS5/BM25 بكاش دائم على القرص |
| `sources/` | **53 ملف مصدر/مرجع مصاحب** (`sources/<id>.md`)؛ لا تُقدَّم الملخصات اليدوية للأنظمة ذات المتن الرسمي عبر `get_regulation_source` (يُولَّد فهرس هيكلي من `corpus/` بدلاً منها) |
| `sources/manifests/` | **53 manifest JSON** (`20 field_tested`، `33 unverified`، و`0 verified` لحين المراجعة المهنية — لا ترقية صامتة) |
| `datasets/` | مجموعة مخاطر العقود التعاقدية [`saudi-contract-risk-dataset.csv`](saudi_legal_mcp/data/datasets/saudi-contract-risk-dataset.csv) (الملف الوحيد المقروء تشغيليًا، بـ 0 `[يحتاج تحقق]`)؛ ملفات المسودات القديمة `datasets/*.md` ومجلدات الأحكام غير المأهولة (`judicial-*`) خارج مسار الأدوات ومستبعدة من حزم التوزيع |
| `examples/` | 14 مثالًا تفاعليًا مع الأدوات + مسار `examples/statement-of-claim/` المجهّز لنماذج صحائف الدعوى في التحديث القادم |
| `prompts/` | نصوص التوجيه (الإجابة الآمنة، الصياغة المقيدة، الكشف عن المخاطر) |
| `scripts/` | `verify_release.py` · `generate_release_evidence.py` · `generate_manifests.py` · `validate_manifests.py` · `ingest_laws.py` (BOE / MOJ / UQN / HRSD PDF / SDAIA PDF) · `build_amendments.py` · `watch_uqn_rss.py` · `check_regulation_updates.py` · `measure_retrieval_perf.py` · والبقية |
| `tests/` | اختبارات آلية شاملة (بدون API خارجي) — تشمل بوابات الصدق والنفاذ المؤجّل، مصدر الحقيقة الواحد، عزل الملغى/المعدّل، كاش FTS5، كشف التغييرات، تغطية الموجات، و`tests/adversarial/` (حقن الأوامر ومنع استيراد HTTP/LLM) |
| `evals/` | **التقييم الذهبي الصارم الرئيسي** (`evals/strict/cases.json` + `evals/metrics/strict_eval_runner.py` — 66 حالة على `search_legal_provision`: إجمالي **100% (66/66)**، دقة المادة **83.3% Top-1 / 100% Top-3**، إعادة صياغة غير معجمية **92.9% / 100%**، امتناع **100%**، قديم/معدّل **100%**، **0** تسربات، **100%** صدق استشهاد) + **التقييم المزدوج للموجز** (`evals/strict/brief_cases.json` + `evals/metrics/brief_eval_runner.py` — 26 حالة: **0/13** تسريب OOS، **0** امتناع خاطئ، **6/6** حالات مشروعة ضمن `4000` حرف، **11/11** إصابة المادة الحاكمة) (التعريفات الكاملة في [evals/strict/README.md](evals/strict/README.md)) + فحص انحدار ثانوي قديم (`eval_runner.py`، 104 أسئلة كلمات مفتاحية بمسار الملخص) + سجل المراقبة `source-registry.json` (**51 مصدرًا**) |
| `releases/` | evidence bundles (`0.8.6-evidence.json`، `0.8.5-evidence.json`، `0.8.4-evidence.json`، `0.8.3-evidence.json`، `0.8.2-evidence.json`، `0.8.1-evidence.json`، `0.8.0`، `0.7.1`، `0.7.0`، `0.6.0`، `0.5.1`، `0.5.0`، `0.4.0`) — المصدر المعلن للحقائق لكل إصدار |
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
| خادم MCP | Docker + 3 أدوات + `.env` | Python مباشر + **9 أدوات**، بلا Docker وبلا مفاتيح |
| النص النظامي | ملخصات مرجعية فقط | **46 ملف متن حرفي (4,587 مادة رسمية: 4,127 نافذة + 176 مؤجَّلة النفاذ + 121 معدّلة مع سجل BOE + 163 ملغاة)** في `corpus/` مع `sha256` وفهرس FTS5/BM25 بكاش دائم (`P95 ≈ 31ms strict / ≈20ms holdout`) |
| الإسناد | روابط عامة | سجل موحّد `catalog.json` + مصدر حقيقة واحد + تصنيف صريح: `portal` / `law_document_url` / `direct_article_url` + كشف تغييرات متعدد المصادر |
| الضمان | — | بوابة إصدار صارمة + اختبارات آلية شاملة + تقييم ذهبي صارم على `search_legal_provision` (66 حالة: **100% (66/66)**، دقة المادة **83.3% Top-1 / 100% Top-3**، امتناع **100%**، **0** تسربات، **100%** صدق استشهاد) + 10 مهارات (9/10 بلا فجوات) |

إن كنت تريد اللصق اليدوي في المحادثة فالأصلي يكفيك;
وإن كنت تريد استرجاعًا موثّقًا عبر MCP فهذا المستودع.

---

## 🔗 الشكر | Credits

- النسخة الأصلية: [Samix2026/saudi-legal-ai-framework](https://github.com/Samix2026/saudi-legal-ai-framework)
- هذا المستودع: [SMSMy/saudi-legal-ai](https://github.com/SMSMy/saudi-legal-ai) — نواة استرجاع MCP محلية
