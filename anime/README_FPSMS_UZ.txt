ANIME BOT — FPS.ms UCHUN TAYYOR PAKET

1) ZIP ichidagi anime papkasining ICHIDAGI fayllarni serverning asosiy papkasiga yuklang.
   bot.py, anime_data.json va requirements.txt bir papkada turishi kerak.

2) FPS.ms panelida Python container tanlang.
   Python 3.11 ishlatish tavsiya etiladi.

3) Environment Variables / Variables bo'limida:
   BOT_TOKEN = BotFather bergan YANGI token
   Tokenni bot.py ichiga yozmang va hech kimga yubormang.

4) Console/Terminal bo'limida:
   pip install -r requirements.txt

5) Startup / Start command:
   python bot.py

6) Start bosing va Console loglarini tekshiring.

MUHIM:
- Oldingi ZIP ichida bot tokeni ochiq bo'lgan. Uni BotFather orqali bekor qilib,
  yangi token oling. Eski tokenni ishlatmang.
- anime_data.json ichida eski admin paroli saqlangan bo'lishi mumkin.
  Bot ishga tushgach admin parolini yangilang.
- anime_data.json faylini o'chirmang: unda anime va epizod ma'lumotlari bor.
- Bepul hostingda 24 soatlik limit/yangilash qoidasi FPS.ms tarifiga bog'liq.
  Panelda Renew/Extend talab qilinsa, muddat tugashidan oldin bosing.
- Bepul tarif xotirasi aiogram uchun yetmasligi mumkin; xotira xatosi chiqsa,
  tarif yoki yengilroq muhit kerak bo'ladi.

YANGI: KANAL POSTIDAGI "YUKLAB OLISH" TUGMASI
- Bot ichida: Admin panel -> "📣 Kanalga post (Yuklab olish)".
- Avval "Post kanalini sozlash" orqali kanalni kiriting (bot kanalda admin bo'lishi kerak).
- Keyin animeni tanlang -> "Kanalga yuborish". Kanalda rasm + "• Yuklab Olish •" tugmasi chiqadi.
- Tugma bosilsa t.me/<bot>?start=anime_<ID> ochiladi va bot ichida shu anime
  (rasm + qismlar tugmalari) chiqadi. Majburiy obuna yoqilgan bo'lsa, obunadan keyin ham shu anime ochiladi.
- Anime ID faqat lotin harf, raqam, _ va - dan iborat bo'lishi kerak (masalan: 2, one_piece).

YANGI: PREMIUM KANAL
- Admin panel -> "Kanalga post" -> "Premium kanalni sozlash": premium kanalni kiriting (bot kanalda admin bo'lsin).
- Qism qo'shishda (anime yaratgandan keyin ham) bot so'raydi: "Qaysi kanalga yuboramiz?"
  * Premium kanalga - har bir yuborilgan video premium kanalga ham tashlanadi (nom, fasl, qism izohi bilan).
  * Oddiy kanalga - "Tugatdim" bosilganda anime posti ("Yuklab Olish" tugmasi bilan) oddiy kanalga tashlanadi.
  * Kanalga yubormasdan - faqat botga saqlanadi.
- Mavjud animening hamma qismini premium kanalga yuborish: Kanalga post -> anime -> "Premium kanalga: barcha qismlar".

YANGI: PREMIUM ANIME
- Anime yaratganda bot so'raydi: "Premium" yoki "Oddiy". Keyin odatdagidek ma'lumotlar va qismlar qo'shiladi.
- Premium animeni faqat premium olgan foydalanuvchi ochadi. Premium olmaganlarga: "Siz premium sotib olmagansiz" + "Premium sotib olish" tugmasi chiqadi
  (qidiruvda, kanal postidagi "Yuklab Olish" tugmasida, qismlar va videoda ham).
- Eski animeni o'zgartirish: Animelarni boshqarish -> anime -> "Turi: Oddiy/Premium" tugmasi.
- Premium berish: Admin panel -> Premium sozlamalari -> "Premium foydalanuvchilar".
  Berish: "ID KUN" (masalan 123456789 30), muddatsiz: "123456789 0", olib tashlash: "-123456789".
  Foydalanuvchi ID si premium tugmasini bosib adminga yozganda xabar ichida avtomatik yoziladi.
- Adminlar (parol bilan kirgan) hamma premium animelarni ko'ra oladi.

YANGI: ULASHISH/SAQLASHNI TAQIQLASH
- Botdagi hamma xabar, rasm va videolar protect_content bilan yuboriladi: forward qilib, saqlab bo'lmaydi.
- Kanalga yuboriladigan anime posti himoyasiz (ulashilsin deb).
