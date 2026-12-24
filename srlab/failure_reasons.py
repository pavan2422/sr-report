"""Plain-language failure explanations for the merchant SR report.

Sources: NPCI UPI error and response codes v2.4.10 (skill npci-upi-error-codes, Obsidian vault),
SOP-PO-04 Failure Analysis and Error Mapping (pgerrorcodes reason/source are the mapping of record),
and the reason values seen in cfsellers.pgerrorcodes for cards and net banking (Dec 2026).

Each entry: key -> (reason, what it means, whose side, suggestion). Suggestions are deliberately
generic and soft ("may improve SR"), so they are safe to share with a merchant.
Extend UPI_CODES / REASONS when the "Other reasons" row of a report gets large.
"""
from __future__ import annotations

import re

CUST, BANK, PSP, PG, MERCH, TECH = ("Customer", "Customer's bank", "UPI app (PSP)", "Payment gateway",
                                    "Merchant setup / compliance", "Bank or network (technical)")

S_CUST = "Customer side: the customer can retry or pay from another account or card."
S_BANK = "The customer's bank decides this, so a different PG is unlikely to change it."
S_TECH = "Technical and usually temporary, so a retry after some time may go through."
S_PG = "Stopped at the gateway stage, before the customer's bank decided."
S_MERCH = "Linked to the merchant's setup or category rules, so a retry the same way is unlikely to go through."
S_INTENT = ("The request lapses if it is not approved in time. Requesting the merchant to show intent before collect may "
            "improve SR, to be confirmed after a trial.")
S_OTP = "Lost at the OTP step. The customer can retry or use another card."
S_RISK = "Risk decisions tend to repeat for the same customer or amount, so a retry is unlikely to help."

