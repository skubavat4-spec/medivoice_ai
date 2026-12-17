import calendar
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone

from accounts.models import DoctorProfile, PatientProfile, User
from appointments.models import Appointment, AppointmentStatusHistory
from hospital.models import Department, DoctorAvailability, HospitalFAQ, HospitalSetting
from notifications.models import Notification
from patientcare.models import FollowUp, HealthReport, PatientVisit

BOOKING_SESSION_KEY = "assistant_booking_state"
LANG_SESSION_KEY = "assistant_lang"

# Trilingual Health Guidance Catalog: (keywords_tuple, department_name, {en, hi, gu})
HEALTH_RULES = [
    (
        ("fever", "bukhar", "temperature", "viral", "chills", "body ache", "body pain",
         "बुखार", "तप", "બુખાર", "તાવ", "શરીર દુખે", "તાવ આવે"),
        "General Medicine",
        {
            "en": "For fever & body ache: stay well hydrated (water, ORS, coconut water, warm soups), rest well, and check temperature every 4-6 hours. Visit General Medicine/Emergency immediately if fever crosses 103°F, lasts >3 days, or causes breathing trouble.",
            "hi": "बुखार और शरीर दर्द के लिए: भरपूर पानी, ओआरएस (ORS), नारियल पानी और हल्का गरम सूप लें, पूरा आराम करें और हर 4-6 घंटे में तापमान जांचें। यदि बुखार 103°F से ऊपर जाए, 3 दिन से अधिक रहे या सांस फूलने लगे, तो तुरंत डॉक्टर को दिखाएं।",
            "gu": "તાવ અને શરીરના દુખાવા માટે: પૂરતું પાણી, ORS, નાળિયેર પાણી અને હળવો સૂપ લો, પૂરતો આરામ કરો અને દર 4-6 કલાકે તાવ માપો. જો તાવ 103°F થી વધુ જાય, 3 દિવસથી વધુ રહે કે શ્વાસ લેવામાં તકલીફ થાય તો તરત જ ડોક્ટરને બતાવો.",
        },
    ),
    (
        ("cold", "cough", "khansi", "jukam", "sore throat", "flu", "throat", "runny nose", "sinus", "congestion",
         "खांसी", "जुकाम", "सर्दी", "गला", "શરદી", "ખાંસી", "ઉધરસ", "ગળું"),
        "General Medicine",
        {
            "en": "For cold, cough & sore throat: sip warm water or ginger-tulsi tea, do warm salt-water gargles 2-3 times daily, and take steam inhalation before sleep. Consult a doctor if cough persists >7 days or causes chest tightness.",
            "hi": "सर्दी, खांसी और गले की खराश के लिए: गुनगुना पानी या अदरक-तुलसी की चाय पिएं, दिन में 2-3 बार गुनगुने नमक के पानी से गरारे करें और भाप (steam) लें। यदि खांसी 7 दिन से ज्यादा रहे या सीने में जकड़न हो तो डॉक्टर से मिलें।",
            "gu": "શરદી, ઉધરસ અને ગળાના દુખાવા માટે: હુંફાળું પાણી અથવા આદુ-તુલસીની ચા પીવો, દિવસમાં 2-3 વાર મીઠાના હુંફાળા પાણીના કોગળા કરો અને નાસ (steam) લો. જો ખાંસી 7 દિવસથી વધુ રહે કે છાતીમાં ભાર લાગે તો ડોક્ટરને મળો.",
        },
    ),
    (
        ("headache", "migraine", "sir dard", "sar dard", "dizzy", "dizziness", "vertigo", "chakkar",
         "सिर दर्द", "सर दर्द", "चक्कर", "માથું", "માથાનો દુખાવો", "ચક્કર", "માથુ દુખે"),
        "Neurology",
        {
            "en": "For headache or migraine: rest in a quiet, dim room, drink plenty of water, limit mobile/laptop screens, and check blood pressure if dizzy. Visit Neurology urgently if headache is sudden/severe with blurred vision or vomiting.",
            "hi": "सिर दर्द या माइग्रेन के लिए: शांत और कम रोशनी वाले कमरे में आराम करें, पर्याप्त पानी पिएं, मोबाइल/स्क्रीन से दूरी रखें और चक्कर आने पर बीपी जांचें। अचानक तेज दर्द या धुंधला दिखने पर तुरंत न्यूरोलॉजी में दिखाएं।",
            "gu": "માથાના દુખાવા કે માઇગ્રેન માટે: શાંત અને ઓછા પ્રકાશવાળા રૂમમાં આરામ કરો, પૂરતું પાણી પીવો, સ્ક્રીનનો ઉપયોગ ઘટાડો અને ચક્કર આવે તો બીપી તપાસાવો. અચાનક તીવ્ર દુખાવો કે ધૂંધળું દેખાય તો તરત જ ન્યુરોલોજી વિભાગમાં બતાવો.",
        },
    ),
    (
        ("chest pain", "heart", "bp", "blood pressure", "hypertension", "palpitation", "breath", "chhati",
         "सीने में दर्द", "दिल", "बीपी", "सांस", "છાતીમાં દુખાવો", "હૃદય", "બીપી", "શ્વાસ", "બ્લડ પ્રેશર"),
        "Cardiology",
        {
            "en": "Heart & BP Care: Sit calmly, avoid salt/caffeine, and measure your blood pressure. EMERGENCY WARNING: If you experience crushing chest pain, sweating, pain radiating to your left arm/jaw, or severe breathlessness, visit Emergency / Cardiology immediately.",
            "hi": "हृदय और बीपी के लिए: शांत बैठें, नमक और कैफीन से बचें और ब्लड प्रेशर जांचें। आपातकालीन चेतावनी: यदि सीने में तेज दर्द, पसीना, बाएं हाथ/जबड़े में दर्द या सांस की गंभीर तकलीफ हो, तो तुरंत इमरजेंसी / कार्डियोलॉजी में जाएं।",
            "gu": "હૃદય અને બીપી માટે: શાંતિથી બેસો, મીઠું અને કેફીન ટાળો અને બ્લડ પ્રેશર માપો. ઈમરજન્સી ચેતવણી: જો છાતીમાં ભારે દુખાવો, પરસેવો, ડાબા હાથ કે જડબામાં દુખાવો કે શ્વાસની ગંભીર તકલીફ હોય તો તરત જ ઈમરજન્સી / કાર્ડિયોલોજીમાં જાઓ.",
        },
    ),
    (
        ("stomach", "acidity", "gas", "pet dard", "vomit", "vomiting", "diarrhea", "loose motion", "ulcer", "digestion", "constipation", "nausea",
         "पेट दर्द", "एसिडिटी", "गैस", "उल्टी", "दस्त", "પેટ", "પેટમાં દુખાવો", "એસિડિટી", "ગેસ", "ઉલટી", "ઝાડા"),
        "General Medicine",
        {
            "en": "For stomach pain, gas or acidity: eat light bland food (khichdi, curd rice, banana), sip ORS slowly after vomiting/loose motions, and avoid spicy or oily food. See a doctor if pain is sharp or lasts over 24 hours.",
            "hi": "पेट दर्द, गैस या एसिडिटी के लिए: हल्का सादा भोजन (खिचड़ी, दही, केला) लें, उल्टी या दस्त होने पर धीरे-धीरे ORS पिएं और तला-भुना खाना न खाएं। यदि दर्द तेज हो या 24 घंटे से अधिक रहे तो डॉक्टर को दिखाएं।",
            "gu": "પેટમાં દુખાવો, ગેસ કે એસિડિટી માટે: હળવો સાદો ખોરાક (ખીચડી, દહીં, કેળું) લો, ઉલટી કે ઝાડા થાય તો ધીમે ધીમે ORS પીવો અને તીખું-તળેલું ટાળો. જો દુખાવો તીવ્ર હોય કે 24 કલાકથી વધુ રહે તો ડોક્ટરને બતાવો.",
        },
    ),
    (
        ("sugar", "diabetes", "insulin", "glucose", "hba1c", "शुगर", "मधुमेह", "डायबिटीज", "શુગર", "ડાયાબિટીસ", "મધુપ્રમેહ"),
        "General Medicine",
        {
            "en": "Diabetes Care: Monitor fasting & post-meal blood sugar regularly, prefer fiber-rich whole grains & green vegetables, walk 30 minutes daily, and never skip prescribed medications.",
            "hi": "डायबिटीज देखभाल: खाली पेट और खाने के बाद शुगर नियमित जांचें, हरी सब्जियां व फाइबर युक्त भोजन लें, रोज़ 30 मिनट टहलें और डॉक्टर की दवाएं समय पर लें।",
            "gu": "ડાયાબિટીસ સંભાળ: ભૂખ્યા પેટે અને જમ્યા પછી નિયમિત શુગર તપાસો, લીલા શાકભાજી અને ફાઈબરયુક્ત ખોરાક લો, રોજ 30 મિનિટ ચાલો અને નિર્ધારિત દવાઓ સમયસર લો.",
        },
    ),
    (
        ("thyroid", "tsh", "थायराइड", "થાઇરોઇડ"),
        "General Medicine",
        {
            "en": "Thyroid Care: Take thyroid medication empty stomach at a fixed time every morning (wait 30-45 minutes before breakfast/tea) and repeat TSH test every 3-6 months.",
            "hi": "थायराइड देखभाल: थायराइड की दवा सुबह खाली पेट एक निश्चित समय पर लें और नाश्ते या चाय से पहले 30-45 मिनट रुकें। हर 3-6 महीने में TSH जांच करवाएं।",
            "gu": "થાઇરોઇડ સંભાળ: થાઇરોઇડની દવા સવારે ખાલી પેટે નિયત સમયે લો અને ચા-નાસ્તા પહેલા 30-45 મિનિટ રાહ જુઓ. દર 3-6 મહિને TSH રિપોર્ટ કરાવો.",
        },
    ),
    (
        ("skin", "rash", "allergy", "itching", "khujli", "acne", "eczema", "fungal", "hair fall",
         "त्वचा", "खुजली", "एलर्जी", "ચામડી", "ખંજવાળ", "એલર્જી", "ફોલ્લી"),
        "Dermatology",
        {
            "en": "Skin Care: Avoid scratching, wash gently with mild fragrance-free soap, wear breathable cotton clothes, and consult Dermatology before using strong creams.",
            "hi": "त्वचा की देखभाल: खुजली न करें, हल्के साबुन से धोएं, सूती कपड़े पहनें और बिना डॉक्टर की सलाह के स्टेरॉयड क्रीम न लगाएं।",
            "gu": "ચામડીની સંભાળ: ખંજવાળવાનું ટાળો, હળવા સાબુથી સાફ કરો, સુતરાઉ કપડાં પહેરો અને ડોક્ટરની સલાહ વગર સ્ટેરોઇડ ક્રીમ ન લગાવો.",
        },
    ),
    (
        ("bone", "joint", "knee", "back pain", "kamar dard", "fracture", "neck", "ortho", "sprain", "arthritis", "muscle",
         "हड्डी", "जोड़ों", "घुटने", "कमर दर्द", "હાડકા", "સાંધા", "ઘૂંટણ", "કમરનો દુખાવો", "કમર દુખે"),
        "Orthopedics",
        {
            "en": "Bone & Joint Care: Rest the affected joint, apply ice for 15 minutes on fresh swelling (or warm compress for stiffness), keep good posture, and visit Orthopedics if pain/swelling continues.",
            "hi": "हड्डी और जोड़ों का दर्द: दर्द वाले हिस्से को आराम दें, नई सूजन पर 15 मिनट बर्फ लगाएं (या अकड़न में हल्की सिकाई करें) और आराम न मिलने पर ऑर्थोपेडिक्स को दिखाएं।",
            "gu": "હાડકા અને સાંધાના દુખાવા માટે: દુખતા ભાગને આરામ આપો, તાજા સોજા પર 15 મિનિટ બરફનો શેક કરો (અથવા જકડન માટે હળવો ગરમ શેક કરો) અને ઓર્થોપેડિક્સ ડોક્ટરને બતાવો.",
        },
    ),
    (
        ("child", "baby", "kid", "pediatric", "baccha", "vaccination", "vaccine", "infant",
         "बच्चा", "बच्चे", "टीका", "બાળક", "રસી"),
        "Pediatrics",
        {
            "en": "Child Care: Keep fluids/ORS steady and watch activity and feeding closely. Visit Pediatrics urgently if a child has high fever, repeated vomiting, rash, or fast breathing.",
            "hi": "शिशु एवं बाल देखभाल: बच्चे को तरल पदार्थ व ORS देते रहें। तेज बुखार, बार-बार उल्टी, दाने या तेज सांस चलने पर तुरंत पीडियाट्रिक्स में दिखाएं।",
            "gu": "બાળ સંભાળ: બાળકને પૂરતું પ્રવાહી અને ORS આપતા રહો. જો વધુ તાવ, વારંવાર ઉલટી કે શ્વાસ ઝડપી ચાલે તો તરત જ પીડિયાટ્રિક્સ વિભાગમાં બતાવો.",
        },
    ),
    (
        ("eye", "vision", "blurred", "red eye", "aankh", "आंख", "आँख", "આંખ"),
        "General Medicine",
        {
            "en": "Eye Care: Do not rub irritated eyes, rinse gently with clean sterile water, reduce screen glare, and consult a doctor urgently for vision changes or severe pain.",
            "hi": "आंखों की देखभाल: आंखों को मसलें नहीं, साफ पानी से हल्के से धोएं, स्क्रीन का समय कम करें और दर्द या धुंधलापन होने पर डॉक्टर को दिखाएं।",
            "gu": "આંખની સંભાળ: આંખને ચોળશો નહીં, ચોખ્ખા પાણીથી ધોવો, સ્ક્રીનનો ઉપયોગ ઓછો કરો અને દુખાવો કે ધૂંધળું દેખાય તો તરત જ ડોક્ટરને મળો.",
        },
    ),
    (
        ("ear", "kaan", "hearing", "ent", "tonsil", "कान", "કાન"),
        "General Medicine",
        {
            "en": "ENT Guidance: Keep the ear dry, avoid inserting cotton buds or sharp objects, and get an ENT evaluation for persistent ear pain or discharge.",
            "hi": "कान-नाक़-गले की देखभाल: कान को सूखा रखें, कान में कॉटन बड या कोई नुकीली चीज न डालें और लगातार दर्द होने पर डॉक्टर को दिखाएं।",
            "gu": "કાન-નાક-ગળાની સંભાળ: કાન સૂકો રાખો, કાનમાં સળી કે ઈયરબડ ન નાખો અને સતત દુખાવો રહે તો ડોક્ટરને બતાવો.",
        },
    ),
    (
        ("tooth", "teeth", "dental", "gum", "daant", "दांत", "દાંત"),
        "General Medicine",
        {
            "en": "Dental Care: Rinse gently with warm salt water, brush softly twice a day, and avoid extreme hot/cold foods until examined.",
            "hi": "दांतों की देखभाल: गुनगुने नमक के पानी से कुल्ला करें, दिन में दो बार नरम ब्रश से साफ करें और अधिक ठंडे या मीठे भोजन से बचें।",
            "gu": "દાંતની સંભાળ: હુંફાળા મીઠાના પાણીથી કોગળા કરો, દિવસમાં બે વાર હળવેથી બ્રશ કરો અને વધુ ઠંડું કે મીઠું ખાવાનું ટાળો.",
        },
    ),
    (
        ("sleep", "insomnia", "stress", "anxiety", "depression", "tension", "neend", "नींद", "तनाव", "ઊંઘ", "તણાવ"),
        "Neurology",
        {
            "en": "Sleep & Stress Wellness: Maintain a regular bedtime, avoid caffeine/screens 1 hour before sleep, practice slow deep breathing, and speak with a doctor if stress persists >2 weeks.",
            "hi": "नींद और तनाव देखभाल: सोने का नियमित समय तय करें, सोने से 1 घंटे पहले मोबाइल व चाय-कॉफी से बचें, गहरी सांस लेने का अभ्यास करें और जरूरत होने पर डॉक्टर से बात करें।",
            "gu": "ઊંઘ અને તણાવ સંભાળ: ઊંઘવાનો નિયત સમય રાખો, સૂવાના 1 કલાક પહેલા સ્ક્રીન અને ચા-કોફી ટાળો, ઊંડા શ્વાસની કસરત કરો અને જરૂર પડે ડોક્ટરની સલાહ લો.",
        },
    ),
    (
        ("weakness", "tired", "fatigue", "kamzori", "vitamin", "anemia", "hemoglobin", "iron", "d3", "b12",
         "कमजोरी", "थकान", "નબળાઈ", "થાક", "વિટામિન"),
        "General Medicine",
        {
            "en": "Fatigue & Nutrition: Eat iron & protein-rich foods (spinach, dal, sprouts, dates), stay hydrated, get 7-8 hours of sleep, and consider CBC + Vitamin B12/D3 screening.",
            "hi": "थकान और कमजोरी: आयरन व प्रोटीन युक्त आहार (पालक, दाल, अंकुरित अनाज, खजूर) लें, 7-8 घंटे की नींद लें और डॉक्टर की सलाह से CBC व विटामिन B12/D3 जांच करवाएं।",
            "gu": "નબળાઈ અને થાક માટે: આયર્ન અને પ્રોટીનયુક્ત ખોરાક (પાલક, દાળ, ફણગાવેલા કઠોળ, ખજૂર) લો, 7-8 કલાકની ઊંઘ લો અને જરૂર પડે CBC તથા વિટામિન B12/D3 ટેસ્ટ કરાવો.",
        },
    ),
    (
        ("urine", "uti", "burning", "kidney", "stone", "peshab", "पेशाब", "किडनी", "પેશાબ", "કિડની", "પથરી"),
        "General Medicine",
        {
            "en": "Urinary & Kidney Care: Drink 2.5-3L clean water daily, never hold urine for long, and consult a doctor promptly if burning sensation occurs with fever or back pain.",
            "hi": "मूत्र व किडनी देखभाल: दिन भर पर्याप्त साफ पानी पिएं, पेशाब न रोकें और जलन के साथ बुखार या कमर दर्द हो तो तुरंत डॉक्टर से संपर्क करें।",
            "gu": "પેશાબ અને કિડની સંભાળ: દિવસભર પૂરતું ચોખ્ખું પાણી પીવો, પેશાબ રોકી ન રાખો અને બળતરા સાથે તાવ કે કમરનો દુખાવો હોય તો તરત ડોક્ટરને બતાવો.",
        },
    ),
    (
        ("diet", "water", "nutrition", "exercise", "health", "wellness", "healthy", "weight", "fitness", "bmi",
         "डाइट", "व्यायाम", "स्वास्थ्य", "આહાર", "કસરત", "સ્વાસ્થ્ય"),
        "General Medicine",
        {
            "en": "Healthy Lifestyle: Drink 2.5-3L water daily, include fresh vegetables, fruits & daily protein (dal, paneer, sprouts), sleep 7-8 hours, and walk/exercise 30 minutes daily.",
            "hi": "स्वस्थ जीवनशैली: रोज 2.5-3 लीटर पानी पिएं, ताज़ी सब्जियां, फल और प्रोटीन (दाल, पनीर, अंकुरित अनाज) लें, 7-8 घंटे सोएं और 30 मिनट व्यायाम करें।",
            "gu": "સ્વસ્થ જીવનશૈલી: રોજ 2.5-3 લિટર પાણી પીવો, તાજા શાકભાજી, ફળ અને પ્રોટીન (દાળ, પનીર, કઠોળ) લો, 7-8 કલાક ઊંઘ લો અને રોજ 30 મિનિટ ચાલો કે કસરત કરો.",
        },
    ),
]


