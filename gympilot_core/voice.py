"""Hindi, Gujarati and English call scripts (no database or web imports)."""
import hashlib, hmac, os

LANGUAGES = {"hi": "Hindi", "gu": "Gujarati", "en": "English"}
PURPOSES = ("EXPIRY", "EXPIRED", "INACTIVE", "RENEWAL")
MONTHS = {
    "hi": "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(),
    "gu": "જાન્યુઆરી ફેબ્રુઆરી માર્ચ એપ્રિલ મે જૂન જુલાઈ ઑગસ્ટ સપ્ટેમ્બર ઑક્ટોબર નવેમ્બર ડિસેમ્બર".split(),
    "en": "January February March April May June July August September October November December".split(),
}
DEFAULTS = {
    "hi": {
        "EXPIRY": "नमस्ते {member_name} जी। हम {gym_name} जिम से बात कर रहे हैं। आपकी जिम मेंबरशिप {expiry_date} को समाप्त होने वाली है। कृपया अपनी मेंबरशिप समय पर रिन्यू करवाएं। धन्यवाद।",
        "EXPIRED": "नमस्ते {member_name} जी। {gym_name} जिम से। आपकी मेंबरशिप {expiry_date} को समाप्त हो चुकी है। कृपया रिन्यू करवाएं। धन्यवाद।",
        "INACTIVE": "नमस्ते {member_name} जी। {gym_name} जिम से। आप कुछ दिनों से जिम नहीं आए हैं। हम आपका इंतज़ार कर रहे हैं। धन्यवाद।",
        "RENEWAL": "नमस्ते {member_name} जी। {gym_name} जिम से। कृपया अपनी मेंबरशिप रिन्यू करवाएं। धन्यवाद।",
    },
    "gu": {
        "EXPIRY": "નમસ્તે {member_name} જી. અમે {gym_name} જિમ તરફથી વાત કરી રહ્યા છીએ. આપનું જિમ મેમ્બરશિપ {expiry_date} ના રોજ પૂર્ણ થવાનું છે. કૃપા કરીને સમયસર આપનું મેમ્બરશિપ રિન્યૂ કરાવો. આભાર.",
        "EXPIRED": "નમસ્તે {member_name} જી. {gym_name} જિમ તરફથી. આપનું મેમ્બરશિપ {expiry_date} ના રોજ પૂર્ણ થઈ ગયું છે. કૃપા કરીને રિન્યૂ કરાવો. આભાર.",
        "INACTIVE": "નમસ્તે {member_name} જી. {gym_name} જિમ તરફથી. આપ થોડા દિવસોથી જિમ આવ્યા નથી. અમે આપની રાહ જોઈએ છીએ. આભાર.",
        "RENEWAL": "નમસ્તે {member_name} જી. {gym_name} જિમ તરફથી. કૃપા કરીને આપનું મેમ્બરશિપ રિન્યૂ કરાવો. આભાર.",
    },
    "en": {
        "EXPIRY": "Hello {member_name}. This is a reminder from {gym_name}. Your gym membership will expire on {expiry_date}. Please renew your membership. Thank you.",
        "EXPIRED": "Hello {member_name}. This is {gym_name}. Your gym membership expired on {expiry_date}. Please renew it. Thank you.",
        "INACTIVE": "Hello {member_name}. This is {gym_name}. We have not seen you for a few days and look forward to your visit. Thank you.",
        "RENEWAL": "Hello {member_name}. This is {gym_name}. Please renew your gym membership. Thank you.",
    },
}

def language(member_language):
    for value in (member_language, os.getenv("DEFAULT_CALLING_LANGUAGE", "hi")):
        if value in LANGUAGES:
            return value
    return "hi"

def template_purpose(job_purpose, expiry, today):
    if job_purpose.startswith("EXP"):
        return "EXPIRED" if expiry < today else "EXPIRY"
    return "INACTIVE" if job_purpose.startswith("INA") else "RENEWAL"

def render(text, lang, member_name, gym_name, expiry):
    date = f"{expiry.day} {MONTHS[lang][expiry.month - 1]}"
    for key, value in (("member_name", member_name), ("gym_name", gym_name), ("expiry_date", date)):
        text = text.replace("{" + key + "}", value)
    return text

def sign(secret, job_id):
    return f"{job_id}:" + hmac.new(secret.encode(), f"speech:{job_id}".encode(), hashlib.sha256).hexdigest()

def verify(secret, value):
    job_id = value.split(":", 1)[0]
    if job_id.isdigit() and hmac.compare_digest(value.encode(), sign(secret, int(job_id)).encode()):
        return int(job_id)
    return None

def wa_message(purpose, lang, member_name, gym_name, expiry):
    """(template, variables) for reminders sent in the member's language, else None."""
    if purpose == "EXP":
        date = f"{expiry.day} {MONTHS[lang][expiry.month - 1]}"
        return "gym_renewal_reminder", [member_name, gym_name, date]
    if purpose.startswith("INACT"):
        return "gym_we_miss_you", [member_name, gym_name]
    return None