# --------------------------------------------------------------------------------------------- UPI (NPCI)
UPI_CODES: dict[str, tuple[str, str, str, str]] = {
    "U69": ("Collect request expired", "Payment request was sent to the customer's UPI app but not approved in time",
            CUST, S_INTENT),
    "ZA": ("Declined by customer", "Customer rejected the payment request in their UPI app", CUST, S_CUST),
    "Z9": ("Insufficient balance", "Customer's account did not have enough money", CUST, S_CUST),
    "ZM": ("Wrong UPI PIN", "Customer entered an incorrect UPI PIN", CUST, S_CUST),
    "Z6": ("UPI PIN tries exceeded", "Customer entered a wrong PIN too many times", CUST, S_CUST),
    "Z8": ("Bank per-payment limit exceeded", "Amount is above the limit the customer's bank allows per UPI payment",
           CUST, "Customer can check the limit with their bank; mostly seen on high-value payments."),
    "Z7": ("Bank daily count limit exceeded", "Customer crossed the number of UPI payments their bank allows per day",
           CUST, S_CUST),
    "YE": ("Customer account blocked or frozen", "Customer's bank account is blocked or frozen", CUST, S_CUST),
    "ZD": ("Validation error at customer's bank", "Customer's bank rejected the request during validation "
           "(often inactive or dormant account)", BANK, S_BANK),
    "B3": ("Not allowed on this account", "Bank does not allow this payment from this type of account "
           "(for example minor or proprietor account)", BANK, S_MERCH),
    "SA": ("Not allowed for this account type", "Payment is not permitted for the customer's account type", BANK, S_BANK),
    "XP": ("Not permitted to customer", "Customer's bank does not permit this payment for the customer", BANK, S_BANK),
    "U30": ("Debit failed at customer's bank", "Customer's bank could not debit the account (generic decline)",
            BANK, S_BANK),
    "U19": ("Request declined by customer's bank", "Customer's bank declined the payment request", BANK, S_BANK),
    "U16": ("Risk limit exceeded", "Payment stopped by NPCI or the bank's risk limit", BANK,
            S_RISK),
    "K1": ("Suspected fraud (customer's bank)", "Customer's bank declined based on its risk score", BANK,
           S_RISK),
    "U28": ("Customer's bank not available", "Customer's bank system was down or not responding", TECH, S_TECH),
    "XY": ("Customer's bank offline", "Customer's bank core system (CBS) was offline", TECH, S_TECH),
    "IR": ("Internal error at customer's bank", "Customer's bank could not process due to an internal error",
           TECH, S_TECH),
    "U90": ("Customer's bank slow (declined by NPCI)", "NPCI declined because the customer's bank was responding slowly",
            TECH, S_TECH),
    "U91": ("Merchant's bank slow (declined by NPCI)", "NPCI declined because the beneficiary bank was responding slowly",
            TECH, S_TECH),
    "U09": ("Authorisation timeout", "The payment request timed out before it was authorised", TECH, S_TECH),
    "U53": ("Debit acknowledgement not received", "The UPI app did not get confirmation of the debit in time",
            TECH, S_TECH),
    "U67": ("Debit timeout", "Debit leg timed out at the customer's bank", TECH, S_TECH),
    "U68": ("Credit timeout", "Credit leg timed out at the merchant's bank", TECH, S_TECH),
    "U78": ("Merchant's bank offline", "Beneficiary (merchant's) bank was offline", TECH, S_TECH),
    "XT": ("Customer's bank cut-off in progress", "Customer's bank was in its cut-off window", TECH, S_TECH),
    "XU": ("Merchant's bank cut-off in progress", "Beneficiary bank was in its cut-off window", TECH, S_TECH),
    "HS": ("Customer's bank HSM down", "Customer's bank security module was down", TECH, S_TECH),
    "U66": ("Device check failed", "Customer's phone failed the UPI device-binding check", CUST, S_CUST),
    "ZE": ("Not permitted to this merchant VPA", "Merchant's UPI bank (payee PSP) refused payments to this VPA",
           PG, "The merchant's UPI ID is being refused on this terminal, so a terminal that accepts it may improve SR, to be confirmed after a trial."),
    "YG": ("Merchant error at payee PSP", "Merchant's UPI bank returned a merchant-side error "
           "(for TPV merchants: paid from a non-registered account)", MERCH, S_MERCH),
    "ZH": ("Invalid VPA", "The UPI ID used was not valid", CUST, S_CUST),
    "ZG": ("VPA restricted by customer", "Customer has blocked this merchant in their UPI app", CUST, S_CUST),
    "ZB": ("Invalid merchant (payee PSP)", "Merchant not valid at the merchant's UPI bank", MERCH, S_MERCH),
    "YH": ("Merchant error at acquiring bank", "Acquiring bank returned a merchant-side error", MERCH, S_MERCH),
    "XW": ("Compliance violation", "Beneficiary bank flagged a compliance rule", MERCH, S_MERCH),
    "TM": ("Requestor blocked", "Collect request declined as the requestor is blocked", MERCH, S_MERCH),
    "UP": ("UPI app timeout", "Timeout at the customer's UPI app (PSP)", PSP, S_TECH),
    # added 2026-12-04 from a week of platform UPI failures (NPCI v2.4.10 + pgerrorcodes mapping)
    "U31": ("Credit failed (merchant side)", "Customer was debited but the credit to the merchant failed; "
            "for TPV merchants this can be a payment from a non-registered account", MERCH, S_MERCH),
    "U03": ("Net debit cap exceeded", "Customer's bank's net debit cap for UPI was exceeded", BANK, S_BANK),
    "U14": ("Encryption error", "Encryption error between the UPI app and NPCI", TECH, S_TECH),
    "U29": ("Address resolution failed", "The UPI ID could not be resolved to an account", CUST, S_CUST),
    "U54": ("Credential mismatch", "Transaction ID or amount in the PIN block did not match the request", TECH, S_TECH),
    "U92": ("Customer's UPI app not available", "The payer's UPI app (PSP) was not reachable", PSP, S_TECH),
    "UT": ("Customer's bank timeout", "Customer's bank did not respond in time", TECH, S_TECH),
    "S94": ("Bank slow to respond", "The bank or UPI app took too long to respond", TECH, S_TECH),
    "S95": ("Network issue at bank", "Network timeout between the bank and the UPI switch", TECH, S_TECH),
    "S96": ("Customer's bank unavailable", "Request could not be sent to the customer's bank (remitter dispatch "
            "failed)", TECH, S_TECH),
    "S97": ("Customer's bank unavailable", "Request could not be sent to the customer's bank (address resolution "
            "dispatch failed)", TECH, S_TECH),
    "HS3": ("Bank security module error", "Customer's bank had a security module (HSM) communication error",
            TECH, S_TECH),
    "M16": ("Declined by NPCI risk model", "NPCI's risk model declined the payment", BANK,
            S_RISK),
    "M3": ("Customer account blocked or frozen", "Customer's account is blocked or frozen", CUST, S_CUST),
    "B1": ("Mobile number changed at bank", "Mobile number linked to the customer's account was changed or removed",
           CUST, S_CUST),
    "AM": ("UPI PIN not set", "Customer has not set a UPI PIN for this account", CUST, S_CUST),
    "XC": ("Wrong UPI PIN", "Customer entered an incorrect UPI PIN", CUST, S_CUST),
    "XH": ("Account does not exist", "Customer's account does not exist at their bank", CUST, S_CUST),
    "XJ": ("Function not supported by customer's bank", "Customer's bank does not support this request", BANK, S_BANK),
    "XB": ("Invalid transaction (customer's bank)", "Customer's bank could not find a valid response for the request",
           BANK, S_BANK),
    "XR": ("Restricted account", "Customer's bank restricted this account for the payment", BANK, S_BANK),
    "XV": ("Compliance decline (customer's bank)", "Customer's bank declined for a compliance reason", BANK, S_MERCH),
    "YC": ("Do not honour (customer's bank)", "Customer's bank declined without a specific reason", BANK, S_BANK),
    "ZU": ("Bank limit exceeded", "Limit set by the customer's bank was exceeded", CUST, S_CUST),
    "ZX": ("Inactive or dormant account", "Customer's account is inactive or dormant", CUST, S_CUST),
    "NO": ("Original request not found", "Bank found no original request for this debit or credit", TECH, S_TECH),
    "FP": ("New user freeze period", "Customer is a first-time UPI user still in the bank's freeze period", CUST,
           S_CUST),
    "FL": ("First payment limit exceeded", "Amount is above the limit for a new UPI user's first payments", CUST,
           S_CUST),
}

