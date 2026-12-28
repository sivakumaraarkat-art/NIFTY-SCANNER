"""
Auditable RSS and search-indexed social news research scanner, version 2.
Uses headline-only entity matching, conservative sentiment and recency weighting.
Scores are directional indices, not confidence percentages or trade advice.
Unknown publication times are skipped. No claim of real-time X access or verified filings.
Usage: python news_scanner_with_twitter.py --hours 48 --today-only
Dependencies: requests; openpyxl (optional Excel output).

Review 20-Dec-2026:
  * Symbol keys are NSE F&O underlyings (checked against Kite NFO): TATAMOTORS -> TMPV, ZOMATO -> ETERNAL,
    PBFINTECH folded into POLICYBZR, non-F&O ACC/CYIENT/IRCTC/IREDA removed, 120 missing F&O stocks added.
  * Fewer wrong attributions: LT Foods, RBI ("Reserve Bank of India"), MCX commodity prices, global Nestle /
    Siemens / ABB / Bosch / Cummins / Hyundai, and brokers quoted as the source (Motilal Oswal, Anand Rathi,
    Angel One, SBI Securities) no longer count as news on those stocks.
  * Direction: "retains Buy/Sell", "raises/cuts targets", "hits new peak", "soars 24%", "52-week low",
    upper/lower circuit; multi-company headlines are split on commas so each name gets its own clause.
  * Feeds with a stray "&" or control character are repaired instead of dropped (Business Standard failed
    17 of 39 runs).
  * Old news_scan_twitter_*.json logs are pruned after 30 days.
"""

from __future__ import annotations

import sys, io
if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')

import argparse
import json
import logging
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import unescape
from pathlib import Path
from typing import NamedTuple

import requests
try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None

# ──────────────────────────────────────────────────────────────
# IMPROVEMENT 1: WEEKEND & HOLIDAY GUARD
# ──────────────────────────────────────────────────────────────
# Scanning news is allowed every day. No approximate exchange calendar is used.
IST = timezone(timedelta(hours=5, minutes=30))
FETCH_STATUS: dict[str, dict] = {}
FETCH_STATUS_LOCK = threading.Lock()

# ──────────────────────────────────────────────────────────────
# F&O Universe - Configured stock aliases; options eligibility is not verified
# ──────────────────────────────────────────────────────────────
FO_STOCKS: dict[str, list[str]] = {
    "RELIANCE":    ["Reliance Industries", "Reliance", "RIL", "Jio"],
    "TCS":         ["Tata Consultancy", "TCS"],
    "HDFCBANK":    ["HDFC Bank", "HDFCBANK"],
    "INFY":        ["Infosys", "INFY"],
    "ICICIBANK":   ["ICICI Bank", "ICICIBANK"],
    "SBIN":        ["SBI", "State Bank of India", "SBIN"],
    "BHARTIARTL":  ["Bharti Airtel", "Airtel", "BHARTIARTL"],
    "ITC":         ["ITC Limited", "ITC Ltd", r"\bITC\b"],
    "KOTAKBANK":   ["Kotak Mahindra Bank", "Kotak Bank", "KOTAKBANK", "Kotak"],
    "LT":          ["Larsen & Toubro", "Larsen and Toubro", "L&T", r"\bLT\b"],
    "AXISBANK":    ["Axis Bank", "AXISBANK"],
    "BAJFINANCE":  ["Bajaj Finance", "BAJFINANCE"],
    "TMPV":        [r"Tata\s+Motors\s+(?:PV|Passenger(?:\s+Vehicles?)?)", "TMPV"],
    "MARUTI":      ["Maruti Suzuki", "Maruti", "MSIL"],
    "SUNPHARMA":   ["Sun Pharma", "Sun Pharmaceutical", "SUNPHARMA"],
    "TITAN":       ["Titan Company", "Titan Ltd", r"\bTITAN\b", r"\bTitan\s+(?:shares?|stocks?|jewell?ery|watches?|eyecare)\b"],
    "HCLTECH":     ["HCL Tech", "HCL Technologies", "HCLTECH"],
    "WIPRO":       ["Wipro", "WIPRO"],
    "TATASTEEL":   ["Tata Steel", "TATASTEEL"],
    "JSWSTEEL":    ["JSW Steel", "JSWSTEEL"],
    "HINDALCO":    ["Hindalco", "HINDALCO", "Aditya Birla"],
    "NTPC":        ["NTPC", r"\bNTPC\b"],
    "POWERGRID":   ["Power Grid", "POWERGRID", "PGCIL"],
    "ONGC":        ["ONGC", "Oil and Natural Gas", "Oil & Natural Gas", r"\bONGC\b"],
    "COALINDIA":   ["Coal India", "COALINDIA", r"\bCIL\b"],
    "ADANIENT":    ["Adani Enterprises", "ADANIENT"],
    "ADANIPORTS":  ["Adani Ports", "ADANIPORTS", "APSEZ"],
    "M&M":         ["Mahindra & Mahindra", "Mahindra and Mahindra", "M&M", r"\bM&M\b"],
    "BAJAJFINSV":  ["Bajaj Finserv", "BAJAJFINSV"],
    "TECHM":       ["Tech Mahindra", "TECHM"],
    "CIPLA":       ["Cipla", "CIPLA"],
    "DRREDDY":     ["Dr Reddy", "Dr. Reddy", "DRREDDY", "DRL"],
    "INDUSINDBK":  ["IndusInd Bank", "INDUSINDBK"],
    "BPCL":        ["BPCL", "Bharat Petroleum"],
    "DLF":         ["DLF Ltd", r"\bDLF\b"],
    "GAIL":        ["GAIL India", r"\bGAIL\b"],
    "VEDL":        ["Vedanta", "VEDL", "Vedanta Ltd"],
    "TATAPOWER":   ["Tata Power", "TATAPOWER"],
    "JINDALSTEL":  ["Jindal Steel", "JINDALSTEL", "JSPL"],
    "APOLLOHOSP":  ["Apollo Hospitals", "APOLLOHOSP", "Apollo Hospital"],
    "DIVISLAB":    ["Divi's Lab", "Divis Lab", "DIVISLAB"],
    "EICHERMOT":   ["Eicher Motors", "Royal Enfield", "EICHERMOT"],
    "HEROMOTOCO":  ["Hero MotoCorp", "HEROMOTOCO", "Hero Motor"],
    "NESTLEIND":   ["Nestle India", "NESTLEIND"],
    "ULTRACEMCO":  ["UltraTech Cement", "ULTRACEMCO", "UltraTech"],
    "GRASIM":      ["Grasim Industries", "GRASIM", "Grasim"],
    "SBILIFE":     ["SBI Life", "SBILIFE"],
    "HDFCLIFE":    ["HDFC Life", "HDFCLIFE"],
    "BANKBARODA":  ["Bank of Baroda", "BANKBARODA", "BOB"],
    "PNB":         ["Punjab National Bank", r"\bPNB\b"],
    "TATACONSUM":  ["Tata Consumer", "TATACONSUM", "Tata Consumer Products"],
    "ETERNAL":     ["Zomato", "Blinkit", r"(?-i:\bEternal\b)", "ETERNAL"],
    "PAYTM":       ["Paytm", "One97", "PAYTM"],
    "POLYCAB":     ["Polycab", "POLYCAB"],
    "HAL":         ["Hindustan Aeronautics", r"\bHAL\b"],
    "BEL":         ["Bharat Electronics", r"\bBEL\b"],
    "BHEL":        ["Bharat Heavy Electricals", r"\bBHEL\b"],
    "TRENT":       ["Trent", r"\bTRENT\b"],
    "DIXON":       ["Dixon Technologies", "DIXON"],
    "OIL":         ["Oil India", r"(?-i:\bOIL\s+Ltd\b)", r"\bOil\s+India\s+(?:shares?|stocks?)?\b"],
    "SAIL":        ["Steel Authority", "SAIL India", r"\bSAIL\b"],
    "NMDC":        ["NMDC", r"\bNMDC\b"],
}

