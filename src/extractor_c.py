import re
import json
import os

from amount_cleaner import clean_amount
from detail_cleaner import clean_details
from invoice_parser_utils import (
    extract_company_name,
    extract_invoice_date,
    extract_simple_detail,
)


def load_invoice_patterns():

    path = os.path.join(
        os.path.dirname(__file__),
        "..",
        "data",
        "invoice_patterns.json"
    )

    with open(
        path,
        "r",
        encoding="utf-8"
    ) as f:
        return json.load(f)



def extract_c(text):

    data = {}

    patterns = load_invoice_patterns()


    # ------------------------
    # 会社名抽出
    # ------------------------

    company_name = extract_company_name(text)
    if company_name:
        company_name = (
            company_name
            .replace(" ", "")
            .replace("　", "")
        )

        # OCRで会社名の先頭に入った記号ノイズを除去
        company_name = re.sub(
            r"^[⑩-⑳]+",
            "",
            company_name
        )

        # Render環境で住所が会社名の前に結合された場合の補正
        company_name = re.sub(
            r"^.*\d[-0-9]*の?\d*",
            "",
            company_name
        )

        data["会社名"] = company_name

    # ------------------------
    # 請求日抽出
    # ------------------------

    invoice_date = extract_invoice_date(text, patterns["請求日"])
    if invoice_date:
        data["請求日"] = invoice_date



    # ------------------------
    # 合計金額抽出
    # ------------------------

    for keyword in patterns["合計金額"]:

        total_amount = re.search(
            rf"{keyword}[\s\S]*?[\\¥￥]?\s*([0-9０-９,，.．]+)",
            text
        )


        if total_amount:

            data["合計金額"] = clean_amount(
                total_amount.group(1)
            )

            break



    # ------------------------
    # 消費税抽出
    # ------------------------

    for line in text.split("\n"):

        if "消費税" not in line:
            continue


        amounts = re.findall(
            r"[0-9０-９,，.．]+",
            line
        )


        if amounts:

            data["消費税"] = clean_amount(
                amounts[-1]
            )

            break



    # ------------------------
    # 商品明細抽出
    # ------------------------

    data["明細"] = []


    lines = text.split("\n")


    for line in lines:


        if "合計" in line:
            continue



        # OCR補正

        line = line.replace("S.", "5.")
        line = line.replace("「", "")
        line = line.replace("]", "")
        line = line.replace("ぎ", "")
        line = line.replace("、", ",")
        line = line.replace("|", "")



        # ------------------------
        # 商品名 数量 単価 金額
        # ------------------------

        detail = re.search(
            r"^\s*\d+\s+(.+?)\s+\d+\s+.*?([0-9０-９,.．]+)\s*$",
            line
        )


        if detail:


            item_name = detail.group(1).strip()


            amounts = re.findall(
                r"[0-9０-９,.．]+",
                line
            )


            if amounts:

                amount = clean_amount(
                    amounts[-1]
                )


                if amount:

                    data["明細"].append(
                        {
                            "商品名": item_name,
                            "金額": amount
                        }
                    )


                    continue


        simple_detail = extract_simple_detail(line)
        if simple_detail:
            data["明細"].append(simple_detail)
            continue


    # ------------------------
    # 明細ノイズ除去
    # ------------------------

    data["明細"] = clean_details(
        data["明細"]
    )


    return data