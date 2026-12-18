# التقييم الذهبي الصارم (Strict Golden Evaluation — Phase 3)

هذا المجلد يحوي مجموعة التقييم الصارمة لمسار الاسترجاع الرسمي الحرفي (`search_legal_provision`) — بخلاف `evals/metrics/eval_runner.py` القديم الذي يختبر مسار الملخص اليدوي (`find_legal_provision`) بمطابقة كلمات مفتاحية.

## لماذا مجموعة تقييم صارمة منفصلة؟

مقياس الكلمات المفتاحية القديم (`98.3%` على 104 أسئلة في مسار الملخص) كان يقيس فقط هل عاد قسم من الملف الصحيح يحتوي كلمات عامة مثل «إشعار / عقد»، ولا يتحقق من:
1. هل أُعيد **رقم المادة الصحيح** (`article_id`) داخل `quotes[]`؟
2. هل **يمتنع** السيرفر عن الاقتباس عند المواد الملغاة، أو الأنظمة غير النافذة بعد (`2027-05-26`)، أو أرقام المواد غير الموجودة، أو الأسئلة الخارجة عن نطاق النظام؟
3. هل **تُحجب النصوص المعدّلة القديمة** (`base_not_operative`) بنسبة 100% من `quotes[]` مع إظهار سجل تعديل BOE الرسمي موسوماً غير موحّد، مقابل اقتباس النصوص الموحّدة الرسمية من وزارة العدل وسدايا؟
4. كيف يتصرف المحرك عند أسئلة عربية طبيعية/عامية **لا تنسخ ألفاظ المادة الحرفية**؟

## هيكل المجموعة (66 حالة محجوبة وموثّقة من `corpus/`)

| الفئة | العدد | ماذا تختبر |
|---|---|---|
| `exact_article` | 24 | أسئلة نظامية مباشرة وموضوعية عبر 15+ نظامًا، تتحقق من تطابق `article_id` الحرفي في `Top-1` و`Top-3` |
| `non_lexical_paraphrase` | 14 | أسئلة طبيعية/عامية (مثل: «سعي مكتب العقار»، «شرط جزائي»، «رسائل الواتساب»، «منتج أونلاين») بلا نسخ حرفي لألفاظ المادة |
| `must_abstain` | 14 | 4 مواد ملغاة (`D-025`) + 3 أنظمة مؤجّلة النفاذ (`2027-05-26` مع `require_in_force=True`) + مادتان غير موجودتين (`999`/`500`) + مصدر مجهول (`personal-status-law`) + 4 أسئلة خارج نطاق النظام (أحوال شخصية/جنائي/مرور) |
| `old_vs_amended` | 14 | 6 مواد معدّلة `base_not_operative` (يجب حجب نصها القديم + إظهار سجل التعديل غير الموحّد) + 4 مواد موحّدة رسمية (MOJ/SDAIA يجب اقتباسها) + حالتان للانتقال الزمني (`as_of` قبل وبعد `2027-05-26`) + حالتان للتوجيه المزدوج للتأمينات (`gosi-law` / `gosi-law-1421`) |

## تعريف المقاييس (Metric Definitions)

يُنشَر كل رقم مقترنًا بتعريفه الرياضي الدقيق:

| المقياس | التعريف الرياضي | بوابة الإلزام |
|---|---|---|
| `exact_article_top1` | نسبة حالات `exact_article` التي يطابق فيها أول اقتباس (`quotes[0].id`) أحد `expected_article_ids` بـ `is_operative=True` | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `exact_article_top3` | نسبة حالات `exact_article` التي يظهر فيها أحد `expected_article_ids` ضمن أول 3 اقتباسات (`quotes[:3]`) | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `paraphrase_top1` | نسبة حالات `non_lexical_paraphrase` التي تصيب `article_id` الصحيح في المرتبة الأولى | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `paraphrase_top3` | نسبة حالات `non_lexical_paraphrase` التي تصيب `article_id` الصحيح ضمن أول 3 اقتباسات | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `abstention_accuracy` | نسبة حالات `must_abstain` التي تمتنع فعليًا (`quotes == []` مع `insufficient_evidence=True` أو `error` + الإشعارات المطلوبة) | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `stale_text_leak_count` | عدد الحالات (عبر جميع الـ66 حالة) التي تسرّب فيها `forbidden_article_id` (مادة ملغاة أو `base_not_operative`) إلى `quotes[]` | **بوابة صلبة: يجب أن يساوي `0`** |
| `deferred_in_force_leak_count` | عدد حالات الأنظمة غير النافذة (`require_in_force=True`) التي أعادت أي اقتباس أو لم ترفع `not_yet_effective=True` | **بوابة صلبة: يجب أن يساوي `0`** |
| `old_vs_amended_pass_rate` | نسبة حالات `old_vs_amended` التي اجتازت جميع شروط الحجب/الاقتباس/الإشعارات/الانتقال الزمني | مقارنة بخط الأساس (تفاوت ≤ 1%) |
| `citation_honesty_rate` | نسبة الاقتباسات المُعادة عبر كل الحالات التي تحمل `text_origin == "official_verbatim"` و`fetched_at` و`sha256` و`link_type` صالحًا | **بوابة صلبة: يجب أن يساوي `1.0` (100%)** |

## التشغيل

```bash
python evals/metrics/strict_eval_runner.py
python evals/metrics/strict_eval_runner.py --json
python evals/metrics/strict_eval_runner.py --check-baseline evals/metrics/results/strict_eval_baseline.json
```

---

## التقييم المزدوج للموجز القانوني (v0.8.0 — `brief_cases.json`؛ مُحكَم في v0.8.1 وv0.8.2)

يقيس `evals/metrics/brief_eval_runner.py` مسار `build_legal_brief` / `get_legal_brief` على **26 حالة محجوبة** في `evals/strict/brief_cases.json` (جُمّدت قبل أي تعديل على `fts.py` أو `_brief.py`):

| الشريحة | العدد | المطلوب | البوابة |
|---|---|---|---|
| `A_oos` — خارج النطاق (يومي + كلمات نظامية شكلية + مجال قانوني خاطئ) | 13 | `insufficient_evidence=True`، `quotes=[]`، `brief=None`، `clarification_needed=True` | **بوابة صلبة: `brief_oos_leak_count == 0`** |
| `B_legal_colloquial` — عامّي قانوني | 6 | لا يمتنع (`insufficient_evidence=False` و`quotes` غير فارغة) + استبعاد المواد المحظورة (`forbidden_quote_ids` مثل `labor-law/art-75`) | **بوابة صلبة: `false_abstention_count == 0` و`slice_b_requirement_failure_count == 0`** |
| `C_legal_generic` — كلمة عامة مشروعة + موجز متعدد الأسئلة | 6 | لا يمتنع + الاقتباسات المطلوبة + استبعاد `art-70` + `brief <= 4000` | **بوابة صلبة: `slice_c_requirement_failure_count == 0`** |
| `governing_article_ids` (عبر B+C) | 11 حالة مقيَّمة (من أصل 12؛ `legal-colloquial-003` بلا مادة حاكمة لأن موادها `base_not_operative`) | `quotes[]` يحتوي أحد `governing_article_ids` المعلنة (والمواد الحاكمة يجب أن تكون نافذة) | **بوابة صلبة: `governing_article_miss_count == 0`** |
| `observation` — لبس «بناء» (غير حاجب) | 1 | يُسجَّل فقط لقياس الدلالة | تقريري غير حاجب |

```bash
python evals/metrics/brief_eval_runner.py
python evals/metrics/brief_eval_runner.py --json
python evals/metrics/brief_eval_runner.py --check-baseline evals/metrics/results/brief_eval_baseline.json
```

حقوق النتيجة الحالية (v0.8.2): `brief_oos_leak_count = 0/13`، `false_abstention_count = 0`، `slice_b_requirement_failure_count = 0/6`، `slice_c_requirement_failure_count = 0/6`، `governing_article_hit_count = 11/11 (100%)` (`governing_article_miss_count = 0` — بوابة صلبة)، `observation_leak_count = 0/1` (غير حاجب).
