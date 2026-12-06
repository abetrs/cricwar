"""Canonical cricket taxonomies, name normalization, and deterministic IDs."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

# Map raw bowling style descriptions/codes to (canonical_code, category, arm)
BOWLING_STYLE_MAP: dict[str, tuple[str, str, str]] = {
    # Canonical short codes
    "rf": ("RF", "pace", "right"),
    "rfm": ("RFM", "pace", "right"),
    "rmf": ("RMF", "pace", "right"),
    "rm": ("RM", "pace", "right"),
    "lf": ("LF", "pace", "left"),
    "lfm": ("LFM", "pace", "left"),
    "lmf": ("LMF", "pace", "left"),
    "lm": ("LM", "pace", "left"),
    "ob": ("OB", "spin", "right"),
    "lb": ("LB", "spin", "right"),
    "lbg": ("LB", "spin", "right"),
    "sla": ("SLA", "spin", "left"),
    "lws": ("LWS", "spin", "left"),
    "slc": ("LWS", "spin", "left"),
    # Descriptive strings (Cricinfo / Cricsheet enrichment)
    "right arm fast": ("RF", "pace", "right"),
    "right arm fast medium": ("RFM", "pace", "right"),
    "right arm medium fast": ("RMF", "pace", "right"),
    "right arm medium": ("RM", "pace", "right"),
    "left arm fast": ("LF", "pace", "left"),
    "left arm fast medium": ("LFM", "pace", "left"),
    "left arm medium fast": ("LMF", "pace", "left"),
    "left arm medium": ("LM", "pace", "left"),
    "right arm offbreak": ("OB", "spin", "right"),
    "right arm off break": ("OB", "spin", "right"),
    "offbreak": ("OB", "spin", "right"),
    "legbreak": ("LB", "spin", "right"),
    "leg break": ("LB", "spin", "right"),
    "legbreak googly": ("LB", "spin", "right"),
    "right arm legbreak": ("LB", "spin", "right"),
    "slow left arm orthodox": ("SLA", "spin", "left"),
    "left arm orthodox": ("SLA", "spin", "left"),
    "slow left arm wrist spin": ("LWS", "spin", "left"),
    "left arm wrist spin": ("LWS", "spin", "left"),
    "slow left arm chinaman": ("LWS", "spin", "left"),
}

FORMAT_MAP: dict[str, str] = {
    "test": "TEST",
    "tests": "TEST",
    "mdm": "FC",
    "fc": "FC",
    "first class": "FC",
    "odi": "ODI",
    "odis": "ODI",
    "odm": "LIST_A",
    "list a": "LIST_A",
    "t20i": "T20I",
    "t20is": "T20I",
    "it20": "T20I",
    "t20": "OTHER_T20",
    "ipl": "FRANCHISE_T20",
    "bbl": "FRANCHISE_T20",
    "psl": "FRANCHISE_T20",
    "cpl": "FRANCHISE_T20",
    "sa20": "FRANCHISE_T20",
    "ilt20": "FRANCHISE_T20",
    "mlc": "FRANCHISE_T20",
    "franchise_t20": "FRANCHISE_T20",
}

COUNTRY_TO_CONTINENT: dict[str, str] = {
    # Asia
    "india": "Asia",
    "pakistan": "Asia",
    "sri lanka": "Asia",
    "bangladesh": "Asia",
    "afghanistan": "Asia",
    "nepal": "Asia",
    "united arab emirates": "Asia",
    "uae": "Asia",
    "oman": "Asia",
    "hong kong": "Asia",
    "malaysia": "Asia",
    "singapore": "Asia",
    "qatar": "Asia",
    "kuwait": "Asia",
    "bahrain": "Asia",
    "japan": "Asia",
    "thailand": "Asia",
    # Europe
    "england": "Europe",
    "england and wales": "Europe",
    "wales": "Europe",
    "united kingdom": "Europe",
    "scotland": "Europe",
    "ireland": "Europe",
    "northern ireland": "Europe",
    "netherlands": "Europe",
    "jersey": "Europe",
    "guernsey": "Europe",
    "italy": "Europe",
    "germany": "Europe",
    "spain": "Europe",
    "denmark": "Europe",
    # Oceania
    "australia": "Oceania",
    "new zealand": "Oceania",
    "papua new guinea": "Oceania",
    "fiji": "Oceania",
    "vanuatu": "Oceania",
    # Africa
    "south africa": "Africa",
    "zimbabwe": "Africa",
    "namibia": "Africa",
    "kenya": "Africa",
    "uganda": "Africa",
    "nigeria": "Africa",
    "tanzania": "Africa",
    "rwanda": "Africa",
    "botswana": "Africa",
    # Americas
    "west indies": "Americas",
    "barbados": "Americas",
    "jamaica": "Americas",
    "trinidad and tobago": "Americas",
    "trinidad": "Americas",
    "guyana": "Americas",
    "antigua and barbuda": "Americas",
    "antigua": "Americas",
    "st lucia": "Americas",
    "saint lucia": "Americas",
    "grenada": "Americas",
    "st vincent": "Americas",
    "st kitts": "Americas",
    "dominica": "Americas",
    "united states": "Americas",
    "usa": "Americas",
    "canada": "Americas",
    "bermuda": "Americas",
    "cayman islands": "Americas",
    "argentina": "Americas",
}

CITY_TO_COUNTRY: dict[str, str] = {
    # Australia
    "melbourne": "Australia", "sydney": "Australia", "brisbane": "Australia",
    "adelaide": "Australia", "perth": "Australia", "hobart": "Australia",
    "canberra": "Australia", "cairns": "Australia", "darwin": "Australia",
    "townsville": "Australia", "geelong": "Australia", "gold coast": "Australia",
    "launceston": "Australia", "albury": "Australia", "ballarat": "Australia",
    "bendigo": "Australia", "mackay": "Australia", "carrara": "Australia",
    "coffs harbour": "Australia", "alice springs": "Australia",
    # England & Wales
    "london": "England", "manchester": "England", "birmingham": "England",
    "leeds": "England", "nottingham": "England", "southampton": "England",
    "chester le street": "England", "bristol": "England", "cardiff": "England",
    "taunton": "England", "chelmsford": "England", "canterbury": "England",
    "derby": "England", "hove": "England", "leicester": "England",
    "northampton": "England", "worcester": "England", "scarborough": "England",
    "sheffield": "England", "brighton": "England", "edgbaston": "England",
    # India
    "mumbai": "India", "bombay": "India", "kolkata": "India", "calcutta": "India",
    "chennai": "India", "madras": "India", "bengaluru": "India", "bangalore": "India",
    "delhi": "India", "new delhi": "India", "ahmedabad": "India", "hyderabad": "India",
    "pune": "India", "mohali": "India", "chandigarh": "India", "nagpur": "India",
    "indore": "India", "jaipur": "India", "rajkot": "India", "ranchi": "India",
    "dharamsala": "India", "dharamshala": "India", "visakhapatnam": "India",
    "guwahati": "India", "lucknow": "India", "kanpur": "India", "cuttack": "India",
    "thiruvananthapuram": "India", "kochi": "India", "vadodara": "India",
    "surat": "India", "raipur": "India", "dehradun": "India", "greater noida": "India",
    "mullanpur": "India", "navi mumbai": "India", "baroda": "India", "jamshedpur": "India",
    "gwalior": "India", "jodhpur": "India", "margao": "India", "patna": "India",
    "srinagar": "India", "faridabad": "India", "vijayawada": "India", "goa": "India",
    # Pakistan
    "karachi": "Pakistan", "lahore": "Pakistan", "rawalpindi": "Pakistan",
    "multan": "Pakistan", "faisalabad": "Pakistan", "peshawar": "Pakistan",
    "quetta": "Pakistan", "sialkot": "Pakistan", "gujranwala": "Pakistan",
    "hyderabad sind": "Pakistan", "sheikhupura": "Pakistan", "bahawalpur": "Pakistan",
    "sahiwal": "Pakistan", "sargodha": "Pakistan",
    # South Africa
    "johannesburg": "South Africa", "cape town": "South Africa", "durban": "South Africa",
    "centurion": "South Africa", "port elizabeth": "South Africa", "gqeberha": "South Africa",
    "bloemfontein": "South Africa", "paarl": "South Africa", "east london": "South Africa",
    "potchefstroom": "South Africa", "kimberley": "South Africa", "benoni": "South Africa",
    "pietermaritzburg": "South Africa", "pretoria": "South Africa",
    # New Zealand
    "auckland": "New Zealand", "wellington": "New Zealand", "christchurch": "New Zealand",
    "hamilton": "New Zealand", "dunedin": "New Zealand", "napier": "New Zealand",
    "mount maunganui": "New Zealand", "tauranga": "New Zealand", "nelson": "New Zealand",
    "queenstown": "New Zealand", "whangarei": "New Zealand", "new plymouth": "New Zealand",
    "lincoln": "New Zealand", "palmerston north": "New Zealand", "invercargill": "New Zealand",
    # Sri Lanka
    "colombo": "Sri Lanka", "kandy": "Sri Lanka", "galle": "Sri Lanka",
    "dambulla": "Sri Lanka", "hambantota": "Sri Lanka", "pallekele": "Sri Lanka",
    "moratuwa": "Sri Lanka", "kurunegala": "Sri Lanka", "katunayake": "Sri Lanka",
    # Bangladesh
    "dhaka": "Bangladesh", "mirpur": "Bangladesh", "chattogram": "Bangladesh",
    "chittagong": "Bangladesh", "sylhet": "Bangladesh", "khulna": "Bangladesh",
    "fatullah": "Bangladesh", "bogra": "Bangladesh", "cox s bazar": "Bangladesh",
    # West Indies
    "bridgetown": "Barbados", "kingston": "Jamaica", "port of spain": "Trinidad and Tobago",
    "tarouba": "Trinidad and Tobago", "couva": "Trinidad and Tobago",
    "georgetown": "Guyana", "providence": "Guyana",
    "st john s": "Antigua and Barbuda", "north sound": "Antigua and Barbuda",
    "gros islet": "St Lucia", "st george s": "Grenada",
    "basseterre": "St Kitts", "kingstown": "St Vincent", "arnos vale": "St Vincent",
    "roseau": "Dominica", "lauderhill": "United States",
    # UAE, Oman, Asia associates
    "dubai": "United Arab Emirates", "abu dhabi": "United Arab Emirates",
    "sharjah": "United Arab Emirates", "ajman": "United Arab Emirates",
    "al amerat": "Oman", "muscat": "Oman",
    "kirtipur": "Nepal", "kathmandu": "Nepal", "pokhara": "Nepal",
    "kabul": "Afghanistan", "kuala lumpur": "Malaysia", "bangi": "Malaysia",
    "singapore": "Singapore", "bangkok": "Thailand", "doha": "Qatar",
    "hong kong": "Hong Kong", "mong kok": "Hong Kong",
    # Zimbabwe, Africa
    "harare": "Zimbabwe", "bulawayo": "Zimbabwe", "kwekwe": "Zimbabwe",
    "windhoek": "Namibia", "nairobi": "Kenya", "mombasa": "Kenya",
    "kampala": "Uganda", "entebbe": "Uganda", "kigali": "Rwanda", "lagos": "Nigeria",
    # Ireland, Scotland, Netherlands, Europe
    "dublin": "Ireland", "malahide": "Ireland", "belfast": "Ireland",
    "bredy": "Ireland", "bready": "Ireland", "stormont": "Ireland",
    "edinburgh": "Scotland", "aberdeen": "Scotland", "glasgow": "Scotland", "ayr": "Scotland",
    "amstelveen": "Netherlands", "rotterdam": "Netherlands", "the hague": "Netherlands",
    "deventer": "Netherlands", "utrecht": "Netherlands", "voorburg": "Netherlands",
    # Americas
    "toronto": "Canada", "king city": "Canada", "vancouver": "Canada",
    "dallas": "United States", "grand prairie": "United States",
    "morrisville": "United States", "new york": "United States",
    "houston": "United States", "oakland": "United States", "pearland": "United States",
    "hamilton bermuda": "Bermuda",
}


def infer_country_from_venue_text(name: str, city: str | None = None) -> tuple[str | None, str]:
    """Infer (city, country) from venue name/city strings such as 'Lord's, London'."""
    parsed_city = city
    if not parsed_city and "," in name:
        parsed_city = name.rsplit(",", 1)[-1].strip()

    for candidate in (parsed_city, name):
        if not candidate:
            continue
        norm = normalize_name(candidate)
        if norm in CITY_TO_COUNTRY:
            return (parsed_city, CITY_TO_COUNTRY[norm])
        if norm in COUNTRY_TO_CONTINENT:
            return (parsed_city, candidate.strip())
        # Check substring match for city tokens (e.g. "Melbourne Cricket Ground")
        for city_key, ctry in CITY_TO_COUNTRY.items():
            if len(city_key) >= 5 and city_key in norm:
                return (parsed_city or city_key.title(), ctry)

    return (parsed_city, "Unknown")