# Add only explicit company names: a liquid-stock ticker is not necessarily
# a unique word or evidence that the stock currently has exchange-listed options.
FO_STOCKS.update({
    "PERSISTENT": ["Persistent Systems", "PERSISTENT"],
    "IRFC": ["Indian Railway Finance Corporation", "IRFC"],
    "PRESTIGE": ["Prestige Estates", "PRESTIGE"],
    "MCX": ["Multi Commodity Exchange", "MCX"],
    "COROMANDEL": ["Coromandel International", "COROMANDEL"],
    # High-volume active F&O Option stocks
    "AMBER":       ["Amber Enterprises", "AMBER"],
    "POWERINDIA":  ["Hitachi Energy", "POWERINDIA"],
    "POLICYBZR":   ["Policybazaar", "PB Fintech", "POLICYBZR"],
    "GVT&D":       ["GE Vernova T&D", "GE T&D", "GVT&D"],
    "MOTILALOFS":  ["Motilal Oswal", "MOTILALOFS", "MOSL"],
    "DATAPATTNS":  ["Data Patterns", "DATAPATTNS"],
    "KALYANKJIL":  ["Kalyan Jewellers", "KALYANKJIL"],
    "MANAPPURAM":  ["Manappuram Finance", "Manappuram", "MANAPPURAM"],
    "ALKEM":       ["Alkem Laboratories", "Alkem Labs", "ALKEM"],
    "PIDILITIND":  ["Pidilite Industries", "Pidilite", "PIDILITIND"],
    "PETRONET":    ["Petronet LNG", "Petronet", "PETRONET"],
    "SHRIRAMFIN":  ["Shriram Finance", "SHRIRAMFIN"],
    "WAAREEENER":  ["Waaree Energies", "Waaree", "WAAREEENER"],
    "SWIGGY":      ["Swiggy", "SWIGGY"],
    "RVNL":        ["Rail Vikas Nigam", "RVNL"],
    "PAGEIND":     ["Page Industries", "Jockey India", "PAGEIND"],
    "VOLTAS":      ["Voltas", "VOLTAS"],
    "RADICO":      ["Radico Khaitan", "RADICO"],
    "MUTHOOTFIN":  ["Muthoot Finance", "MUTHOOTFIN"],
    "MPHASIS":     ["Mphasis", "MPHASIS"],
    "MARICO":      ["Marico", "MARICO"],
    "JUBLFOOD":    ["Jubilant FoodWorks", "Jubilant Food", "JUBLFOOD"],
    "LODHA":       ["Macrotech Developers", "Lodha", "LODHA"],
    "INDHOTEL":    ["Indian Hotels", "Taj Hotels", "INDHOTEL", "IHCL"],
    "HINDPETRO":   ["Hindustan Petroleum", "HPCL", "HINDPETRO"],
    "HINDUNILVR":  ["Hindustan Unilever", "HUL", "HINDUNILVR"],
    "GLENMARK":    ["Glenmark Pharmaceuticals", "Glenmark", "GLENMARK"],
    "FORCEMOT":    ["Force Motors", "FORCEMOT"],
    "ENRIN":       ["Siemens Energy", "ENRIN"],
    "BDL":         ["Bharat Dynamics", "BDL"],
    "ASHOKLEY":    ["Ashok Leyland", "ASHOKLEY"],
    "ABCAPITAL":   ["Aditya Birla Capital", "ABCAPITAL"],
    "NHPC":        ["NHPC Limited", "NHPC"],
    "SYRMA":       ["Syrma SGS", "SYRMA"],
})

# F&O stocks the list was missing (Kite NFO, 20-Dec-2026). Names only where a bare word is ambiguous.
FO_STOCKS.update({
    "360ONE": ["360 ONE WAM", "360 ONE", "360ONE"], "ABB": ["ABB India"],
    "ACUTAAS": ["Acutaas Chemicals", "Acutaas", "ACUTAAS"],
    "ADANIENSOL": ["Adani Energy Solutions", "Adani Energy", "ADANIENSOL"],
    "ADANIGREEN": ["Adani Green Energy", "Adani Green", "ADANIGREEN"],
    "ADANIPOWER": ["Adani Power", "ADANIPOWER"], "AMBUJACEM": ["Ambuja Cements", "Ambuja Cement", "AMBUJACEM"],
    "ANANDRATHI": ["Anand Rathi Wealth", "Anand Rathi", "ANANDRATHI"], "ANGELONE": ["Angel One", "ANGELONE"],
    "APARINDS": ["Apar Industries", "APARINDS"], "APLAPOLLO": ["APL Apollo", "APLAPOLLO"],
    "ASIANPAINT": ["Asian Paints", "ASIANPAINT"], "ASTRAL": ["Astral Ltd", "Astral Pipes", "ASTRAL"],
    "ATHERENERG": ["Ather Energy", "ATHERENERG"], "AUBANK": ["AU Small Finance Bank", "AU Small Finance", "AU Bank", "AUBANK"],
    "AUROPHARMA": ["Aurobindo Pharma", "Aurobindo", "AUROPHARMA"],
    "BAJAJ-AUTO": ["Bajaj Auto", "BAJAJ-AUTO"], "BANDHANBNK": ["Bandhan Bank", "BANDHANBNK"],
    "BANKINDIA": ["Bank of India", "BANKINDIA"], "BHARATFORG": ["Bharat Forge", "BHARATFORG"],
    "BIOCON": ["Biocon", "BIOCON"], "BLUESTARCO": ["Blue Star", "BLUESTARCO"],
    "BOSCHLTD": ["Bosch Ltd", "Bosch India", "BOSCHLTD"], "BRITANNIA": ["Britannia", "BRITANNIA"],
    "BSE": ["BSE Ltd", "BSE Limited",
            r"(?-i:(?<!on )(?<!to )(?<!with )(?<!NSE and )(?<!NSE & )(?<!NSE, )(?<!NSE/)\bBSE\b"
            r"(?!\s*(?:Sensex|SME|Midcap|Smallcap|Small[- ]?cap|Mid[- ]?cap|Large[- ]?cap|IPO|StAR|Star|India\s+INX|"
            r"\d|:|-listed|listed|filings?|data)|\s*(?:/|,|and|&)\s*NSE))"],
    "CAMS": ["Computer Age Management", "CAMS"], "CANBK": ["Canara Bank", "CANBK"],
    "CDSL": ["Central Depository Services", "CDSL"], "CGPOWER": ["CG Power", "CGPOWER"],
    "CHOLAFIN": ["Cholamandalam Investment", "Cholamandalam", "CHOLAFIN"],
    "COCHINSHIP": ["Cochin Shipyard", "COCHINSHIP"], "COFORGE": ["Coforge", "COFORGE"],
    "COLPAL": ["Colgate-Palmolive India", "Colgate Palmolive India", "Colgate India", "COLPAL"],
    "CONCOR": ["Container Corporation", "Container Corp", "CONCOR"], "CROMPTON": ["Crompton Greaves Consumer", "Crompton", "CROMPTON"],
    "CUB": ["City Union Bank", "CUB"], "CUMMINSIND": ["Cummins India", "CUMMINSIND"],
    "DABUR": ["Dabur", "DABUR"], "DELHIVERY": ["Delhivery", "DELHIVERY"],
    "DMART": ["Avenue Supermarts", "DMart", "D-Mart", "DMART"],
    "FEDERALBNK": [r"(?-i:\bFederal Bank\b)", "FEDERALBNK"], "FORTIS": ["Fortis Healthcare", "FORTIS"],
    "GMRAIRPORT": ["GMR Airports", "GMR Airport", "GMRAIRPORT"],
    "GODFRYPHLP": ["Godfrey Phillips", "GODFRYPHLP"], "GODREJCP": ["Godrej Consumer", "GODREJCP"],
    "GODREJPROP": ["Godrej Properties", "GODREJPROP"], "HAVELLS": ["Havells", "HAVELLS"],
    "HDFCAMC": ["HDFC AMC", "HDFC Asset Management", "HDFCAMC"], "HINDZINC": ["Hindustan Zinc", "HINDZINC"],
    "HYUNDAI": ["Hyundai Motor India", "Hyundai India", "HMIL"],
    "ICICIGI": ["ICICI Lombard", "ICICIGI"], "ICICILIFE": ["ICICI Prudential Life", "ICICI Pru Life", "ICICI Life", "ICICILIFE"],
    "IDEA": ["Vodafone Idea", "IDEA", r"(?-i:\bVi\b)(?=\s+(?:stock|shares?|Q[1-4]|results?|AGR|tariff|board|to\s+raise))"], "IDFCFIRSTB": ["IDFC First Bank", "IDFC First", "IDFCFIRSTB"],
    "INDIANB": [r"(?-i:\bIndian Bank\b)(?!s\b|\s+(?:stocks|sector|Association|employees))", "INDIANB"],
    "INDIGO": ["InterGlobe Aviation", "InterGlobe", r"(?-i:\bIndiGo\b)", "INDIGO"],
    "INDUSTOWER": ["Indus Towers", "INDUSTOWER"], "INOXWIND": ["Inox Wind", "INOXWIND"],
    "IOC": ["Indian Oil", "IOCL", "IOC"], "JIOFIN": ["Jio Financial", "JIOFIN"],
    "JSWENERGY": ["JSW Energy", "JSWENERGY"], "KARURVYSYA": ["Karur Vysya", "KARURVYSYA"],
    "KAYNES": ["Kaynes Technology", "Kaynes", "KAYNES"], "KEI": ["KEI Industries", "KEI"],
    "KFINTECH": ["KFin Technologies", "KFin Tech", "KFINTECH"], "KPITTECH": ["KPIT Technologies", "KPIT", "KPITTECH"],
    "LAURUSLABS": ["Laurus Labs", "LAURUSLABS"], "LICHSGFIN": ["LIC Housing", "LICHSGFIN"],
    "LICI": ["Life Insurance Corporation", "LIC", "LICI"], "LTF": [r"L&T\s+Fin(?:ance)?", "LTF"],
    "LTM": ["LTIMindtree", "LTIM", "LTM Ltd"], "LUPIN": ["Lupin", "LUPIN"],
    "MAHABANK": ["Bank of Maharashtra", "MAHABANK"], "MANKIND": ["Mankind Pharma", "MANKIND"],
    "MAXHEALTH": ["Max Healthcare", "MAXHEALTH"], "MAZDOCK": ["Mazagon Dock", "MAZDOCK"],
    "MFSL": ["Max Financial", "MFSL"], "MOTHERSON": ["Samvardhana Motherson", "Motherson", "MOTHERSON"],
    "NAM-INDIA": ["Nippon Life India", "Nippon India AMC", "NAM-INDIA"],
    "NATIONALUM": ["National Aluminium", "Nalco", "NATIONALUM"], "NAUKRI": ["Info Edge", "Naukri", "NAUKRI"],
    "NAVINFLUOR": ["Navin Fluorine", "NAVINFLUOR"], "NBCC": ["NBCC"], "NYKAA": ["Nykaa", "FSN E-Commerce", "NYKAA"],
    "OBEROIRLTY": ["Oberoi Realty", "OBEROIRLTY"], "OFSS": ["Oracle Financial Services", "OFSS"],
    "PATANJALI": ["Patanjali Foods", "PATANJALI"], "PFC": ["Power Finance Corporation", "Power Finance Corp", "PFC"],
    "PGEL": ["PG Electroplast", "PGEL"], "PHOENIXLTD": ["Phoenix Mills", "PHOENIXLTD"],
    "PIIND": ["PI Industries", "PIIND"], "PNBHOUSING": ["PNB Housing", "PNBHOUSING"],
    "PREMIERENE": ["Premier Energies", "PREMIERENE"], "RBLBANK": ["RBL Bank", "RBLBANK"],
    "RECLTD": ["REC Ltd", "REC Limited", "RECLTD", "REC"], "SAGILITY": ["Sagility", "SAGILITY"],
    "SBICARD": [r"SBI\s+Cards?", "SBICARD"], "SHREECEM": ["Shree Cement", "SHREECEM"],
    "SIEMENS": ["Siemens Ltd", "Siemens India", "SIEMENS"], "SOLARINDS": ["Solar Industries", "SOLARINDS"],
    "SONACOMS": ["Sona BLW", "Sona Comstar", "SONACOMS"], "SRF": ["SRF"], "SUPREMEIND": ["Supreme Industries", "SUPREMEIND"],
    "SUZLON": ["Suzlon", "SUZLON"], "TATAELXSI": ["Tata Elxsi", "TATAELXSI"],
    "TIINDIA": ["Tube Investments", "TIINDIA"], "TORNTPHARM": ["Torrent Pharma", "TORNTPHARM"],
    "TVSMOTOR": ["TVS Motor", "TVSMOTOR"], "UJJIVANSFB": ["Ujjivan Small Finance", "Ujjivan", "UJJIVANSFB"],
    "UNIONBANK": ["Union Bank of India", "Union Bank", "UNIONBANK"], "UNITDSPR": ["United Spirits", "UNITDSPR"],
    "UNOMINDA": ["Uno Minda", "UNOMINDA"], "UPL": ["UPL"], "VBL": ["Varun Beverages", "VBL"],
    "VMM": ["Vishal Mega Mart", "VMM"], "YESBANK": ["Yes Bank", "YESBANK"], "ZYDUSLIFE": ["Zydus Lifesciences", "Zydus", "ZYDUSLIFE"],
})
FO_STOCKS["RELIANCE"] = ["Reliance Industries", "RIL", "RELIANCE"]
FO_STOCKS["KOTAKBANK"] = ["Kotak Mahindra Bank", "Kotak Bank", "KOTAKBANK"]
FO_STOCKS["HINDALCO"] = ["Hindalco"]
FO_STOCKS["POLICYBZR"] = ["Policybazaar", "PB Fintech", "POLICYBZR"]