def detect_language(text: str, explicit_lang: str = None, session_lang: str = "en") -> str:
    """Resolve user language cleanly across English ('en'), Hindi ('hi'), and Gujarati ('gu')."""
    q = (text or "").lower()
    if any(p in q for p in ("speak in gujarati", "gujarati ma", "gujarati me", "ગુજરાતીમાં", "ગુજરાતી")):
        return "gu"
    if any(p in q for p in ("speak in hindi", "hindi me", "hindi mein", "हिन्दी में", "हिंदी में", "हिंदी")):
        return "hi"
    if any(p in q for p in ("speak in english", "in english", "english me", "અંગ્રેજીમાં", "अंग्रेजी में")):
        return "en"

    # Script auto-detection overrides dropdown cleanly when user types/speaks native script
    if re.search(r"[\u0A80-\u0AFF]", text or ""):
        return "gu"
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "hi"

    if explicit_lang in ("en", "hi", "gu"):
        return explicit_lang
    if session_lang in ("en", "hi", "gu"):
        return session_lang
    return "en"


def _tr(lang: str, en_text: str, hi_text: str, gu_text: str) -> str:
    if lang == "hi":
        return hi_text
    if lang == "gu":
        return gu_text
    return en_text


def _extract_date_from_text(text: str, today: date):
    q = text.lower().strip()
    if any(k in q for k in ("day after tomorrow", "parso", "परसों", "પરમદિવસે", "પરમ દિવસે")):
        return today + timedelta(days=2)
    if any(k in q for k in ("tomorrow", "tmrw", "tommorrow", "kal", "कल", "આવતીકાલે", "આવતીકાલ", "કાલે")):
        return today + timedelta(days=1)
    if any(k in q for k in ("today", "aaj", "आज", "આજે", "આજ")):
        return today

    # ISO YYYY-MM-DD
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", q)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass

    # DD/MM/YYYY or DD-MM-YYYY or DD/MM
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", q)
    if m:
        d_num, m_num = int(m.group(1)), int(m.group(2))
        y_num = int(m.group(3)) if m.group(3) else today.year
        if y_num < 100:
            y_num += 2000
        try:
            parsed = date(y_num, m_num, d_num)
            if not m.group(3) and parsed < today:
                parsed = date(y_num + 1, m_num, d_num)
            return parsed
        except ValueError:
            pass

    # Month names: "20 Dec" or "December 20"
    months = {m.lower(): idx for idx, m in enumerate(calendar.month_name) if m}
    months.update({m.lower(): idx for idx, m in enumerate(calendar.month_abbr) if m})
    m1 = re.search(r"\b(\d{1,2})\s+([a-z]{3,9})(?:\s+(\d{4}))?\b", q)
    if m1 and m1.group(2) in months:
        try:
            yr = int(m1.group(3)) if m1.group(3) else today.year
            parsed = date(yr, months[m1.group(2)], int(m1.group(1)))
            if not m1.group(3) and parsed < today:
                parsed = date(yr + 1, months[m1.group(2)], int(m1.group(1)))
            return parsed
        except ValueError:
            pass
    m2 = re.search(r"\b([a-z]{3,9})\s+(\d{1,2})(?:\s*,?\s*(\d{4}))?\b", q)
    if m2 and m2.group(1) in months:
        try:
            yr = int(m2.group(3)) if m2.group(3) else today.year
            parsed = date(yr, months[m2.group(1)], int(m2.group(2)))
            if not m2.group(3) and parsed < today:
                parsed = date(yr + 1, months[m2.group(1)], int(m2.group(2)))
            return parsed
        except ValueError:
            pass

    # Weekday names
    weekdays = {
        "monday": 0, "mon": 0, "somvar": 0, "સોમવાર": 0, "सोमवार": 0,
        "tuesday": 1, "tue": 1, "mangalvar": 1, "મંગળવાર": 1, "मंगलवार": 1,
        "wednesday": 2, "wed": 2, "budhvar": 2, "બુધવાર": 2, "बुधवार": 2,
        "thursday": 3, "thu": 3, "guruvar": 3, "ગુરુવાર": 3, "गुरुवार": 3,
        "friday": 4, "fri": 4, "shukravar": 4, "શુક્રવાર": 4, "शुक्रवार": 4,
        "saturday": 5, "sat": 5, "shanivar": 5, "શનિવાર": 5, "शनिवार": 5,
        "sunday": 6, "sun": 6, "ravivar": 6, "રવિવાર": 6, "रविवार": 6,
    }
    for wname, widx in weekdays.items():
        if wname in q:
            delta = (widx - today.weekday()) % 7
            return today + timedelta(days=(delta if delta > 0 else 7))
    return None