STANDARD_INTERNATIONAL_TEAMS: tuple[tuple[str, str, str, str, str], ...] = (
    # (team_id, name, short_name, country, continent)
    ("ind", "India", "IND", "India", "Asia"),
    ("aus", "Australia", "AUS", "Australia", "Oceania"),
    ("eng", "England", "ENG", "England", "Europe"),
    ("pak", "Pakistan", "PAK", "Pakistan", "Asia"),
    ("rsa", "South Africa", "RSA", "South Africa", "Africa"),
    ("nz", "New Zealand", "NZ", "New Zealand", "Oceania"),
    ("wi", "West Indies", "WI", "West Indies", "Americas"),
    ("sl", "Sri Lanka", "SL", "Sri Lanka", "Asia"),
    ("ban", "Bangladesh", "BAN", "Bangladesh", "Asia"),
    ("afg", "Afghanistan", "AFG", "Afghanistan", "Asia"),
    ("zim", "Zimbabwe", "ZIM", "Zimbabwe", "Africa"),
    ("ire", "Ireland", "IRE", "Ireland", "Europe"),
    ("sco", "Scotland", "SCO", "Scotland", "Europe"),
    ("ned", "Netherlands", "NED", "Netherlands", "Europe"),
    ("nep", "Nepal", "NEP", "Nepal", "Asia"),
    ("uae", "United Arab Emirates", "UAE", "United Arab Emirates", "Asia"),
    ("usa", "United States of America", "USA", "United States", "Americas"),
    ("nam", "Namibia", "NAM", "Namibia", "Africa"),
    ("oma", "Oman", "OMA", "Oman", "Asia"),
    ("can", "Canada", "CAN", "Canada", "Americas"),
    ("png", "Papua New Guinea", "PNG", "Papua New Guinea", "Oceania"),
    ("ken", "Kenya", "KEN", "Kenya", "Africa"),
    ("uga", "Uganda", "UGA", "Uganda", "Africa"),
)