# ──────────────────────────────────────────────────────────────
# RSS FEED SOURCES (Configured Feeds; availability is checked per run)
# ──────────────────────────────────────────────────────────────
RSS_FEEDS: list[tuple[str, str]] = [
    # Top Tier Indian Financial Media
    ("ET Markets",           "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("ET Stocks",            "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Livemint",             "https://www.livemint.com/rss/markets"),
    ("NDTV Profit",          "https://feeds.feedburner.com/ndtvprofit-latest"),
    ("Business Standard",    "https://www.business-standard.com/rss/markets-106.rss"),
    ("Zerodha Pulse",        "https://pulse.zerodha.com/feed.php"),
    ("Hindu Business Line",  "https://www.thehindubusinessline.com/markets/feeder/default.rss"),
    ("StockEdge",            "https://blog.stockedge.com/feed/"),
    # Google News Targeted Financial Feeds
    ("Moneycontrol",         "https://news.google.com/rss/search?q=site:moneycontrol.com/news/business/stocks&hl=en-IN&gl=IN&ceid=IN:en"),
    ("StockEdge Intelligence","https://news.google.com/rss/search?q=site:stockedge.com+OR+%22StockEdge%22+stocks+NSE&hl=en-IN&gl=IN&ceid=IN:en"),
    ("Google News Business", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-IN&gl=IN&ceid=IN:en"),
    ("Google News Stocks",   "https://news.google.com/rss/search?q=Nifty+stocks+OR+NSE+stock+market+India&hl=en-IN&gl=IN&ceid=IN:en"),
    ("Google News Corporate","https://news.google.com/rss/search?q=NSE+stocks+earnings+OR+order+win+OR+brokerage+target+price+OR+dividend&hl=en-IN&gl=IN&ceid=IN:en"),
    # Google News searches for exchange-related reporting (not direct filings)
    ("Corporate News Search", "https://news.google.com/rss/search?q=%22BSE%22+OR+%22Regulation+30%22+OR+%22Corporate+Announcement%22+OR+%22Binding+MoU%22+OR+%22slump+sale%22+stocks&hl=en-IN&gl=IN&ceid=IN:en"),
    ("Exchange News Search","https://news.google.com/rss/search?q=%22NSE%22+OR+%22Exchange+Filing%22+OR+%22Board+Meeting%22+OR+%22Acquisition%22+OR+%22MoU%22+stocks+India&hl=en-IN&gl=IN&ceid=IN:en"),
    ("Deals News Search",   "https://news.google.com/rss/search?q=%22Regulation+30%22+OR+%22Slump+Sale%22+OR+%22Joint+Venture%22+OR+%22Warrant+Allotment%22+India+stocks&hl=en-IN&gl=IN&ceid=IN:en"),
    # Global Macro News
    ("BBC Business",         "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("CNBC World",           "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362"),
]

# ──────────────────────────────────────────────────────────────
# FINANCIAL & TWITTER SENTIMENT KEYWORDS
# ──────────────────────────────────────────────────────────────

# ──────────────────────────────────────────────────────────────
# LIVE TWITTER/SOCIAL SEARCH QUERIES (Scanned Dynamically)
# ──────────────────────────────────────────────────────────────
TWITTER_SEARCH_QUERIES = [
    ("Indian Traders",       "site:x.com OR site:twitter.com indian stock market traders"),
    ("Market Analysts",      "site:x.com OR site:twitter.com india nse bse stock analysis"),
    ("Options Traders",      "site:x.com OR site:twitter.com india options trading f&o"),
    ("Earnings & Results",   "site:x.com OR site:twitter.com india company quarterly results stocks"),
    ("StockEdge Commentary", "site:x.com OR site:twitter.com stockedge stock analysis"),
]

# ──────────────────────────────────────────────────────────────
# PROMOTIONAL SPAM FILTER (NOT FACT CHECKING)
# ──────────────────────────────────────────────────────────────
SPAM_AND_FAKE_PATTERNS = [
    r"\bt\.me\/",
    r"\btelegram\b",
    r"\bwhatsapp\b",
    r"join group",
    r"dm for calls",
    r"jackpot call",
    r"free tips",
    r"sure shot",
    r"100% (accurate|profit|guaranteed|gain)",
    r"guaranteed (return|profit)",
    r"multibagger tip",
    r"secret stock",
    r"inbox me",
    r"paid group",
    r"insider tip",
]


def is_spam_or_fake_signal(text: str) -> bool:
    """Detect and filter clickbait, promotional spam, and pump-and-dump hype."""
    if not text:
        return False
    text_lower = text.lower()
    for pattern in SPAM_AND_FAKE_PATTERNS:
        if re.search(pattern, text_lower):
            return True
    return False

# ──────────────────────────────────────────────────────────────
# SETUP LOGGING
# ──────────────────────────────────────────────────────────────
LOG_DIR = Path("logs")
# Output directories are created only when saving reports.

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    logger.addHandler(handler)


# ──────────────────────────────────────────────────────────────
# NEWS ITEM CLASS
# ──────────────────────────────────────────────────────────────
class NewsItem(NamedTuple):
    """Represents an authentic news/tweet item with real publication date"""
    source: str
    title: str
    url: str
    published: datetime  # Timezone-aware UTC datetime
    sentiment: str       # "bullish", "bearish", "neutral"
    symbol: str          # matched F&O symbol
    score: float         # direction score, 50 neutral; NOT a probability
    publisher: str = ""
    timestamp_kind: str = "published"
    matched_alias: str = ""
    description: str = ""
    event_id: str = ""


# ──────────────────────────────────────────────────────────────
# ROBUST DATE/TIME PARSING (Requires Explicit Timezone)
# ──────────────────────────────────────────────────────────────
def parse_datetime_robust(date_str: str | None) -> datetime | None:
    """Accept only timestamps carrying an explicit offset; never invent a zone."""
    if not isinstance(date_str, str) or not date_str.strip():
        return None
    value = date_str.strip()
    for parser in (parsedate_to_datetime, lambda v: datetime.fromisoformat(v.replace('Z', '+00:00'))):
        try:
            dt = parser(value)
            if dt.tzinfo is not None and dt.utcoffset() is not None:
                return dt.astimezone(timezone.utc)
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def _find_first_child(item: ET.Element, tags: list[str]) -> ET.Element | None:
    """Helper to find first matching XML child tag without evaluating truthiness of Element"""
    for t in tags:
        elem = item.find(t)
        if elem is not None:
            return elem
    return None


# ──────────────────────────────────────────────────────────────
# FETCH RSS FEEDS WITH RETRY LOGIC & ACCURATE DATES
# ──────────────────────────────────────────────────────────────
_BARE_AMP = re.compile(rb'&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)')
_XML_CTRL = re.compile(rb'[\x00-\x08\x0b\x0c\x0e-\x1f]')


_ITEM_BLOCK = re.compile(rb'<(item|entry)\b[^>]*>.*?</\1>', re.S)
_NS_DECL = re.compile(rb'\sxmlns(?::[\w.-]+)?="[^"]*"')


def parse_feed_xml(content: bytes) -> ET.Element:
    """Parse a feed; on a stray '&' or control character repair the bytes once instead of dropping it.

    If the repaired feed still does not parse (e.g. one article with an invalid character, as
    Business Standard served on 15-17 Dec 2026), parse each <item>/<entry> on its own and keep
    the ones that parse, so one broken article no longer drops the whole feed.
    """
    try:
        return ET.fromstring(content)
    except ET.ParseError:
        pass
    repaired = _XML_CTRL.sub(b'', _BARE_AMP.sub(b'&amp;', content))
    try:
        return ET.fromstring(repaired)
    except ET.ParseError as err:
        blocks = [m.group(0) for m in _ITEM_BLOCK.finditer(repaired)]
        if not blocks:
            raise
        head = repaired[:repaired.find(blocks[0])]
        ns = b' '.join(dict.fromkeys(m.group(0).strip() for m in _NS_DECL.finditer(head)))
        root = ET.Element('rss')
        channel = ET.SubElement(root, 'channel')
        for block in blocks:
            try:
                channel.append(ET.fromstring(b'<wrap ' + ns + b'>' + block + b'</wrap>')[0])
            except ET.ParseError:
                continue
        if not len(channel):
            raise err
        logger.warning("Feed XML broken (%s); kept %d of %d items", err, len(channel), len(blocks))
        return root


def fetch_rss_feed(url: str, max_retries: int = 2) -> list[dict]:
    """Read publication dates and actual publishers, with visible feed failures."""
    error = ''
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, headers={'User-Agent': 'NewsResearchScanner/2.0'}, timeout=12)
            resp.raise_for_status()
            root = parse_feed_xml(resp.content)
            entries = root.findall('.//item')
            if not entries:
                entries = root.findall('.//{http://www.w3.org/2005/Atom}entry') or root.findall('.//entry')
            items = []
            no_date_count = 0
            for entry in entries:
                title = _find_first_child(entry, ['title', '{http://www.w3.org/2005/Atom}title'])
                if title is None or not title.text:
                    continue
                link = _find_first_child(entry, ['link', '{http://www.w3.org/2005/Atom}link'])
                desc = _find_first_child(entry, ['description', 'summary', '{http://www.w3.org/2005/Atom}summary'])
                pub = _find_first_child(entry, ['pubDate', 'pubdate', '{http://purl.org/dc/elements/1.1/}date', 'date', 'published', '{http://www.w3.org/2005/Atom}published'])
                updated = _find_first_child(entry, ['updated', '{http://www.w3.org/2005/Atom}updated'])
                source = entry.find('source')
                pub_dt = parse_datetime_robust(pub.text if pub is not None else None)
                if pub_dt is None:
                    no_date_count += 1
                items.append({
                    'title': clean_text(title.text),
                    'link': (link.get('href', '') or link.text or '').strip() if link is not None else '',
                    'description': clean_text(desc.text or '') if desc is not None else '',
                    'published': pub_dt,
                    'updated': parse_datetime_robust(updated.text if updated is not None else None),
                    'timestamp_kind': 'published',
                    'publisher_url': source.get('url', '') if source is not None else '',
                    'publisher_name': clean_text(source.text or '') if source is not None else '',
                })
            dated_count = len(items) - no_date_count
            if len(entries) == 0:
                status = 'EMPTY_FEED'
                is_ok = True
            elif dated_count == 0 and no_date_count > 0:
                status = 'NO_USABLE_DATES'
                is_ok = False
            elif dated_count > 0:
                status = 'OK'
                is_ok = True
            else:
                status = 'HEALTHY_EMPTY'
                is_ok = True

            with FETCH_STATUS_LOCK:
                FETCH_STATUS[url] = {
                    'ok': is_ok,
                    'fetched': len(entries),
                    'dated': dated_count,
                    'rejected_no_date': no_date_count,
                    'status': status
                }
            return items
        except (requests.RequestException, ET.ParseError, ValueError) as exc:
            error = str(exc)
            if attempt + 1 < max_retries:
                time.sleep(0.25)
    with FETCH_STATUS_LOCK:
        FETCH_STATUS[url] = {'ok': False, 'error': error}
    logger.warning('Feed failed: %s: %s', url, error)
    return []


# ──────────────────────────────────────────────────────────────
# EXTRACT SENTIMENT FROM TEXT
# ──────────────────────────────────────────────────────────────
def extract_sentiment(text: str) -> str:
    """Detect bullish and bearish catalysts with clause-level context and denial handling."""
    value = clean_text(text)
    if not value:
        return 'neutral'

    # Direct high-impact Bearish catalysts (SEBI/RBI actions, data breaches, probes, fraud, defaults, downgrades)
    critical_negative = [
        r'\b(?:data\s+breach|data\s+leak|cyber\s*attack|dark\s*web|hacked|compromised\s+data)\b',
        r'\b(?:probe\s+finds|investigation\s+finds|leaked\s+confidential)\b',
        r'\b(?:sebi|ed|cbi|sfio|rbi)\b.*\b(?:probe|raid|raids|searches|notice|action|ban|curbs|fine|penalty|penalized|barred|inquiry|investigation)\b',
        r'\b(?:usfda|fda)\b.*\b(?:warning\s+letter|import\s+alert|form\s+483|483\s+observations?|oai)\b',
        r'\b(?:fraud|scam|forgery|money\s+laundering|tax\s+evasion|bribe|bribery|whistleblower)\b',
        r'\b(?:auditor|cfo|ceo|md)\s+(?:resigns?|resigned|quits?|stepped\s+down|fired|ousted)\b',
        r'\b(?:default|defaults|defaulted|insolvency|nclt|bankruptcy|debt\s+distress)\b',
        r'\b(?:downgrade[ds]?|underperform|underweight|sell\s+rating|target\s+cut|slashes?\s+target)\b',
        r'\b(?:net\s+loss|losses?\s+widen|widened\s+loss|guidance\s+cut|profit\s+warning)\b',
        r'\b(?:plant\s+shutdown|operations?\s+halted|fatal\s+accident|fire\s+incident)\b',
        r'\b(?:falls?|drops?|slumps?|tumbles?|down)\s+(?:[\w%]+\s+){0,3}despite\b',
    ]

    # General directional patterns
    positive = [
        r'\bbullish\b',
        r'\b(?:profit|revenue|sales|pat|net\s+profit|ebitda)\s+(?:rises?|rose|jumps?|surges?|grows?|up|growth|climbs?|beats?)\b',
        r'\b(?:beats?|beat)\s+(?:estimates?|expectations?)\b',
        r'\b(?:secures?|bags?|wins?|won)\s+(?:[\w$₹.]+\s+)*(?:order|contract|deal)\b',
        r'\b(?:upgrade[ds]?|outperform|overweight)\b',
        r'\b(?:target\s+raised|raises?\s+target|buy\s+rating|buy\s+call)\b',
        r'\b(?:maintains?|gives?|reiterates?|initiates?)\s+(?:a\s+)?(?:\'buy\'|"buy"|buy)\b',
        r'\b(?:buy\s+[A-Za-z0-9&.\s]+[;:–-]?\s*target|target\s+of\s+rs|sees\s+\d+%\s+upside)\b',
        r'\b(?:order\s+between|large\s+order|binding\s+mou|joint\s+venture|deal\s+win|stake\s+buy|order\s+win)\b',
        r'\b(?:shares?|stocks?|prices?)\s+(?:\w+\s+)*(?:surges?|soars?|jumps?|rallies|rally|climbs?|gains?|rises?|rose|hits?\s+(?:new|fresh|record|52-week|all-time)\s+high)\b',
        r'\b(?:all-time|52-week|record|multi-year|fresh)\s+highs?\b',
        r'\b(?:margin\s+expansion|strong\s+q[1-4]|robust\s+growth|turnaround)\b',
        r'\b(?:bonus\s+issue|stock\s+split|share\s+buyback)\b',
        r'\b(?:retains?|keeps?|reiterates?|maintains?)\s+(?:a\s+|its\s+)?[\'"‘’“”]?(?:buy|outperform|overweight|accumulate|add)\b',
        r'\b(?:raises?|raised|hikes?|hiked|ups)\s+(?:its\s+|the\s+)?(?:price\s+)?targets?\b',
        r'\btargets?\s+(?:price\s+)?(?:raised|hiked)\b',
        r'\b(?:hits?|scales?|touches?|at)\s+(?:a\s+)?(?:new|fresh|record|all-time|52-week|lifetime)\s+(?:peak|high)s?\b',
        r'\b(?:soars?|surges?|jumps?|zooms?|skyrockets?|rallies|climbs?|spurts?|gains?|rises?|rose|advances?)\s+(?:up\s+)?(?:over\s+|nearly\s+|about\s+|as\s+much\s+as\s+)?\d+(?:\.\d+)?\s*%',
        r'\bupper\s+circuit\b',
    ]
    negative = [
        r'\bbearish\b',
        r'\b(?:profit|revenue|sales|pat|net\s+profit)\s+(?:falls?|fell|drops?|dropped|plunges?|slumps?|declines?|tumbles?|crashes?|down)\b',
        r'\b(?:misses?|missed)\s+(?:estimates?|expectations?)\b',
        r'\b(?:margins?\s+(?:contraction|squeeze|pressure|contracts?|drops?|falls?))\b',
        r'\b(?:shares?|stocks?|prices?)\s+(?:\w+\s+)*(?:plunges?|slumps?|tumbles?|crashes?|tanks?|dives?|cracks?|falls?|drops?|down)\b',
        r'\b(?:probe|penalty|fined|penalized|lawsuit|dispute|curbs|ban)\b',
        r'\b(?:retains?|keeps?|reiterates?|maintains?)\s+(?:a\s+|its\s+)?[\'"‘’“”]?(?:sell|underperform|underweight|reduce)\b',
        r'\b(?:cuts?|slashes?|lowers?|lowered|trims?|trimmed)\s+(?:its\s+|the\s+)?(?:price\s+)?targets?\b',
        r'\btargets?\s+(?:price\s+)?(?:cut|lowered|slashed|trimmed)\b',
        r'\b(?:plunges?|slumps?|tumbles?|crashes?|sinks?|tanks?|dives?|plummets?|slides?|falls?|drops?)\s+(?:over\s+|nearly\s+|about\s+|as\s+much\s+as\s+)?\d+(?:\.\d+)?\s*%',
        r'\b(?:52-week|record|multi-year)\s+lows?\b',
        r'\blower\s+circuit\b',
        r'\b(?:outage|services?\s+(?:down|disrupted))\b',
    ]

    denial_pattern = r'\b(?:denies?|denied|dismisses?|refutes?|cleared\s+of|no\s+evidence\s+of|untrue|false\s+allegation|rules?\s+out|rejects?)\b'
    negated_positive = r'\b(?:not|no|never|unlikely\s+to|without|fails?\s+to|denies?|denied|refutes?|rules?\s+out|rejects?)\s+(?:\w+\s+){0,3}(?:grow|growth|rise|jump|beat|outperform|win|bag|gain|buy|bullish|expand)\b'
    negated_negative = r'\b(?:not|no|never|denies?|cleared\s+of|refutes?|no\s+evidence\s+of|rules?\s+out)\s+(?:\w+\s+){0,3}(?:fall|drop|miss|plunge|breach|fraud|default|probe|penalty|guilty|scam|warning)\b'

    def score_clause(c: str) -> str:
        cl = c.lower().strip()
        is_denial = bool(re.search(denial_pattern, cl))
        has_crit = any(re.search(p, cl) for p in critical_negative)
        neg_pos = bool(re.search(negated_positive, cl))
        neg_neg = bool(re.search(negated_negative, cl))

        pos = any(re.search(p, cl) for p in positive) and not neg_pos
        neg = (has_crit or any(re.search(p, cl) for p in negative)) and not neg_neg

        if has_crit and not neg_neg:
            return 'bearish'
        if neg and not pos:
            return 'bearish'
        if pos and not neg:
            return 'bullish'
        if is_denial:
            return 'disputed'
        return 'neutral'

    # "Shares slid even though profit rose": the share price move is the news, not the part after "even though".
    contrast = re.split(r'\b(?:even\s+though|even\s+as|despite|in\s+spite\s+of|although)\b', value, maxsplit=1, flags=re.I)
    if len(contrast) == 2 and re.search(r'\b(?:shares?|stock)\b', contrast[0], re.I):
        slid = r'\b(?:shares?|stock)\s+(?:price\s+)?(?:\w+\s+){0,2}(?:slid|slides?|slips?|slipped|fell|dropped|sank|sinks?|tumbled|plunged|slumped|crashed)\b'
        lead = 'bearish' if re.search(slid, contrast[0], re.I) else score_clause(contrast[0])
        if lead in ('bullish', 'bearish') and not re.search(r'[;,|]|\b(?:and|but|while|whereas)\b', contrast[0], re.I):
            return lead

    # Split on contrastive conjunctions, clause-joining 'and', or punctuation to isolate independent claims
    clauses = [c.strip() for c in re.split(r'\b(?:and|but|however|although|whereas|while)\b|[;,]', value, flags=re.I) if c.strip()]
    votes = [score_clause(c) for c in clauses]
    bull_count = votes.count('bullish')
    bear_count = votes.count('bearish')
    disputed_count = votes.count('disputed')

    # If contrasting signals exist (e.g. profit rises but guidance cut), flag as neutral/conflicting
    if bull_count > 0 and bear_count > 0:
        return 'neutral'
    if bear_count > 0:
        return 'bearish'
    if bull_count > 0:
        return 'bullish'
    if disputed_count > 0:
        return 'neutral'  # Denials alone are treated as neutral/disputed, not bearish crimes
    return 'neutral'


# ──────────────────────────────────────────────────────────────
# MATCH NEWS TO F&O STOCKS (With Smart Word Boundary Logic)
# ──────────────────────────────────────────────────────────────
def match_symbol(title: str, description: str = '') -> str | None:
    symbols = match_symbols(title, description)
    return symbols[0] if len(symbols) == 1 else None


# ──────────────────────────────────────────────────────────────
# CALCULATE NEWS SCORE WITH REAL AGE DECAY
# ──────────────────────────────────────────────────────────────
def calculate_news_score(sentiment: str, age_hours: float) -> float:
    """Direction only. Recency is applied as an aggregation weight, not a bonus."""
    return {'bullish': 75.0, 'bearish': 25.0}.get(sentiment, 50.0)


# ──────────────────────────────────────────────────────────────
# SCAN NEWS FROM RSS FEEDS (Concurrent Fetching)
# ──────────────────────────────────────────────────────────────
def scan_rss_feeds(hours: int = 24, today_only: bool = False) -> dict:
    return scan_sources(RSS_FEEDS, hours, today_only)


# ──────────────────────────────────────────────────────────────
# SCAN TWITTER/SOCIAL SENTIMENT (Search-Indexed Mentions)
# ──────────────────────────────────────────────────────────────
def scan_twitter_sentiment(hours: int = 24, today_only: bool = False) -> dict:
    """Search-indexed social mentions, not a live X API or verified tweet feed."""
    sources = [(f'Social search/{label}', 'https://news.google.com/rss/search?q=' + urllib.parse.quote(query) + '&hl=en-IN&gl=IN&ceid=IN:en') for label, query in TWITTER_SEARCH_QUERIES]
    return scan_sources(sources, hours, today_only)


# ──────────────────────────────────────────────────────────────
# AGGREGATE RESULTS
# ──────────────────────────────────────────────────────────────
# A neutral list headline ("Stocks to watch: A, B, C", "Sensex live: A, B top losers") says little about
# any one stock, so it must not outvote real company news (Dr Reddy's USFDA setback, 21-Dec-2026).
LIST_HEADLINE_WEIGHT = 0.25
LIST_HEADLINE = re.compile(r'\b(?:stocks?\s+(?:to\s+(?:watch|buy)|in\s+(?:news|focus)|picks?)|stock\s+market\s+(?:today|live)|'
                           r'sensex\s+today|top\s+(?:losers|gainers))\b', re.I)


def article_weights(symbol: str, articles: list[NewsItem], now: datetime) -> list[float]:
    """Half the weight every 12 hours. Neutral list headlines count a quarter, but only when at least two
    headlines about this company alone agree on a direction; one headline cannot make a call this way."""
    own = [a.sentiment for a in articles if a.sentiment in ('bullish', 'bearish') and match_symbols(a.title) == [symbol]]
    agree = len(own) >= 2 and len(set(own)) == 1
    weights = []
    for a in articles:
        weight = 2 ** (-max(0, (now - a.published).total_seconds() / 3600) / 12)
        if agree and a.sentiment == 'neutral' and (LIST_HEADLINE.search(a.title) or len(match_symbols(a.title)) > 1):
            weight *= LIST_HEADLINE_WEIGHT
        weights.append(weight)
    return weights


def headlines_seen_on_earlier_days(output_dir: Path, now: datetime | None = None, days: int = 4) -> set[tuple[str, str]]:
    """(symbol, headline key) pairs already reported by a scan on an earlier IST date."""
    today = (now or datetime.now(timezone.utc)).astimezone(IST).date()
    seen: set[tuple[str, str]] = set()
    for f in output_dir.glob('news_scan_twitter_*.json'):
        m = re.match(r'news_scan_twitter_(\d{8})_', f.name)
        try:
            day = datetime.strptime(m.group(1), '%Y%m%d').date() if m else None
            if day is None or not today - timedelta(days=days) <= day < today:
                continue
            data = json.loads(f.read_text(encoding='utf-8')).get('data', {})
            for symbol, entry in data.items():
                seen.update((symbol, headline_key(a['title'])) for a in entry.get('articles', []))
                seen.update((symbol, k) for k in entry.get('repeated_headline_keys', []))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # an unreadable old log must never stop today's scan
    return seen


def aggregate_results(rss_results: dict, twitter_results: dict, seen_before: set[tuple[str, str]] | None = None) -> dict:
    grouped = defaultdict(list)
    for source in (rss_results, twitter_results):
        for symbol, items in source.items():
            grouped[symbol].extend(items)
    result = {}
    now = datetime.now(timezone.utc)
    for symbol, articles in grouped.items():
        seen_keys = set()
        seen_urls = set()
        unique = []
        for article in articles:
            # Normalize URL to strip tracking tokens (utm_, ref, src)
            raw_url = article.url or ''
            clean_url = re.sub(r'([?&])(?:utm_[^&]+|ref=[^&]+|src=[^&]+)', '', raw_url).rstrip('?&')
            key = headline_key(article.title)

            # Duplicate coverage has one vote, regardless of feed or publisher
            if key not in seen_keys and (not clean_url or clean_url not in seen_urls):
                seen_keys.add(key)
                if clean_url:
                    seen_urls.add(clean_url)
                unique.append(article)
        if not unique:
            continue
        # A headline already reported on an earlier day is old news: no second bullish/bearish vote.
        repeated = [headline_key(a.title) for a in unique if (symbol, headline_key(a.title)) in (seen_before or set())]
        unique = [a._replace(sentiment='neutral', score=50.0) if headline_key(a.title) in repeated else a for a in unique]
        weights = [w * (LIST_HEADLINE_WEIGHT if headline_key(a.title) in repeated else 1.0)
                   for a, w in zip(unique, article_weights(symbol, unique, now))]
        total = sum(weights)
        bull = sum(w for a,w in zip(unique,weights) if a.sentiment == 'bullish')/total
        bear = sum(w for a,w in zip(unique,weights) if a.sentiment == 'bearish')/total
        score = round(sum(a.score*w for a,w in zip(unique,weights))/total, 1)
        conflict = bull >= 0.2 and bear >= 0.2
        direction = 'NEUTRAL' if conflict else 'BULLISH' if score >= 60 else 'BEARISH' if score <= 40 else 'NEUTRAL'
        result[symbol] = {'news': unique, 'avg_score': score, 'count': len(unique),
                          'sentiment': direction, 'is_conflicting': conflict,
                          'bullish_weight': round(bull,4), 'bearish_weight': round(bear,4),
                          'repeated_headline_keys': repeated}
    return result


# ──────────────────────────────────────────────────────────────
# SENTIMENT DRIVER ANALYSIS & ACTION MAPPING
# ──────────────────────────────────────────────────────────────
def analyze_sentiment_and_reason(symbol: str, data: dict) -> dict:
    items = data.get('news', [])
    direction = data.get('sentiment', 'NEUTRAL')
    conflicting = data.get('is_conflicting', False)
    # Prefer a recent headline supporting the reported direction.
    relevant = [a for a in items if a.sentiment.upper() == direction]
    top = max(relevant or items, key=lambda a:a.published) if items else None
    latest = max(items, key=lambda a:a.published) if items else None
    known = {'economictimes.indiatimes.com','livemint.com','ndtvprofit.com',
             'business-standard.com','thehindubusinessline.com','moneycontrol.com',
             'cnbctv18.com','bbc.co.uk','bbc.com','cnbc.com'}
    publishers = sorted(set(a.publisher for a in items if a.publisher))
    supporting_publishers = sorted(set(a.publisher for a in (relevant or items) if a.publisher))
    top_publisher_trusted = (top.publisher in known) if top and top.publisher else False
    has_trusted = top_publisher_trusted or (any(p in known for p in supporting_publishers) if direction != 'NEUTRAL' else any(p in known for p in publishers))
    # Independent verification is not possible from search headlines alone.
    badge = 'CONFLICTING' if conflicting else 'MEDIUM' if has_trusted else 'LOW'
    confidence = 'CONFLICTING (Mixed coverage)' if conflicting else 'MEDIUM (Known publisher; event unverified)' if has_trusted else 'LOW (Unverified publisher / social / aggregator)'
    category, reason = catalyst_for(top)
    pub = top.published if top else None
    age = max(0,int((datetime.now(timezone.utc)-pub).total_seconds()/60)) if pub else None
    age_text = f'{age}m ago' if age is not None and age < 60 else f'{age//60}h {age%60}m ago' if age is not None else ''
    date_text = pub.astimezone(IST).strftime('%d-%b-%Y %I:%M %p IST') if pub else 'Unknown'
    return {'symbol':symbol, 'sentiment':direction, 'action_target':'REVIEW MIXED NEWS' if conflicting else 'RESEARCH / WATCH',
            'action_type':'WATCH', 'confidence_tier':confidence, 'confidence_badge':badge, 'credibility_badge':badge,
            'catalyst_category':category, 'short_explanation':reason,
            'top_headline':top.title if top else '', 'top_headline_url':top.url if top else '',
            'top_headline_published_at':pub.isoformat() if pub else None,
            'supporting_publisher': top.publisher if top else '',
            'supporting_publisher_trusted': top_publisher_trusted,
            'latest_coverage_at':latest.published.isoformat() if latest else None,
            'primary_sources':', '.join(publishers) or 'Unknown', 'unique_sources':len(publishers),
            'mentions':len(items), 'has_tier1':has_trusted, 'is_conflicting':conflicting,
            'news_received_time':date_text, 'news_time_ago':age_text}


# ──────────────────────────────────────────────────────────────
# AUTOMATED EXCEL REPORT GENERATION (Atomic Latest Report Update)
# ──────────────────────────────────────────────────────────────
def generate_sentiment_excel(results: dict, hours: int, output_dir: Path = Path('reports')) -> str | None:
    if openpyxl is None:
        logger.warning('Excel skipped: install openpyxl; JSON report remains available.')
        return None
    output_dir.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'News research'
    ws.append(['Symbol','Direction score (not probability)','Sentiment','Confidence','Research action','Catalyst','Explanation','Headline','Headline published IST','Latest coverage UTC','Publisher domains','Articles','URL'])
    for symbol,data in sorted(results.items(), key=lambda kv:abs(kv[1]['avg_score']-50), reverse=True):
        a=analyze_sentiment_and_reason(symbol,data)
        values=[symbol,data['avg_score'],a['sentiment'],a['confidence_tier'],a['action_target'],a['catalyst_category'],a['short_explanation'],a['top_headline'],a['news_received_time'],a['latest_coverage_at'],a['primary_sources'],data['count'],a['top_headline_url']]
        # Treat external text as text, never as an Excel formula.
        ws.append(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in values])
    ws.freeze_panes='A2'
    ws.auto_filter.ref=ws.dimensions
    for cell in ws[1]:
        cell.font=Font(bold=True,color='FFFFFF')
        cell.fill=PatternFill('solid',fgColor='16324F')
    for idx,width in enumerate([18,23,16,45,24,24,65,75,32,32,40,12,60],1):
        ws.column_dimensions[get_column_letter(idx)].width=width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment=Alignment(vertical='top',wrap_text=True)
    target=output_dir/'latest_news_sentiment.xlsx'
    temp=output_dir/'latest_news_sentiment.tmp.xlsx'
    try:
        wb.save(temp)
        temp.replace(target)
        return str(target)
    except OSError as exc:
        logger.error('Excel report could not be saved: %s',exc)
        return None


# ──────────────────────────────────────────────────────────────
# SAVE EXECUTION LOG
# ──────────────────────────────────────────────────────────────
LOG_RETENTION_DAYS = 30


def prune_old_logs(output_dir: Path, days: int = LOG_RETENTION_DAYS) -> int:
    """Delete this scanner's own timestamped JSON logs older than `days` (consumers read only the newest)."""
    cutoff = time.time() - days * 86400
    removed = 0
    for f in output_dir.glob('news_scan_twitter_*.json'):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def save_execution_log(results: dict, hours: int, output_dir: Path = Path('logs'), today_only: bool = False, feed_success: int = 1) -> str:
    output_dir.mkdir(parents=True,exist_ok=True)
    enriched={}
    now=datetime.now(timezone.utc)
    for symbol,data in results.items():
        analysis=analyze_sentiment_and_reason(symbol,data)
        direction = data.get('sentiment', 'NEUTRAL')
        # Measure freshness on directional evidence specifically
        relevant = [a for a in data.get('news', []) if a.sentiment.upper() == direction] if direction != 'NEUTRAL' else data.get('news', [])
        directional_art = max(relevant, key=lambda a: a.published) if relevant else (max(data['news'], key=lambda a: a.published) if data.get('news') else None)
        dir_age_hours = round(max(0, (now - directional_art.published).total_seconds() / 3600), 1) if directional_art else 999.0

        enriched[symbol]={**analysis,'avg_score':data['avg_score'],'article_count':data['count'],
            'repeated_headline_keys': data.get('repeated_headline_keys', []),
            'directional_headline': directional_art.title if directional_art else '',
            'directional_headline_published_at': directional_art.published.isoformat() if directional_art else None,
            'directional_age_hours': dir_age_hours,
            'news_age_hours': dir_age_hours,
            'is_fresh': dir_age_hours <= 24.0,
            'articles':[{**a._asdict(),'published':a.published.isoformat()} for a in data['news']]}
    record={'schema_version':2,'timestamp':now.isoformat(),'script':'news_scanner_with_twitter',
        'hours_scanned':hours,'today_only_ist':today_only,'symbols_found':len(results),
        'scan_status':'SUCCESS' if feed_success > 0 else 'NETWORK_FAILED',
        'expires_at':(now + timedelta(hours=hours)).isoformat(),
        'score_definition':'0-100 direction index, 50 neutral; recency-weighted, not a probability or trade recommendation',
        'verification':'Headline heuristics only; publisher identity is not independent event verification',
        'feed_status':dict(FETCH_STATUS),'data':enriched}
    prune_old_logs(output_dir)
    target=output_dir/f"news_scan_twitter_{now.astimezone(IST).strftime('%Y%m%d_%H%M%S_%f')}.json"
    payload=json.dumps(record,indent=2,ensure_ascii=False)
    target.write_text(payload,encoding='utf-8')

    # Keep JSON and Excel consistent: update latest if feeds succeeded (even if 0 matches found)
    if feed_success > 0:
        latest=output_dir/'latest_news_sentiment.json'
        temp=output_dir/'latest_news_sentiment.tmp.json'
        temp.write_text(payload,encoding='utf-8')
        temp.replace(latest)
    else:
        logger.warning('Total feed failure (%d feeds ok). Preserving existing latest_news_sentiment.json to prevent downstream crash.', feed_success)
    return str(target)


# ──────────────────────────────────────────────────────────────
# MAIN EXECUTION
# ──────────────────────────────────────────────────────────────
def main():
    parser=argparse.ArgumentParser(description='Auditable news research scanner; scores are not trading probabilities.')
    parser.add_argument('--hours',type=int,default=24)
    parser.add_argument('--today-only',action='store_true',help='Only publications since midnight IST, within --hours.')
    parser.add_argument('--min-score',type=float,default=0,help='Minimum directional strength: 2*abs(score-50). Applies symmetrically to both directions, terminal only.')
    parser.add_argument('--output-dir',type=Path,default=Path('logs'))
    parser.add_argument('--skip-social',action='store_true')
    parser.add_argument('--no-excel',action='store_true')
    args=parser.parse_args()
    if args.hours <= 0 or not 0 <= args.min_score <= 100:
        parser.error('--hours must be positive and --min-score must be between 0 and 100')
    FETCH_STATUS.clear()
    rss=scan_rss_feeds(args.hours,args.today_only)
    social={} if args.skip_social else scan_twitter_sentiment(args.hours,args.today_only)
    combined=aggregate_results(rss,social,headlines_seen_on_earlier_days(args.output_dir))
    success=sum(bool(status.get('ok')) for status in FETCH_STATUS.values())
    log=save_execution_log(combined,args.hours,args.output_dir,args.today_only,success)
    excel=None if args.no_excel or not success else generate_sentiment_excel(combined,args.hours,args.output_dir)
    for symbol,data in sorted(combined.items(),key=lambda kv:abs(kv[1]['avg_score']-50),reverse=True):
        if 2*abs(data['avg_score']-50) < args.min_score:
            continue
        a=analyze_sentiment_and_reason(symbol,data)
        print(f"{symbol:<14} {data['avg_score']:5.1f}  {a['sentiment']:<10} {a['confidence_tier']}")
        print(f"  {a['top_headline']} | {a['news_received_time']}")
    print(f'Found {len(combined)} stocks. Feeds successful: {success}/{len(FETCH_STATUS)}. JSON: {log}')
    if excel:
        print(f'Excel: {excel}')
    if not success:
        logger.error('No feeds succeeded. This run cannot establish absence of news.')
        return 2
    return 0


def clean_text(value: str) -> str:
    return re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]*>', ' ', value or ''))).strip()

