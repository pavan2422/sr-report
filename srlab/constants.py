"""Domain constants (moved verbatim from the original app.py)."""

TIER_1_BANKS = frozenset([
    "AXIS BANK", "HDFC BANK", "ICICI BANK",
    "KOTAK MAHINDRA BANK", "STATE BANK OF INDIA", "YES BANK LTD",
])
CARD_MODES = frozenset([
    "CREDIT_CARD", "DEBIT_CARD", "CARD", "PREPAID_CARD", "CREDIT_CARD_EMI",
])

PSP_MAP = {
    "abcdicici": "ABCD (Aditya Birla Capital)", "abfspay": "Bajaj Finserv / Markets",
    "airtel": "Airtel Thanks App", "allbank": "Allahabad Bank (Now Indian Bank)",
    "amazonpay": "Amazon Pay", "andb": "Andhra Bank (Now Union Bank)", "apl": "Amazon Pay",
    "ary": "Aryavart Bank", "aubank": "AU Small Finance Bank", "axisb": "Axis Mobile / CRED",
    "axisbank": "Axis Mobile App", "axl": "PhonePe", "bandhan": "Bandhan Bank",
    "barodampay": "bob World", "barodapay": "bob World", "bhim": "BHIM App",
    "boi": "BHIM Aadhaar / Mobile", "bombob": "BHIM BOM", "bpaywallet": "BharatPe",
    "bpunity": "BharatPe", "cbin": "Central Bank Mobile", "centralbank": "Central Bank Mobile",
    "citi": "Citibank India (Now Axis)", "citigold": "Citibank India (Now Axis)",
    "cnrb": "Candy / Canara ai1", "corp": "Corporation Bank (Now Union Bank)", "cred": "CRED",
    "csbpay": "CSB Bank", "cub": "CUB mBank Plus", "db": "Deutsche Bank",
    "dbs": "DBS Digibank", "dhani": "Dhani App", "digikhata": "DigiKhata",
    "dlb": "Dhanlaxmi Bank", "dnsbank": "DNS Bank", "draxisbank": "DR", "drbob": "DR",
    "drcanb": "DR", "drfederal": "DR", "drhdfcbank": "DR", "dricici": "DR",
    "dridbi": "DR", "dridfc": "DR", "drindus": "DR", "drkotak": "DR", "drpnb": "DR",
    "drsbi": "DR", "drubi": "DR", "druco": "DR", "dryesb": "DR", "ebixcash": "EbixCash",
    "equitas": "Equitas Mobile", "equitasbank": "Equitas Mobile", "esaf": "ESAF Mobile",
    "fam": "FamPay", "fbl": "FedMobile / CoinTab", "federal": "FedMobile",
    "fifederal": "Fi Money", "fincarebank": "Fincare Mobile", "finobank": "FinoPay",
    "fkaxis": "Flipkart", "freecharge": "Freecharge", "freoicici": "Freo",
    "goaxb": "Kiwi", "gwaxis": "Genwise", "hdfc": "HDFC Bank Mobile",
    "hdfcbank": "HDFC Bank Mobile", "hsbc": "HSBC India", "hsbcbank": "HSBC India",
    "ibl": "PhonePe", "icici": "iMobile / Pockets", "idbi": "IDBI Go Mobile+",
    "idfcbank": "IDFC First Mobile", "idfcfirst": "IDFC First Mobile", "ikwik": "MobiKwik",
    "imobile": "iMobile Pay", "indianbank": "IndOASIS", "indianbk": "IndOASIS",
    "indie": "INDIE", "indus": "IndusMobile", "indusind": "IndusMobile",
    "inhdfc": "Tata Neu", "iob": "IOB Mobile", "janabank": "Jana Mobile",
    "jarunity": "Jar App", "jio": "MyJio / JioPay", "jkb": "J&K Bank",
    "jsb": "Janaseva Bank", "jupiter": "Jupiter Money", "jupiteraxis": "Jupiter Money",
    "kaypay": "Kotak (Legacy)", "kbaxis": "KreditBee", "kbl": "KBL Mobile",
    "kotak": "Kotak Mobile", "kotak811": "Kotak 811", "kphdfc": "Kredit.Pe",
    "kvb": "KVB Dlite", "liv": "LivQuik", "lxaxis": "LiquiLoans", "mahb": "MahaMobile",
    "maxaxis": "Max Life", "mbk": "MobiKwik", "mbkns": "MobiKwik",
    "mboi": "Bank of India Mobile", "mvhdfc": "Money View", "naviaxis": "Navi App",
    "niyoicici": "Niyo", "nsdl": "NSDL Jiffy", "nye": "Niyo", "nyes": "Niyo",
    "obopay": "Obopay", "okaxis": "Google Pay", "okhdfcbank": "Google Pay",
    "okicici": "Google Pay", "oksbi": "Google Pay", "omni": "OmniCard",
    "oneyes": "OneCard", "paytm": "Paytm", "paytmwallet": "Paytm", "payu": "PayU",
    "payworld": "Payworld", "payzapp": "PayZapp", "phonepe": "PhonePe",
    "pinelabs": "Pine Labs", "pingpay": "Samsung Pay Mini", "pnb": "PNB One",
    "pnyes": "PennyDrop", "pockets": "Pockets", "postbank": "IPPB Mobile",
    "psb": "PSB UnIC", "psbank": "PSB UnIC", "ptaxis": "Paytm", "pthdfc": "Paytm",
    "ptsbi": "Paytm", "ptyes": "Paytm", "pz": "PayZapp", "pzh": "PayZapp",
    "pzw": "PayZapp", "rapl": "Amazon Pay", "razorpay": "Razorpay",
    "rbl": "RBL MoBank", "rmrbl": "Resilient", "sbi": "BHIM SBI Pay / Yono",
    "sbmbank": "SBM Bank", "scb": "SC Mobile", "seyes": "SalarySe",
    "shriramhdfcbank": "Shriram Finance", "sib": "Mirror+", "slc": "Slice",
    "slice": "Slice", "sliceaxis": "Slice", "slicepay": "Slice",
    "spicepay": "Spice Money", "superyes": "Super.Money",
    "suryoday": "Suryoday Mobile", "tapicici": "Tata Neu",
    "tbl": "Thane Bharat Bank", "timecosmos": "TimePay", "tjsb": "TJSB Mobile",
    "tmb": "TMB Digilobby", "topay": "ToPay", "trans": "Cheq / Transcorp",
    "trio": "Trio", "ubi": "Union Bank", "uboi": "Union Bank", "uco": "UCO mBanking",
    "ujjivan": "Ujjivan Mobile", "unionbank": "Union Bank",
    "unionbankofindia": "Union Bank", "unitypay": "Unity Bank", "upi": "BHIM",
    "utkarshbank": "Utkarsh Mobile", "waaxis": "WhatsApp Pay",
    "wahdfcbank": "WhatsApp Pay", "waicici": "WhatsApp Pay", "wasbi": "WhatsApp Pay",
    "yapl": "Amazon Pay", "ybl": "PhonePe", "yes": "Yes Bank",
    "yesbank": "Iris by Yes Bank", "yescred": "CRED", "yescurie": "CRED (Curie)",
    "yesfam": "FamPay", "yesg": "Groww Pay", "yesgo": "Yes Bank",
    "yespay": "Yes Pay Next", "yespop": "POP", "yestp": "Third Party App",
    "zoicici": "Zomato", "ztrbl": "Zeta",
}

