"""
damodaran.py — تكلفة رأس المال حسب القطاع من جداول Aswath Damodaran (جامعة نيويورك، تحديث يناير 2026).

نستخدم «تكلفة حقوق الملكية» للقطاع في السوق الأمريكية (عائد خالٍ من المخاطر + بيتا القطاع × علاوة السوق)،
ثم نضيف علاوة مخاطر الدولة (country_data.CRP) وعلاوة حجم وسيولة لمشروع صغير غير مدرج.
فيصبح معدل الخصم موثقاً بمصدرين منشورين بدل معدل أساس عام.
"""
from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

SOURCE = ("Damodaran, Cost of Equity and Capital by Industry (US, يناير 2026): "
          "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/wacc.html")
# علاوة الحجم والسيولة لمشروع صغير غير مدرج (تقدير تحليلي معلن)
SIZE_PREMIUM = 0.02
DEFAULT_INDUSTRY = "Total Market (without financials)"

# القطاع ← (بيتا، تكلفة حقوق الملكية، تكلفة رأس المال)
INDUSTRIES: Dict[str, Tuple[float, float, float]] = {
    "Advertising": (1.21, 0.0935, 0.0781),
    "Aerospace/Defense": (0.95, 0.0817, 0.0760),
    "Air Transport": (1.19, 0.0924, 0.0672),
    "Apparel": (0.94, 0.0812, 0.0713),
    "Auto & Truck": (1.46, 0.1045, 0.0938),
    "Auto Parts": (1.34, 0.0992, 0.0818),
    "Beverage (Alcoholic)": (0.81, 0.0757, 0.0648),
    "Beverage (Soft)": (0.64, 0.0681, 0.0633),
    "Broadcasting": (0.47, 0.0605, 0.0509),
    "Building Materials": (1.11, 0.0891, 0.0785),
    "Business & Consumer Services": (0.89, 0.0791, 0.0723),
    "Chemical (Basic)": (1.01, 0.0846, 0.0622),
    "Chemical (Specialty)": (0.97, 0.0828, 0.0725),
    "Computer Services": (1.09, 0.0880, 0.0783),
    "Construction Supplies": (1.15, 0.0908, 0.0829),
    "Drugs (Pharmaceutical)": (0.98, 0.0833, 0.0785),
    "Education": (0.78, 0.0743, 0.0675),
    "Electrical Equipment": (1.25, 0.0953, 0.0899),
    "Engineering/Construction": (1.21, 0.0935, 0.0869),
    "Entertainment": (0.83, 0.0763, 0.0713),
    "Environmental & Waste Services": (0.95, 0.0817, 0.0743),
    "Farming/Agriculture": (1.13, 0.0899, 0.0727),
    "Food Processing": (0.61, 0.0666, 0.0579),
    "Food Wholesalers": (0.87, 0.0782, 0.0653),
    "Furn/Home Furnishings": (0.82, 0.0762, 0.0653),
    "Green & Renewable Energy": (0.86, 0.0777, 0.0604),
    "Healthcare Products": (0.91, 0.0800, 0.0754),
    "Healthcare Support Services": (0.87, 0.0784, 0.0683),
    "Hospitals/Healthcare Facilities": (0.80, 0.0752, 0.0619),
    "Hotel/Gaming": (1.08, 0.0877, 0.0736),
    "Household Products": (0.82, 0.0759, 0.0703),
    "Information Services": (0.92, 0.0806, 0.0700),
    "Machinery": (0.96, 0.0825, 0.0770),
    "Metals & Mining": (1.04, 0.0860, 0.0820),
    "Oil/Gas Distribution": (0.67, 0.0693, 0.0578),
    "Oilfield Svcs/Equip.": (0.95, 0.0819, 0.0704),
    "Packaging & Container": (1.02, 0.0851, 0.0675),
    "Paper/Forest Products": (0.96, 0.0822, 0.0693),
    "Power": (0.48, 0.0610, 0.0501),
    "Real Estate (Development)": (0.84, 0.0771, 0.0582),
    "Real Estate (Operations & Services)": (0.97, 0.0826, 0.0741),
    "Recreation": (1.02, 0.0851, 0.0676),
    "Restaurant/Dining": (0.92, 0.0807, 0.0716),
    "Retail (Distributors)": (0.95, 0.0818, 0.0722),
    "Retail (General)": (0.81, 0.0754, 0.0727),
    "Retail (Grocery and Food)": (1.12, 0.0894, 0.0724),
    "Retail (Special Lines)": (1.09, 0.0881, 0.0801),
    "Rubber& Tires": (0.53, 0.0631, 0.0448),
    "Shipbuilding & Marine": (0.75, 0.0731, 0.0669),
    "Software (Internet)": (1.69, 0.1148, 0.1066),
    "Software (System & Application)": (1.28, 0.0964, 0.0934),
    "Steel": (1.06, 0.0869, 0.0776),
    "Telecom. Services": (0.63, 0.0675, 0.0539),
    "Tobacco": (0.79, 0.0749, 0.0694),
    "Transportation": (0.86, 0.0779, 0.0672),
    "Trucking": (1.01, 0.0846, 0.0752),
    "Utility (Water)": (0.41, 0.0579, 0.0493),
    "Total Market (without financials)": (0.99, 0.0837, 0.0772),
}

