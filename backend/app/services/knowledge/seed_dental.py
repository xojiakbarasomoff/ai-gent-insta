"""Seed data for a demo DENTAL (stomatologiya) clinic — deterministic, bilingual.

Backs the Telegram bot's dental-only Q&A. Idempotent: skips seeding if the
knowledge base already has items (unless force=True). Tag conventions match the
KB search anchor tags (narx/price/цена, xizmat/service/услуга, ish_vaqti/hours/
часы, manzil/address/адрес, shifokor/doctor/врач, tayyorgarlik/preparation) so
intent-targeted search grounds answers correctly.
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_item import KnowledgeItem
from app.services.knowledge.service import KBCategory

# Each entry: (category, title, content_uz, content_ru, tags)
_SEED: list[tuple[str, str, str, str, list[str]]] = [
    # --- clinic_info ---
    (KBCategory.CLINIC_INFO.value, "Klinika manzili",
     "Stomatologiya klinikasi manzili: Toshkent shahri, Yunusobod tumani, Amir Temur shoh ko'chasi 45.",
     "Адрес стоматологической клиники: город Ташкент, Юнусабадский район, проспект Амира Темура 45.",
     ["manzil", "address", "адрес", "klinika"]),
    (KBCategory.CLINIC_INFO.value, "Ish vaqti",
     "Klinika dushanbadan shanbagacha 09:00 dan 19:00 gacha ishlaydi. Yakshanba — dam olish kuni.",
     "Клиника работает с понедельника по субботу с 09:00 до 19:00. Воскресенье — выходной.",
     ["ish_vaqti", "hours", "часы", "klinika"]),
    (KBCategory.CLINIC_INFO.value, "Kontaktlar",
     "Telefon: +998 71 250 10 10.",
     "Телефон: +998 71 250 10 10.",
     ["kontakt", "telefon", "телефон", "klinika"]),
    # --- services_prices (dental) ---
    (KBCategory.SERVICES_PRICES.value, "Stomatolog ko'rigi narxi",
     "Stomatolog ko'rigi va konsultatsiyasi narxi: 100 000 so'm.",
     "Стоимость осмотра и консультации стоматолога: 100 000 сум.",
     ["stomatolog", "стоматолог", "korik", "konsultatsiya", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Tish davolash narxi (karies)",
     "Karies davolash va plomba qo'yish narxi: 250 000 so'mdan boshlanadi.",
     "Лечение кариеса и установка пломбы: от 250 000 сум.",
     ["karies", "кариес", "plomba", "пломба", "davolash", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Tish olib tashlash narxi",
     "Tishni olib tashlash (ekstraksiya) narxi: 200 000 so'mdan boshlanadi.",
     "Удаление зуба (экстракция): от 200 000 сум.",
     ["olib", "ekstraksiya", "удаление", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Professional tish tozalash narxi",
     "Professional tish tozalash (gigiyena) narxi: 350 000 so'm.",
     "Профессиональная чистка зубов (гигиена): 350 000 сум.",
     ["tozalash", "gigiyena", "чистка", "гигиена", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Tish protezlash narxi",
     "Tish protezlash va koronka narxi: 1 200 000 so'mdan boshlanadi.",
     "Протезирование зубов и коронка: от 1 200 000 сум.",
     ["protez", "koronka", "протез", "коронка", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Tish implantatsiyasi narxi",
     "Tish implantatsiyasi narxi: 4 500 000 so'mdan boshlanadi.",
     "Имплантация зуба: от 4 500 000 сум.",
     ["implant", "implantatsiya", "имплант", "имплантация", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    (KBCategory.SERVICES_PRICES.value, "Tishni oqartirish narxi",
     "Tishni oqartirish (otbelivaniye) narxi: 800 000 so'm.",
     "Отбеливание зубов: 800 000 сум.",
     ["oqartirish", "отбеливание", "tish", "narx", "price", "цена", "xizmat", "service", "услуга"]),
    # --- doctors (dental) ---
    (KBCategory.DOCTORS.value, "Dr. Karimova — Stomatolog-terapevt",
     "Dr. Karimova — stomatolog-terapevt, karies va kanal davolash bo'yicha 8 yillik tajriba.",
     "Доктор Каримова — стоматолог-терапевт, 8 лет опыта в лечении кариеса и каналов.",
     ["karimova", "stomatolog", "стоматолог", "terapevt", "shifokor", "doctor", "врач"]),
    (KBCategory.DOCTORS.value, "Dr. Rashidov — Stomatolog-xirurg",
     "Dr. Rashidov — stomatolog-xirurg, tish olib tashlash va implantatsiya bo'yicha 12 yillik tajriba.",
     "Доктор Рашидов — стоматолог-хирург, 12 лет опыта в удалении зубов и имплантации.",
     ["rashidov", "stomatolog", "стоматолог", "xirurg", "хирург", "implant", "shifokor", "doctor", "врач"]),
    (KBCategory.DOCTORS.value, "Dr. Yusupova — Ortodont",
     "Dr. Yusupova — ortodont, breket va tishlarni to'g'rilash bo'yicha 9 yillik tajriba.",
     "Доктор Юсупова — ортодонт, 9 лет опыта в установке брекетов и исправлении прикуса.",
     ["yusupova", "ortodont", "ортодонт", "breket", "брекет", "shifokor", "doctor", "врач"]),
    # --- doctor_schedule (dental) ---
    (KBCategory.DOCTOR_SCHEDULE.value, "Stomatolog-terapevt qabul jadvali",
     "Stomatolog-terapevt Dr. Karimova qabuli: dushanba-shanba, 10:00-17:00.",
     "Приём стоматолога-терапевта доктора Каримовой: понедельник-суббота, 10:00-17:00.",
     ["stomatolog", "стоматолог", "karimova", "jadval", "ish_vaqti", "hours", "часы", "schedule"]),
    (KBCategory.DOCTOR_SCHEDULE.value, "Stomatolog-xirurg qabul jadvali",
     "Stomatolog-xirurg Dr. Rashidov qabuli: dushanba, chorshanba, juma, 09:00-14:00.",
     "Приём стоматолога-хирурга доктора Рашидова: понедельник, среда, пятница, 09:00-14:00.",
     ["stomatolog", "стоматолог", "xirurg", "rashidov", "jadval", "ish_vaqti", "hours", "часы", "schedule"]),
    # --- faq (dental) ---
    (KBCategory.FAQ.value, "Qabulga yozilish",
     "Qabulga telefon orqali yoki Telegram bot orqali yozilishingiz mumkin.",
     "Записаться на приём можно по телефону или через Telegram-бот.",
     ["navbat", "yozilish", "запись", "qabul", "faq"]),
    (KBCategory.FAQ.value, "To'lov usullari",
     "To'lovni naqd, plastik karta yoki bo'lib to'lash (rassrochka) orqali amalga oshirishingiz mumkin.",
     "Оплата возможна наличными, картой или в рассрочку.",
     ["tolov", "оплата", "rassrochka", "рассрочка", "faq"]),
    (KBCategory.FAQ.value, "Bolalar stomatologi",
     "Bizda bolalar stomatologi (detskiy stomatolog) qabuli mavjud.",
     "У нас есть приём детского стоматолога.",
     ["bolalar", "детский", "stomatolog", "стоматолог", "faq"]),
    (KBCategory.FAQ.value, "Kafolat",
     "Plomba va protez ishlariga kafolat beriladi; muddati ish turiga bog'liq.",
     "На пломбы и протезы предоставляется гарантия; срок зависит от вида работы.",
     ["kafolat", "гарантия", "faq"]),
    (KBCategory.FAQ.value, "Avtoturargoh",
     "Klinika oldida bepul avtoturargoh mavjud.",
     "Перед клиникой есть бесплатная парковка.",
     ["avtoturargoh", "parkovka", "парковка", "faq"]),
    (KBCategory.FAQ.value, "Tilni tanlash",
     "Biz o'zbek va rus tillarida xizmat ko'rsatamiz.",
     "Мы обслуживаем на узбекском и русском языках.",
     ["til", "язык", "faq"]),
    # --- preparation_instructions (dental) ---
    (KBCategory.PREPARATION_INSTRUCTIONS.value, "Tish olishdan oldin tayyorgarlik",
     "Tish olib tashlashdan oldin yengil ovqatlaning va spirtli ichimliklardan saqlaning.",
     "Перед удалением зуба легко поешьте и воздержитесь от алкоголя.",
     ["olib", "удаление", "tayyorgarlik", "preparation", "подготовка"]),
    (KBCategory.PREPARATION_INSTRUCTIONS.value, "Implantatsiyaga tayyorgarlik",
     "Implantatsiyadan oldin shifokor ko'rsatmasiga ko'ra rentgen (KT) qildiring.",
     "Перед имплантацией сделайте рентген (КТ) по назначению врача.",
     ["implant", "имплант", "rentgen", "tayyorgarlik", "preparation", "подготовка"]),
    # --- operator_rules ---
    (KBCategory.OPERATOR_RULES.value, "Operatorga ulash qoidasi",
     "Murakkab, tibbiy yoki noaniq holatlarda suhbat operatorga uzatiladi.",
     "В сложных, медицинских или неясных случаях разговор передаётся оператору.",
     ["operator", "оператор", "rules"]),
    # --- emergency_policy ---
    (KBCategory.EMERGENCY_POLICY.value, "Favqulodda holat siyosati",
     "Favqulodda tibbiy holatda (kuchli og'riq, qattiq qon ketishi, shish) darhol 103 raqamiga "
     "qo'ng'iroq qiling yoki eng yaqin shifoxonaga murojaat qiling.",
     "В экстренной медицинской ситуации (сильная боль, обильное кровотечение, отёк) немедленно "
     "звоните по номеру 103 или обратитесь в ближайшую больницу.",
     ["favqulodda", "103", "emergency", "экстренн"]),
]


async def seed_dental_clinic(session: AsyncSession, *, force: bool = False) -> int:
    """Insert demo dental KB items. Returns the number inserted (0 if already seeded)."""
    if not force:
        existing = await session.scalar(select(func.count()).select_from(KnowledgeItem))
        if existing:
            return 0

    session.add_all(
        KnowledgeItem(
            category=cat, title=title, content_uz=uz, content_ru=ru, tags=tags, is_active=True
        )
        for (cat, title, uz, ru, tags) in _SEED
    )
    await session.flush()
    return len(_SEED)