@lru_cache(maxsize=4096)  # each headline is matched several times per scan
def entity_mentions(text: str) -> list[tuple[int, int, str, str]]:
    """Prefer specific company names; never match ambiguous words case-insensitively."""
    text = clean_text(text)
    masked = text
    # These names must not be attributed to a listed company (L&T Finance, SBI Card and Jio Financial
    # are now their own F&O stocks and win by the longest match).
    for pattern in NOT_A_LISTED_STOCK:
        masked = re.sub(pattern, lambda m: ' ' * len(m.group()), masked, flags=re.I)
    masked = mask_broker_attribution(masked)

    # Strip trailing research analyst / broker attribution so the broker isn't mistaken for the stock being covered
    broker_attr = r'[:;–-]\s*(?:Motilal\s+Oswal|MOSL|ICICI\s+(?:Securities|Direct)|Kotak\s+(?:Securities|Equities|Institutional)|HDFC\s+Sec(?:urities)?|Axis\s+(?:Securities|Direct)|Sharekhan|Nuvama|Prabhudas\s+Lilladher|Choice\s+Broking)\b.*$'
    masked = re.sub(broker_attr, '', masked, flags=re.I)
    hits = []
    for symbol, aliases in FO_STOCKS.items():
        for alias in aliases:
            is_regex = any(c in alias for c in ('(', ')', '|', '+', '*', '[', ']')) or r'\s' in alias
            if is_regex:
                try:
                    pat = re.compile(alias, re.I)
                    for match in pat.finditer(masked):
                        hits.append((match.start(), match.end(), symbol, match.group()))
                except re.error:
                    pass
            else:
                literal = alias[2:-2] if alias.startswith(r'\b') and alias.endswith(r'\b') else alias
                # Short all-caps aliases, and dynamically ambiguous company tickers,
                # require original uppercase text. Full names are case-insensitive.
                ticker = literal.upper() == literal or literal.upper() in {'PERSISTENT', 'PRESTIGE'}
                for match in re.finditer(r'(?<!\w)' + re.escape(literal) + r'(?!\w)', masked, 0 if ticker else re.I):
                    hits.append((match.start(), match.end(), symbol, literal))
    selected = []
    for hit in sorted(hits, key=lambda h: (-(h[1]-h[0]), h[0], h[2])):
        if not any(hit[0] < h[1] and h[0] < hit[1] for h in selected):
            selected.append(hit)
    return sorted(selected)