# ---------------------------------------------------------------------------- cards / net banking (pgerrorcodes.reason)
REASONS: dict[str, tuple[str, str, str, str]] = {
    "customer_did_not_enter_otp": ("OTP / 3DS not completed", "Customer did not finish the OTP or other 2FA step",
                                   CUST, S_OTP),
    "issuer_reject": ("OTP / 3DS not completed", "Customer did not finish the OTP or other 2FA step", CUST,
                      S_OTP),
    "insufficient_funds": ("Insufficient funds", "Not enough balance or limit on the card / account", CUST, S_CUST),
    "insufficient_balance": ("Insufficient funds", "Not enough balance on the account", CUST, S_CUST),
    "invalid_cvv": ("Wrong CVV", "Customer entered an incorrect CVV", CUST, S_CUST),
    "invalid_expiry_date": ("Wrong expiry date", "Customer entered an incorrect card expiry date", CUST, S_CUST),
    "invalid_bank_account": ("Invalid card details", "Card details entered were not valid", CUST, S_CUST),
    "user_cancelled": ("Cancelled by customer", "Customer cancelled on the payment or bank page", CUST, S_CUST),
    "transaction_not_compeleted_by_user": ("Not completed by customer", "Customer did not complete the payment",
                                           CUST, S_CUST),
    "online_transaction_not_enabled_on_customer's_card": (
        "Card not enabled for online use", "Customer's card is not enabled for online payments", CUST, S_CUST),
    "pin_retry_exceeded_limit_at_bank_end.": ("PIN tries exceeded", "Too many wrong PIN / OTP attempts", CUST, S_CUST),
    "transaction_declined_due_to_suspected_fraud_at_bank_end.": (
        "Suspected fraud (issuer)", "Card issuer declined the payment as suspected fraud", BANK,
        S_RISK),
    "transaction_declined_due_to_suspected_fraud": (
        "Suspected fraud (issuer)", "Card issuer declined the payment as suspected fraud", BANK,
        S_RISK),
    "risk_denied": ("Risk declined (gateway)", "Payment rejected by risk checks before reaching the bank", PG,
                    "Blocked by a risk rule before the bank was asked, so changing PG is unlikely to help."),
    "gateway_error": ("Gateway error", "Payment could not be started or completed at the gateway", PG, S_PG),
    "debit_failed": ("Debit failed at bank", "Customer's bank declined without a specific reason", BANK, S_BANK),
    "declined_by_bank": ("Declined by bank", "Customer's bank declined the payment", BANK, S_BANK),
    "declined_by_issuing_bank": ("Declined by bank", "Customer's bank declined the payment", BANK, S_BANK),
    "bank_decline": ("Declined by bank", "Customer's bank declined the payment", BANK, S_BANK),
    "transaction_declined": ("Declined by bank", "Customer's bank declined the payment", BANK, S_BANK),
    "transaction_reversed": ("Reversed by bank", "Customer's bank reversed the payment; any debit is returned",
                             BANK, S_BANK),
    "lost_card": ("Lost or stolen card", "Card was reported lost or stolen", BANK, S_CUST),
    "lost_or_stolen_card": ("Lost or stolen card", "Card was reported lost or stolen", BANK, S_CUST),
    "restriced_card_at_bank_end": ("Card blocked or restricted", "Card is blocked or restricted by the issuer",
                                   BANK, S_CUST),
    "restricted_card": ("Card blocked or restricted", "Card is restricted for this type of payment", BANK, S_CUST),
    "customer_has_blocked_the_card_used_for_this_transaction": (
        "Card blocked or restricted", "Customer has blocked the card", BANK, S_CUST),
    "transaction_not_allowed_by_customer's_bank": (
        "Not allowed by issuer", "Card issuer does not allow this payment on the card", BANK, S_BANK),
    "transaction_not_permitted_on_card": (
        "Not allowed by issuer", "Card issuer does not allow this payment on the card", BANK, S_BANK),
    "violation_of_law": ("Issuer policy decline", "Card issuer declined due to a policy or law restriction",
                         BANK, S_BANK),
    "invalid_card_authentication_data": ("Card authentication failed", "Issuer could not verify the card "
                                         "authentication data", BANK, S_BANK),
    "transaction_declined_due_to_a_technical_failure": (
        "Technical failure at issuer", "Issuer reversed the payment due to a temporary issue", TECH, S_TECH),
    "customer's_bank_unavaialble.": ("Bank unavailable", "Customer's bank was temporarily unavailable", TECH, S_TECH),
    "technical_error": ("Technical error at bank", "Technical error at the customer's bank", TECH, S_TECH),
    "remitter_bank_unavailable": ("Bank unavailable", "Customer's bank was not responding", TECH, S_TECH),
    "terminal_not_permitted": ("Terminal not permitted", "This payment type is not allowed on the terminal", MERCH,
                               S_MERCH),
}

