import os
from PIL import Image, ImageDraw, ImageFont

os.makedirs("sample_data/images", exist_ok=True)

font_candidates = [
    r"C:\Windows\Fonts\meiryo.ttc",
    r"C:\Windows\Fonts\msgothic.ttc",
]
font_path = next((p for p in font_candidates if os.path.exists(p)), None)
if not font_path:
    raise FileNotFoundError("日本語フォントが見つかりませんでした")

def make_invoice(filename, title, company, date, items, total):
    img = Image.new("RGB", (800, 1000), "white")
    draw = ImageDraw.Draw(img)

    f_title = ImageFont.truetype(font_path, 36)
    f_body = ImageFont.truetype(font_path, 24)
    f_bold = ImageFont.truetype(font_path, 28)

    draw.text((310, 50), title, fill="black", font=f_title)
    draw.text((60, 140), f"発行元: {company}", fill="black", font=f_body)
    draw.text((520, 140), f"請求日: {date}", fill="black", font=f_body)
    draw.line((50, 200, 750, 200), fill="black", width=2)

    draw.text((60, 230), "商品名", fill="black", font=f_bold)
    draw.text((580, 230), "金額", fill="black", font=f_bold)
    draw.line((50, 275, 750, 275), fill="gray", width=1)

    y = 300
    for name, amount in items:
        draw.text((60, y), name, fill="black", font=f_body)
        draw.text((580, y), f"¥{amount:,}", fill="black", font=f_body)
        y += 55

    draw.line((50, y + 20, 750, y + 20), fill="black", width=2)
    draw.text((400, y + 50), f"合計金額:  ¥{total:,}", fill="black", font=f_title)

    path = os.path.join("sample_data", "images", filename)
    img.save(path)
    print(f"作成しました: {path}")

make_invoice(
    "sample_ok.png",
    "請求書",
    "株式会社ABC",
    "2026年12月19日",
    [("商品A", 50000), ("消費税", 5000)],
    55000,
)

make_invoice(
    "sample_ng.png",
    "請求書",
    "サンプル商事株式会社",
    "2026年12月19日",
    [("Webカメラ フルHD", 12000), ("HDMIケーブル 2m", 2500), ("消費税", 1450)],
    22500,
)