NOT_A_LISTED_STOCK = (
    r'\bKotak\s+(?:MF|Mutual\s+Fund)\b', r'\bSBI\s+(?:Mutual\s+Fund|MF|Funds)\b',
    r'\bSBI\s+(?:Securities|Caps?|Capital(?:\s+Markets)?|Research|General(?:\s+Insurance)?)\b',
    r'\bLT\s+Foods?\b', r'\bL&T\s+Tech(?:nology)?(?:\s+Services)?\b',
    r'\b(?:Reserve|Central|Exim|Export-Import)\s+Bank\s+of\s+India\b', r'\bWaaree\s+Renewables?\b',
    r'\bMCX\s+(?:crude|gold|silver|natural\s+gas|copper|zinc|aluminium|aluminum|nickel|lead|bullion|futures?|'
    r'commodit\w*|cotton|mentha|Bulldex|iCOMDEX|holidays?|timings?|trading\s+hours|market\s+hours)\b', r'\b(?:on|at)\s+(?:the\s+)?MCX\b',
    r'\bLIC\s+(?:MF|Mutual\s+Fund)\b', r'\bHDFC\s+(?:MF|Mutual\s+Fund)\b',
    # 28-Dec-2026: the demerged Vedanta companies trade separately; VEDL is only the parent
    r'\bVedanta\s+(?:Alumini?um|Oil|Power|Iron|Steel|Group)\b', r'\bSouth\s+Indian\s+Bank\b',
)