# keyword fallback for failures with no reason in pgerrorcodes (checked in order on txmsg + description)
TEXT_RULES = [
    (("INSUFFICIENT", "NOT HAVE SUFFICIENT"), "insufficient_funds"),
    (("CANCELLED BY USER", "CANCELED BY USER", "USER CANCEL"), "user_cancelled"),
    (("TIMEOUT", "TIME OUT", "TIMED OUT", "UNABLE TO PROCESS", "TRY LATER", "TECHNICAL"), "technical_error"),
    (("OTP", "AUTHENTICATION"), "customer_did_not_enter_otp"),
    (("CVV",), "invalid_cvv"),
    (("EXPIR",), "invalid_expiry_date"),
    (("FRAUD", "RISK", "BLACKLIST"), "risk_denied"),
    (("REVERS",), "transaction_reversed"),
    (("DECLINED", "TRANSACTION FAILED", "FAILED RESPONSE"), "declined_by_bank"),
]

SIDE_WORDS = {"customer": CUST, "issuing_bank": BANK, "bank": BANK, "psp": PSP, "cashfree": PG, "gateway": PG,
              "pg": PG, "merchant": MERCH, "npci": TECH, "acquirer": PG}
SIDE_SUGGEST = {CUST: S_CUST, BANK: S_BANK, PSP: S_TECH, PG: S_PG, MERCH: S_MERCH, TECH: S_TECH}

_CODE = re.compile(r"^[A-Z0-9]{2,4}$")


def upi_code(txmsg: str | None, pgerrorcode: str | None) -> str | None:
    """NPCI code from 'U30::YE::DEBIT HAS BEEN FAILED' style txmsg (prefers the specific sub-code)."""
    parts = [p.strip().upper() for p in (txmsg or "").split("::")]
    if parts and parts[0] in {"REQUEST_EXPIRED", "EXPIRED"}:  # Kotak sends REQUEST_EXPIRED
        return "U69"
    if parts and parts[0] not in UPI_CODES and len(parts) > 1 and parts[1] in UPI_CODES:  # 'NA::U69::..', 'U30::YE::..'
        return parts[1]
    if parts and parts[0] in {"U30", "U19"} and len(parts) > 1 and parts[1] in UPI_CODES:
        return parts[1]
    if parts and _CODE.match(parts[0] or "") and parts[0] != "NULL":
        return parts[0]
    pc = (pgerrorcode or "").strip().upper()
    return pc if _CODE.match(pc) else None


def is_collect_expiry(txmsg: str | None, pgerrorcode: str | None) -> bool:
    """Expired collect request. Axis and Kotak record these with status USER_DROPPED, not FAILED."""
    return upi_code(txmsg, pgerrorcode) == "U69" or "EXPIRED" in (txmsg or "").upper()


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", "_", (s or "").strip().lower())


