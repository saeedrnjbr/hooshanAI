"""Create a Persian DOCX fixture; this script never connects to a database."""

from argparse import ArgumentParser
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


def build_sample(output: Path) -> None:
    document = Document()
    document.core_properties.title = "راهنمای نمونهٔ شرکت ریتون"
    document.add_heading("راهنمای نمونهٔ شرکت ریتون", 0)
    document.add_paragraph(
        "این سند فقط برای آزمایش سرویس چانک‌سازی ساخته شده است. "
        "قواعد و اعداد آن نمونه هستند و نباید به‌عنوان آیین‌نامهٔ واقعی استفاده شوند."
    )

    document.add_heading("مرخصی", 1)
    document.add_heading("درخواست مرخصی", 2)
    document.add_paragraph(
        "کارکنان درخواست مرخصی خود را در سامانه ثبت می‌کنند. "
        "درخواست باید شامل تاریخ شروع، تاریخ پایان و نام جانشین باشد. "
        "مدیر مستقیم پس از بررسی برنامهٔ تیم، نتیجه را اعلام می‌کند."
    )
    document.add_paragraph("تاریخ‌های پیشنهادی را در سامانه وارد کنید.", style="List Number")
    document.add_paragraph("نام جانشین و اطلاعات تماس را ثبت کنید.", style="List Number")
    document.add_paragraph("تا دریافت تأیید مدیر، درخواست قطعی نیست.", style="List Number")

    document.add_heading("مدارک و شرایط", 2)
    for index in range(1, 13):
        document.add_paragraph(
            f"بند آزمایشی {index}: مدارک هر درخواست باید خوانا و مرتبط با همان درخواست باشند. "
            "در صورت ناقص بودن اطلاعات، مسئول منابع انسانی درخواست اصلاح می‌فرستد. "
            "کارمند می‌تواند توضیح تکمیلی را به همان درخواست اضافه کند؛ "
            "ایجاد درخواست جدید برای یک موضوع یکسان ضروری نیست."
        )

    document.add_paragraph("جدول نمونهٔ مدارک مرخصی", style="Caption")
    table = document.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    headers = ("نوع درخواست", "مدرک", "تأییدکننده")
    for cell, label in zip(table.rows[0].cells, headers, strict=True):
        cell.text = label
    repeated_header = OxmlElement("w:tblHeader")
    repeated_header.set(qn("w:val"), "true")
    table.rows[0]._tr.get_or_add_trPr().append(repeated_header)
    for values in (
        ("استحقاقی", "فرم درخواست", "مدیر مستقیم"),
        ("استعلاجی", "گواهی مربوط", "منابع انسانی"),
        ("بدون حقوق", "درخواست کتبی", "مدیر واحد"),
    ):
        for cell, value in zip(table.add_row().cells, values, strict=True):
            cell.text = value

    document.add_heading("تجهیزات", 1)
    document.add_paragraph(
        "هر تجهیز با شناسهٔ دارایی ثبت می‌شود. در زمان تحویل، مشخصات تجهیز و نام "
        "تحویل‌گیرنده در فرم ثبت می‌شود. درخواست تعمیر باید با همان شناسه ارسال شود."
    )
    document.add_heading("پشتیبانی", 2)
    document.add_paragraph(
        "برای پیگیری درخواست پشتیبانی، شناسهٔ درخواست را به واحد مربوط اعلام کنید. "
        "در این متن، کاراکترهای فارسی و نیم‌فاصله، مانند می‌شود و به‌روزرسانی، حفظ می‌شوند."
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    document.save(output)
    print(output.resolve())


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/documents/sample.docx"))
    args = parser.parse_args()
    build_sample(args.output)