# Brokers that are also listed F&O stocks: when the headline quotes them as the source of a view,
# the news is about the stock they cover, not about the broker.
BROKERS_THAT_ARE_STOCKS = r'\b(?:Motilal\s+Oswal|MOSL|Anand\s+Rathi|Angel\s+One)\b'
BROKER_OWN_NEWS = (r'\s*(?:Financial\s+Services\s*|Wealth\s*|Share\s*&\s*Stock\s+Brokers\s*)?'
                   r'(?:shares?|stock|Q[1-4]|results?|share\s+price|net\s+profit|profit|revenue|AMC|IPO|board|'
                   r'dividend|stake|acquires?|block\s+deal)\b')
ATTRIBUTION_WORDS = (r"\b(?:says?|said|recommends?|suggests?|picks?|radar|favou?rs?|targets?|retains?|maintains?|"
                     r"upgrades?|downgrades?|initiates?|sees|expects?|bets?|bullish|bearish|buy|sell|accumulate|"
                     r"technical|according\s+to|analysts?|brokerage|stocks\s+to\s+(?:buy|watch)|top\s+\d+|'s\s+view)\b")


def mask_broker_attribution(text: str) -> str:
    if not re.search(ATTRIBUTION_WORDS, text, re.I):
        return text
    def blank(m: re.Match) -> str:
        if re.match(BROKER_OWN_NEWS, text[m.end():], re.I):
            return m.group()
        return ' ' * len(m.group())
    return re.sub(BROKERS_THAT_ARE_STOCKS, blank, text, flags=re.I)