def explain(is_upi: bool, txmsg: str | None, pgerrorcode: str | None, reason: str | None,
            source: str | None, description: str | None) -> tuple[str, str, str, str]:
    """(reason, what it means, whose side, suggestion) for one failure signature."""
    if is_upi:
        code = upi_code(txmsg, pgerrorcode)
        if code in UPI_CODES:
            return UPI_CODES[code]
    r = _norm(reason)
    if r in REASONS:
        return REASONS[r]
    if not (reason or "").strip():  # no mapping in pgerrorcodes: classify from the bank message text
        t = f"{txmsg or ''} {description or ''}".upper()
        for words, key in TEXT_RULES:
            if any(w in t for w in words):
                return REASONS[key]
    side = SIDE_WORDS.get(_norm(source), "Not mapped")
    label = (reason or "").replace("_", " ").strip().capitalize() or "Other / unmapped failure"
    if is_upi:
        code = upi_code(txmsg, pgerrorcode)
        if code and label == "Unmapped failure":
            label = f"UPI code {code}"
    meaning = (description or "").strip() or "No mapped description for this error; read the bank message."
    if re.search(r"risk|fraud", label, re.I):
        return label, meaning, side, S_RISK
    return label, meaning, side, SIDE_SUGGEST.get(side, "The bank message gives no more detail than this.")


# IFSC bank code -> bank name (UPI remitter bank). Unknown codes are shown as the code itself.
IFSC_BANKS = {
    "PPIW": "Wallets on UPI (PPI)", "ANDB": "Andhra Bank", "CORP": "Corporation Bank", "DCBL": "DCB Bank",
    "NSPB": "NSDL Payments Bank", "KLGB": "Kerala Gramin Bank", "MAHG": "Maharashtra Gramin Bank",
    "LAVB": "Lakshmi Vilas Bank", "NTBL": "Nainital Bank", "RMGB": "Rajasthan Marudhara Gramin Bank",
    "GSCB": "Gujarat State Co-op Bank", "ABHY": "Abhyudaya Co-op Bank", "BACB": "Bassein Catholic Co-op Bank",
    "NKGS": "NKGSB Co-op Bank", "STCB": "SBM Bank", "VARA": "Varachha Co-op Bank", "CLBL": "Capital SFB",
    "RNSB": "Rajkot Nagarik Bank", "DNSB": "Dombivli Nagari Bank", "JSBP": "Janata Sahakari Bank",
    "SBIN": "State Bank of India", "HDFC": "HDFC Bank", "ICIC": "ICICI Bank", "UTIB": "Axis Bank",
    "KKBK": "Kotak Mahindra Bank", "BARB": "Bank of Baroda", "PUNB": "Punjab National Bank", "CNRB": "Canara Bank",
    "UBIN": "Union Bank of India", "BKID": "Bank of India", "IDIB": "Indian Bank", "IOBA": "Indian Overseas Bank",
    "CBIN": "Central Bank of India", "UCBA": "UCO Bank", "MAHB": "Bank of Maharashtra", "PSIB": "Punjab & Sind Bank",
    "YESB": "Yes Bank", "INDB": "IndusInd Bank", "IDFB": "IDFC First Bank", "FDRL": "Federal Bank",
    "AUBL": "AU Small Finance Bank", "RATN": "RBL Bank", "KARB": "Karnataka Bank", "KVBL": "Karur Vysya Bank",
    "SIBL": "South Indian Bank", "CIUB": "City Union Bank", "TMBL": "Tamilnad Mercantile Bank",
    "JAKA": "J&K Bank", "IBKL": "IDBI Bank", "DBSS": "DBS Bank", "SCBL": "Standard Chartered",
    "HSBC": "HSBC", "CITI": "Citibank", "ESFB": "Equitas SFB", "UJVN": "Ujjivan SFB", "BDBL": "Bandhan Bank",
    "AIRP": "Airtel Payments Bank", "PYTM": "Paytm Payments Bank", "IPOS": "India Post Payments Bank",
    "FINO": "Fino Payments Bank", "JIOP": "Jio Payments Bank", "DLXB": "Dhanlaxmi Bank", "CSBK": "CSB Bank",
    "NESF": "North East SFB", "SURY": "Suryoday SFB", "UTKS": "Utkarsh SFB", "ESMF": "ESAF SFB",
    "FSFB": "Fincare SFB", "JSFB": "Jana SFB", "KCCB": "Kalupur Bank", "SVCB": "SVC Co-op Bank",
    "COSB": "Cosmos Bank", "SRCB": "Saraswat Bank", "TJSB": "TJSB Bank", "APGB": "Andhra Pragathi Grameena Bank",
}
