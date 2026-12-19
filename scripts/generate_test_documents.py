import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "tests" / "fixtures"
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
FONT_CANDIDATES = (
    FONT_DIR / "meiryo.ttc",
    FONT_DIR / "msgothic.ttc",
    FONT_DIR / "YuGothM.ttc",
)


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for font_path in FONT_CANDIDATES:
        if font_path.exists():
            return ImageFont.truetype(str(font_path), size)
    raise FileNotFoundError(
        "日本語フォントが見つかりません。メイリオまたはMSゴシックを"
        r" C:\Windows\Fonts に配置してください。"
    )


def draw_invoice() -> Path:
    image = Image.new("RGB", (1100, 1400), "white")
    draw = ImageDraw.Draw(image)
    title_font = load_font(48)
    heading_font = load_font(32)
    body_font = load_font(28)
    small_font = load_font(23)

    draw.text((550, 80), "請 求 書", fill="black", font=title_font, anchor="mm")
    draw.text((90, 180), "発行元: 株式会社テストテック", fill="black", font=body_font)
    draw.text(
        (90, 235),
        "インボイス登録番号: T1234567890123",
        fill="black",
        font=body_font,
    )
    draw.text((90, 290), "請求日: 2026年12月19日", fill="black", font=body_font)
    draw.line((80, 360, 1020, 360), fill="black", width=3)

    draw.text((105, 395), "品名", fill="black", font=heading_font)
    draw.text((900, 395), "金額", fill="black", font=heading_font, anchor="ra")
    draw.line((80, 450, 1020, 450), fill="black", width=2)

    rows = (
        ("クラウドサーバー利用料", "¥10,000"),
        ("消費税（10%）", "¥1,000"),
    )
    y = 500
    for name, amount in rows:
        draw.text((105, y), name, fill="black", font=body_font)
        draw.text((900, y), amount, fill="black", font=body_font, anchor="ra")
        y += 80

    draw.line((80, y + 10, 1020, y + 10), fill="black", width=2)
    draw.text(
        (105, y + 50),
        "合計",
        fill="black",
        font=heading_font,
    )
    draw.text(
        (900, y + 50),
        "¥11,000",
        fill="black",
        font=heading_font,
        anchor="ra",
    )
    draw.text(
        (90, 800),
        "お支払期限: 2027年1月31日",
        fill="black",
        font=small_font,
    )

    path = OUTPUT_DIR / "test_invoice.png"
    image.save(path)
    return path


def draw_receipt() -> Path:
    image = Image.new("RGB", (900, 1450), "white")
    draw = ImageDraw.Draw(image)
    title_font = load_font(46)
    body_font = load_font(29)
    small_font = load_font(24)
    center_x = image.width // 2

    draw.text((center_x, 70), "レ シ ー ト", fill="black", font=title_font, anchor="mm")
    draw.text(
        (center_x, 155),
        "コンビニ〇〇 熊本店",
        fill="black",
        font=body_font,
        anchor="mm",
    )
    draw.text(
        (center_x, 220),
        "インボイス登録番号: T9876543210987",
        fill="black",
        font=small_font,
        anchor="mm",
    )
    draw.text(
        (center_x, 275),
        "購入日: 2026年12月18日",
        fill="black",
        font=small_font,
        anchor="mm",
    )
    draw.line((75, 330, 825, 330), fill="black", width=2)

    rows = (
        ("ボールペン", "¥220"),
        ("お茶", "¥108"),
    )
    y = 370
    for name, amount in rows:
        draw.text((90, y), name, fill="black", font=body_font)
        draw.text((800, y), amount, fill="black", font=body_font, anchor="ra")
        y += 75

    draw.text(
        (110, y - 10),
        "（10%対象）",
        fill="black",
        font=small_font,
    )
    draw.text(
        (110, y + 65),
        "（軽減8%対象）",
        fill="black",
        font=small_font,
    )
    draw.line((75, y + 130, 825, y + 130), fill="black", width=2)
    draw.text((90, y + 165), "合計", fill="black", font=body_font)
    draw.text(
        (800, y + 165),
        "¥328",
        fill="black",
        font=body_font,
        anchor="ra",
    )
    draw.text(
        (center_x, y + 260),
        "10%対象 220円 / 軽減8%対象 108円",
        fill="black",
        font=small_font,
        anchor="mm",
    )

    path = OUTPUT_DIR / "test_receipt.png"
    image.save(path)
    return path


def draw_ryoshusho() -> Path:
    image = Image.new("RGB", (1100, 1400), "white")
    draw = ImageDraw.Draw(image)
    title_font = load_font(50)
    heading_font = load_font(34)
    body_font = load_font(29)
    small_font = load_font(24)

    draw.text((550, 85), "領 収 書", fill="black", font=title_font, anchor="mm")
    draw.text(
        (90, 190),
        "発行元: 〇〇タクシー株式会社",
        fill="black",
        font=body_font,
    )
    draw.text((90, 255), "発行日: 2026年12月17日", fill="black", font=body_font)
    draw.line((80, 330, 1020, 330), fill="black", width=2)

    draw.text(
        (550, 430),
        "領収金額",
        fill="black",
        font=heading_font,
        anchor="mm",
    )
    draw.text(
        (550, 510),
        "¥2,400（税込）",
        fill="black",
        font=title_font,
        anchor="mm",
    )
    draw.line((180, 580, 920, 580), fill="black", width=2)
    draw.text(
        (100, 660),
        "但し書き: 乗車料金として",
        fill="black",
        font=body_font,
    )
    draw.text(
        (100, 730),
        "勘定科目候補: 旅費交通費",
        fill="black",
        font=small_font,
    )

    path = OUTPUT_DIR / "test_ryoshusho.png"
    image.save(path)
    return path


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    paths = (draw_invoice(), draw_receipt(), draw_ryoshusho())
    for path in paths:
        print(f"作成しました: {path}")


if __name__ == "__main__":
    main()