def match_symbols(title: str, description: str = '') -> list[str]:
    """Require headline evidence; descriptions cannot assign unrelated headlines."""
    return list(dict.fromkeys(hit[2] for hit in entity_mentions(title)))

def symbol_sentiment(title: str, symbol: str) -> str:
    symbols = match_symbols(title)
    if symbols == [symbol]:
        return extract_sentiment(title)
    # Only attribute a directional clause if it names exactly this company ("Kotak downgrades TVS Motor,
    # retains 'Sell' on Hero MotoCorp" -> one clause each).
    clauses = re.split(r'[;,|]|\bwhile\b|\bwhereas\b|\bbut\b', title, flags=re.I)
    votes = [extract_sentiment(c) for c in clauses if match_symbols(c) == [symbol]]
    directional = set(v for v in votes if v != 'neutral')
    return next(iter(directional)) if len(directional) == 1 else 'neutral'

def publisher_identity(item: dict, feed_url: str) -> str:
    source_url = item.get('publisher_url', '')
    # Aggregator results without publisher metadata remain unknown.
    target = source_url or (feed_url if 'news.google.com' not in feed_url else '')
    host = (urllib.parse.urlparse(target).hostname or '').lower().removeprefix('www.')
    groups = {
        'economictimes.indiatimes.com': 'economictimes.indiatimes.com',
        'm.economictimes.com': 'economictimes.indiatimes.com',
        'thehindubusinessline.com': 'thehindubusinessline.com',
    }
    return groups.get(host, host)