def normalize_name(raw: str) -> str:
    """Return ASCII-folded, lowercased, punctuation-stripped canonical text."""
    decomposed = unicodedata.normalize("NFKD", raw or "")
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii").lower()
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_only)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def deterministic_id(prefix: str, *parts: str) -> str:
    """Create a deterministic, collision-resistant ID such as 'cw_a1b2c3d4e5'."""
    joined = "|".join(normalize_name(p) for p in parts)
    digest = hashlib.sha1(joined.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def normalize_batting_hand(raw: str | None) -> str:
    """Normalize batting handedness to 'RHB', 'LHB', or 'UNK'."""
    if not raw:
        return "UNK"
    norm = normalize_name(raw)
    if norm in {"rhb", "right", "right hand", "right handed", "right hand bat"}:
        return "RHB"
    if norm in {"lhb", "left", "left hand", "left handed", "left hand bat"}:
        return "LHB"
    if "right" in norm:
        return "RHB"
    if "left" in norm:
        return "LHB"
    return "UNK"


def normalize_bowling_style(raw: str | None) -> tuple[str, str, str]:
    """Normalize raw bowling style into (canonical_style, category, arm)."""
    if not raw:
        return ("UNK", "UNK", "UNK")
    norm = normalize_name(raw)
    if norm in BOWLING_STYLE_MAP:
        return BOWLING_STYLE_MAP[norm]

    arm = "left" if "left" in norm else ("right" if "right" in norm else "UNK")
    if any(tok in norm for tok in ("spin", "break", "orthodox", "googly", "chinaman")):
        return ("UNK", "spin", arm)
    if any(tok in norm for tok in ("fast", "medium", "pace", "seam")):
        return ("UNK", "pace", arm)
    return ("UNK", "UNK", arm)


def normalize_format(raw: str) -> str:
    """Normalize match format strings to CricWAR's canonical format enum."""
    key = normalize_name(raw)
    if key in FORMAT_MAP:
        return FORMAT_MAP[key]
    upper = raw.strip().upper()
    if upper in {"TEST", "ODI", "T20I", "FRANCHISE_T20", "FC", "LIST_A", "OTHER_T20"}:
        return upper
    raise ValueError(f"Unsupported match format: {raw!r}")


def country_to_continent(country: str | None) -> str:
    """Map country name to continent; returns 'Unknown' if unmapped."""
    if not country:
        return "Unknown"
    return COUNTRY_TO_CONTINENT.get(normalize_name(country), "Unknown")