def _extract_time_from_text(text: str):
    q = text.lower().strip()
    is_pm_hint = any(k in q for k in ("pm", "p.m", "evening", "afternoon", "shaam", "dopahar", "sanje", "bapore", "शाम", "दोपहर", "બપોરે", "સાંજે"))
    is_am_hint = any(k in q for k in ("am", "a.m", "morning", "subah", "savare", "सुबह", "સવારે"))

    # Match "10:30 am", "10:30", "4 pm", "11 baje", "10 વાગ્યે"
    m = re.search(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|baje|बजे|વાગ્યે)?(?!\d)", q)
    if m:
        hr = int(m.group(1))
        mn = int(m.group(2) or 0)
        suffix = (m.group(3) or "").replace(".", "")
        # Avoid falsely treating a bare date number or doctor option number ("1", "2026") as time unless :, am/pm, or time cue is present
        has_time_clue = bool(m.group(2) is not None or suffix or is_pm_hint or is_am_hint or any(w in q for w in ("at ", "time", "slot", "बजे", "વાગ્યે", "baje")))
        if has_time_clue and 0 <= hr <= 23 and 0 <= mn <= 59:
            if suffix == "pm" and 1 <= hr <= 11:
                hr += 12
            elif suffix == "am" and hr == 12:
                hr = 0
            elif suffix not in ("am", "pm") and is_pm_hint and 1 <= hr <= 8:
                hr += 12
            elif suffix not in ("am", "pm") and not is_am_hint and 1 <= hr <= 7:
                # Clinic hours 1..7 without am/pm usually mean afternoon/evening (1 PM - 7 PM)
                hr += 12
            return time(hr, mn)

    if any(k in q for k in ("morning", "subah", "savare", "સવાર", "સવારે", "सुबह")):
        return time(10, 0)
    if any(k in q for k in ("afternoon", "dopahar", "bapore", "બપોર", "બપોરે", "दोपहर")):
        return time(14, 30)
    if any(k in q for k in ("evening", "shaam", "sanje", "સાંજ", "સાંજે", "शाम")):
        return time(17, 30)
    return None