KNOWN_PUBLISHER_SUFFIXES = re.compile(
    r'\s+[-–—|]\s+(?:'
    r'moneycontrol(?:\.com)?|livemint(?:\.com)?|et\s+now|(?:the\s+)?economic\s+times|'
    r'ndtv\s+profit|reuters|business\s+standard|cnbc[- ]tv18|cnbc|'
    r'bloomberg|zee\s+business|financial\s+express|(?:the\s+)?hindu(?:\s+business\s+line)?|'
    r'business\s+today|news18|ndtv|x|twitter|yahoo\s+finance|'
    r'equitymaster|business\s+upturn|scanx(?:\.trade)?|solarquarter|bq\s+prime|news9live'
    r')\s*$', re.I
)

def headline_key(title: str) -> str:
    cleaned = clean_text(title)
    cleaned = KNOWN_PUBLISHER_SUFFIXES.sub('', cleaned)
    return re.sub(r'[^\w]+', '', cleaned.lower())

def scan_sources(sources: list[tuple[str, str]], hours: int, today_only: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    if today_only:
        cutoff = max(cutoff, now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc))
    def process(source):
        label, url = source
        found = []
        for item in fetch_rss_feed(url):
            pub = item.get('published')
            if pub is None or not cutoff <= pub <= now:
                continue
            title = item['title']
            if is_spam_or_fake_signal(title + ' ' + item.get('description', '')):
                continue
            for symbol in match_symbols(title):
                sent = symbol_sentiment(title, symbol)
                found.append(NewsItem(label, title, item['link'], pub, sent, symbol,
                    calculate_news_score(sent, (now-pub).total_seconds()/3600),
                    publisher_identity(item, url), 'published',
                    ', '.join(h[3] for h in entity_mentions(title) if h[2] == symbol),
                    item.get('description', ''), headline_key(title)))
        return found
    result = defaultdict(list)
    if not sources:
        return result
    with ThreadPoolExecutor(max_workers=min(12, len(sources))) as executor:
        for batch in executor.map(process, sources):
            for article in batch:
                result[article.symbol].append(article)
    return result

def catalyst_for(article: NewsItem | None) -> tuple[str, str]:
    if article is None:
        return 'Unclassified', 'No headline available.'
    title = article.title
    if len(match_symbols(title)) > 1:
        return 'Multiple companies', 'Headline mentions several companies; review the original article for attribution.'
    rules = [
        (r'\b(?:denies?|denied|dismisses?|refutes?|cleared\s+of|no\s+evidence\s+of|rules?\s+out)\b', 'Disputed / Denial', 'Headline reports company denial, rebuttal or dismissal; treat underlying event as disputed.'),
        (r'\bdividend\b', 'Dividend', 'Headline reports dividend-related news; check the amount, dates and filing.'),
        (r'\b(?:joint venture|JV)\b', 'Joint venture', 'Headline reports joint-venture-related news.'),
        (r'\b(?:secures?|bags?|wins?|won)\s+(?:[\w$₹.]+\s+)*(?:order|contract|deal)\b', 'Order / contract', 'Headline reports an order or contract win.'),
        (r'\b(?:results?|earnings|profit|revenue|Q[1-4]|pat)\b', 'Earnings / results', 'Headline discusses earnings; expectations and margins require separate verification.'),
        (r'\b(?:data\s+breach|data\s+leak|cyber\s*attack|dark\s*web|hacked)\b', 'Cybersecurity / Breach', 'Headline reports cybersecurity incident, data breach or dark web customer data exposure.'),
        (r'\b(?:probe|raid|searches|sebi|ed|cbi|rbi|penalty|fine|investigation|notice|curbs|ban|lawsuit)\b', 'Legal / regulatory', 'Headline reports regulatory action, probe or penalty.'),
        (r'\b(?:auditor|cfo|ceo|md)\s+(?:resigns?|resigned|quits?|fired|ousted)\b', 'Governance / Resignation', 'Headline reports key executive or auditor resignation.'),
        (r'\b(?:default|defaults|insolvency|nclt|bankruptcy|debt\s+distress)\b', 'Debt / Solvency', 'Headline reports debt distress, default or insolvency concerns.'),
        (r'\b(?:upgrade|downgrade|rating|target price|target cut|target raised|buy rating|buy call|target of rs|maintains buy)\b', 'Broker commentary', 'Headline reports broker commentary.'),
        (r'\b(?:rally|shares rise|shares fall|plunges|tumbles|slumps|surges|soars|zooms|jumps|hits? new (?:high|peak)|52-week (?:high|low)|record (?:high|low)|upper circuit|lower circuit)\b', 'Price commentary', 'Headline describes price movement; no technical breakout is verified.'),
    ]
    for pattern, category, explanation in rules:
        if re.search(pattern, title, re.I):
            return category, explanation
    return 'General news', 'No specific directional catalyst established by the headline.'

if __name__ == "__main__":
    raise SystemExit(main())
