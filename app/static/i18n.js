(function () {
  const AR = {
    "nav.features": "المميزات",
    "nav.compare": "وفر التكاليف",
    "nav.pricing": "الأسعار",
    "nav.guide": "الشرح والدليل",
    "nav.login": "تسجيل الدخول",
    "nav.start_trial": "ابدأ تجربة مجانية",
    "hero.pill": "تجربة مجانية 7 أيام · بدون بطاقة بنكية",
    "hero.title": "اربط أرقام واتساب متعددة بـ GoHighLevel في 60 ثانية",
    "hero.sub": "مراسلة ثنائية الاتجاه داخل محادثات وأوتوميشن GoHighLevel. امسح QR كود، أضف تاجات تلقائياً، ووجّه ردود الأرقام بذكاء.",
    "hero.cta_primary": "أنشئ حسابك وابدأ التجربة المجانية",
    "hero.cta_sec": "احسب التوفير",
    "feat.title": "مصمم لوكالات والشركات على GoHighLevel",
    "feat.sub": "كل ما تحتاجه لتشغيل واتساب مباشرة داخل الـ CRM.",
    "feat.1.t": "ربط فوري بالـ QR",
    "feat.1.d": "ثبّت التطبيق، امسح الـ QR كود، وابدأ الإرسال والاستقبال في أقل من دقيقة.",
    "feat.2.t": "تعدد الأرقام والتوجيه الذكي",
    "feat.2.d": "اربط عدة أرقام لكل Sub-account، والردود ترجع تلقائياً من نفس الرقم الذي راسلك منه العميل.",
    "feat.3.t": "تاجات تلقائية وأوتوميشن",
    "feat.3.d": "أضف تاجات مخصصة لكل رقم تلقائياً وشغّل رسائل الواتساب من Workflows.",
    "feat.4.t": "فويس نوت وميديا ثنائية الاتجاه",
    "feat.4.d": "سجّل وأرسل Voice Notes حقيقية من داخل GoHighLevel، مع استقبال وإرسال الصور والفيديو والملفات.",
    "feat.5.t": "مزامنة جروبات الواتساب",
    "feat.5.d": "إمكانية تحويل رسائل جروبات الواتساب إلى GoHighLevel باسم المرسل عشان فريقك يتابع كل العملاء.",
    "feat.6.t": "باقات مرنة للوكالات (Agencies)",
    "feat.6.d": "أدِر عدة Sub-accounts تحت حساب وكالة واحد بحد أقصى مرن لعدد الحسابات والأرقام حسب الاتفاق.",
    "cmp.title": "توقف عن دفع رسوم Templates لـ Meta",
    "cmp.sub": "واجهة Meta الرسمية تحاسبك على كل رسالة تسويقية. قارن بنفسك:",
    "cmp.meta.t": "Meta API الرسمي",
    "cmp.meta.p": "3–5.5 جنيه / رسالة",
    "cmp.meta.1": "200–350 رسالة تسويقية = 1,000+ جنيه",
    "cmp.meta.2": "1,000 رسالة = 5,000+ جنيه شهرياً",
    "cmp.meta.3": "موافقات قوالب معقدة وتأخير",
    "cmp.our.p": "1,000 جنيه / شهر ثابت",
    "cmp.our.1": "رسائل غير محدودة في المحادثات والأوتوميشن",
    "cmp.our.2": "بدون أي رسوم على الرسائل أو القوالب",
    "cmp.our.3": "ربط فوري بالـ QR في 60 ثانية",
    "cmp.fair.t": "حماية Anti-Ban والاستخدام العادل",
    "cmp.fair.d": "يتضمن طابور حماية مدمج (Anti-Ban Queue) مع محاكاة الكتابة (Typing...) وفواصل زمنية عشوائية. عند إرسال حملات Bulk في GHL استخدم دائماً وضع Drip Mode وتجنب السبام لحماية رقمك.",
    "how.title": "كيف يعمل؟",
    "how.sub": "ثلاث خطوات بسيطة للانطلاق.",
    "how.1.t": "1. أنشئ حسابك",
    "how.1.d": "سجّل بياناتك وفعّل حسابك بكود OTP.",
    "how.2.t": "2. اربط GoHighLevel و QR",
    "how.2.d": "اختر الـ Sub-account وامسح الـ QR كود.",
    "how.3.t": "3. أتمت وتوسّع",
    "how.3.d": "تحدث من GHL وفعّل باقتك عبر Paymob أو Kashier.",
    "price.title": "باقات واضحة وبسيطة",
    "price.sub": "ابدأ بتجربة مجانية 7 أيام، وقم بالترقية في أي وقت.",
    "auth.signup_title": "ابدأ تجربتك المجانية (7 أيام)",
    "auth.signup_sub": "أنشئ حسابك أولاً، ثم اربط حساب GoHighLevel الخاص بك.",
    "auth.name": "الاسم الكامل",
    "auth.email": "البريد الإلكتروني",
    "auth.phone": "رقم الواتساب / الهاتف",
    "auth.pass": "كلمة المرور (6 أحرف على الأقل)",
    "auth.signup_btn": "إنشاء الحساب والمتابعة",
    "auth.have_acc": "لديك حساب بالفعل؟",
    "auth.login_link": "تسجيل الدخول",
    "auth.login_title": "مرحباً بعودتك",
    "auth.login_sub": "سجّل دخولك لإدارة ربط الواتساب بـ GoHighLevel.",
    "auth.login_btn": "دخول",
    "auth.no_acc": "ليس لديك حساب؟",
    "auth.otp_title": "تفعيل الحساب",
    "auth.otp_sub": "أرسلنا كود تحقق من 6 أرقام إلى بريدك الإلكتروني / واتساب:",
    "auth.otp_btn": "تأكيد وتفعيل التجربة",
    "auth.otp_resend": "إعادة إرسال الكود",
    "app.connect_ghl": "+ ربط حساب GoHighLevel",
    "app.linked": "الحسابات المربوطة (Sub-accounts)",
    "app.manage": "إدارة الأرقام والتاجات والاشتراك",
    "app.logout": "تسجيل الخروج",
    "connect.title": "أرقام الواتساب والإعدادات",
    "connect.add": "+ إضافة رقم واتساب",
    "connect.upgrade": "ترقية / تجديد الاشتراك",
    "connect.tags": "تاجات تلقائية للعملاء الجدد (مفصولة بفاصلة)",
    "connect.groups": "قراءة رسائل الجروبات (تحويلها لـ GHL)",
    "connect.save": "حفظ الإعدادات",
    "connect.scan": "مسح QR كود",
    "connect.disconnect": "فصل الرقم",
    "guide.nav_app": "لوحة التحكم",
    "guide.title": "دليل الاستخدام والإعداد الكامل",
    "guide.sub": "شرح كامل لكيفية ربط واتساب بـ GoHighLevel، إدارة الأرقام، إرسال الميديا والفويس نوت، وباقات الوكالات.",
    "guide.s1.t": "1. البداية في 4 خطوات",
    "guide.s1.a_t": "1) إنشاء وتفعيل الحساب",
    "guide.s1.a_d": "سجّل من /signup وفعّل كود OTP من 6 أرقام عبر الإيميل أو واتساب لبدء التجربة المجانية.",
    "guide.s1.b_t": "2) ربط حساب GoHighLevel",
    "guide.s1.b_d": "اضغط \"+ ربط حساب GoHighLevel\" من /app واختار الـ Sub-account.",
    "guide.s1.c_t": "3) مسح الـ QR كود",
    "guide.s1.c_d": "من داخل تبويب الواتساب في GHL (/connect)، أنشئ الـ QR وامسحه من الأجهزة المرتبطة في واتساب.",
    "guide.s1.d_t": "4) ابدأ المراسلة والأوتوميشن",
    "guide.s1.d_d": "رد مباشرة من محادثات GHL أو أرسل رسائل تلقائية من Workflows.",
    "guide.s2.t": "2. كل ما يمكنك فعله",
    "guide.s2.1": "تعدد الأرقام والتوجيه الذكي: اربط عدة أرقام في نفس الـ Sub-account، والرد يخرج تلقائياً من نفس الرقم الذي راسلك منه العميل.",
    "guide.s2.2": "تاجات تلقائية لكل رقم: أضف تاجات مخصصة تلقائياً للعملاء الجدد حسب رقم الواتساب.",
    "guide.s2.3": "مزامنة الجروبات: فعّل خيار قراءة الجروبات لتحويل رسائل الجروبات لـ GHL باسم المرسل.",
    "guide.s2.4": "الميديا والملفات ثنائية الاتجاه: أرسل واستقبل الصور والفيديو والـ PDF. الملفات الواردة تُرفع مباشرة على GHL Media Storage ولا تنتهي صلاحيتها.",
    "guide.s2.5": "فويس نوت حقيقية (PTT): أي ملف صوتي يُرسل من GHL يصل كـ Voice Note حقيقية على واتساب (يُحوّل تلقائياً إلى OGG/Opus).",
    "guide.s2.6": "باقات مرنة للوكالات: تدير الوكالة عدة Sub-accounts تحت حساب واحد حسب الحد المتفق عليه.",
    "guide.s3.t": "3. إضافة زرار المايكروفون (Voice Note) داخل GHL",
    "guide.s3.d": "يمكن للوكالات إضافة أيقونة المايكروفون داخل شريط أدوات المحادثات في GHL (بجانب الإيموجي والمرفقات):",
    "guide.s3.st1": "افتح Agency View ← Settings ← Company ← Custom JS في GoHighLevel.",
    "guide.s3.st2": "انسخ الكود التالي وألصقه هناك ثم اضغط Save changes.",
    "guide.s3.st3": "اعمل Refresh لصفحة المحادثات في GHL وستظهر أيقونة 🎤 بجانب باقي الأيقونات.",
    "guide.s3.copy": "نسخ الكود",
    "guide.s4.t": "4. نصائح الاستخدام الآمن وحماية الأرقام",
    "guide.s4.queue": "طابور حماية مدمج (Anti-Ban Queue & Typing): كل رسالة صادرة ترسل مؤشر 'جاري الكتابة...' (أو 'جاري التسجيل...' للفويس نوت) مع فواصل زمنية عشوائية لمنع الإرسال المتزامن.",
    "guide.s4.1": "سخّن الأرقام الجديدة تدريجياً قبل إرسال حملات أوتوميشن كبيرة.",
    "guide.s4.2": "أضف فواصل زمنية بين خطوات الـ Workflows وتجنب السبام العشوائي.",
    "guide.s4.3": "الجلسات محفوظة في قاعدة البيانات ولن تفصل مع تحديثات السيرفر.",
    "guide.drip.t": "⚠️ مهم جداً: استخدم دائماً وضع Drip Mode عند إرسال Bulk في GHL",
    "guide.drip.d": "لا ترسل رسائل جماعية لمئات العملاء دفعة واحدة حتى لا يتعرض رقمك للحظر. فعّل Drip Mode داخل GoHighLevel:",
    "guide.drip.1": "افتح Contacts ← Smart Lists، حدد العملاء، واضغط Send SMS / WhatsApp.",
    "guide.drip.2": "اختر Add in Drip Mode (ولا تختر الإرسال دفعة واحدة).",
    "guide.drip.3": "اضبط Batch Quantity على 10–20 عميل وRepeat After على 5–10 دقائق (أو أكثر للأرقام الجديدة)."
  };

  const EN = {};

  function applyLang(lang) {
    const isAr = lang === "ar";
    document.documentElement.dir = isAr ? "rtl" : "ltr";
    document.documentElement.lang = isAr ? "ar" : "en";

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (!(key in EN)) EN[key] = el.textContent;
      el.textContent = isAr && AR[key] ? AR[key] : EN[key];
    });

    const btn = document.getElementById("lang-btn");
    if (btn) btn.textContent = isAr ? "EN" : "عربي";
    localStorage.setItem("wa_bridge_lang", lang);
  }

  window.toggleLang = function () {
    const cur = localStorage.getItem("wa_bridge_lang") || "en";
    applyLang(cur === "ar" ? "en" : "ar");
  };

  window.applyCurrentLang = function () {
    applyLang(localStorage.getItem("wa_bridge_lang") || "en");
  };

  document.addEventListener("DOMContentLoaded", function () {
    applyLang(localStorage.getItem("wa_bridge_lang") || "en");
  });
})();