def _match_doctor(text: str, docs_list):
    q = text.lower().strip()
    # Option number e.g. "1" or "doctor 2"
    num_m = re.fullmatch(r"(?:doctor|dr|option|no|#|\s)*(\d{1,2})", q)
    if num_m:
        idx = int(num_m.group(1)) - 1
        if 0 <= idx < len(docs_list):
            return docs_list[idx]

    # Exact / partial name match (ignore "dr." prefix)
    for d in docs_list:
        raw_name = d.user.full_name.lower()
        clean_name = re.sub(r"\bdr\.?\s*", "", raw_name).strip()
        tokens = [t for t in re.split(r"\s+", clean_name) if len(t) >= 3]
        if raw_name in q or clean_name in q or any(tok in q for tok in tokens):
            return d

    # Department match if only 1-N doctors in that department
    for d in docs_list:
        if d.department.department_name.lower() in q:
            return d
    return None


def _match_health_rule(q: str):
    for keywords, dept_name, answers in HEALTH_RULES:
        if any(k in q for k in keywords):
            return dept_name, answers
    return None, None


def _is_cancel_word(q: str) -> bool:
    return any(w in q for w in ("cancel", "stop", "exit", "abort", "nevermind", "radd", "band", "रद्द", "बंद", "नहीं चाहिए", "રદ", "બંધ", "નથી કરવી"))


def _is_confirm_word(q: str) -> bool:
    clean = re.sub(r"[.!?,]+", " ", q).strip()
    words = {
        "yes", "y", "yeah", "yep", "confirm", "confirmed", "ok", "okay", "sure", "done", "book", "proceed",
        "haan", "ha", "han", "hanji", "theek hai", "thik hai", "kar do", "kardo",
        "हाँ", "हां", "कन्फर्म", "ठीक है", "बुक करें", "कर दो",
        "હા", "હાં", "કન્ફર્મ", "બરાબર", "બુક કરો", "કરી દો",
    }
    return clean in words or any(w in clean.split() for w in ("yes", "confirm", "haan", "हाँ", "हां", "હા"))


def _create_pending_appointment(patient_profile, doctor, req_date: date, req_time: time, appt_type: str, reason: str, channel: str, lang: str):
    code = f"APT-{date.today().year}-{Appointment.objects.count() + 101}"
    appt = Appointment.objects.create(
        appointment_code=code,
        patient=patient_profile,
        doctor=doctor,
        department=doctor.department,
        requested_date=req_date,
        requested_time=req_time,
        appointment_date=req_date,
        appointment_time=req_time,
        appointment_type=appt_type if appt_type in ("In-Person", "Online") else "In-Person",
        request_source=channel if channel in ("Voice", "Text") else "Text",
        status="Pending",
        reason_for_visit=reason or "General Consultation",
    )
    AppointmentStatusHistory.objects.create(
        appointment=appt,
        old_status="New",
        new_status="Pending",
        changed_by=patient_profile.user,
        change_reason=f"Booked via MediVoice {channel} Assistant ({lang.upper()}) — awaiting Receptionist confirmation",
    )
    Notification.objects.create(
        user=patient_profile.user,
        appointment=appt,
        notification_type="Appointment Requested",
        title=f"Request Submitted ({code}) — Pending Confirmation",
        message=f"Your AI {channel} booking with {doctor.user.full_name} on {req_date.strftime('%d %b %Y')} at {req_time.strftime('%I:%M %p')} is awaiting Receptionist confirmation.",
        channel="InApp",
        delivery_status="Sent",
        sent_at=timezone.now(),
    )
    for rec_user in User.objects.filter(role__role_name="Receptionist", account_status="Active"):
        Notification.objects.create(
            user=rec_user,
            appointment=appt,
            notification_type="New Appointment Request",
            title=f"AI {channel} Booking Request: {code}",
            message=f"{patient_profile.user.full_name} requested {doctor.user.full_name} ({doctor.department.department_name}) on {req_date.strftime('%d %b %Y')} at {req_time.strftime('%I:%M %p')}. Confirm at Reception Desk.",
            channel="InApp",
            delivery_status="Sent",
            sent_at=timezone.now(),
        )
    return appt


def _is_greeting_or_thanks(q: str):
    clean = re.sub(r"[^\w\s\u0900-\u097F\u0A80-\u0AFF]", "", q).strip()
    greetings = {
        "hi", "hello", "hey", "hii", "hiii", "namaste", "namaskar", "kem cho", "kem chho",
        "good morning", "good afternoon", "good evening", "नमस्ते", "नमस्कार", "हेलो", "હેલો", "નમસ્તે", "કેમ છો",
    }
    thanks = {"thanks", "thank you", "thankyou", "thx", "dhanyawad", "aabhar", "धन्यवाद", "शुक्रिया", "આભાર", "થેન્ક્સ"}
    if clean in greetings or any(clean.startswith(g + " ") for g in ("hi", "hello", "hey", "namaste", "नमस्ते", "કેમ છો", "હેલો")):
        return "greet"
    if clean in thanks or "thank" in clean or "धन्यवाद" in clean or "આભાર" in clean:
        return "thanks"
    if any(p in clean for p in ("how are you", "who are you", "what can you do", "help me", "help", "મદદ", "मदद", "કઈ રીતે", "कैसे")):
        return "help"
    return None


def _is_personal_records_query(q: str) -> bool:
    history_markers = (
        "my ", "mera ", "meri ", "mari ", "maro ", "report", "pdf", "medicine", "dawai", "dava",
        "prescription", "follow", "visit", "status", "history", "रिपोर्ट", "दवाई", "मेरी", "मेरा",
        "મારી", "મારા", "રિપોર્ટ", "દવા", "સ્ટેટસ",
    )
    book_markers = ("book", "बुक", "બુક", "નવી એપોઇન્ટમેન્ટ", "नई अपॉइंटमेंट", "schedule new")
    return any(w in q for w in history_markers) and not any(b in q for b in book_markers)


def _is_booking_intent(q: str) -> bool:
    triggers = (
        "book", "appointment", "appt", "slot", "reschedule", "book visit", "want to see doctor",
        "बुक", "अपॉइंटमेंट", "डॉक्टर से मिलना", "નંબર લખાવો", "વારો", "એપોઇન્ટમેન્ટ", "બુક કર", "ડોક્ટરને બતાવ",
    )
    return any(t in q for t in triggers)


