import re

from amount_cleaner import clean_amount


_COMPANY_NAME_PATTERN = re.compile(
    r"(?:株式会社|有限会社|合同会社)\s*"
    r"[A-Za-zＡ-Ｚａ-ｚ0-9一-龯ぁ-んァ-ヶー・＆&.-]{1,30}"
    r"|[A-Za-zＡ-Ｚａ-ｚ0-9一-龯ぁ-んァ-ヶー・＆&.-]{1,30}"
    r"(?:株式会社|有限会社|合同会社)"
)
_COMPANY_LABEL_PATTERN = re.compile(
    r"請求日|発行日|作成日|請求書番号|請求番号|請求金額|ご請求金額|"
    r"合計金額|総額|発行元|発行者|会社名|住所",
)
_DATE_PATTERN = (
    r"(\d{4})[ \t]*(?:年|/|-)[ \t]*"
    r"(\d{1,2})[ \t]*(?:月|/|-)[ \t]*(\d{1,2})[ \t]*日?"
)
_SIMPLE_DETAIL_PATTERN = re.compile(
    r"^\s*(?P<product_name>.+?)"
    r"(?:\s*[¥￥\\]\s*|\s+)"
    r"(?P<amount>[0-9０-９][0-9０-９,，.．]*[,，]*)"
    r"\s*(?:円)?\s*$"
)
_NON_DETAIL_WORDS = (
    "合計",
    "請求日",
    "請求番号",
    "請求金額",
    "ご請求金額",
    "総額",
    "発行日",
    "発行元",
    "発行者",
    "会社名",
    "商品名",
    "金額",
)


def extract_company_name(text: str) -> str | None:
    companies = []
    for match in _COMPANY_NAME_PATTERN.finditer(text):
        company = _COMPANY_LABEL_PATTERN.split(match.group(0), maxsplit=1)[0]
        company = re.sub(r"\s+", "", company).strip(":：")
        if company and "御中" not in company:
            companies.append(company)
    return max(companies, key=len) if companies else None


def extract_invoice_date(text: str, keywords: list[str]) -> str | None:
    for keyword in keywords:
        match = re.search(
            rf"{keyword}[^\n]*?{_DATE_PATTERN}",
            text,
            re.IGNORECASE,
        )
        if match:
            year, month, day = (int(value) for value in match.groups())
            return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def extract_simple_detail(line: str) -> dict | None:
    if any(word in line for word in _NON_DETAIL_WORDS):
        return None

    if re.match(r"^\s*\d+\s+", line):
        return None

    match = _SIMPLE_DETAIL_PATTERN.fullmatch(line)
    if not match:
        return None

    amount = clean_amount(match.group("amount"))
    if amount is None:
        return None

    return {
        "商品名": match.group("product_name").strip(),
        "金額": amount,
    }