# كلمات مفتاحية (عربي/إنجليزي) ← قطاع Damodaran، تُستخدم إن لم يحدد المخطط القطاع
_KEYWORDS = [
    (r"زيت|عصر|مطحن|طحين|ألبان|البان|أغذية|اغذية|غذائ|تمور|تعبئة مياه|حلويات|مخبز|food|dairy|oil mill|flour", "Food Processing"),
    (r"مزرعة|زراع|دواجن|أسماك|اسماك|استزراع|محاصيل|بذور|farm|poultry|aquaculture|agri", "Farming/Agriculture"),
    (r"مطعم|مقهى|كافيه|كوفي|restaurant|cafe|coffee shop", "Restaurant/Dining"),
    (r"فندق|منتجع|نزل|سياح|hotel|resort|tourism", "Hotel/Gaming"),
    (r"منصة|تطبيق|متجر إلكتروني|تجارة إلكترونية|marketplace|platform|app|e-?commerce|saas", "Software (Internet)"),
    (r"برمج|software", "Software (System & Application)"),
    (r"توصيل|نقل|شحن|لوجست|logistic|delivery|shipping|transport", "Transportation"),
    (r"شاحنات|trucking", "Trucking"),
    (r"مستشفى|عيادة|مركز طبي|hospital|clinic", "Hospitals/Healthcare Facilities"),
    (r"دواء|أدوية|ادوية|صيدل|pharma", "Drugs (Pharmaceutical)"),
    (r"مدرسة|تعليم|تدريب|أكاديمية|school|education|training", "Education"),
    (r"إسمنت|اسمنت|طوب|بلوك|رخام|cement|brick|block", "Building Materials"),
    (r"مقاولات|إنشاء|انشاء|construction", "Engineering/Construction"),
    (r"حديد|صلب|steel", "Steel"),
    (r"تعدين|منجم|ذهب|mining", "Metals & Mining"),
    (r"طاقة شمسية|متجددة|رياح|solar|renewable", "Green & Renewable Energy"),
    (r"كهرباء|محطة توليد|power plant", "Power"),
    (r"بلاستيك|تغليف|عبوات|كرتون|packaging|plastic", "Packaging & Container"),
    (r"ورق|مناديل|paper|tissue", "Paper/Forest Products"),
    (r"منظفات|صابون|detergent|soap", "Household Products"),
    (r"كيماو|أسمدة|اسمدة|chemical|fertili", "Chemical (Basic)"),
    (r"ملابس|خياطة|نسيج|أقمشة|apparel|textile|garment", "Apparel"),
    (r"أثاث|اثاث|furniture", "Furn/Home Furnishings"),
    (r"سوبرماركت|بقالة|هايبر|grocery|supermarket", "Retail (Grocery and Food)"),
    (r"تجزئة|محل|retail|shop", "Retail (Special Lines)"),
    (r"جملة|توزيع|wholesale|distribut", "Retail (Distributors)"),
    (r"عقار|سكني|real estate", "Real Estate (Development)"),
    (r"نفايات|تدوير|recycl|waste", "Environmental & Waste Services"),
    (r"مياه|تحلية|water", "Utility (Water)"),
    (r"مشروبات|عصائر|beverage|juice", "Beverage (Soft)"),
    (r"ورشة|سيارات|قطع غيار|auto parts|garage", "Auto Parts"),
    (r"مصنع|تصنيع|factory|manufactur", "Machinery"),
    (r"اتصالات|telecom", "Telecom. Services"),
    (r"إعلان|اعلان|تسويق|advertis|marketing", "Advertising"),
    (r"خدمات|استشار|services|consult", "Business & Consumer Services"),
]


def match_industry(text: str = "", hint: Optional[str] = None) -> str:
    """يحدد قطاع Damodaran: من اسم صريح يقترحه المخطط، وإلا من الكلمات المفتاحية، وإلا متوسط السوق."""
    if hint:
        h = hint.strip().lower()
        for name in INDUSTRIES:
            if name.lower() == h:
                return name
    low = (text or "").lower()
    for pattern, name in _KEYWORDS:
        if re.search(pattern, low):
            return name
    return DEFAULT_INDUSTRY


def sector_cost_of_equity(industry: str) -> Tuple[float, float]:
    """(بيتا، تكلفة حقوق الملكية) للقطاع."""
    beta, coe, _ = INDUSTRIES.get(industry, INDUSTRIES[DEFAULT_INDUSTRY])
    return beta, coe
