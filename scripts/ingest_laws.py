"""
ingest_laws.py — explicit, local-only ingestion of Saudi law pages into corpus/.

This script is NOT imported by the retrieval server.  It is the only place in
the repository that performs network I/O for legal text, and it runs only when
a human invokes it.

Examples (from inside the Kingdom; BOE is blocked from GitHub CI):

    python scripts/ingest_laws.py --source labor-law
    python scripts/ingest_laws.py --source civil-transactions-law
    python scripts/ingest_laws.py --source pdpl --source pdpl-exec-regulations

Re-parsing a saved page (no network):

    python scripts/ingest_laws.py --source labor-law --input saved.html

Safety gate: a page is rejected if the parser finds no article structure, an
unexpectedly low article count, an empty in-force article, or HTML tags in the
article text.  Nothing is written unless the whole page passes.
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from saudi_legal_mcp.tools.article_numbers import parse_arabic_article_number  # noqa: E402
from saudi_legal_mcp.tools.change_detection import (  # noqa: E402
    extract_superseding_clause,
    normalize_law_status,
)

try:
    from bs4 import BeautifulSoup, Tag  # noqa: E402
except ImportError:  # pragma: no cover - optional ingest dependency
    print(
        "ERROR: beautifulsoup4 is required for ingestion.\n"
        "Install it with: pip install beautifulsoup4",
        file=sys.stderr,
    )
    raise SystemExit(2)

ALLOWED_HOSTS = {
    "laws.boe.gov.sa",
    "www.boe.gov.sa",
    "boe.gov.sa",
    "uqn.gov.sa",
    "www.uqn.gov.sa",
    "laws-gateway.moj.gov.sa",
    "laws.moj.gov.sa",
    "hrsd.gov.sa",
    "www.hrsd.gov.sa",
    "sdaia.gov.sa",
    "www.sdaia.gov.sa",
}

SOURCES: dict[str, dict[str, Any]] = {
    "labor-law": {
        "url": "https://www.hrsd.gov.sa/sites/default/files/2025-11/labor-law.pdf",
        "kind": "hrsd_statute_pdf",
        "title_ar": "نظام العمل",
        "instrument": "المرسوم الملكي م/51 بتاريخ 23/8/1426هـ وتعديلاته حتى م/44 بتاريخ 8/2/1446هـ (النسخة الموحّدة الرسمية — وزارة الموارد البشرية، نوفمبر 2025)",
        "publisher": "وزارة الموارد البشرية والتنمية الاجتماعية / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 240,
        "max_articles": 260,
    },
    "commercial-courts": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=5-3nY9odCRxj7FPBTXJG0Q",
        "document_url": "https://laws.moj.gov.sa/legislation/5-3nY9odCRxj7FPBTXJG0Q",
        "kind": "moj",
        "title_ar": "نظام المحاكم التجارية",
        "instrument": "المرسوم الملكي م/93 بتاريخ 15/10/1441هـ وتعديلاته حتى م/191 بتاريخ 29/11/1444هـ (النسخة الموحّدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 85,
        "max_articles": 110,
    },
    "companies-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/a8376aea-1bc3-49d4-9027-aed900b555af/1",
        "kind": "boe",
        "title_ar": "نظام الشركات",
        "instrument": "المرسوم الملكي م/132 بتاريخ 1/12/1443هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 270,
        "max_articles": 292,
    },
    "arbitration-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=b_jI6RVZmizpiPSUSqLs7g",
        "document_url": "https://laws.moj.gov.sa/legislation/b_jI6RVZmizpiPSUSqLs7g",
        "kind": "moj",
        "title_ar": "نظام التحكيم",
        "instrument": "المرسوم الملكي م/34 بتاريخ 24/5/1433هـ وتعديلاته حتى م/21 بتاريخ 26/1/1447هـ (النسخة الموحّدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 50,
        "max_articles": 65,
    },
    "e-commerce-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/360de590-0286-4fa5-a243-aa9100c31979/1",
        "kind": "boe",
        "title_ar": "نظام التجارة الإلكترونية",
        "instrument": "المرسوم الملكي م/126 لعام 1440هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 20,
        "max_articles": 32,
    },
    "pdpl": {
        "url": "https://sdaia.gov.sa/ar/SDAIA/about/Documents/PersonalData.pdf",
        "kind": "sdaia_pdf",
        "title_ar": "نظام حماية البيانات الشخصية",
        "instrument": "المرسوم الملكي م/19 بتاريخ 9/2/1443هـ المعدّل بالمرسوم الملكي م/148 بتاريخ 5/9/1444هـ (النسخة الموحّدة الرسمية من سدايا)",
        "publisher": "الهيئة السعودية للبيانات والذكاء الاصطناعي (سدايا)",
        "min_articles": 38,
        "max_articles": 50,
    },
    "evidence-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/2716057c-c097-4bad-8e1e-ae1400c678d5/1",
        "kind": "boe",
        "title_ar": "نظام الإثبات",
        "instrument": "المرسوم الملكي م/43 بتاريخ 26/5/1443هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 120,
        "max_articles": 140,
    },
    "bankruptcy-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=-FF20eK5iu1hvvKJe5GZVQ",
        "document_url": "https://laws.moj.gov.sa/legislation/-FF20eK5iu1hvvKJe5GZVQ",
        "kind": "moj",
        "title_ar": "نظام الإفلاس",
        "instrument": "المرسوم الملكي م/50 بتاريخ 28/5/1439هـ وتعديلاته حتى م/89 بتاريخ 9/7/1441هـ (النسخة الموحّدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 220,
        "max_articles": 245,
    },
    "whistleblower-protection": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/6c421c5c-c137-442e-a854-b12200c46ffe/1",
        "kind": "boe",
        "title_ar": "نظام حماية المبلغين والشهود والخبراء والضحايا",
        "instrument": "المرسوم الملكي م/148 بتاريخ 8/8/1445هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 30,
        "max_articles": 45,
    },
    "enforcement-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/67dd54bc-c33a-48c8-8356-b44700a9ab55/1",
        "kind": "boe",
        "title_ar": "نظام التنفيذ",
        "instrument": "المرسوم الملكي م/237 بتاريخ 3/11/1447هـ (يحل محل م/53 لعام 1433هـ)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 55,
        "max_articles": 80,
    },
    "pleadings-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=sSe-gyvwrajdndY5P08WZg",
        "document_url": "https://laws.moj.gov.sa/legislation/sSe-gyvwrajdndY5P08WZg",
        "kind": "moj",
        "title_ar": "نظام المرافعات الشرعية",
        "instrument": "المرسوم الملكي م/1 بتاريخ 22/1/1435هـ وتعديلاته حتى م/191 بتاريخ 29/11/1444هـ (النسخة الموحّدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 225,
        "max_articles": 260,
    },
    "civil-transactions-law": {
        "url": "https://uqn.gov.sa/details?p=23125",
        "kind": "uqn",
        "title_ar": "نظام المعاملات المدنية",
        "instrument": "المرسوم الملكي م/191 بتاريخ 29/11/1444هـ",
        "publisher": "جريدة أم القرى",
        "min_articles": 700,
        "max_articles": 730,
    },
    "pdpl-exec-regulations": {
        "url": "https://uqn.gov.sa/details?p=23595",
        "kind": "uqn",
        "title_ar": "اللائحة التنفيذية لنظام حماية البيانات الشخصية",
        "instrument": "قرار رئيس مجلس إدارة سدايا رقم (298/م/ق) بتاريخ 1445/2/22هـ",
        "publisher": "جريدة أم القرى",
        "min_articles": 30,
        "max_articles": 60,
    },
    "judicial-costs-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/3e368087-7b31-46e7-8005-ada100b8f703/1",
        "kind": "boe",
        "title_ar": "نظام التكاليف القضائية",
        "instrument": "المرسوم الملكي م/16 بتاريخ 30/1/1443هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 18,
        "max_articles": 30,
    },
    "judicial-costs-exec-reg": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/d7e8efd3-4021-4413-8255-ae7c00f190de/1",
        "kind": "boe",
        "title_ar": "اللائحة التنفيذية لنظام التكاليف القضائية",
        "instrument": "قرار مجلس الوزراء رقم (519) بتاريخ 11/9/1443هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 12,
        "max_articles": 25,
    },
    "commercial-courts-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=AOQoW16lDlm3PYZCshWpNw",
        "document_url": "https://laws.moj.gov.sa/legislation/AOQoW16lDlm3PYZCshWpNw",
        "kind": "moj",
        "title_ar": "اللائحة التنفيذية لنظام المحاكم التجارية",
        "instrument": "قرار وزير العدل رقم (8344) بتاريخ 26/10/1441هـ",
        "publisher": "وزارة العدل",
        "min_articles": 260,
        "max_articles": 300,
    },
    "pleadings-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=3PpcH7Pox63dH0Jw82s-UA",
        "document_url": "https://laws.moj.gov.sa/legislation/3PpcH7Pox63dH0Jw82s-UA",
        "kind": "moj",
        "title_ar": "اللوائح التنفيذية لنظام المرافعات الشرعية",
        "instrument": "قرار وزير العدل رقم (39933) بتاريخ 19/5/1435هـ وتعديلاتها (حتى قرار 512 بتاريخ 5/1/1445هـ)",
        "publisher": "وزارة العدل",
        "min_articles": 600,
        "max_articles": 680,
    },
    "enforcement-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=x_FJkA-Ltfan7NZMbMf60Q",
        "document_url": "https://laws.moj.gov.sa/legislation/x_FJkA-Ltfan7NZMbMf60Q",
        "kind": "moj",
        "title_ar": "اللائحة التنفيذية لنظام التنفيذ ١٤٤٨هـ",
        "instrument": "قرار وزير العدل رقم (617) بتاريخ 7/5/1448هـ",
        "publisher": "وزارة العدل",
        "min_articles": 45,
        "max_articles": 70,
    },
    "labor-exec-reg": {
        "url": "https://www.hrsd.gov.sa/sites/default/files/2025-04/%D8%A7%D9%84%D9%84%D8%A7%D8%A6%D8%AD%D8%A9%20%D8%A7%D9%84%D8%AA%D9%86%D9%81%D9%8A%D8%B0%D9%8A%D8%A9%20%D9%84%D9%86%D8%B8%D8%A7%D9%85%20%D8%A7%D9%84%D8%B9%D9%85%D9%84%20%D9%88%D9%85%D9%84%D8%AD%D9%82%D8%A7%D8%AA%D9%87%D8%A7.pdf",
        "kind": "hrsd_pdf",
        "title_ar": "اللائحة التنفيذية لنظام العمل وملحقاتها",
        "instrument": "قرار وزير الموارد البشرية والتنمية الاجتماعية رقم (115921) بتاريخ 19/8/1446هـ (نسخة أبريل 2025)",
        "publisher": "وزارة الموارد البشرية والتنمية الاجتماعية",
        "min_articles": 40,
        "max_articles": 55,
    },
    "labor-inspection-reg": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/c0469b2e-535b-43ca-a5a8-a9a700f2c095/1",
        "kind": "boe",
        "title_ar": "اللائحة التنفيذية لضبط أعمال تفتيش العمل وتنظيمها",
        "instrument": "قرار مجلس الوزراء رقم (264) بتاريخ 14/8/1428هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 18,
        "max_articles": 30,
    },
    "gosi-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/eaee8a20-3a54-4aaf-b0d9-b1ad00998962/1",
        "kind": "boe",
        "title_ar": "نظام التأمينات الاجتماعية",
        "instrument": "المرسوم الملكي م/273 بتاريخ 26/12/1445هـ (نافذ من 2024-07-03 للمشتركين الجدد)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 55,
        "max_articles": 75,
    },
    "gosi-exec-reg": {
        "url": "https://www.uqn.gov.sa/details?p=25240",
        "kind": "uqn",
        "title_ar": "اللائحة التنفيذية لنظام التأمينات الاجتماعية",
        "instrument": "قرار وزير المالية رئيس مجلس إدارة التأمينات رقم (230/تأمينات) بتاريخ 26/12/1445هـ",
        "publisher": "جريدة أم القرى",
        "published_at": "2024-07-05",
        "published_hijri": "1445-12-29",
        "min_articles": 100,
        "max_articles": 115,
    },
    "gosi-law-1421": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/8ff3cd90-e466-4bf9-a071-a9a700f2a70d/1",
        "kind": "boe",
        "title_ar": "نظام التأمينات الاجتماعية 1421هـ",
        "instrument": "المرسوم الملكي م/33 بتاريخ 3/9/1421هـ وتعديلاته (ساري للمشتركين القائمين قبل 2024-07-03)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 65,
        "max_articles": 80,
    },
    "saned-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/c331efa7-58ec-48c9-b70e-a9a700f2ba82/1",
        "kind": "boe",
        "title_ar": "نظام التأمين ضد التعطل عن العمل",
        "instrument": "المرسوم الملكي م/18 بتاريخ 12/3/1435هـ وتعديلاته",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 24,
        "max_articles": 35,
    },
    "real-estate-registration-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=R6fIk9qPUhuhF88Guk0ElQ",
        "document_url": "https://laws.moj.gov.sa/legislation/R6fIk9qPUhuhF88Guk0ElQ",
        "kind": "moj",
        "title_ar": "نظام التسجيل العيني للعقار",
        "instrument": "المرسوم الملكي م/91 بتاريخ 19/9/1443هـ وتعديلاته حتى م/123 بتاريخ 10/6/1447هـ (النسخة الموحّدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 35,
        "max_articles": 48,
    },
    "real-estate-registration-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=BYdqpHdqmwrPxK4Ztzcuyw",
        "document_url": "https://laws.moj.gov.sa/legislation/BYdqpHdqmwrPxK4Ztzcuyw",
        "kind": "moj",
        "title_ar": "اللائحة التنفيذية لنظام التسجيل العيني للعقار",
        "instrument": "قرار مجلس إدارة الهيئة العامة للعقار رقم (20/1/ت/22)",
        "publisher": "وزارة العدل / الهيئة العامة للعقار",
        "min_articles": 45,
        "max_articles": 60,
    },
    "unit-ownership-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/d19fbfe8-6517-4e8b-b06a-b09000cefe1b/1",
        "kind": "boe",
        "title_ar": "نظام ملكية الوحدات العقارية وفرزها وإدارتها",
        "instrument": "المرسوم الملكي م/85 بتاريخ 2/7/1441هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 28,
        "max_articles": 40,
    },
    "unit-ownership-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=WI7DvWXdAUlTbxUcmor2cQ",
        "document_url": "https://laws.moj.gov.sa/legislation/WI7DvWXdAUlTbxUcmor2cQ",
        "kind": "moj",
        "title_ar": "اللائحة التنفيذية لنظام ملكية الوحدات العقارية وفرزها وإدارتها",
        "instrument": "قرار وزير الشؤون البلدية والقروية والإسكان رقم (168)",
        "publisher": "وزارة العدل / الهيئة العامة للعقار",
        "min_articles": 35,
        "max_articles": 50,
    },
    "real-estate-brokerage-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/f1bfd1f1-0c50-468e-b9a5-aeee008e493a/1",
        "kind": "boe",
        "title_ar": "نظام الوساطة العقارية",
        "instrument": "المرسوم الملكي م/130 بتاريخ 30/11/1443هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 20,
        "max_articles": 30,
    },
    "off-plan-sales-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/99613e6a-6b85-423c-87af-b0ec00b4633e/1",
        "kind": "boe",
        "title_ar": "نظام بيع وتأجير مشروعات عقارية على الخارطة",
        "instrument": "المرسوم الملكي م/44 بتاريخ 10/3/1445هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 25,
        "max_articles": 38,
    },
    "non-saudi-property-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/a1bdadb5-c518-48bb-a1d0-b33000e66fd1/1",
        "kind": "boe",
        "title_ar": "نظام تملك غير السعوديين للعقار",
        "instrument": "المرسوم الملكي م/14 بتاريخ 19/1/1447هـ (14/07/2025م)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 12,
        "max_articles": 22,
    },
    "vat-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/f98f4238-0289-4891-8a22-a9a700f1f538/1",
        "kind": "boe",
        "title_ar": "نظام ضريبة القيمة المضافة",
        "instrument": "المرسوم الملكي م/113 بتاريخ 2/11/1438هـ وتعديلاته (بما فيها الأمر الملكي أ/638 بتاريخ 15/10/1441هـ)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 45,
        "max_articles": 60,
    },
    "rett-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/eef585a5-c63a-4906-a951-b208009b3eff/1",
        "kind": "boe",
        "title_ar": "نظام ضريبة التصرفات العقارية",
        "instrument": "المرسوم الملكي م/84 بتاريخ 19/3/1446هـ (22/09/2024م)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 15,
        "max_articles": 28,
    },
    "copyright-law": {
        "url": "https://www.uqn.gov.sa/details?p=28845",
        "kind": "uqn",
        "title_ar": "نظام حقوق المؤلف",
        "instrument": "نظام حقوق المؤلف الجديد (جريدة أم القرى p=28845، نشر 1447/08/25هـ الموافق 2026-02-13م — يحل محل م/41 لعام 1424هـ)",
        "publisher": "جريدة أم القرى",
        "published_at": "2026-02-13",
        "published_hijri": "1447-08-25",
        "effective_on_iso": "2026-08-12",
        "effective_note": "يُعمل بالنظام بعد 180 يومًا من تاريخ نشره (المادة 61) ويحل محل م/41 لعام 1424هـ (المادة 59).",
        "min_articles": 55,
        "max_articles": 68,
    },
    "trademarks-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/b2d0decd-a691-45b9-9af0-a9a700f1e86f/1",
        "kind": "boe",
        "title_ar": "قانون (نظام) العلامات التجارية لدول مجلس التعاون لدول الخليج العربية",
        "instrument": "المرسوم الملكي م/51 بتاريخ 26/7/1435هـ وتعديلاته",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 45,
        "max_articles": 60,
    },
    "patents-law-1425": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/6cfde53b-e803-49be-b2c6-a9a700f1c434/1",
        "kind": "boe",
        "title_ar": "نظام براءات الاختراع والتصميمات التخطيطية للدارات المتكاملة والأصناف النباتية والنماذج الصناعية",
        "instrument": "المرسوم الملكي م/27 بتاريخ 29/5/1425هـ وتعديلاته (ساري خلال الفترة الانتقالية قبل نفاذ أنظمة 1448هـ)",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 58,
        "max_articles": 75,
    },
    "patents-utility-models-law": {
        "url": "https://www.uqn.gov.sa/decisions-and-regulations/4002498",
        "kind": "uqn",
        "title_ar": "نظام براءات الاختراع ونماذج المنفعة",
        "instrument": "جريدة أم القرى — معرف 4002498 (نشر 1448/06/17هـ الموافق 2026-11-27م)",
        "publisher": "جريدة أم القرى",
        "published_at": "2026-11-27",
        "published_hijri": "1448-06-17",
        "effective_on_iso": "2027-05-26",
        "effective_note": "يُعمل بالنظام بعد مضي 180 يومًا من تاريخ نشره في الجريدة الرسمية (المادة 69).",
        "min_articles": 62,
        "max_articles": 75,
    },
    "plant-varieties-law": {
        "url": "https://www.uqn.gov.sa/decisions-and-regulations/4002500",
        "kind": "uqn",
        "title_ar": "نظام الأصناف النباتية الجديدة",
        "instrument": "جريدة أم القرى — معرف 4002500 (نشر 1448/06/17هـ الموافق 2026-11-27م)",
        "publisher": "جريدة أم القرى",
        "published_at": "2026-11-27",
        "published_hijri": "1448-06-17",
        "effective_on_iso": "2027-05-26",
        "effective_note": "يُعمل بالنظام بعد مضي 180 يومًا من تاريخ نشره في الجريدة الرسمية (المادة 59).",
        "min_articles": 52,
        "max_articles": 65,
    },
    "designs-law": {
        "url": "https://www.uqn.gov.sa/decisions-and-regulations/4002502",
        "kind": "uqn",
        "title_ar": "نظام التصاميم",
        "instrument": "جريدة أم القرى — معرف 4002502 (نشر 1448/06/17هـ الموافق 2026-11-27م)",
        "publisher": "جريدة أم القرى",
        "published_at": "2026-11-27",
        "published_hijri": "1448-06-17",
        "effective_on_iso": "2027-05-26",
        "effective_note": "يُعمل بالنظام بعد مضي 180 يومًا من تاريخ نشره في الجريدة الرسمية (المادة 48).",
        "min_articles": 45,
        "max_articles": 52,
    },
    "commercial-agency-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/b19a8aa6-7b50-43f0-ab8c-a9a700f1a446/1",
        "kind": "boe",
        "title_ar": "نظام الوكالات التجارية",
        "instrument": "المرسوم الملكي رقم 11 بتاريخ 20/2/1382هـ وتعديلاته",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 5,
        "max_articles": 15,
    },
    "e-transactions-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/6f509360-2c39-4358-ae2a-a9a700f2ed16/1",
        "kind": "boe",
        "title_ar": "نظام التعاملات الإلكترونية",
        "instrument": "المرسوم الملكي م/18 بتاريخ 8/3/1428هـ وتعديلاته",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 25,
        "max_articles": 40,
    },
    "competition-law": {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/e3605c0d-ef87-4cff-b5da-aa3f0102bbb4/1",
        "kind": "boe",
        "title_ar": "نظام المنافسة",
        "instrument": "المرسوم الملكي م/75 بتاريخ 29/6/1440هـ",
        "publisher": "هيئة الخبراء بمجلس الوزراء",
        "min_articles": 22,
        "max_articles": 35,
    },
    "legal-profession-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=PP5rr6HnHC8skiEH5baGkg",
        "document_url": "https://laws.moj.gov.sa/legislation/PP5rr6HnHC8skiEH5baGkg",
        "kind": "moj",
        "title_ar": "نظام المحاماة",
        "instrument": "المرسوم الملكي م/38 بتاريخ 28/7/1422هـ وتعديلاته (النسخة الموحدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 45,
        "max_articles": 68,
    },
    "legal-profession-exec-reg": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=5huwCrAuvCK62BbuXv7fjg",
        "document_url": "https://laws.moj.gov.sa/legislation/5huwCrAuvCK62BbuXv7fjg",
        "kind": "moj",
        "title_ar": "اللائحة التنفيذية لنظام المحاماة ١٤٤٦هـ",
        "instrument": "قرار وزير العدل رقم (676) بتاريخ 19/4/1446هـ",
        "publisher": "وزارة العدل",
        "min_articles": 75,
        "max_articles": 110,
    },
    "sports-law": {
        "url": "https://www.uqn.gov.sa/details?p=28707",
        "kind": "uqn",
        "title_ar": "نظام الرياضة",
        "instrument": "المرسوم الملكي م/121 بتاريخ 10/6/1447هـ (قرار مجلس الوزراء 414 بتاريخ 4/6/1447هـ — جريدة أم القرى p=28707)",
        "publisher": "جريدة أم القرى",
        "published_at": "2025-12-12",
        "published_hijri": "1447-06-21",
        "effective_on_iso": "2026-06-10",
        "effective_note": "يُعمل بالنظام بعد مضي 180 يومًا من تاريخ نشره في الجريدة الرسمية (المادة 97 — نافذ منذ 2026-06-10م)، ويحل محل النظام الأساسي للاتحادات الرياضية واللجنة الأولمبية م/55 لعام 1407هـ (المادة 96).",
        "min_articles": 85,
        "max_articles": 110,
    },
    "aml-law": {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=Pks9qcrIXuX5Lae5DxuqhA",
        "document_url": "https://laws.moj.gov.sa/legislation/Pks9qcrIXuX5Lae5DxuqhA",
        "kind": "moj",
        "title_ar": "نظام مكافحة غسل الأموال",
        "instrument": "المرسوم الملكي م/20 بتاريخ 5/2/1439هـ وتعديلاته (النسخة الموحدة عبر بوابة العدل)",
        "publisher": "وزارة العدل / هيئة الخبراء بمجلس الوزراء",
        "min_articles": 40,
        "max_articles": 65,
    },
}

_WS_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")


def clean_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("\u00ad", "").replace("\u0640", "").replace("\u200f", "")
    value = value.replace("\u00a0", " ")
    return _WS_RE.sub(" ", value).strip()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def corpus_content_sha256(
    articles: list[dict],
    *,
    law_status: Optional[str] = None,
    issuance_tools: Optional[list[dict]] = None,
    statute_version_id: Optional[str] = None,
    change_decree: Optional[dict] = None,
) -> str:
    """Stable digest of law-level status + issuance tools + version metadata +
    article content, status, text_status, amendment_history hash, and links
    (ignores fetch timestamps).

    Including `law_status`, `issuance_tools`, `statute_version_id`,
    `change_decree`, and `amendment_history_sha256` guarantees that a law-level
    cancellation, a new MOJ revision, a newly attached decree, or a new
    amendment/repeal popup ALWAYS changes the digest and creates a tracked
    version instead of being silently treated as unchanged.
    """
    payload: dict = {
        "law_status": law_status,
        "issuance_tools": issuance_tools or [],
        "articles": [
            {
                "article_key": a.get("article_key"),
                "article": a.get("article"),
                "text_sha256": a.get("sha256"),
                "status": a.get("status"),
                "text_status": a.get("text_status"),
                "amendment_history_sha256": (
                    sha256_text(a["amendment_history"])
                    if a.get("amendment_history")
                    else None
                ),
                "article_url": a.get("article_url"),
            }
            for a in articles
        ],
    }
    if statute_version_id is not None:
        payload["statute_version_id"] = statute_version_id
    if change_decree is not None:
        payload["change_decree"] = change_decree
    return sha256_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def extract_boe_law_metadata(soup: BeautifulSoup, base_url: str) -> dict:
    """Extract law-level metadata from BOE's `.system_info` block:
    title, issue date, publication date, law status (ساري/ملغي/...), and
    issuance tools (Royal Decree / Cabinet Resolution + Viewer URLs)."""
    meta: dict = {
        "title_ar": None,
        "issued_at_raw": None,
        "published_at_raw": None,
        "law_status_ar": None,
        "law_status": "unknown",
        "issuance_tools": [],
    }
    info = soup.select_one(".system_info")
    if info is None:
        return meta

    for block in info.find_all("div", recursive=False):
        label_el = block.find("label")
        if label_el is None:
            continue
        label = clean_text(label_el.get_text(" ", strip=True))
        if label == "الاسم":
            span = block.find("span")
            if span:
                meta["title_ar"] = clean_text(span.get_text(" ", strip=True)) or None
        elif label == "تاريخ الإصدار":
            span = block.find("span")
            if span:
                meta["issued_at_raw"] = clean_text(span.get_text(" ", strip=True)) or None
        elif label == "تاريخ النشر":
            span = block.find("span")
            if span:
                meta["published_at_raw"] = clean_text(span.get_text(" ", strip=True)) or None
        elif label == "الحالة":
            span = block.find("span")
            if span:
                raw = clean_text(span.get_text(" ", strip=True)) or None
                meta["law_status_ar"] = raw
                meta["law_status"] = normalize_law_status(raw)
        elif "أدوات إصدار" in label:
            tools: list[dict] = []
            for li in block.find_all("li"):
                a = li.find("a", href=True)
                text = clean_text(li.get_text(" ", strip=True))
                if not text:
                    continue
                tools.append({
                    "label": text,
                    "viewer_url": urljoin(base_url, str(a["href"])) if a else None,
                })
            meta["issuance_tools"] = tools
    return meta


def fetch(url: str, timeout: int = 90) -> bytes:
    host = urlparse(url).netloc.lower()
    if host not in ALLOWED_HOSTS:
        raise SystemExit(f"Refusing to fetch non-allowlisted host: {host}")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36"
        ),
        "Accept-Language": "ar,en;q=0.8",
    }
    if host == "laws-gateway.moj.gov.sa":
        headers["Accept"] = "application/json, text/plain, */*"
        headers["Origin"] = "https://laws.moj.gov.sa"
        headers["Referer"] = "https://laws.moj.gov.sa/"
    request = Request(url, headers=headers)
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - allowlist checked
        final_host = urlparse(response.geturl()).netloc.lower()
        if final_host not in ALLOWED_HOSTS:
            raise SystemExit(f"Redirected outside allowlist: {final_host}")
        data = response.read(6_000_000)
    if len(data) >= 6_000_000:
        raise SystemExit("Page exceeds 6 MB limit; refusing to ingest.")
    return data


def _is_article_heading(text: str) -> bool:
    cleaned = clean_text(text)
    return cleaned.startswith("المادة") or bool(
        re.match(r"^مادة\s*\(\s*[0-9٠-٩]", cleaned)
    )


def _first_article_heading(item: Tag) -> Optional[str]:
    for heading in item.find_all("h3"):
        text = clean_text(heading.get_text(" ", strip=True))
        if _is_article_heading(text):
            return text
    return None


def _direct_html_containers(item: Tag) -> list[Tag]:
    """Return HTMLContainer nodes that are current text, not amendment popups."""
    containers: list[Tag] = []
    for node in item.find_all("div", class_="HTMLContainer"):
        if node.find_parent(class_="popup-list") is not None:
            continue
        if node.find_parent(class_="article_btns") is not None:
            continue
        containers.append(node)
    return containers


def _popup_text(item: Tag) -> Optional[str]:
    popup = item.select_one(".popup-list")
    if popup is None:
        return None
    text = clean_text(popup.get_text("\n", strip=True))
    return text or None


def _article_url(item: Tag, base_url: str) -> Optional[str]:
    for link in item.find_all("a", href=True):
        href = str(link.get("href", ""))
        if "/Viewer/" not in href:
            continue
        if link.find_parent(class_="popup-list") is not None:
            continue
        return urljoin(base_url, href)
    return None


def _chapter_for(item: Tag) -> Optional[str]:
    for heading in item.find_all_previous("h3"):
        text = clean_text(heading.get_text(" ", strip=True))
        if not text:
            continue
        if text.startswith(("الباب", "الفصل", "الفرع", "القسم")):
            return text
        if _is_article_heading(text):
            # We reached the previous article before a structural heading.
            continue
    return None


_INSTRUCTION_MARKERS = (
    "ليكون النص",
    "لتكون بالنص",
    "ليكون بالنص",
    "إضافة مادة",
    "أضيفت هذه المادة",
)


def extract_operative_text(text: str) -> tuple[str, Optional[str]]:
    """Extract the article text from a BOE amendment/add instruction.

    Some BOE pages expose an added article as:
        "- إضافة مادة تحمل الرقم (...) ليكون النص كالآتي: " النص " ..."
    Storing that instruction as the article text is wrong even though its hash
    is stable.  This function returns (operative_text, amendment_note).  If no
    instruction shape is found, it returns the original text unchanged.
    """
    cleaned = clean_text(text)
    if not any(marker in cleaned for marker in _INSTRUCTION_MARKERS):
        return cleaned, None

    markers = (
        "بالنص الآتي:",
        "بالنص الآتي :",
        "النص كالآتي:",
        "النص كالآتي :",
        "ليكون النص كالآتي:",
        "لتكون بالنص الآتي:",
        "ليكون النص كالآتي :",
        "لتكون بالنص الآتي :",
    )
    start = -1
    for marker in markers:
        idx = cleaned.find(marker)
        if idx != -1:
            start = idx + len(marker)
            break
    if start == -1:
        return cleaned, None

    quote_start = -1
    for quote in ('"', "“", "«"):
        idx = cleaned.find(quote, start)
        if idx != -1 and (quote_start == -1 or idx < quote_start):
            quote_start = idx
    if quote_start == -1:
        return cleaned, None

    quote_end = -1
    for quote in ('"', "”", "»"):
        idx = cleaned.rfind(quote)
        if idx > quote_start:
            quote_end = max(quote_end, idx)
    if quote_end == -1:
        return cleaned, None

    operative = clean_text(cleaned[quote_start + 1:quote_end]).lstrip("- ").strip()
    if len(operative) < 20:
        return cleaned, None
    if any(marker in operative for marker in ("ليكون النص", "لتكون بالنص", "إضافة مادة")):
        return cleaned, None
    return operative, cleaned


def _instrument_history(history: Optional[str]) -> list[dict]:
    if not history:
        return []
    found: list[dict] = []
    pattern = re.compile(
        r"(?:المرسوم الملكي|مرسوم ملكي|الأمر الملكي|أمر ملكي|قرار)[^()]{0,40}?(?:رقم\s*)?"
        r"\(\s*([^)]+?)\s*\)[^()]{0,40}?"
        r"(?:وتاريخ|الصادر بتاريخ|بتاريخ)\s*"
        r"([0-9]{1,4}\s*/\s*[0-9]{1,2}\s*/\s*[0-9]{1,4})(?:\s*هـ?)?"
    )
    for match in pattern.finditer(history):
        instrument = re.sub(r"\s*/\s*", "/", clean_text(match.group(1)))
        date = re.sub(r"\s*/\s*", "/", clean_text(match.group(2)))
        parts = date.split("/")
        if len(parts) == 3 and len(parts[0]) <= 2 and len(parts[2]) >= 4:
            # BOE uses both Y/M/D and D/M/Y; store Y/M/D consistently.
            date = "/".join((parts[2], parts[1], parts[0]))
        item = {"instrument": instrument, "date": date}
        if item not in found:
            found.append(item)
    return found


def _parse_boe_heading_number(title: str) -> Optional[str]:
    """Parse a BOE article heading into a canonical article string, supporting
    standard Arabic ordinals, GCC parenthesized numbers (`مادة (1) تعريفات:` -> `'1'`),
    and `مكرر` suffixes (e.g. `المادة الثامنة والخمسون مكرر :` -> `'58 مكرر'`)."""
    head = clean_text(title.split(":")[0]).strip(" :،-.")
    for candidate in (head, clean_text(title).strip(" :،-.")):
        m_gcc = re.match(
            r"^(?:ال)?مادة\s*\(\s*([0-9٠-٩]{1,4})(?:\s+مكرر(?:\s*\(?\s*([0-9٠-٩]{1,2})\s*\)?)?)?\s*\)",
            candidate,
        )
        if m_gcc:
            base = m_gcc.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
            if "مكرر" in m_gcc.group(0):
                sub = (m_gcc.group(2) or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
                return f"{base} مكرر {sub}" if sub else f"{base} مكرر"
            return base
        m_mkr = re.search(r"\s+مكرر(?:\s*\(?\s*([0-9٠-٩]{1,2})\s*\)?)?$", candidate)
        if m_mkr:
            base_part = candidate[:m_mkr.start()].strip()
            base_num = parse_arabic_article_number(base_part)
            if base_num is not None:
                sub = (m_mkr.group(1) or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
                return f"{base_num} مكرر {sub}" if sub else f"{base_num} مكرر"
        num = parse_arabic_article_number(candidate)
        if num is not None:
            return str(num)
    return None


def parse_boe(html_bytes: bytes, source: dict, source_key: str) -> dict:
    soup = BeautifulSoup(html_bytes, "html.parser", from_encoding="utf-8")
    law_meta = extract_boe_law_metadata(soup, source["url"])
    items = soup.select("div.article_item")
    if not items:
        raise ValueError("No div.article_item found — parser did not recognize the page.")

    entries: list[dict] = []
    skipped_headings = 0
    empty_in_force = 0
    duplicate_numbers = 0
    seen_numbers: dict[str, int] = {}

    for box_idx, item in enumerate(items, start=1):
        title = _first_article_heading(item)
        if title is None:
            skipped_headings += 1
            continue
        # The number always precedes the colon ("المادة الأولى: تعريفات");
        # the subject after it must not veto parsing.  The full title is
        # kept as article_label.
        number = _parse_boe_heading_number(title)
        if number is None:
            # Parenthetical old-number notes are history, not current articles.
            if "حاليا" in clean_text(title):
                continue
            raise ValueError(f"Unparseable article heading: {title!r}")

        if item.find(["script", "style", "iframe", "object", "embed"]):
            raise ValueError(
                f"Active content found inside article {number}; refusing to ingest."
            )

        classes_raw = item.get("class")
        classes: list[str] = (
            classes_raw if isinstance(classes_raw, list)
            else ([classes_raw] if classes_raw else [])
        )
        canceled = "canceled-article" in classes
        changed = "changed-article" in classes
        containers = _direct_html_containers(item)
        text = clean_text("\n".join(c.get_text("\n", strip=True) for c in containers))
        if not text:
            # Some BOE pages put the current text in a direct <p>.
            paragraphs = [
                p for p in item.find_all("p", recursive=False)
                if p.find_parent(class_="popup-list") is None
            ]
            text = clean_text("\n".join(p.get_text("\n", strip=True) for p in paragraphs))

        history = _popup_text(item)
        if not text and history:
            # Do not invent: if the page only exposes history, keep it as a
            # non-quotable record rather than presenting amendment prose as law.
            text = ""

        if not canceled and not text:
            empty_in_force += 1
        if _TAG_RE.search(text):
            raise ValueError(f"HTML tag survived in article {number}: {text[:120]!r}")

        raw_text = text
        # Multi-signal cancellation detection: primary signal is BOE's
        # `canceled-article` CSS class; secondary fallback catches standalone
        # inline repeal notices ("ألغيت هذه المادة" / "حذفت هذه المادة") when
        # no active body text remains.
        norm_short = re.sub(r"[\u064B-\u0652\u0670]", "", clean_text(text))
        inline_canceled = (
            not canceled
            and len(norm_short) <= 180
            and any(
                m in norm_short
                for m in ("ألغيت هذه المادة", "الغيت هذه المادة", "حذفت هذه المادة")
            )
        )
        if inline_canceled:
            canceled = True

        status = "canceled" if canceled else ("amended" if changed else "in_force")
        addition_marker = clean_text(f"{text[:200]} {history or ''}")
        addition_marker = re.sub(r"[\u064B-\u0652\u0670]", "", addition_marker)
        if not canceled and (
            "أضيفت هذه المادة" in addition_marker or "إضافة مادة" in addition_marker
        ):
            status = "added"

        amendment_note: Optional[str] = None
        if status in ("added", "amended"):
            operative, amendment_note = extract_operative_text(text)
            if amendment_note is not None:
                text = operative
                if not text:
                    empty_in_force += 1

        # The original amendment/add instruction must survive.  When BOE has
        # no popup (e.g. articles 233-235), the extracted instruction itself is
        # the history; it is never moved out of `amendment_history`.
        effective_history = history or amendment_note
        instruments = _instrument_history(
            " ".join(part for part in (effective_history, raw_text) if part)
        )
        # Phase A + M0 (D-025): canceled articles are never operative; pulled
        # text predating a later amendment is tagged base_not_operative.
        if status == "canceled":
            text_status = "canceled"
            quote_policy = "historical_only"
        elif status == "amended" and effective_history:
            text_status = "base_not_operative"
            quote_policy = "stale_base_not_quotable"
        else:
            text_status = "operative"
            quote_policy = "allow_verbatim"

        # D-027: canonical stable article_key independent of displayed number.
        boe_article_id = item.get("data-articleid") or item.get("data-id")
        text_sha = sha256_text(text)
        article_key = (
            f"{source_key}:boe-{str(boe_article_id).strip()}"
            if boe_article_id
            else f"{source_key}:box-{box_idx}:{text_sha[:8]}"
        )
        slug_num = str(number).replace(" ", "-")
        article = {
            "id": f"{source_key}/art-{slug_num}",
            "article_key": article_key,
            "article": str(number),
            "article_label": title.rstrip(" :"),
            "text": text,
            "text_origin": "official_verbatim",
            "text_status": text_status,
            "quote_policy": quote_policy,
            "status": status,
            "chapter": _chapter_for(item),
            "instrument": source["instrument"],
            "amendment_history": effective_history,
            "amendment_note": amendment_note,
            "amendment_instruments": instruments,
            "article_url": _article_url(item, source["url"]),
            "document_url": source["url"],
            "fetched_at": None,  # filled at corpus level
            "fetched_by": "local",
            "sha256": text_sha,
        }

        key = str(number)
        if key in seen_numbers:
            duplicate_numbers += 1
            previous_index = seen_numbers[key]
            previous = entries[previous_index]
            # Prefer the later "added" version if the page appends a replacement;
            # otherwise keep the first (the earlier entry is the operative one).
            if status == "added" and previous.get("status") != "added":
                previous["duplicate_of"] = article["id"]
                article["duplicate_versions"] = [previous]
                entries[previous_index] = article
            else:
                previous.setdefault("duplicate_versions", []).append(article)
            continue

        seen_numbers[key] = len(entries)
        entries.append(article)

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"Article count {len(entries)} outside safety range "
            f"{source['min_articles']}..{source['max_articles']}"
        )
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force articles have empty text.")

    instruction_left = [
        a["article"] for a in entries
        if any(marker in a.get("text", "") for marker in _INSTRUCTION_MARKERS)
    ]
    if instruction_left:
        raise ValueError(
            "Amendment instruction survived as article text: "
            + ", ".join(instruction_left[:10])
        )

    fetched_at = datetime.now(timezone.utc).isoformat()
    for article in entries:
        article["fetched_at"] = fetched_at

    supersedes_clause = extract_superseding_clause(entries)
    return {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": source["url"],
        "change_detection_profile": "boe_law_details",
        "law_metadata": law_meta,
        "supersedes_law_clause": supersedes_clause,
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(html_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(
            entries,
            law_status=law_meta.get("law_status"),
            issuance_tools=law_meta.get("issuance_tools"),
        ),
        "provenance_level": "fetched_official",
        "article_entries": len(items),
        "article_count": len(entries),
        "skipped_headings": skipped_headings,
        "duplicate_numbers_merged": duplicate_numbers,
        "articles": entries,
        "safety": {
            "parser": "boe_article_item_v2",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "article_count_ok": True,
        },
    }


def parse_uqn(html_bytes: bytes, source: dict, source_key: str) -> dict:
    soup = BeautifulSoup(html_bytes, "html.parser", from_encoding="utf-8")
    desc = soup.select_one("div.article-desc, div.article_desc")
    if desc is None:
        raise ValueError("No div.article-desc found — parser did not recognize the page.")
    lines = [clean_text(line) for line in desc.get_text("\n", strip=True).splitlines()]
    lines = [line for line in lines if line]

    entries: list[dict] = []
    current: Optional[dict] = None
    chapter: Optional[str] = None
    empty_in_force = 0

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        text = clean_text("\n".join(current.pop("_body")))
        text_sha = sha256_text(text)
        current["text"] = text
        current["sha256"] = text_sha
        current["article_key"] = f"{source_key}:uqn-{len(entries) + 1}:{text_sha[:8]}"
        current["quote_policy"] = "allow_verbatim"
        if not text:
            nonlocal empty_in_force
            empty_in_force += 1
        entries.append(current)
        current = None

    for line in lines:
        if line.startswith("المادة"):
            number_part = line.split(":", 1)[0].strip()
            m_num = re.fullmatch(r"المادة\s*\(?\s*([0-9٠-٩]{1,4})\s*\)?", number_part)
            if m_num:
                number: Optional[int] = int(
                    m_num.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
                )
            else:
                number = parse_arabic_article_number(number_part)
            # Ignore inline prose lines that merely start with "المادة (X) من النظام..."
            if number is None and len(line) > 50 and ":" not in line[:45]:
                if current is not None:
                    current["_body"].append(line)
                continue
            if number is None:
                raise ValueError(f"Unparseable article heading: {line!r}")
            flush()
            title_part = line.split(":", 1)[1].strip() if ":" in line else ""
            body_tail = ""
            # When UQN places the article body on the same line after "المادة (X):",
            # preserve it as body text instead of mistaking long prose for a title.
            if len(title_part) > 80:
                body_tail = title_part
                title_part = ""
            current = {
                "id": f"{source_key}/art-{number}",
                "article": str(number),
                "article_label": number_part if body_tail else line.rstrip(" :"),
                "article_title": title_part,
                "text_origin": "official_verbatim",
                "text_status": "operative",
                "status": "in_force",
                "chapter": chapter,
                "instrument": source["instrument"],
                "amendment_history": None,
                "amendment_instruments": [],
                "article_url": None,
                "document_url": source["url"],
                "fetched_at": None,
                "fetched_by": "local",
                "_body": [body_tail] if body_tail else [],
            }
            continue

        if line.startswith(("الباب", "باب", "الفصل", "الفرع", "القسم", "التمهيد")):
            flush()
            chapter = line
            continue

        if current is not None:
            current["_body"].append(line)

    flush()

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"Article count {len(entries)} outside safety range "
            f"{source['min_articles']}..{source['max_articles']}"
        )
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force articles have empty text.")
    numbers = [int(a["article"]) for a in entries]
    if sorted(numbers) != list(range(1, len(entries) + 1)):
        raise ValueError("Article numbers are not contiguous from 1; refusing to ingest.")

    fetched_at = datetime.now(timezone.utc).isoformat()
    for article in entries:
        article["fetched_at"] = fetched_at
        if _TAG_RE.search(article["text"]):
            raise ValueError(f"HTML tag survived in article {article['article']}")

    supersedes_clause = extract_superseding_clause(entries)
    result = {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": source["url"],
        "change_detection_profile": "uqn_gazette_html",
        "supersedes_law_clause": supersedes_clause,
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(html_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(entries),
        "provenance_level": "fetched_official",
        "article_count": len(entries),
        "articles": entries,
        "safety": {
            "parser": "uqn_article_desc_v1",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "contiguous_numbers": True,
        },
    }
    for meta_key in ("published_at", "published_hijri", "effective_on_iso", "effective_note"):
        if source.get(meta_key):
            result[meta_key] = source[meta_key]
    return result


def _parse_moj_article_number(sequence: str) -> str:
    """Parse a MOJ node sequence into a canonical article number string.

    Handles:
      - Compound regulation numbers (`١/١`, `٥/١٧`, `١/٢٤٢`) -> `1/1`, `5/17`, `1/242`
      - Standard Arabic ordinal headings (`المادة الأولى:`, `الحادية والثمانون بعد المائتين:`)
      - Plain or Arabic-Indic digits (`المادة 15`, `١٥`)
    """
    cleaned = clean_text(sequence).strip(" :،-.")
    ascii_val = cleaned.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    m_compound = re.fullmatch(r"(?:المادة\s*)?(\d{1,4})\s*/\s*(\d{1,4})", ascii_val)
    if m_compound:
        return f"{m_compound.group(1)}/{m_compound.group(2)}"
    m_digits = re.fullmatch(r"(?:المادة\s*)?(\d{1,4})", ascii_val)
    if m_digits:
        return m_digits.group(1)
    # Handle known MOJ publisher typos ("المادية الحادية والستون", "المادة الثاثة عشرة")
    fixed_typo = re.sub(r"^المادية\b", "المادة", cleaned)
    fixed_typo = re.sub(r"\bالثاثة\b", "الثالثة", fixed_typo)
    # Handle `مكرر` suffixes with optional dash/sub-number (e.g. "المادة الحادية والعشرون مكرر",
    # "التاسعة والأربعون - مكرر", "المادة السادسة عشرة مكرر (1)").
    m_mkr = re.search(r"(?:\s*[-–—]\s*|\s+)مكرر(?:\s*\(?\s*([0-9٠-٩]{1,2})\s*\)?)?$", fixed_typo)
    if m_mkr:
        base_part = fixed_typo[:m_mkr.start()].strip(" -–—:،.")
        base_num = parse_arabic_article_number(base_part)
        if base_num is not None:
            sub = (m_mkr.group(1) or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
            return f"{base_num} مكرر {sub}" if sub else f"{base_num} مكرر"
    parsed = parse_arabic_article_number(fixed_typo)
    if parsed is not None:
        return str(parsed)
    raise ValueError(f"Unparseable MOJ article sequence: {sequence!r}")


def _moj_html_to_text(raw_html: Optional[str]) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    if soup.find(["script", "style", "iframe", "object", "embed"]):
        raise ValueError("Active HTML content found inside MOJ article text; refusing to ingest.")
    # Decode nested HTML entities (&nbsp;, &quot;, etc.) and normalize whitespace.
    text = html_lib.unescape(soup.get_text("\n", strip=True))
    return clean_text(text)


def parse_moj(json_bytes: bytes, source: dict, source_key: str) -> dict:
    """Parse a Ministry of Justice Legislative Gateway (`laws-gateway.moj.gov.sa`)
    detail JSON payload into the canonical corpus schema.

    MOJ's change/amendment/cancellation semantics differ from BOE:
      - Law-level: `statuteVersionId`, `legalStatueName`/`legalStatus`,
        `changeDecree`, and `statuteFlowHistoryDataList`.
      - Article-level: explicit `isCancelled` + `legalStatusName`
        (`اصلية`/`معدلة`/`مضافة`/`ملغاة`) + `isChangePublished` + `decree`.
      - When `legalStatusName == "معدلة"` and `isChangePublished == True`,
        MOJ publishes consolidated operative text directly in `node.text`
        (unlike BOE where `changed-article` holds stale base text).
        Unpublished edits (`isChangePublished == False`) fail closed as
        `base_not_operative`, and `isCancelled == True` / `ملغاة` fail closed
        as `canceled` / `historical_only`.
    """
    payload = json.loads(json_bytes.decode("utf-8"))
    model = payload.get("model") if isinstance(payload, dict) else None
    if not isinstance(model, dict):
        raise ValueError("MOJ payload missing 'model' object.")
    structure = model.get("statuteStructure")
    if not isinstance(structure, list) or not structure:
        raise ValueError("MOJ payload has empty 'statuteStructure'.")

    raw_law_status_ar = clean_text(model.get("legalStatueName") or "") or None
    law_status = normalize_law_status(raw_law_status_ar)
    if law_status == "unknown" and str(model.get("legalStatus") or "").lower() == "active":
        law_status = "in_force"

    raw_change_decree = model.get("changeDecree")
    change_decree: Optional[dict] = None
    if isinstance(raw_change_decree, dict) and (
        raw_change_decree.get("decree") or raw_change_decree.get("decreeDate")
    ):
        change_decree = {
            "decree": clean_text(raw_change_decree.get("decree") or "") or None,
            "decree_date": (raw_change_decree.get("decreeDate") or "").split("T")[0] or None,
        }

    issuance_tool = clean_text(model.get("issuanceDepartmentTool") or "")
    issuance_tools = [{"label": issuance_tool, "viewer_url": None}] if issuance_tool else []
    law_meta: dict[str, Any] = {
        "title_ar": clean_text(model.get("name") or "") or source["title_ar"],
        "statute_id": model.get("statuteId"),
        "statute_version_id": model.get("statuteVersionId"),
        "serial": model.get("serial"),
        "issued_at_raw": (model.get("issuanceDate") or "").split("T")[0] or None,
        "published_at_raw": (model.get("publishDate") or "").split("T")[0] or None,
        "valid_from_raw": (
            (model.get("validFromDate") or model.get("gregorianValidFromDate") or "").split("T")[0]
            or None
        ),
        "law_status_ar": raw_law_status_ar,
        "law_status": law_status,
        "issuance_tools": issuance_tools,
        "change_decree": change_decree,
        "flow_history_count": len(model.get("statuteFlowHistoryDataList") or []),
    }

    document_url = source.get("document_url") or (
        f"https://laws.moj.gov.sa/legislation/{model.get('serial')}"
        if model.get("serial")
        else source["url"]
    )
    fetched_at = datetime.now(timezone.utc).isoformat()
    entries: list[dict] = []
    empty_in_force = 0
    seen_numbers: dict[str, int] = {}

    def walk(node: dict, current_chapter: Optional[str]) -> None:
        nonlocal empty_in_force
        nt = node.get("type")
        chapter = current_chapter
        if nt in (2, 3):
            heading = _moj_html_to_text(node.get("name")) or _moj_html_to_text(node.get("sequence"))
            if heading:
                chapter = heading
        if nt == 1:
            seq = clean_text(node.get("sequence") or "")
            number = _parse_moj_article_number(seq)
            name_part = _moj_html_to_text(node.get("name"))
            if seq.startswith("المادة"):
                base_label = seq.rstrip(":").strip()
            elif "/" in number:
                base_label = f"المادة {number}"
            else:
                base_label = f"المادة {seq.rstrip(':').strip()}"
            label = f"{base_label}: {name_part}" if name_part else base_label

            text = _moj_html_to_text(node.get("text"))
            if _TAG_RE.search(text):
                raise ValueError(f"HTML tag survived in MOJ article {number}: {text[:120]!r}")

            raw_status_ar = clean_text(node.get("legalStatusName") or "")
            is_cancelled = bool(node.get("isCancelled")) or any(
                k in raw_status_ar for k in ("ملغ", "محذوف")
            )
            is_change_published = bool(node.get("isChangePublished"))
            if not is_cancelled and not text:
                empty_in_force += 1

            if is_cancelled:
                status = "canceled"
                text_status = "canceled"
                quote_policy = "historical_only"
            elif "معدل" in raw_status_ar:
                status = "amended"
                if is_change_published:
                    text_status = "operative"
                    quote_policy = "allow_verbatim"
                else:
                    text_status = "base_not_operative"
                    quote_policy = "stale_base_not_quotable"
            elif "مضاف" in raw_status_ar:
                status = "added"
                text_status = "operative"
                quote_policy = "allow_verbatim"
            else:
                status = "in_force"
                text_status = "operative"
                quote_policy = "allow_verbatim"

            decree = clean_text(node.get("decree") or "") or None
            decree_date = (node.get("decreeDate") or "").split("T")[0] or None
            amendment_history: Optional[str] = None
            amendment_instruments: list[dict] = []
            if decree and status in ("amended", "added", "canceled"):
                date_suffix = f" بتاريخ {decree_date}" if decree_date else ""
                amendment_history = f"{label}: حالة المادة ({raw_status_ar or status}) بموجب {decree}{date_suffix}."
                amendment_instruments.append({
                    "instrument": decree,
                    "date": decree_date.replace("-", "/") if decree_date else "",
                })

            text_sha = sha256_text(text)
            node_id = str(node.get("id") or "").strip()
            article_key = (
                f"{source_key}:moj-{node_id}"
                if node_id
                else f"{source_key}:idx-{len(entries) + 1}:{text_sha[:8]}"
            )
            seen_numbers[number] = seen_numbers.get(number, 0) + 1
            art_id = (
                f"{source_key}/art-{number}"
                if seen_numbers[number] == 1
                else f"{source_key}/art-{number}-v{seen_numbers[number]}"
            )
            entries.append({
                "id": art_id,
                "article_key": article_key,
                "article": number,
                "article_label": label,
                "text": text,
                "text_origin": "official_verbatim",
                "text_status": text_status,
                "quote_policy": quote_policy,
                "status": status,
                "moj_legal_status_ar": raw_status_ar or None,
                "is_change_published": is_change_published,
                "chapter": chapter,
                "instrument": source["instrument"],
                "amendment_history": amendment_history,
                "amendment_note": None,
                "amendment_instruments": amendment_instruments,
                "consolidated_text": None,
                "consolidation_status": (
                    "not_required" if text_status in ("operative", "canceled") else "needs_review"
                ),
                "article_url": None,
                "document_url": document_url,
                "fetched_at": fetched_at,
                "fetched_by": "local",
                "sha256": text_sha,
            })
        for child in node.get("items") or []:
            walk(child, chapter)

    for root in structure:
        walk(root, None)

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"MOJ article count {len(entries)} outside expected range "
            f"[{source['min_articles']}, {source['max_articles']}] for {source_key}."
        )
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force MOJ articles have empty text.")

    supersedes_clause = extract_superseding_clause(entries)
    return {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": document_url,
        "api_url": source["url"],
        "change_detection_profile": "moj_gateway_json",
        "law_metadata": law_meta,
        "supersedes_law_clause": supersedes_clause,
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(json_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(
            entries,
            law_status=law_meta["law_status"],
            issuance_tools=law_meta["issuance_tools"],
            statute_version_id=law_meta["statute_version_id"],
            change_decree=law_meta["change_decree"],
        ),
        "provenance_level": "fetched_official",
        "article_count": len(entries),
        "articles": entries,
        "safety": {
            "parser": "moj_gateway_json_v1",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "article_count_ok": True,
        },
    }


def _paren_imbalance(text: str) -> int:
    """Count unbalanced parentheses (negative depth events + unclosed opens)."""
    depth = 0
    neg = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                neg += 1
                depth = 0
    return neg + depth


def _normalize_pdf_parens(lines: list[str]) -> list[str]:
    """Detect and normalize visually mirrored RTL PDF parentheses (`)نص(` -> `(نص)`).

    Word-to-PDF Arabic exports frequently emit mirrored `)` / `(` glyphs in the
    logical text stream. Auto-detecting mirrored polarity across the extracted
    lines fixes all single-line and multi-line parens (including `(50)`, `(160)`)
    without corrupting future PDFs that already emit logical parentheses.
    """
    joined = "\n".join(lines)
    swapped = joined.translate(str.maketrans("()", ")("))
    if _paren_imbalance(swapped) < _paren_imbalance(joined):
        return [ln.translate(str.maketrans("()", ")(")) for ln in lines]
    return list(lines)


def _tighten_paren_spaces(text: str) -> str:
    """Tighten whitespace immediately inside parentheses: `( 50 )` -> `(50)`."""
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text


def _bracket_imbalance(text: str) -> int:
    """Count unbalanced square brackets (negative depth events + unclosed opens)."""
    depth = 0
    neg = 0
    for ch in text:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                neg += 1
                depth = 0
    return neg + depth


_REVERSED_ARABIC_ANCHORS = (
    "ةداملا",
    "ةدالما",
    "لماعلا",
    "ماظنلا",
    "لمعلا",
    "موسرلما",
    "ىكللما",
    "بحاص",
)
_PRESENTATION_FORM_RE = re.compile(r"[\uFB50-\uFDFF\uFE70-\uFEFF]")


def _normalize_for_integrity_compare(text: str) -> str:
    s = unicodedata.normalize("NFKC", text)
    s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", s)
    s = re.sub(r"[أإآٱ]", "ا", s)
    s = s.replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"[^\w\s]", " ", s)
    return _WS_RE.sub(" ", s).strip()


def validate_arabic_integrity(
    articles: list[dict],
    reference_articles: Optional[list[dict]] = None,
    *,
    min_unchanged_similarity: float = 0.98,
) -> dict[str, Any]:
    """Mandatory Arabic Integrity Gate for extracted PDF statutes.

    Rejects (raises ValueError) immediately if ANY article contains:
      - Unnormalized Arabic Presentation Forms (FB50-FDFF / FE70-FEFF)
      - Unbalanced parentheses `()` or square brackets `[]`
      - Reversed Arabic anchor tokens or Arabic words (>=3 chars) starting with `ة`
      - Surviving HTML tags

    When `reference_articles` is supplied, compares unchanged `in_force`
    reference articles against matching extracted articles (after Arabic
    normalization, using SequenceMatcher with autojunk=False) and rejects if:
      - No unchanged reference article is comparable
      - Average similarity < min_unchanged_similarity (default 0.98)
      - Any single unchanged article scores < 0.95
      - More than 5% of unchanged articles score < min_unchanged_similarity
    """
    from difflib import SequenceMatcher  # noqa: PLC0415

    if not articles:
        raise ValueError("Arabic integrity check failed: empty articles list.")

    for art in articles:
        art_id = str(art.get("article") or art.get("id") or "?")
        for field_name in ("article_label", "text"):
            val = str(art.get(field_name) or "")
            if not val:
                continue
            if _TAG_RE.search(val):
                raise ValueError(
                    f"Arabic integrity check failed: HTML tag in article {art_id} ({field_name})."
                )
            if _PRESENTATION_FORM_RE.search(val):
                raise ValueError(
                    f"Arabic integrity check failed: presentation form glyph in article {art_id} ({field_name})."
                )
            if _paren_imbalance(val) != 0:
                raise ValueError(
                    f"Arabic integrity check failed: unbalanced parentheses in article {art_id} ({field_name}): {val[:140]!r}"
                )
            if _bracket_imbalance(val) != 0:
                raise ValueError(
                    f"Arabic integrity check failed: unbalanced brackets in article {art_id} ({field_name}): {val[:140]!r}"
                )
            if (
                field_name == "text"
                and art.get("text_status", "operative") == "operative"
                and art.get("status") != "canceled"
                and val.rstrip().endswith(":")
            ):
                raise ValueError(
                    f"Arabic integrity check failed: operative article {art_id} appears truncated (ends with ':')."
                )
            for anchor in _REVERSED_ARABIC_ANCHORS:
                if anchor in val:
                    raise ValueError(
                        f"Arabic integrity check failed: reversed Arabic token {anchor!r} in article {art_id} ({field_name})."
                    )
            words = re.findall(r"[\u0621-\u064A]{3,}", val)
            bad_ta = next((w for w in words if w.startswith("ة")), None)
            if bad_ta is not None:
                raise ValueError(
                    f"Arabic integrity check failed: reversed word {bad_ta!r} starting with 'ة' in article {art_id} ({field_name})."
                )

    unchanged_compared = 0
    avg_sim: Optional[float] = None
    min_sim: Optional[float] = None
    if reference_articles is not None:
        new_by_num = {str(a.get("article")): a for a in articles}
        sims: list[tuple[str, float]] = []
        for old_a in reference_articles:
            if old_a.get("status") != "in_force":
                continue
            num = str(old_a.get("article"))
            new_a = new_by_num.get(num)
            if new_a is None:
                raise ValueError(
                    f"Arabic integrity check failed: unchanged reference article {num} missing from extracted corpus."
                )
            old_norm = _normalize_for_integrity_compare(str(old_a.get("text") or ""))
            new_norm = _normalize_for_integrity_compare(str(new_a.get("text") or ""))
            ratio = SequenceMatcher(None, old_norm, new_norm, autojunk=False).ratio()
            sims.append((num, ratio))

        if not sims:
            raise ValueError(
                "Arabic integrity check failed: zero unchanged reference articles comparable."
            )
        unchanged_compared = len(sims)
        avg_sim = sum(r for _, r in sims) / unchanged_compared
        min_num, min_val = min(sims, key=lambda x: x[1])
        min_sim = min_val
        below_thresh = [(n, round(r, 4)) for n, r in sims if r < min_unchanged_similarity]
        if min_val < 0.95:
            raise ValueError(
                f"Arabic integrity check failed: article {min_num} similarity {min_val:.4f} < 0.95 floor."
            )
        if avg_sim < min_unchanged_similarity:
            raise ValueError(
                f"Arabic integrity check failed: average similarity {avg_sim:.5f} < {min_unchanged_similarity:.2f}."
            )
        if len(below_thresh) > max(1, int(unchanged_compared * 0.05)):
            raise ValueError(
                f"Arabic integrity check failed: {len(below_thresh)}/{unchanged_compared} unchanged articles below "
                f"{min_unchanged_similarity:.2f}: {below_thresh[:10]}"
            )

    return {
        "passed": True,
        "checked_articles": len(articles),
        "unchanged_compared": unchanged_compared,
        "unchanged_avg_similarity": round(avg_sim, 5) if avg_sim is not None else None,
        "unchanged_min_similarity": round(min_sim, 5) if min_sim is not None else None,
        "unbalanced_parens": 0,
        "unbalanced_brackets": 0,
        "presentation_forms": 0,
        "reversed_arabic_hits": 0,
    }


def _parse_hrsd_statute_heading(heading: str) -> Optional[str]:
    h_clean = clean_text(heading).rstrip(" :،-.")
    m_mkr = re.search(r"(?:\s*[-–—]\s*|\s+)مكرر(?:\s*\(?\s*([0-9٠-٩]{1,2})\s*\)?)?$", h_clean)
    if m_mkr:
        base_part = h_clean[:m_mkr.start()].strip(" -–—:،.")
        base_num = parse_arabic_article_number(base_part)
        if base_num is not None:
            sub = (m_mkr.group(1) or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
            return f"{base_num} مكرر {sub}" if sub else f"{base_num} مكرر"
    num = parse_arabic_article_number(h_clean)
    return str(num) if num is not None else None


def parse_hrsd_statute_pdf(
    pdf_bytes: bytes,
    source: dict,
    source_key: str,
    *,
    reference_articles: Optional[list[dict]] = None,
) -> dict:
    """Parse an official HRSD consolidated statute PDF (e.g. 2025-11/labor-law.pdf).

    Layout convention verified against HRSD 2025-11 Labor Law (68 pages):
      - Native PyMuPDF block/line order is exact logical Arabic reading order.
      - Bottom-of-page 7.92pt footnotes use a visually reversed glyph stream,
        and 8.4pt digits are superscript markers. BOTH (size <= 9.0) are
        stripped unconditionally and NEVER enter `text` or `amendment_history`.
      - Headings >= 15.0pt are chapter/section context.
      - Headings 13.0 <= max_sz < 15.0 starting with `المادة` are article headers.
      - Body spans > 9.0pt preserve tatweel-continued words across justified lines.
      - Mandatory `validate_arabic_integrity` runs before returning.
    """
    try:
        import pymupdf  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - optional ingest dep
        raise SystemExit("pymupdf is required for HRSD PDF ingestion: pip install pymupdf") from exc

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    items: list[tuple[str, str, bool]] = []
    for pno in range(len(doc)):
        page = doc[pno]
        page_height = page.rect.height
        page_dict = page.get_text("dict")
        text_blocks = [b for b in page_dict.get("blocks", []) if b.get("type") == 0]
        # Sort blocks by vertical top (y0) so floating PDF title/decree boxes
        # exported out of order (e.g. Page 5 header after Art 2) never truncate
        # article bodies.  Line order inside each block stays native.
        text_blocks.sort(key=lambda b: round(float(b["bbox"][1]), 1))
        for block in text_blocks:
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                if not spans:
                    continue
                y0 = float(line["bbox"][1])
                raw_joined = "".join(str(s.get("text") or "") for s in spans)
                raw_nfkc = unicodedata.normalize("NFKC", raw_joined)
                sizes = [
                    float(s.get("size") or 0.0)
                    for s in spans
                    if str(s.get("text") or "").strip()
                ]
                if not sizes:
                    continue
                max_sz = max(sizes)
                txt = clean_text(raw_nfkc)
                if not txt:
                    continue
                if y0 >= page_height - 70 and (
                    re.fullmatch(r"[0-9٠-٩]{1,3}", txt)
                    or "www." in txt.lower()
                ):
                    continue
                if max_sz <= 9.0:
                    continue
                if max_sz >= 15.0:
                    head_parts = [
                        clean_text(unicodedata.normalize("NFKC", str(s.get("text") or "")))
                        for s in spans
                        if not (
                            float(s.get("size") or 0.0) <= 9.2
                            and re.fullmatch(
                                r"[0-9٠-٩]{1,3}",
                                clean_text(unicodedata.normalize("NFKC", str(s.get("text") or ""))),
                            )
                        )
                    ]
                    head_txt = clean_text(" ".join(p for p in head_parts if p))
                    if head_txt:
                        items.append(("chapter", head_txt, False))
                elif 13.0 <= max_sz < 15.0 and txt.startswith("المادة"):
                    head_parts = [
                        clean_text(unicodedata.normalize("NFKC", str(s.get("text") or "")))
                        for s in spans
                        if not (
                            float(s.get("size") or 0.0) <= 9.2
                            and re.fullmatch(
                                r"[0-9٠-٩]{1,3}",
                                clean_text(unicodedata.normalize("NFKC", str(s.get("text") or ""))),
                            )
                        )
                    ]
                    head_txt = clean_text(" ".join(p for p in head_parts if p))
                    if head_txt:
                        items.append(("article", head_txt, False))
                else:
                    body_parts = [
                        unicodedata.normalize("NFKC", str(s.get("text") or ""))
                        for s in spans
                        if float(s.get("size") or 0.0) > 9.0
                    ]
                    joined_body = "".join(body_parts)
                    tatweel_cont = joined_body.lstrip().startswith("\u0640")
                    btxt = clean_text(joined_body)
                    if btxt:
                        items.append(("body", btxt, tatweel_cont))

    norm_strs = _normalize_pdf_parens([it[1] for it in items])
    norm_items = [
        (kind, norm_val, tat)
        for (kind, _, tat), norm_val in zip(items, norm_strs)
    ]

    entries: list[dict] = []
    current: Optional[dict] = None
    current_chapter: Optional[str] = None
    chapter_open = False
    seen_numbers: set[str] = set()
    empty_in_force = 0

    def flush() -> None:
        nonlocal current, empty_in_force
        if current is None:
            return
        text = _tighten_paren_spaces(clean_text(" ".join(current.pop("_body"))))
        text = re.sub(r"(\d+)\s+\.(?=\s)", r"\1.", text)
        norm_short = re.sub(r"[\u064B-\u0652\u0670().\s]", "", text)
        norm_head60 = re.sub(r"[\u064B-\u0652\u0670]", "", text[:60])
        is_canceled = (
            len(norm_short) <= 25
            and norm_short in ("ملغاة", "ملغاه", "ملغى", "ملغي", "محذوفة", "محذوفه")
        ) or ("ألغيت هذه المادة" in norm_head60)
        if is_canceled:
            current["status"] = "canceled"
            current["text_status"] = "canceled"
            current["quote_policy"] = "historical_only"
        else:
            if not text:
                empty_in_force += 1
            current["status"] = "added" if "مكرر" in current["article"] else "in_force"
            current["text_status"] = "operative"
            current["quote_policy"] = "allow_verbatim"

        text_sha = sha256_text(text)
        slug_num = current["article"].replace(" ", "-")
        current["text"] = text
        current["sha256"] = text_sha
        current["consolidated_text"] = None
        current["consolidation_status"] = "not_required"
        current["id"] = f"{source_key}/art-{slug_num}"
        current["article_key"] = f"{source_key}:hrsd-statute-{slug_num}:{text_sha[:8]}"
        entries.append(current)
        current = None

    for kind, val, tat in norm_items:
        if kind == "chapter":
            if "والله الموفق" in val:
                flush()
                chapter_open = False
                continue
            if val.startswith(("الباب", "الفصل", "الفرع", "القسم")):
                flush()
                current_chapter = val
                chapter_open = True
            elif re.match(
                r"^(?:أولاً|أولا|ثانياً|ثانيا|ثالثاً|ثالثا|رابعاً|رابعا|خامساً|خامسا)\s*:",
                val,
            ):
                if current is None:
                    chapter_open = False
            elif chapter_open and current is None and current_chapter:
                current_chapter = f"{current_chapter} {val}"
            continue
        if kind == "article":
            flush()
            chapter_open = False
            art_num = _parse_hrsd_statute_heading(val)
            if art_num is None:
                raise ValueError(f"Unparseable HRSD statute article heading: {val!r}")
            if art_num in seen_numbers:
                raise ValueError(f"Duplicate HRSD statute article number: {art_num!r}")
            seen_numbers.add(art_num)
            current = {
                "article": art_num,
                "article_label": val.rstrip(" :"),
                "text_origin": "official_verbatim",
                "chapter": current_chapter,
                "instrument": source["instrument"],
                "amendment_history": None,
                "amendment_note": None,
                "amendment_instruments": [],
                "article_url": None,
                "document_url": source["url"],
                "fetched_at": None,
                "fetched_by": "local",
                "_body": [],
            }
            continue
        if current is not None:
            if tat and current["_body"]:
                current["_body"][-1] = current["_body"][-1] + val
            else:
                current["_body"].append(val)

    flush()

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"HRSD statute PDF article count {len(entries)} outside expected range "
            f"[{source['min_articles']}, {source['max_articles']}] for {source_key}."
        )
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force HRSD statute articles have empty text.")

    integrity = validate_arabic_integrity(entries, reference_articles=reference_articles)

    fetched_at = datetime.now(timezone.utc).isoformat()
    for art in entries:
        art["fetched_at"] = fetched_at

    law_meta: dict[str, Any] = {
        "title_ar": source["title_ar"],
        "law_status_ar": "ساري",
        "law_status": "in_force",
        "issuance_tools": [{"label": source["instrument"], "viewer_url": None}],
        "pdf_total_pages": len(doc),
    }
    return {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": source["url"],
        "change_detection_profile": "hrsd_pdf_statute",
        "law_metadata": law_meta,
        "supersedes_law_clause": extract_superseding_clause(entries),
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(
            entries,
            law_status=law_meta["law_status"],
            issuance_tools=law_meta["issuance_tools"],
        ),
        "provenance_level": "fetched_official",
        "article_count": len(entries),
        "articles": entries,
        "safety": {
            "parser": "hrsd_statute_pdf_v1",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "article_count_ok": True,
            "arabic_integrity": integrity,
        },
    }


def parse_hrsd_pdf(pdf_bytes: bytes, source: dict, source_key: str) -> dict:
    """Parse an official HRSD consolidated implementing-regulation PDF
    (e.g. Labor Law Implementing Regulations, Decision 115921 / 1446H).

    HRSD layout convention:
      - Parent Labor Law articles are printed as Arabic ordinal headings
        (`المادة السادسة:`) followed by the statutory text for context;
        those boxes are skipped (Labor Law lives in `labor-law.json`) and
        recorded as the `chapter` context for the regulation articles below.
      - Implementing Regulation articles are numbered (`المادة (1)` ..
        `المادة (40)` plus `4 مكرر`, `15 مكرر`, `16 مكرر 1`, `16 مكرر 2`,
        `22 مكرر`).
      - Explicitly canceled regulation articles carry `(ملغاة)` body text
        (Arts 2, 36, 37) and are tagged `status="canceled"`,
        `text_status="canceled"`, `quote_policy="historical_only"`.
      - Uses block-level footer filtering (`y0 >= page.rect.height - 52`) so
        page numbers & classification watermarks are stripped without losing
        in-body numeric list indices or table quantities.
      - Stops cleanly before Annexes (`ملحق رقم ...`).
    """
    try:
        import pymupdf  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - optional ingest dep
        raise SystemExit("pymupdf is required for HRSD PDF ingestion: pip install pymupdf") from exc

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    raw_lines: list[str] = []
    annex_start_page: Optional[int] = None
    for pno in range(len(doc)):
        page = doc[pno]
        page_height = page.rect.height
        stopped = False
        for block in page.get_text("blocks"):
            if block[6] != 0:  # text blocks only
                continue
            block_text = block[4].strip()
            if not block_text:
                continue
            # Strip ONLY bottom-margin page numbers and Classification watermarks
            # (leaving in-body standalone numbers like list indices or table quantities intact).
            if block[1] >= page_height - 52 and (
                re.fullmatch(r"\d{1,3}", block_text) or "Classi" in block_text
            ):
                continue
            for raw_ln in block[4].splitlines():
                ln = clean_text(raw_ln)
                if not ln:
                    continue
                if re.match(r"^ملحق\s+رقم\b", ln):
                    annex_start_page = pno + 1
                    stopped = True
                    break
                if "Classi" in ln and ("Strict" in ln or "Classification" in ln):
                    continue
                if ln in ("اللائحة التنفيذية", "اللائحة التنفيذية لنظام العمل وملحقاتها"):
                    continue
                raw_lines.append(ln)
            if stopped:
                break
        if stopped:
            break

    normalized_lines = _normalize_pdf_parens(raw_lines)

    # Join wrapped article heading continuations: e.g. 'المادة (15' + ') مكرر'
    merged_lines: list[str] = []
    idx = 0
    while idx < len(normalized_lines):
        ln = normalized_lines[idx]
        if (
            re.fullmatch(r"المادة\s*\(\s*\d{1,3}", ln)
            and idx + 1 < len(normalized_lines)
            and re.fullmatch(r"\)(?:\s*مكرر(?:\s*\(\s*\d{1,2}\s*\))?)?", normalized_lines[idx + 1])
        ):
            nxt = normalized_lines[idx + 1]
            m_num = re.search(r"\d{1,3}", ln)
            num_str = m_num.group(0) if m_num else ""
            if "مكرر" in nxt:
                m_sub = re.search(r"\d{1,2}", nxt)
                suffix = f" مكرر {m_sub.group(0)}" if m_sub else " مكرر"
                merged_lines.append(f"المادة ({num_str}{suffix})")
            else:
                merged_lines.append(f"المادة ({num_str})")
            idx += 2
            continue
        merged_lines.append(ln)
        idx += 1

    entries: list[dict] = []
    current: Optional[dict] = None
    current_parent_law: Optional[str] = None
    in_law_quote = False
    empty_in_force = 0
    seen_numbers: set[str] = set()

    def flush() -> None:
        nonlocal current, empty_in_force
        if current is None:
            return
        text = _tighten_paren_spaces(clean_text("\n".join(current.pop("_body"))))
        # Normalize split Arabic list indices (`10\n.` -> `10.`) and fix spaced parens.
        text = re.sub(r"(\d+)\s+\.(?=\s)", r"\1.", text)
        if _TAG_RE.search(text):
            raise ValueError(f"HTML tag survived in HRSD article {current['article']}: {text[:100]!r}")
        norm_short = re.sub(r"[\u064B-\u0652\u0670()\s]", "", text)
        is_canceled = len(norm_short) <= 25 and norm_short in (
            "ملغاة", "ملغاه", "ملغى", "ملغي", "محذوفة", "محذوفه",
        )
        if is_canceled:
            current["status"] = "canceled"
            current["text_status"] = "canceled"
            current["quote_policy"] = "historical_only"
        else:
            if not text:
                empty_in_force += 1
            current["status"] = "added" if "مكرر" in current["article"] else "in_force"
            current["text_status"] = "operative"
            current["quote_policy"] = "allow_verbatim"
        text_sha = sha256_text(text)
        current["text"] = text
        current["sha256"] = text_sha
        slug_num = current["article"].replace(" ", "-")
        current["id"] = f"{source_key}/art-{slug_num}"
        current["article_key"] = f"{source_key}:hrsd-{len(entries) + 1}:{text_sha[:8]}"
        entries.append(current)
        current = None

    reg_heading_re = re.compile(
        r"^المادة\s*\(\s*(\d{1,3}(?:\s+مكرر(?:\s+\d{1,2})?)?)\s*\)\s*:?$"
    )
    law_heading_re = re.compile(r"^المادة\s+[\u0621-\u064A\s]{2,50}:$")

    for ln in merged_lines:
        m_reg = reg_heading_re.match(ln)
        if m_reg:
            flush()
            in_law_quote = False
            art_num = re.sub(r"\s+", " ", m_reg.group(1)).strip()
            if art_num in seen_numbers:
                raise ValueError(f"Duplicate HRSD regulation article number: {art_num!r}")
            seen_numbers.add(art_num)
            current = {
                "article": art_num,
                "article_label": f"المادة ({art_num})",
                "text_origin": "official_verbatim",
                "chapter": (
                    f"تنفيذًا لـ {current_parent_law} من نظام العمل"
                    if current_parent_law
                    else None
                ),
                "instrument": source["instrument"],
                "amendment_history": None,
                "amendment_note": None,
                "amendment_instruments": [],
                "article_url": None,
                "document_url": source["url"],
                "fetched_at": None,
                "fetched_by": "local",
                "_body": [],
            }
            continue

        if law_heading_re.match(ln) and parse_arabic_article_number(ln.rstrip(":")) is not None:
            flush()
            current_parent_law = ln.rstrip(":").strip()
            in_law_quote = True
            continue

        if not in_law_quote and current is not None:
            current["_body"].append(ln)

    flush()

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"HRSD PDF article count {len(entries)} outside expected range "
            f"[{source['min_articles']}, {source['max_articles']}] for {source_key}."
        )
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force HRSD articles have empty text.")

    fetched_at = datetime.now(timezone.utc).isoformat()
    for art in entries:
        art["fetched_at"] = fetched_at

    law_meta: dict[str, Any] = {
        "title_ar": source["title_ar"],
        "law_status_ar": "ساري",
        "law_status": "in_force",
        "issuance_tools": [{"label": source["instrument"], "viewer_url": None}],
        "pdf_total_pages": len(doc),
        "annex_start_page": annex_start_page,
    }
    return {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": source["url"],
        "change_detection_profile": "hrsd_pdf_regulation",
        "law_metadata": law_meta,
        "supersedes_law_clause": (
            "تحل اللائحة التنفيذية الصادرة بالقرار الوزاري رقم (115921) وتاريخ 1446/08/19هـ "
            "محل اللائحة التنفيذية السابقة الصادرة بالقرار الوزاري رقم (70273) وتاريخ 1440/04/11هـ."
        ),
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(
            entries,
            law_status=law_meta["law_status"],
            issuance_tools=law_meta["issuance_tools"],
        ),
        "provenance_level": "fetched_official",
        "article_count": len(entries),
        "articles": entries,
        "safety": {
            "parser": "hrsd_pdf_v1",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "article_count_ok": True,
        },
    }


def parse_sdaia_pdf(pdf_bytes: bytes, source: dict, source_key: str) -> dict:
    """Parse an official SDAIA consolidated Arabic statute PDF (e.g. PDPL
    PersonalData.pdf post-M/148).

    Safety gates:
      - NFKC normalization converts Arabic Presentation Forms-B back to standard
        Unicode Arabic.
      - `_normalize_pdf_parens` repairs mirrored RTL Word-to-PDF parentheses and
        fails closed if any article remains with unbalanced parentheses.
      - Refuses to ingest if reversed Arabic words (e.g. starting with `ة` or
        known reversed markers) appear in article bodies.
      - Requires contiguous 1..N article numbering and zero empty in-force texts.
      - Explicitly marks `(مُلغاة.)` articles (e.g. PDPL Art 32) as `canceled` /
        `historical_only`.
    """
    try:
        import pymupdf  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - optional ingest dep
        raise SystemExit("pymupdf is required for SDAIA PDF ingestion: pip install pymupdf") from exc

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    raw_lines: list[str] = []
    for page in doc:  # type: ignore[attr-defined]
        page_height = page.rect.height
        for block in page.get_text("blocks"):
            if block[6] != 0:
                continue
            btxt = unicodedata.normalize("NFKC", block[4]).strip()
            if not btxt:
                continue
            # Strip standalone header/footer page numbers only.
            if (block[1] <= 55 or block[1] >= page_height - 55) and re.fullmatch(
                r"[0-9٠-٩]{1,3}", btxt
            ):
                continue
            for raw_ln in btxt.splitlines():
                ln = clean_text(raw_ln)
                if ln:
                    raw_lines.append(ln)

    start_idx = next(
        (i for i, ln in enumerate(raw_lines) if ln.startswith("المادة الأولى")),
        None,
    )
    if start_idx is None:
        raise ValueError("SDAIA PDF missing 'المادة الأولى' heading; refusing to ingest.")

    body_lines = _normalize_pdf_parens(raw_lines[start_idx:])

    # Repair Word-to-PDF line splits around Arabic numeric list bullets (`1\n-`)
    # and inline numeric parentheticals (`(\n1)`).
    merged_lines: list[str] = []
    idx = 0
    while idx < len(body_lines):
        ln = body_lines[idx]
        if (
            re.fullmatch(r"\d{1,2}", ln)
            and idx + 1 < len(body_lines)
            and body_lines[idx + 1].startswith("-")
        ):
            merged_lines.append(f"{ln}{body_lines[idx + 1]}")
            idx += 2
            continue
        if (
            ln.endswith("(")
            and idx + 1 < len(body_lines)
            and re.match(r"^\d{1,2}\)?", body_lines[idx + 1])
        ):
            merged_lines.append(ln + body_lines[idx + 1])
            idx += 2
            continue
        merged_lines.append(ln)
        idx += 1

    art_re = re.compile(r"^(المادة\s+[^:]{2,45}):\s*(.*)$")
    entries: list[dict] = []
    current: Optional[dict] = None
    empty_in_force = 0

    def flush() -> None:
        nonlocal current, empty_in_force
        if current is None:
            return
        text = _tighten_paren_spaces(clean_text(" ".join(current.pop("_body"))))
        text = re.sub(r"\(\s*(\d+)\s*\)", r"(\1)", text)
        if _TAG_RE.search(text):
            raise ValueError(f"HTML tag survived in SDAIA article {current['article']}: {text[:100]!r}")
        if _paren_imbalance(text) != 0:
            raise ValueError(
                f"Unbalanced parentheses in SDAIA article {current['article']}: {text[:160]!r}"
            )
        # RTL-reversal integrity check: no Arabic word may start with `ة`.
        words = re.findall(r"[\u0621-\u064A]{3,}", text)
        if any(w.startswith("ة") for w in words):
            raise ValueError(
                f"Reversed Arabic text detected in SDAIA article {current['article']}; refusing."
            )

        norm_short = re.sub(r"[\u064B-\u0652\u0670().\s]", "", text)
        is_canceled = len(norm_short) <= 25 and norm_short in (
            "ملغاة", "ملغاه", "ملغى", "ملغي", "محذوفة", "محذوفه",
        )
        if is_canceled:
            current["status"] = "canceled"
            current["text_status"] = "canceled"
            current["quote_policy"] = "historical_only"
        else:
            if not text:
                empty_in_force += 1
            current["status"] = "in_force"
            current["text_status"] = "operative"
            current["quote_policy"] = "allow_verbatim"

        text_sha = sha256_text(text)
        current["text"] = text
        current["sha256"] = text_sha
        current["consolidated_text"] = None
        current["consolidation_status"] = "not_required"
        current["id"] = f"{source_key}/art-{current['article']}"
        current["article_key"] = f"{source_key}:sdaia-{current['article']}:{text_sha[:8]}"
        entries.append(current)
        current = None

    for ln in merged_lines:
        m = art_re.match(ln)
        if m:
            parsed_num = parse_arabic_article_number(m.group(1))
            if parsed_num is not None:
                flush()
                current = {
                    "article": str(parsed_num),
                    "article_label": m.group(1).strip(),
                    "text_origin": "official_verbatim",
                    "chapter": None,
                    "instrument": source["instrument"],
                    "amendment_history": None,
                    "amendment_note": None,
                    "amendment_instruments": [],
                    "article_url": None,
                    "document_url": source["url"],
                    "fetched_at": None,
                    "fetched_by": "local",
                    "_body": [],
                }
                if m.group(2).strip():
                    current["_body"].append(m.group(2).strip())
                continue
        if current is not None:
            current["_body"].append(ln)

    flush()

    if len(entries) < source["min_articles"] or len(entries) > source["max_articles"]:
        raise ValueError(
            f"SDAIA PDF article count {len(entries)} outside expected range "
            f"[{source['min_articles']}, {source['max_articles']}] for {source_key}."
        )
    numbers = [int(a["article"]) for a in entries]
    if numbers != list(range(1, len(entries) + 1)):
        raise ValueError(f"SDAIA PDF articles are not contiguous 1..{len(entries)}: {numbers[:10]}")
    if empty_in_force:
        raise ValueError(f"{empty_in_force} in-force SDAIA articles have empty text.")

    fetched_at = datetime.now(timezone.utc).isoformat()
    for art in entries:
        art["fetched_at"] = fetched_at

    law_meta: dict[str, Any] = {
        "title_ar": source["title_ar"],
        "law_status_ar": "ساري",
        "law_status": "in_force",
        "issuance_tools": [{"label": source["instrument"], "viewer_url": None}],
        "pdf_total_pages": len(doc),
    }
    return {
        "schema_version": "1.0",
        "law": source_key,
        "title_ar": source["title_ar"],
        "instrument": source["instrument"],
        "publisher": source["publisher"],
        "document_url": source["url"],
        "change_detection_profile": "sdaia_pdf_statute",
        "law_metadata": law_meta,
        "supersedes_law_clause": extract_superseding_clause(entries),
        "fetched_at": fetched_at,
        "fetched_by": "local",
        "source_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "content_sha256": corpus_content_sha256(
            entries,
            law_status=law_meta["law_status"],
            issuance_tools=law_meta["issuance_tools"],
        ),
        "provenance_level": "fetched_official",
        "article_count": len(entries),
        "articles": entries,
        "safety": {
            "parser": "sdaia_pdf_v1",
            "empty_in_force_articles": empty_in_force,
            "html_tags_in_text": False,
            "contiguous_numbers": True,
            "balanced_parentheses": True,
            "article_count_ok": True,
        },
    }


def write_corpus(source_key: str, corpus: dict, out_dir: Path) -> Path:
    """Write the corpus, preserving the previous version on change.

    A changed page never replaces history silently: the previous successful
    file is copied to `versions/<source>/<fetched_at>.json`, and the new file
    points at it through `supersedes`.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{source_key}.json"

    if out_path.exists():
        try:
            previous = json.loads(out_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            previous = None

        if previous:
            same_content = previous.get("content_sha256") == corpus.get("content_sha256")
            if same_content:
                # The legal text did not change (the page bytes may still differ
                # because of chrome/session tokens).  Update the fetch stamp but
                # do not create a meaningless version.
                corpus["supersedes"] = previous.get("supersedes")
            else:
                versions_dir = out_dir / "versions" / source_key
                versions_dir.mkdir(parents=True, exist_ok=True)
                stamp = re.sub(
                    r"[^0-9A-Za-z_.-]+",
                    "-",
                    str(previous.get("fetched_at") or "unknown"),
                ).strip("-")
                version_path = versions_dir / f"{stamp or 'unknown'}.json"
                if not version_path.exists():
                    version_path.write_text(
                        json.dumps(previous, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                corpus["supersedes"] = {
                    "fetched_at": previous.get("fetched_at"),
                    "source_sha256": previous.get("source_sha256"),
                    "content_sha256": previous.get("content_sha256"),
                    "version_file": str(version_path.relative_to(out_dir)).replace("\\", "/"),
                }

    out_path.write_text(
        json.dumps(corpus, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest official Saudi law pages into corpus/.")
    parser.add_argument(
        "--source",
        action="append",
        required=True,
        choices=sorted(SOURCES),
        help="Source key to ingest (repeatable).",
    )
    parser.add_argument(
        "--input",
        help="Optional saved HTML file to parse instead of fetching (single source only).",
    )
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / "saudi_legal_mcp" / "data" / "corpus"),
        help="Output corpus directory.",
    )
    args = parser.parse_args()

    if args.input and len(args.source) != 1:
        parser.error("--input can only be used with exactly one --source")

    out_dir = Path(args.out)
    for source_key in args.source:
        source = SOURCES[source_key]
        if args.input:
            html_bytes = Path(args.input).read_bytes()
        else:
            print(f"[ingest] fetching {source['url']}", file=sys.stderr)
            html_bytes = fetch(source["url"])

        if source["kind"] == "boe":
            corpus = parse_boe(html_bytes, source, source_key)
        elif source["kind"] == "moj":
            corpus = parse_moj(html_bytes, source, source_key)
        elif source["kind"] == "hrsd_statute_pdf":
            ref_articles: Optional[list[dict]] = None
            existing_path = out_dir / f"{source_key}.json"
            if existing_path.exists():
                try:
                    existing_data = json.loads(existing_path.read_text(encoding="utf-8"))
                    if (
                        isinstance(existing_data, dict)
                        and existing_data.get("change_detection_profile") != "hrsd_pdf_statute"
                        and isinstance(existing_data.get("articles"), list)
                    ):
                        ref_articles = existing_data["articles"]
                except (json.JSONDecodeError, OSError):
                    ref_articles = None
            if ref_articles is None:
                versions_dir = out_dir / "versions" / source_key
                if versions_dir.is_dir():
                    for vp in sorted(versions_dir.glob("*.json"), reverse=True):
                        try:
                            vdata = json.loads(vp.read_text(encoding="utf-8"))
                        except (json.JSONDecodeError, OSError):
                            continue
                        if (
                            isinstance(vdata, dict)
                            and vdata.get("change_detection_profile") != "hrsd_pdf_statute"
                            and isinstance(vdata.get("articles"), list)
                        ):
                            ref_articles = vdata["articles"]
                            break
            corpus = parse_hrsd_statute_pdf(
                html_bytes, source, source_key, reference_articles=ref_articles
            )
        elif source["kind"] == "hrsd_pdf":
            corpus = parse_hrsd_pdf(html_bytes, source, source_key)
        elif source["kind"] == "sdaia_pdf":
            corpus = parse_sdaia_pdf(html_bytes, source, source_key)
        else:
            corpus = parse_uqn(html_bytes, source, source_key)

        path = write_corpus(source_key, corpus, out_dir)
        print(
            f"[ingest] {source_key}: {corpus['article_count']} articles "
            f"({corpus['safety']['empty_in_force_articles']} empty) -> {path}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
