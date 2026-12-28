"""Regional languages a hospital can choose for refined transcripts."""

LANGUAGES: dict[str, str] = {
    "kn": "Kannada",
    "hi": "Hindi",
    "ta": "Tamil",
    "te": "Telugu",
    "ml": "Malayalam",
    "mr": "Marathi",
    "bn": "Bengali",
    "gu": "Gujarati",
    "pa": "Punjabi",
    "or": "Odia",
}

# Script of each language, as it starts the Unicode character names.
SCRIPTS: dict[str, str] = {
    "kn": "KANNADA",
    "hi": "DEVANAGARI",
    "ta": "TAMIL",
    "te": "TELUGU",
    "ml": "MALAYALAM",
    "mr": "DEVANAGARI",
    "bn": "BENGALI",
    "gu": "GUJARATI",
    "pa": "GURMUKHI",
    "or": "ORIYA",
}