def _extract_reason_and_type(text: str, active_depts):
    q = text.lower()
    appt_type = "Online" if any(k in q for k in ("online", "video", "tele", "ऑनलाइन", "ઓનલાઇન")) else "In-Person"
    dept_hint, _ = _match_health_rule(q)
    for phrase in ("reason", "for ", "because ", "problem", "symptom", "fever", "cough", "pain", "headache", "checkup", "बुखार", "दर्द", "તાવ", "દુખાવો", "તપાસ"):
        if phrase in q:
            return text.strip(), appt_type, dept_hint
    return "", appt_type, dept_hint


def process_assistant_turn(request, user, text: str, channel: str = "Text", explicit_lang: str = None, format_prescriptions_fn=None):
    """Main trilingual + booking-capable MediVoice AI turn processor."""
    session_lang = request.session.get(LANG_SESSION_KEY, "en")
    lang = detect_language(text, explicit_lang=explicit_lang, session_lang=session_lang)
    request.session[LANG_SESSION_KEY] = lang

    q = text.lower().strip()
    patient_profile = PatientProfile.objects.filter(user=user).first()
    setting = HospitalSetting.objects.first()
    docs = list(DoctorProfile.objects.select_related("user", "department").filter(user__account_status="Active").order_by("doctor_code"))
    depts = list(Department.objects.filter(status="Active").order_by("department_name"))

    today = timezone.localdate()
    intent_name = "hospital_faq"
    booked_code = None

    # Explicit language switch acknowledgement
    if any(p in q for p in ("speak in gujarati", "gujarati ma", "gujarati me", "ગુજરાતીમાં બોલો", "ગુજરાતીમાં વાત")):
        request.session[LANG_SESSION_KEY] = "gu"
        return {
            "reply": f"નમસ્તે {user.full_name}! હવે હું ગુજરાતીમાં વાત કરીશ. તમે મને સ્વાસ્થ્યના સવાલો, ડોક્ટરની માહિતી, અથવા એપોઇન્ટમેન્ટ બુક કરવા વિશે પૂછી શકો છો.",
            "language": "gu",
            "intent": "hospital_faq",
            "booking_step": None,
            "booked_code": None,
        }
    if any(p in q for p in ("speak in hindi", "hindi me", "hindi mein", "हिन्दी में बोलो", "हिंदी में बात")):
        request.session[LANG_SESSION_KEY] = "hi"
        return {
            "reply": f"नमस्ते {user.full_name}! अब मैं हिन्दी में बात करूँगा। आप मुझसे स्वास्थ्य सलाह, डॉक्टर की जानकारी या अपॉइंटमेंट बुक करने के बारे में पूछ सकते हैं।",
            "language": "hi",
            "intent": "hospital_faq",
            "booking_step": None,
            "booked_code": None,
        }
    if any(p in q for p in ("speak in english", "in english", "english me")):
        request.session[LANG_SESSION_KEY] = "en"
        return {
            "reply": f"Hello {user.full_name}! Switched to English. You can ask me health questions, doctor availability, or book an appointment.",
            "language": "en",
            "intent": "hospital_faq",
            "booking_step": None,
            "booked_code": None,
        }

    booking_state = request.session.get(BOOKING_SESSION_KEY)

    # Allow cancelling an ongoing booking wizard cleanly
    if booking_state and _is_cancel_word(q):
        request.session.pop(BOOKING_SESSION_KEY, None)
        reply = _tr(
            lang,
            "Appointment booking request cancelled. Feel free to ask any health question or start a new booking anytime.",
            "अपॉइंटमेंट बुकिंग प्रक्रिया रद्द कर दी गई है। आप कोई भी स्वास्थ्य प्रश्न पूछ सकते हैं या कभी भी नई बुकिंग शुरू कर सकते हैं।",
            "એપોઇન્ટમેન્ટ બુકીંગ પ્રક્રિયા રદ કરવામાં આવી છે. તમે કોઈપણ સ્વાસ્થ્ય સવાલ પૂછી શકો છો અથવા ગમે ત્યારે નવું બુકીંગ શરૂ કરી શકો છો.",
        )
        return {"reply": reply, "language": lang, "intent": "book_appointment", "booking_step": None, "booked_code": None}

    # If currently in an interactive booking wizard OR user triggered booking intent
    if booking_state or (_is_booking_intent(q) and not _is_personal_records_query(q)):
        intent_name = "book_appointment"
        if not patient_profile:
            request.session.pop(BOOKING_SESSION_KEY, None)
            reply = _tr(
                lang,
                f"You are signed in as {user.role.role_name}. Appointment booking via AI is enabled for Patient accounts.",
                f"आप {user.role.role_name} अकाउंट से लॉग इन हैं। AI द्वारा अपॉइंटमेंट बुकिंग केवल पेशेंट अकाउंट के लिए है।",
                f"તમે {user.role.role_name} એકાઉન્ટથી લૉગ ઇન છો. AI દ્વારા એપોઇન્ટમેન્ટ બુકીંગ માત્ર પેશન્ટ એકાઉન્ટ માટે ઉપલબ્ધ છે.",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": None, "booked_code": None}

        if not docs:
            request.session.pop(BOOKING_SESSION_KEY, None)
            reply = _tr(
                lang,
                "No active doctors are available in the system right now. Please contact Reception Desk or check again shortly.",
                "अभी सिस्टम में कोई सक्रिय डॉक्टर उपलब्ध नहीं है। कृपया रिसेप्शन डेस्क से संपर्क करें।",
                "હાલમાં સિસ્ટમમાં કોઈ સક્રિય ડોક્ટર ઉપલબ્ધ નથી. કૃપા કરીને રિસેપ્શન ડેસ્કનો સંપર્ક કરો.",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": None, "booked_code": None}

        if not booking_state:
            booking_state = {
                "step": "doctor",
                "doctor_id": None,
                "date": None,
                "time": None,
                "appt_type": "In-Person",
                "reason": "",
            }

        # Confirmation step
        if booking_state.get("step") == "confirm":
            if _is_confirm_word(q):
                doc = next((d for d in docs if d.doctor_id == booking_state["doctor_id"]), docs[0])
                req_d = datetime.strptime(booking_state["date"], "%Y-%m-%d").date()
                req_t = datetime.strptime(booking_state["time"], "%H:%M").time()
                appt = _create_pending_appointment(
                    patient_profile,
                    doc,
                    req_d,
                    req_t,
                    booking_state.get("appt_type", "In-Person"),
                    booking_state.get("reason") or "General Consultation",
                    channel,
                    lang,
                )
                booked_code = appt.appointment_code
                request.session.pop(BOOKING_SESSION_KEY, None)
                d_str = req_d.strftime("%d %b %Y")
                t_str = req_t.strftime("%I:%M %p")
                reply = _tr(
                    lang,
                    f"Appointment request {booked_code} submitted for {doc.user.full_name} ({doc.department.department_name}) on {d_str} at {t_str} ({appt.appointment_type}). Status: Pending Receptionist Confirmation. Once our Receptionist confirms it, you and the doctor will immediately receive a confirmation email plus 24-hour and 2-hour reminders!",
                    f"आपका अपॉइंटमेंट अनुरोध {booked_code} डॉक्टर {doc.user.full_name} ({doc.department.department_name}) के साथ {d_str} को {t_str} ({appt.appointment_type}) के लिए भेज दिया गया है। स्थिति: रिसेप्शनिस्ट की पुष्टि (Pending)। जैसे ही रिसेप्शनिस्ट इसे कन्फर्म करेंगे, आपको और डॉक्टर को तुरंत कन्फर्मेशन ईमेल और 24 घंटे व 2 घंटे पहले रिमाइंडर ईमेल मिल जाएगा!",
                    f"તમારી એપોઇન્ટમેન્ટ વિનંતી {booked_code} ડૉ. {doc.user.full_name} ({doc.department.department_name}) સાથે {d_str} ના રોજ {t_str} ({appt.appointment_type}) માટે મોકલી દેવામાં આવી છે. સ્થિતિ: રિસેપ્શનિસ્ટ કન્ફર્મેશન બાકી (Pending). રિસેપ્શનિસ્ટ કન્ફર્મ કરશે એટલે તરત જ તમને અને ડોક્ટરને કન્ફર્મેશન ઈમેલ તથા 24 કલાક અને 2 કલાક પહેલા રિમાઈન્ડર ઈમેલ મળી જશે!",
                )
                return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "submitted", "booked_code": booked_code}
            else:
                # Allow updating date/time/reason on the fly or prompt yes/cancel
                maybe_d = _extract_date_from_text(text, today)
                maybe_t = _extract_time_from_text(text)
                if maybe_d and maybe_d >= today:
                    booking_state["date"] = maybe_d.strftime("%Y-%m-%d")
                if maybe_t:
                    booking_state["time"] = maybe_t.strftime("%H:%M")
                if not maybe_d and not maybe_t:
                    reply = _tr(
                        lang,
                        "Please reply 'Yes' or 'Confirm' to submit this appointment request to the Receptionist, or say 'Cancel' to stop.",
                        "कृपया इस अपॉइंटमेंट अनुरोध को रिसेप्शनिस्ट के पास भेजने के लिए 'हाँ' या 'Confirm' कहें, या रोकने के लिए 'Cancel' बोलें।",
                        "કૃપા કરીને આ એપોઇન્ટમેન્ટ વિનંતી રિસેપ્શનિસ્ટને મોકલવા માટે 'હા' અથવા 'Confirm' કહો, અથવા બંધ કરવા માટે 'Cancel' બોલો.",
                    )
                    request.session[BOOKING_SESSION_KEY] = booking_state
                    return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "confirm", "booked_code": None}

        # Extract any fields naturally from current utterance
        matched_doc = _match_doctor(text, docs)
        if matched_doc:
            booking_state["doctor_id"] = matched_doc.doctor_id
        elif booking_state.get("step") == "doctor" and not booking_state.get("doctor_id"):
            # Try department hint from symptoms
            hint_dept, _ = _match_health_rule(q)
            if hint_dept:
                dept_doc = next((d for d in docs if hint_dept.lower() in d.department.department_name.lower()), None)
                if dept_doc:
                    booking_state["doctor_id"] = dept_doc.doctor_id

        parsed_date = _extract_date_from_text(text, today)
        if parsed_date:
            if parsed_date < today:
                request.session[BOOKING_SESSION_KEY] = booking_state
                reply = _tr(
                    lang,
                    "Please choose today or an upcoming date (past dates cannot be booked).",
                    "कृपया आज या आने वाली कोई तारीख चुनें (पुरानी तारीख बुक नहीं हो सकती)।",
                    "કૃપા કરીને આજની કે આવનારી તારીખ પસંદ કરો (જૂની તારીખ બુક થઈ શકે નહીં).",
                )
                return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "date", "booked_code": None}
            booking_state["date"] = parsed_date.strftime("%Y-%m-%d")

        parsed_time = _extract_time_from_text(text)
        if parsed_time:
            booking_state["time"] = parsed_time.strftime("%H:%M")

        if "online" in q or "video" in q or "ऑनलाइन" in q or "ઓનલાઇન" in q:
            booking_state["appt_type"] = "Online"
        elif "in-person" in q or "hospital" in q or "clinic" in q:
            booking_state["appt_type"] = "In-Person"

        # If currently asking for reason, capture user input cleanly (unless skip)
        if booking_state.get("step") == "reason":
            if any(k in q for k in ("skip", "normal", "general", "routine", "छोड़ें", "સામાન્ય", "સ્કિપ")):
                booking_state["reason"] = "General Consultation"
            else:
                booking_state["reason"] = text.strip()[:220]
        elif not booking_state.get("reason"):
            r_txt, r_type, _ = _extract_reason_and_type(text, depts)
            if r_type:
                booking_state["appt_type"] = r_type
            if r_txt and not _is_booking_intent(q):
                booking_state["reason"] = r_txt[:220]
            elif r_txt and any(sep in q for sep in ("for ", "ke liye", "માટે")):
                booking_state["reason"] = r_txt[:220]

        # Decide next step!
        if not booking_state.get("doctor_id"):
            booking_state["step"] = "doctor"
            request.session[BOOKING_SESSION_KEY] = booking_state
            doc_lines = " | ".join(
                f"{idx}. {d.user.full_name} ({d.department.department_name}, ₹{d.consultation_fee or 500})"
                for idx, d in enumerate(docs[:6], 1)
            )
            reply = _tr(
                lang,
                f"Sure! Which doctor would you like to book? Reply with doctor's name or number: {doc_lines}",
                f"ज़रूर! आप किस डॉक्टर से अपॉइंटमेंट लेना चाहते हैं? डॉक्टर का नाम या नंबर बोलें/लिखें: {doc_lines}",
                f"ચોક્કસ! તમે કયા ડોક્ટર સાથે એપોઇન્ટમેન્ટ લેવા માંગો છો? ડોક્ટરનું નામ અથવા નંબર કહો/લખો: {doc_lines}",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "doctor", "booked_code": None}

        chosen_doc = next((d for d in docs if d.doctor_id == booking_state["doctor_id"]), docs[0])

        if not booking_state.get("date"):
            booking_state["step"] = "date"
            request.session[BOOKING_SESSION_KEY] = booking_state
            reply = _tr(
                lang,
                f"Great, selected {chosen_doc.user.full_name} ({chosen_doc.department.department_name}). Which date do you prefer? (e.g. 'Today', 'Tomorrow', or '20 Dec')",
                f"बढ़िया, {chosen_doc.user.full_name} ({chosen_doc.department.department_name}) चुने गए। आप किस तारीख को आना चाहते हैं? (जैसे 'आज', 'कल' या '20 Dec')",
                f"સરસ, ડૉ. {chosen_doc.user.full_name} ({chosen_doc.department.department_name}) પસંદ કર્યા. તમને કઈ તારીખ અનુકૂળ છે? (જેમ કે 'આજે', 'આવતીકાલે' અથવા '20 Dec')",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "date", "booked_code": None}

        if not booking_state.get("time"):
            booking_state["step"] = "time"
            request.session[BOOKING_SESSION_KEY] = booking_state
            avail = DoctorAvailability.objects.filter(doctor=chosen_doc, status="Available").first()
            opd_hint = f" (OPD: {avail.start_time.strftime('%I:%M %p')}-{avail.end_time.strftime('%I:%M %p')})" if avail else ""
            reply = _tr(
                lang,
                f"Got it ({booking_state['date']}). What time slot works best for you?{opd_hint} (e.g. '10:30 AM', 'Morning', or '04:00 PM')",
                f"तारीख {booking_state['date']} सेट हो गई है। आप किस समय मिलना चाहते हैं?{opd_hint} (जैसे 'सुबह 10:30', 'दोपहर 2 बजे' या 'शाम 5 बजे')",
                f"તારીખ {booking_state['date']} સેટ થઈ ગઈ છે. તમને કયો સમય અનુકૂળ છે?{opd_hint} (જેમ કે 'સવારે 10:30', 'બપોરે 2 વાગ્યે' અથવા 'સાંજે 5 વાગ્યે')",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "time", "booked_code": None}

        if not booking_state.get("reason"):
            booking_state["step"] = "reason"
            request.session[BOOKING_SESSION_KEY] = booking_state
            reply = _tr(
                lang,
                "Please share your symptoms or reason for visit (and say 'Online' if you want a video visit, or say 'Skip' for General Checkup).",
                "कृपया अपनी समस्या या लक्षण बताएं (यदि ऑनलाइन वीडियो परामर्श चाहिए तो 'Online' बोलें, या 'Skip' कहें)।",
                "કૃપા કરીને તમારા લક્ષણો અથવા મુલાકાતનું કારણ જણાવો (જો ઓનલાઈન કન્સલ્ટેશન જોઈએ તો 'Online' કહો, અથવા 'Skip' બોલો).",
            )
            return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "reason", "booked_code": None}

        # Everything gathered -> Confirmation prompt!
        booking_state["step"] = "confirm"
        request.session[BOOKING_SESSION_KEY] = booking_state
        req_d = datetime.strptime(booking_state["date"], "%Y-%m-%d").date()
        req_t = datetime.strptime(booking_state["time"], "%H:%M").time()
        d_str, t_str = req_d.strftime("%d %b %Y"), req_t.strftime("%I:%M %p")
        reply = _tr(
            lang,
            f"Please confirm your booking request: Doctor: {chosen_doc.user.full_name} ({chosen_doc.department.department_name}), Date: {d_str}, Time: {t_str}, Type: {booking_state['appt_type']}, Reason: {booking_state['reason']}. Note: Receptionist will finalize confirmation. Reply 'Yes' to send request!",
            f"कृपया अपने अपॉइंटमेंट अनुरोध की पुष्टि करें: डॉक्टर: {chosen_doc.user.full_name} ({chosen_doc.department.department_name}), तारीख: {d_str}, समय: {t_str}, प्रकार: {booking_state['appt_type']}, कारण: {booking_state['reason']}। नोट: फाइनल पुष्टि रिसेप्शनिस्ट करेंगे। भेजने के लिए 'हाँ' या 'Confirm' कहें!",
            f"કૃપા કરીને તમારી એપોઇન્ટમેન્ટ વિનંતી કન્ફર્મ કરો: ડોક્ટર: {chosen_doc.user.full_name} ({chosen_doc.department.department_name}), તારીખ: {d_str}, સમય: {t_str}, પ્રકાર: {booking_state['appt_type']}, કારણ: {booking_state['reason']}. નોંધ: ફાઈનલ કન્ફર્મેશન રિસેપ્શનિસ્ટ કરશે. વિનંતી મોકલવા 'હા' અથવા 'Confirm' કહો!",
        )
        return {"reply": reply, "language": lang, "intent": intent_name, "booking_step": "confirm", "booked_code": None}

    # --- Normal Q&A (Greetings, Personal Records, Health Advice, Doctors, Hospital Info, FAQs) ---
    conv_type = _is_greeting_or_thanks(q)
    if conv_type == "greet":
        reply = _tr(
            lang,
            f"Hello {user.full_name}! I am MediVoice AI Assistant. You can speak or chat in English, Hindi, or Gujarati to ask health questions, check doctors & timings, view your visits/PDFs, or book an appointment!",
            f"नमस्ते {user.full_name}! मैं MediVoice AI असिस्टेंट हूँ। आप मुझसे अंग्रेज़ी, हिन्दी या गुजराती में स्वास्थ्य सवाल पूछ सकते हैं, डॉक्टर व समय जान सकते हैं, रिपोर्ट देख सकते हैं या अपॉइंटमेंट बुक कर सकते हैं!",
            f"નમસ્તે {user.full_name}! હું MediVoice AI આસિસ્ટન્ટ છું. તમે મારી સાથે અંગ્રેજી, હિન્દી અથવા ગુજરાતીમાં સ્વાસ્થ્યના સવાલો પૂછી શકો છો, ડોક્ટર અને સમય જાણી શકો છો, રિપોર્ટ જોઈ શકો છો અથવા એપોઇન્ટમેન્ટ બુક કરી શકો છો!",
        )
    elif conv_type == "thanks":
        reply = _tr(
            lang,
            f"You're very welcome, {user.full_name}! Take care of your health and reach out anytime.",
            f"आपका स्वागत है, {user.full_name}! अपना ध्यान रखें, कभी भी पूछें।",
            f"તમારો ખૂબ ખૂબ આભાર, {user.full_name}! તમારા સ્વાસ્થ્યનું ધ્યાન રાખો, ગમે ત્યારે પૂછી શકો છો.",
        )
    elif conv_type == "help":
        reply = _tr(
            lang,
            f"Hi {user.full_name}! I speak English, Hindi & Gujarati. Ask me to: (1) Book a doctor appointment (sent to Reception for confirmation), (2) Give guidance on symptoms like fever, cough, migraine, BP, sugar, acidity, (3) Show live hospital doctors, fees & timings, or (4) Check your appointments, medicines & PDF reports.",
            f"नमस्ते {user.full_name}! मैं अंग्रेज़ी, हिन्दी और गुजराती में सहायता कर सकता हूँ: (1) डॉक्टर अपॉइंटमेंट बुक करना (रिसेप्शनिस्ट कन्फर्मेशन के साथ), (2) बुखार, खांसी, सिरदर्द, बीपी, शुगर आदि की सलाह, (3) अस्पताल के डॉक्टर व समय, (4) आपकी रिपोर्ट और दवाइयाँ देखना।",
            f"નમસ્તે {user.full_name}! હું અંગ્રેજી, હિન્દી અને ગુજરાતીમાં મદદ કરી શકું છું: (1) ડોક્ટર એપોઇન્ટમેન્ટ બુક કરવી (રિસેપ્શનિસ્ટ કન્ફર્મેશન સાથે), (2) તાવ, ઉધરસ, માથાનો દુખાવો, બીપી, શુગર અંગે સલાહ, (3) હોસ્પિટલના ડોક્ટર અને સમય, (4) તમારા રિપોર્ટ અને દવાઓ તપાસવી.",
        )

    elif _is_personal_records_query(q):
        intent_name = "fetch_report"
        if patient_profile:
            appts = list(Appointment.objects.select_related("doctor__user", "department").filter(patient=patient_profile).order_by("-appointment_date", "-appointment_time"))
            visits = list(PatientVisit.objects.select_related("doctor__user").filter(patient=patient_profile).order_by("-visit_date"))
            fu_qs = list(FollowUp.objects.filter(patient=patient_profile, status__in=["Upcoming", "Due"]).order_by("followup_date"))
            reps = list(HealthReport.objects.select_related("report_type").filter(patient=patient_profile).order_by("-report_date"))

            if appts:
                la = appts[0]
                ap_d = (la.appointment_date or la.requested_date).strftime("%d %b %Y")
                ap_msg = _tr(
                    lang,
                    f"Latest Appointment ({len(appts)} total): {la.doctor.user.full_name} ({la.department.department_name}) on {ap_d} [Status: {la.status}].",
                    f"आपका नवीनतम अपॉइंटमेंट (कुल {len(appts)}): {la.doctor.user.full_name} ({la.department.department_name}) {ap_d} को [स्थिति: {la.status}]।",
                    f"તમારી તાજેતરની એપોઇન્ટમેન્ટ (કુલ {len(appts)}): {la.doctor.user.full_name} ({la.department.department_name}) {ap_d} ના રોજ [સ્થિતિ: {la.status}].",
                )
            else:
                ap_msg = _tr(
                    lang,
                    "You have no appointments booked yet (say 'Book appointment' to schedule one!).",
                    "अभी कोई अपॉइंटमेंट बुक नहीं है (बुक करने के लिए 'अपॉइंटमेंट बुक करें' बोलें!)।",
                    "હજુ સુધી કોઈ એપોઇન્ટમેન્ટ બુક નથી (બુક કરવા માટે 'એપોઇન્ટમેન્ટ બુક કરો' બોલો!).",
                )

            extra = []
            if visits and format_prescriptions_fn:
                meds = ", ".join(format_prescriptions_fn(visits[0].treatment_notes)[:3])
                extra.append(_tr(
                    lang,
                    f"Visits ({len(visits)}): Last diagnosis {visits[0].diagnosis_notes or 'Consulted'}; Rx: {meds}.",
                    f"विज़िट ({len(visits)}): पिछला निदान {visits[0].diagnosis_notes or 'परामर्श'}; दवाइयाँ: {meds}।",
                    f"વિઝિટ ({len(visits)}): છેલ્લું નિદાન {visits[0].diagnosis_notes or 'તપાસ'}; દવાઓ: {meds}.",
                ))
            if fu_qs:
                fd = fu_qs[0].followup_date.strftime("%d %b %Y")
                extra.append(_tr(
                    lang,
                    f"Next Follow-up: {fd}.",
                    f"अगला फॉलो-अप: {fd}।",
                    f"આગળનું ફોલો-અપ: {fd}.",
                ))
            if reps:
                extra.append(_tr(
                    lang,
                    f"Medical Reports: {len(reps)} PDF(s) ready in Profile (latest: {reps[0].report_title}).",
                    f"मेडिकल रिपोर्ट: प्रोफ़ाइल में {len(reps)} PDF तैयार हैं (नवीनतम: {reps[0].report_title})।",
                    f"મેડિકલ રિપોર્ટ: પ્રોફાઈલમાં {len(reps)} PDF તૈયાર છે (તાજેતરનો: {reps[0].report_title}).",
                ))
            header = _tr(
                lang,
                f"Care Summary for {user.full_name}:",
                f"{user.full_name} का स्वास्थ्य सारांश:",
                f"{user.full_name} નો સ્વાસ્થ્ય સારાંશ:",
            )
            reply = " ".join([header, ap_msg] + extra)
        else:
            reply = _tr(
                lang,
                f"You are logged in as {user.full_name} ({user.role.role_name}). Open your dashboard to view records.",
                f"आप {user.full_name} ({user.role.role_name}) के रूप में लॉग इन हैं।",
                f"તમે {user.full_name} ({user.role.role_name}) તરીકે લૉગ ઇન છો.",
            )

    elif _match_health_rule(q)[0] is not None:
        intent_name = "general_health"
        rec_dept, answers = _match_health_rule(q)
        advice = answers.get(lang, answers["en"])
        dept_docs = [d for d in docs if rec_dept.lower() in d.department.department_name.lower()]
        if dept_docs:
            doc_str = ", ".join(f"{d.user.full_name} (₹{d.consultation_fee or 500})" for d in dept_docs[:3])
            tail = _tr(
                lang,
                f"Recommended Department: {rec_dept}. Available specialist(s): {doc_str}. Say 'Book appointment with {dept_docs[0].user.full_name}' to schedule!",
                f"सुझाया गया विभाग: {rec_dept}। उपलब्ध डॉक्टर: {doc_str}। अपॉइंटमेंट के लिए बोलें: '{dept_docs[0].user.full_name} के साथ अपॉइंटमेंट बुक करें'!",
                f"ભલામણ કરેલ વિભાગ: {rec_dept}. ઉપલબ્ધ ડોક્ટર: {doc_str}. બુક કરવા બોલો: '{dept_docs[0].user.full_name} સાથે એપોઇન્ટમેન્ટ બુક કરો'!",
            )
        else:
            tail = _tr(
                lang,
                f"Recommended Department: {rec_dept}. Say 'Book appointment' anytime to schedule a doctor visit.",
                f"सुझाया गया विभाग: {rec_dept}। अपॉइंटमेंट के लिए कभी भी 'अपॉइंटमेंट बुक करें' बोलें।",
                f"ભલામણ કરેલ વિભાગ: {rec_dept}. ડોક્ટરની મુલાકાત માટે ગમે ત્યારે 'એપોઇન્ટમેન્ટ બુક કરો' બોલો.",
            )
        reply = f"{advice} {tail}"

    elif any(d.department_name.lower() in q for d in depts) or _match_doctor(text, docs):
        intent_name = "doctor_timings"
        matched_dept = next((d for d in depts if d.department_name.lower() in q), None)
        matched_doc = _match_doctor(text, docs)
        matched_docs = [d for d in docs if d.department_id == matched_dept.department_id] if matched_dept else ([matched_doc] if matched_doc else [])
        if matched_docs:
            doc_summaries = []
            for d in matched_docs[:5]:
                avail = DoctorAvailability.objects.filter(doctor=d, status="Available").first()
                slot_txt = f"{avail.day_of_week} {avail.start_time.strftime('%I:%M %p')}-{avail.end_time.strftime('%I:%M %p')}" if avail else "9:30 AM-5:30 PM"
                doc_summaries.append(f"{d.user.full_name} ({d.department.department_name}, ₹{d.consultation_fee or 500}, {slot_txt})")
            joined = " | ".join(doc_summaries)
            reply = _tr(
                lang,
                f"Available Specialist(s): {joined}. Would you like me to book an appointment with them?",
                f"उपलब्ध विशेषज्ञ डॉक्टर: {joined}। क्या आप इनके साथ अपॉइंटमेंट बुक करना चाहेंगे?",
                f"ઉપલબ્ધ નિષ્ણાત ડોક્ટર: {joined}. શું તમે તેમની સાથે એપોઇન્ટમેન્ટ બુક કરવા માંગો છો?",
            )
        else:
            reply = _tr(
                lang,
                f"{matched_dept.department_name} department is active. Approved doctors will be listed once onboarded.",
                f"{matched_dept.department_name} विभाग सक्रिय है। डॉक्टर जुड़ते ही यहाँ दिखाई देंगे।",
                f"{matched_dept.department_name} વિભાગ સક્રિય છે. ડોક્ટર ઉમેરાતા જ અહીં દેખાશે.",
            )

    elif any(w in q for w in ("hospital", "department", "doctor", "specialist", "timing", "time", "hour", "emergency", "address", "contact", "phone", "service", "location", "fee", "fees", "ambulance",
                              "अस्पताल", "डॉक्टर", "विभाग", "समय", "फीस", "इमरजेंसी", "હોસ્પિટલ", "ડોક્ટર", "વિભાગ", "સમય", "ફી", "ઈમરજન્સી")):
        intent_name = "doctor_timings"
        hosp_name = setting.hospital_name if setting else "MediVoice AI Hospital"
        hours = f"{setting.opening_time.strftime('%I:%M %p')} - {setting.closing_time.strftime('%I:%M %p')} ({setting.working_days or 'Mon-Sat'})" if setting and setting.opening_time and setting.closing_time else "Mon-Sat 9:00 AM - 8:00 PM (Emergency 24/7)"
        emerg = setting.emergency_contact if setting and setting.emergency_contact else (setting.contact_number if setting and setting.contact_number else "108 / Hospital Reception")
        dept_list = ", ".join(d.department_name for d in depts)
        doc_list = ", ".join(f"{d.user.full_name} ({d.department.department_name}, ₹{d.consultation_fee or 500})" for d in docs[:5]) if docs else _tr(lang, "No doctors active yet", "अभी कोई डॉक्टर सक्रिय नहीं", "હાલમાં કોઈ ડોક્ટર સક્રિય નથી")
        reply = _tr(
            lang,
            f"{hosp_name} | OPD Hours: {hours} | Emergency: {emerg}. Departments: {dept_list}. Doctors: {doc_list}. Say 'Book appointment' to schedule!",
            f"{hosp_name} | ओपीडी समय: {hours} | इमरजेंसी: {emerg}। विभाग: {dept_list}। डॉक्टर: {doc_list}। बुक करने के लिए 'अपॉइंटमेंट बुक करें' बोलें!",
            f"{hosp_name} | ઓપીડી સમય: {hours} | ઈમરજન્સી: {emerg}. વિભાગો: {dept_list}. ડોક્ટર્સ: {doc_list}. બુક કરવા માટે 'એપોઇન્ટમેન્ટ બુક કરો' બોલો!",
        )

    else:
        matched_faq = None
        for faq in HospitalFAQ.objects.filter(status="Active"):
            kws = [k.strip().lower() for k in (faq.keywords or "").split(",") if k.strip()]
            if any(k in q for k in kws) or any(word in faq.question.lower() for word in q.split() if len(word) > 3):
                matched_faq = faq
                break
        if matched_faq:
            reply = matched_faq.answer
        else:
            reply = _tr(
                lang,
                f"I'm here to help, {user.full_name}! You can ask about symptoms (fever, cold, headache, BP, diabetes), doctors & hospital timings, your medical reports, or say 'Book appointment with doctor'!",
                f"मैं आपकी मदद के लिए तैयार हूँ, {user.full_name}! आप मुझसे बुखार, खांसी, सिरदर्द, बीपी/शुगर, डॉक्टर व अस्पताल के समय, अपनी रिपोर्ट्स पूछ सकते हैं या 'अपॉइंटमेंट बुक करें' कह सकते हैं!",
                f"હું તમારી મદદ માટે અહીં છું, {user.full_name}! તમે મને તાવ, શરદી, માથાનો દુખાવો, બીપી/શુગર, ડોક્ટર અને હોસ્પિટલનો સમય, તમારા રિપોર્ટ્સ પૂછી શકો છો અથવા 'એપોઇન્ટમેન્ટ બુક કરો' કહી શકો છો!",
            )

    return {
        "reply": reply,
        "language": lang,
        "intent": intent_name,
        "booking_step": None,
        "booked_code": booked_code,
    }
