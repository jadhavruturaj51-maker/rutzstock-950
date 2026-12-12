# NSE F&O (Futures & Options) stocks universe — curated liquid list.
# NSE's official F&O list is ~190 stocks; this covers the bulk of it
# (official list could not be downloaded from NSE — site blocked this VM).
# Yahoo Finance ticker differs from the NSE symbol for these (renames/demergers).
# Verified 2026-11-30 via yfinance: each maps to a working Yahoo symbol.
# PEL (Piramal Enterprises) has NO working Yahoo symbol (PEL.NS, PIRAMAL.NS,
# 500302.BO all 404) — removed from the list on 2026-11-30; re-add if Yahoo fixes it.
YAHOO_MAP = {
    "LIC": "LICI",
    "NALCO": "NATIONALUM",
    "ZOMATO": "ETERNAL",
    "REC": "RECLTD",
    "GMRINFRA": "GMRAIRPORT",
    "CEAT": "CEATLTD",
    "TATAMOTORS": "TMPV",
    "LTIM": "LTM",
}

def yahoo_ticker(tk):
    """Yahoo Finance symbol (without .NS) for an NSE ticker in TICKERS."""
    return YAHOO_MAP.get(tk, tk)

# Yahoo Finance tickers (.NS suffix) — use yahoo_ticker() to build the symbol.
TICKERS = [
    # Large cap / Nifty 50
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "HINDUNILVR", "ITC",
    "SBIN", "BHARTIARTL", "KOTAKBANK", "LT", "AXISBANK", "MARUTI", "BAJFINANCE",
    "ASIANPAINT", "HCLTECH", "WIPRO", "SUNPHARMA", "TATAMOTORS", "TATASTEEL",
    "TITAN", "ULTRACEMCO", "POWERGRID", "NTPC", "ONGC", "COALINDIA", "BPCL",
    "EICHERMOT", "BAJAJFINSV", "BAJAJ-AUTO", "M&M", "NESTLEIND", "DRREDDY",
    "CIPLA", "DIVISLAB", "GRASIM", "ADANIENT", "ADANIPORTS", "INDUSINDBK",
    "HEROMOTOCO", "TECHM", "HINDALCO", "JSWSTEEL", "APOLLOHOSP", "LTIM",
    "SHRIRAMFIN", "TRENT",
    # Banks / financials
    "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "IDFCFIRSTB", "FEDERALBNK",
    "BANDHANBNK", "AUBANK", "RBLBANK", "YESBANK", "LIC", "M&MFIN", "CHOLAFIN",
    "MANAPPURAM", "MUTHOOTFIN", "LTF", "SBICARD", "BSE", "CDSL", "MCX",
    "ANGELONE", "KFINTECH", "CAMS", "HDFCAMC", "ABFRL",
    # PSU / energy / infra
    "HAL", "BEL", "BDL", "BHEL", "IRCTC", "IRFC", "RVNL", "HUDCO", "NBCC",
    "NHPC", "SJVN", "PFC", "REC", "IREDA", "OIL", "GAIL", "IOC", "HINDPETRO",
    "CONCOR", "SAIL", "NMDC", "JINDALSTEL", "NALCO", "HINDZINC", "VEDL",
    "GMRINFRA", "IRB", "TATAPOWER", "ADANIENSOL", "ADANIGREEN", "ADANIPOWER",
    "JSWENERGY", "TORNTPOWER", "CESC",
    # Auto / ancillary
    "TVSMOTOR", "ESCORTS", "BHARATFORG", "MOTHERSON", "ASHOKLEY", "BALKRISIND",
    "MRF", "APOLLOTYRE", "CEAT", "EXIDEIND", "BOSCHLTD",
    # Pharma / healthcare
    "ZYDUSLIFE", "LUPIN", "AUROPHARMA", "ALKEM", "BIOCON", "GLENMARK",
    "MANKIND", "SYNGENE", "LAURUSLABS", "IPCALAB", "TORNTPHARM", "FORTIS",
    "MAXHEALTH", "MEDANTA", "METROPOLIS",
    # FMCG / consumer
    "COLPAL", "DABUR", "MARICO", "GODREJCP", "BRITANNIA", "TATACONSUM",
    "JUBLFOOD", "ZOMATO", "PAYTM", "POLICYBZR", "NYKAA", "DELHIVERY",
    "BATAINDIA", "PAGEIND", "DMART", "VBL", "UBL",
    # IT / tech
    "MPHASIS", "PERSISTENT", "COFORGE", "LTTS", "KPITTECH", "TATAELXSI",
    "OFSS", "NAUKRI",
    # Industrials / chemicals / materials
    "CUMMINSIND", "ABB", "SIEMENS", "HAVELLS", "VOLTAS", "BLUESTARCO",
    "DIXON", "AMBER", "KAYNES", "CGPOWER", "PIIND", "SRF", "ATUL", "AARTIIND",
    "NAVINFLUOR", "COROMANDEL", "CHAMBLFERT", "GNFC", "DEEPAKNTR", "POLYCAB",
    "KEI", "SUPREMEIND", "ASTRAL", "APLAPOLLO", "JINDALSTEL",
    # Others
    "ZEEL", "IDEA", "INDIGO", "GODREJPROP", "OBEROIRLTY", "DLF", "LODHA",
    "PHOENIXLTD", "PRESTIGE", "INDHOTEL", "LICHSGFIN", "NATIONALUM",
    "TATAELXSI", "MAZDOCK", "COCHINSHIP", "GRSE", "HINDCOPPER",
]
TICKERS = sorted(set(TICKERS))