# ---------------------------------------------------------------------------
# Added in v2
# ---------------------------------------------------------------------------
SUCCESS = "SUCCESS"
USER_DROPPED = "USER_DROPPED"
FAILED = "FAILED"
INCOMPLETE_STATUSES = frozenset(["PENDING", "INCOMPLETE", "FLAGGED", "CANCELLED"])
KNOWN_STATUSES = frozenset([SUCCESS, USER_DROPPED, FAILED]) | INCOMPLETE_STATUSES

# Columns of Metabase card 23625 ("SR REPORT DATA"). Only the first group is required.
REQUIRED_COLUMNS = ("merchantid", "txtime", "txstatus", "paymentmode")
OPTIONAL_COLUMNS = ("transactionid", "amount", "bankname", "cardtype", "cardcountry", "pg",
                    "txmsg", "cardnumber", "sessionid", "display", "cferrordescription",
                    "pgerrorcode")

# Dimensions offered in the Explore / Compare / Investigate pages (column -> label).
DIMENSIONS = {
    "merchantid": "Merchant (MID)",
    "mode_family": "Mode family",
    "paymentmode": "Payment mode",
    "sub_category": "Sub-category",
    "display": "Payment method (display)",
    "pg": "Payment gateway",
    "bankname": "Bank",
    "bank_tier": "Bank tier",
    "cardtype": "Card network",
    "card_category": "Card geo",
    "upi_handle": "UPI handle",
    "psp_app": "UPI app (PSP)",
    "amount_category": "Amount bucket",
    "failure_category": "Failure category",
    "pgerrorcode": "PG error code",
    "txmsg": "Tx message",
}

# Default dimensions the automatic driver search walks through, in tie-break order.
DRIVER_DIMENSIONS = ["mode_family", "pg", "sub_category", "merchantid", "bankname",
                     "psp_app", "cardtype", "card_category", "amount_category"]
