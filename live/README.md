# البث المباشر 24/7

ختمة واحدة متصلة من الفاتحة إلى الناس، ثم تبدأ ختمة جديدة. القارئ يُختار عشوائياً لكل سورة، ولا يتكرر في سورتين متتاليتين عند التبديل. القارئ يبقى للسور التالية حتى يتجاوز مجموع تلاوته 10 دقائق (`min_seconds`). الشاشة: صورة مكة نفسها مع تأثير القطرات المستخدم في فيديوهات الدوسري، ويتغير اسم القارئ واسم السورة مع كل سورة. الصوت من mp3quran.net لكل القرّاء.

هذا المجلد مستقل عن النشر اليومي، ولا يمسّ `pipeline.py` ولا الحالة `state/`.

## التشغيل على Oracle Cloud Always Free
1. أنشئ VM: **Ampere A1** (ARM)، بـ 2 OCPU و12GB، ونظام Ubuntu 22.04. الـ E2.1.Micro ضعيف جداً للترميز.
2. من YouTube Studio: Create ← Go live ← Stream. انسخ **Stream key** (اختر مفتاحاً دائماً Reusable). وفي الإعدادات:
   - **Auto-start: تشغيل**
   - **Auto-stop: إيقاف**، حتى لا ينتهي البث عند انقطاع قصير.
3. على السيرفر:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/abdullahallawi83-vb/quran-channel/main/live/setup.sh | sudo bash -s -- STREAM_KEY
   ```
4. المتابعة: `journalctl -u quran-live -f`

## أوامر
| الأمر | الوظيفة |
|---|---|
| `python live/stream.py --check` | مصدر كل قارئ وعدد سوره (يجب 114) |
| `python live/stream.py --plan 60` | محاكاة ترتيب القرّاء دون بث |
| `sudo systemctl restart quran-live` | إعادة التشغيل (يكمل من نفس السورة) |

## إضافة قارئ
سطر واحد في `config/live.json` ضمن `reciters`، ثم `sudo systemctl restart quran-live`:
```json
{"id": "afasy", "name_ar": "مشاري العفاسي", "name_en": "Mishary Alafasy", "mp3quran": "مشاري العفاسي"}
```
- `mp3quran`: اسم القارئ بالعربي كما في mp3quran.net (المصحف المرتل، حفص).
- `archive_id` (اختياري): إذا وُضع يُقدَّم على mp3quran.
- صورة القارئ (اختياري): `reciters/<id>/photo.jpg`.

## ضمانات
- موضع الختمة يُحفظ عند بداية كل سورة، فيكمل بعد أي إعادة تشغيل.
- إذا انقطع الاتصال بيوتيوب، يُعاد تشغيل المُرمّز وحده خلال 5 ثوانٍ.
- إذا فشل تنزيل ملف قارئ، يقرأ السورةَ قارئٌ آخر، فلا تُتخطى أي سورة.
- أثناء انتظار التنزيل، يستمر البث بصمت قصير ولا ينقطع.
