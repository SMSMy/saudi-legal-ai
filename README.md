# المنظومة القانونية السعودية للذكاء الاصطناعي — Saudi Legal AI MCP

[![Version](https://img.shields.io/badge/version-0.9.4-blue.svg)](https://github.com/SMSMy/saudi-legal-ai/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-stdio-blue.svg)](https://modelcontextprotocol.io)

خادم **MCP محلي خالص** للاسترجاع الحرفي الموثَّق من الأنظمة واللوائح السعودية — يعمل مع أي عميل MCP (`Claude Desktop`، `Cursor`، `Cline`، `Codex`، `Gemini CLI`، `OpenClaw` وغيرها) **بدون مفاتيح API، وبدون Docker، وبدون أي اتصال شبكي في مسار الاستعلام**.

> **تنبيه قانوني:** هذه الأداة للبحث الأولي فقط ولا تُعد استشارة قانونية؛ يُرجى مراجعة محامٍ مرخّص في المملكة العربية السعودية.
> **الإصدار الرسمي:** يُعتمد رقم semver في `pyproject.toml` فقط (حاليًا `0.9.4`؛ سجل الأدلة المحفوظ في [`releases/`](releases/)).

---

## نظرة سريعة بالأرقام

| البُعد | الحالة الموثَّقة في [`releases/0.9.4-evidence.json`](releases/0.9.4-evidence.json) |
|---|---|
| **المتون الرسمية (`corpus/`)** | **46** ملف متن رسمي (**4,591** مادة): **4,193** نافذة قابلة للاقتباس الآن (منها 7 أنظمة بنسخ رسمية موحّدة)، **176** مؤجّلة النفاذ حتى `2027-05-26`، **21** معدّلة تُعرض بسجل هيئة الخبراء غير الموحّد، و**201** ملغاة معزولة. |
| **الإحالات والمهارات** | **10** مهارات قانونية (**9/10** بلا فجوات) + فهرس إحالات متبادلة ثنائي الاتجاه (**1,554** مادة / **2,566** رابطًا / `0` روابط مكسورة). |
| **المحرك والأداء المحلي** | `Dual-Channel Light-Stem FTS5 v4` + `Okapi BM25` بكاش SQLite دائم: `P95 = 8.12ms` (نظام واحد)، `14.08ms` (بحث عابر للأنظمة)، وجلب مباشر `< 5ms`. |
| **التقييمات الصارمة** | الذهبي ([`evals/strict`](evals/strict/README.md)): **100% (68/68)** — دقة المادة **100% Top-1 / 100% Top-3**، إعادة الصياغة **92.9% / 100%** · الموجز: **26/26** (`12/12` مادة حاكمة) · `Holdout`: **47/50** و**31/32** بـ `0` تسربات و`100%` صدق استشهاد وامتناع. |
| **الاعتماديات** | Python فقط (`mcp<2.0.0`). حزمة إعادة الترتيب الدلالي `[semantic]` اختيارية ومغلقة افتراضيًا (`NoOpReranker`). |

---

## التركيب والتشغيل السريع

```bash
git clone https://github.com/SMSMy/saudi-legal-ai.git
cd saudi-legal-ai
python3 -m venv .venv
```

**تثبيت الحزمة:**
- Linux / macOS: `.venv/bin/pip install -e .`
- Windows (PowerShell): `.venv\Scripts\pip install -e .`

**التسجيل في أي عميل MCP (`stdio`):**
استخدم المسار التنفيذي `.venv/bin/saudi-legal-mcp` (أو `.venv\Scripts\saudi-legal-mcp.exe` على Windows) بدون متغيرات بيئة إضافية.

```json
{
  "mcpServers": {
    "saudi-legal": {
      "command": "/path/to/saudi-legal-ai/.venv/bin/saudi-legal-mcp",
      "args": []
    }
  }
}
```

<details>
<summary>مثال التسجيل عبر OpenClaw وحل خطأ <code>mcp 2.0</code></summary>

```bash
# Linux/macOS
openclaw mcp set saudi-legal '{"command":"'$(pwd)'/.venv/bin/saudi-legal-mcp","args":[]}'
# Windows (PowerShell)
openclaw mcp set saudi-legal '{"command":"'$(Get-Location)'\\.venv\\Scripts\\saudi-legal-mcp.exe","args":[]}'
openclaw mcp reload
```

إن ظهر `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` فبيئتك تحتوي `mcp 2.0`؛ أزله وأعد التثبيت:
`pip uninstall mcp && pip install -e .`

</details>

---

## أدوات MCP (7 أدوات افتراضية)

> **المسار الموصى به للوكيل:** ابدأ بـ `search_legal_provision` للاقتباس الحرفي، واستخدم `get_legal_article` عند معرفة رقم المادة، و`list_legal_domains` لاكتشاف المعرّفات الصالحة.

| الأداة | الدور |
|---|---|
| `search_legal_provision` | **الأداة الأساسية:** بحث حرفي في المتن النافذ لنظام واحد (`source_id`) أو عابر لكل الأنظمة (`source_id=None`) مع عزل الملغى والمعدّل والمؤجّل وإرجاع `quotes[]` و`related_articles[]`. |
| `get_legal_article` | جلب مباشر `O(1)` للنص الكامل غير المقتطع (حتى 10 مواد: أرقام، ترتيبي، مركّب، `مكرر`) مع الإحالات المتبادلة وعزل الحالات غير النافذة. |
| `get_legal_brief` | تجميع مذكرة قانونية مختصرة (`<= 4000` حرف) تدمج المهارة والنصوص ومخاطر العقود وأسئلة إيضاح مرتبطة بالمواد المقتبسة فقط. |
| `get_legal_skill` | استرجاع أدلة التفكير المجالية (`reasoning_guide` — ليست نصًا نظاميًا ولا تُقتبس كحكم). |
| `get_regulation_source` | بطاقة تعريف وفهرس هيكلي مُولَّد من المتن (`corpus_metadata_generated`) مع حالة المراجعة والحداثة والتحذيرات. |
| `list_legal_domains` | فهرس المجالات والمصادر بوضع مدمج `detail="compact"` (افتراضي) أو تفصيلي `detail="full"`. |
| `search_contract_risks` | بحث ثنائي اللغة (`query` عربي/إنجليزي + فلاتر) في أنماط مخاطر العقود مع فحص الأدلة `enforce_evidence`. |

*(الأداة الثامنة `report_source_issue` معطّلة افتراضيًا وتُسجَّل فقط عند تفعيل `ENABLE_LOCAL_REPORTS=true`.)*

---

## الإسناد وحدود الضمان

### تصنيف النصوص والروابط

| الوسم / الحقل | الدلالة |
|---|---|
| `official_verbatim` | نص مادة مسحوب حرفيًا من مصدر رسمي (`BOE` / `MOJ` / `UQN` / `HRSD` / `SDAIA`) مع `fetched_at` و`sha256`. |
| `corpus_metadata_generated` | بطاقة تعريف وفهرس هيكلي مُولَّد آليًا من المتن الرسمي في `get_regulation_source` (دون ملخصات قديمة). |
| `hand_written_summary` | ملخص بشري للمصادر التي لم يُسحب متنها بعد؛ لا يُقتبس كحكم نظامي. |
| `direct_article_url` / `law_document_url` / `portal` | تصنيف صريح لقوة الرابط (مادة مباشرة / وثيقة النظام كاملة / بوابة عامة)، مع إعلان صريح عند الغياب عبر `citation_note`. |

### ما يضمنه الخادم وما لا يضمنه

- **مضمون بنيويًا وبالاختبارات:** لا ادعاء بلا دليل (`evidence[]` أو `insufficient_evidence: true`)، عزل تام للمواد الملغاة والمعدّلة غير الموحّدة والأنظمة المؤجّلة (`2027-05-26`)، عدم وجود أي عميل شبكة أو SDK نموذج داخل `saudi_legal_mcp/`، وحماية مثبتة ضد حقن الأوامر (`tests/adversarial/`).
- **حد بنيوي صريح:** هذا خادم **استرجاع خالص** لا يملك سلطة على صياغة النموذج المستهلك لإجابته النهائية. قواعد الصياغة المقيدة مضمّنة في `docstrings` الأدوات وحقول JSON و`instructions` (المرجع الكامل: [`prompts/answer-drafting-discipline.md`](saudi_legal_mcp/data/prompts/answer-drafting-discipline.md))، لكن الالتزام النهائي يظل بيد النموذج المستهلك.

---

## التحقق وبوابة الإصدار

يمر كل إصدار عبر بوابة آلية موحّدة تفشل فورًا عند أي خرق:

```bash
python scripts/verify_release.py
```

<details>
<summary>تفاصيل البوابات الإحدى عشرة وحزمة الأدلة</summary>

1. **`generate_manifests.py --check` و`validate_manifests.py`:** تطابق `sha256` وصحة الـ54 manifest (`20 field_tested`، `34 unverified`، `0 verified` آليًا).
2. **بوابة `2.5` (`article_xrefs`):** تحقق من حتمية وتناظر `article_xrefs.json` (`broken_xrefs == 0`).
3. **بوابة `2.6` (`version sync`):** تطابق رقم الإصدار عبر `pyproject.toml` و`__init__.py` و`README.md` و`ROADMAP.md`.
4. **بوابة `2.7` (`validate_claim_examples.py`):** منع أي بيانات شخصية غير مجهّلة تحت `examples/statement-of-claim/`.
5. **`pytest tests/ -q`:** `534` اختبارًا محليًا تشمل اختبارات `stdio` الحقيقية، والحتمية، والاختبارات العدائية.
6. **بوابات التقييم (`4`، `4.5`، `4.6`، `4.7`):** التقييم الذهبي (`68/68`)، تقييم الموجز المزدوج (`26/26`)، ومجموعتا `holdout_cases.json` (`47/50`) و`holdout_v2.json` (`31/32`) ببوابات أمان وامتناع صلبة (`0` تسربات و`100%` صدق استشهاد).
7. **فحص الانحدار القديم (`eval_runner.py`):** تحذير ثانوي على `105` أسئلة كلمات مفتاحية عبر مسار الملخص اليدوي فقط.
8. **حزمة الأدلة (`generate_release_evidence.py`):** تولّد `releases/<version>-evidence.json` من تشغيل حي مربوط بـ`git_commit`.

</details>

---

## بنية المستودع

| المسار | المحتوى |
|---|---|
| `saudi_legal_mcp/` | خادم MCP ومحرك الاسترجاع (`fts.py`، `arabic_stem.py`، `xrefs.py`، `reranker.py`، ووحدات الموجز الأربع). |
| `saudi_legal_mcp/data/` | `corpus/` (46 متنًا رسميًا)، `catalog/` (`catalog.json`، `article_xrefs.json`، `clarifying_templates.json`)، `skills/` (10 مهارات)، `sources/`، `datasets/`، `prompts/`، `examples/`. |
| `scripts/` | أدوات السحب اليدوي المحلي (`ingest_laws.py`) وبناء الفهارس وبوابات التحقق وقياس الأداء. |
| `evals/` و`tests/` | مجموعات التقييم المحجوبة واختبارات الوحدة و`stdio` والاختبارات العدائية. |
| `releases/` | حزم الأدلة الموثّقة لكل إصدار، مع خطة وتفاصيل المراحل في [`ROADMAP.md`](ROADMAP.md). |

---

## English Summary

**Saudi Legal AI MCP** is a pure-local, zero-API-key, zero-Docker **Model Context Protocol (`stdio`)** retrieval server for Saudi statutes and implementing regulations.

- **Corpus & Trust:** 46 official verbatim files (4,591 articles: 4,193 currently operative, 176 deferred until `2027-05-26` fail-closed by default, 21 BOE amended with non-consolidated history notices, 201 canceled isolated) + bidirectional `article_xrefs.json` (1,554 articles / 2,566 edges, 0 broken).
- **Surface & Speed:** 7 focused MCP tools (`search_legal_provision`, `get_legal_article`, `get_legal_brief`, `get_legal_skill`, `get_regulation_source`, `list_legal_domains`, `search_contract_risks`), Dual-Channel Light-Stem FTS5 v4 + Okapi BM25 (`single P95 = 8.12ms`, `global P95 = 14.08ms`), and an optional offline `RerankerProtocol` (`NoOpReranker` default).
- **Verification:** `python scripts/verify_release.py` enforces 534 tests, strict golden eval (`100% (68/68)`), dual brief eval (`26/26`), two zero-touch holdout suites (`47/50` and `31/32` with `0` leaks and `100%` citation honesty), version sync, and PII anonymization checks.

---

## الفرق عن الإطار الأصلي

هذا المستودع مشتق من [Samix2026/saudi-legal-ai-framework](https://github.com/Samix2026/saudi-legal-ai-framework) (مهارات للنسخ اليدوي + خادم Docker بثلاث أدوات وملخصات فقط). طُوّر هنا إلى حزمة Python مباشرة بـ7 أدوات `stdio`، و46 متنًا حرفيًا رسميًا، وفهرس إحالات متبادلة، وبوابة إصدار وتقييمات محجوبة.

## المساهمة والترخيص

نرحب بالمساهمات (روابط وثائق رسمية، تحديثات سحب من داخل المملكة، حالات تقييم، أو تصحيحات إسناد) — راجع [`CONTRIBUTING.md`](CONTRIBUTING.md).

- الكود والمهارات مرخّصة تحت [MIT License](LICENSE) مع إلزام الإبقاء على إخلاء المسؤولية القانوني.
- النصوص النظامية الرسمية في `corpus/` تخضع لضوابط [`DATA-LICENSE`](DATA-LICENSE).
