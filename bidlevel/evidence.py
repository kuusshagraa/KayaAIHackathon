from io import BytesIO
import re
import pdfplumber
import pypdfium2 as pdfium
from PIL import ImageDraw
from .verify import normalize


def page_image(pdf_bytes: bytes, page_number: int, quote: str | None = None) -> tuple[bytes, bool]:
    pdf = pdfium.PdfDocument(pdf_bytes)
    if page_number < 1 or page_number > len(pdf):
        raise ValueError("Invalid evidence page.")
    scale = 1.35
    img = pdf[page_number-1].render(scale=scale).to_pil().convert("RGB")
    highlighted = False
    if quote:
        with pdfplumber.open(BytesIO(pdf_bytes)) as source:
            words = source.pages[page_number-1].extract_words()
            tokens = [normalize(w["text"]) for w in words]
            needle = normalize(quote).split()
            # Highlight only an exact token sequence on the original page.
            for i in range(len(tokens)-len(needle)+1):
                if tokens[i:i+len(needle)] == needle:
                    overlay = img.convert("RGBA")
                    draw = ImageDraw.Draw(overlay, "RGBA")
                    for w in words[i:i+len(needle)]:
                        draw.rectangle((w["x0"]*scale,w["top"]*scale,w["x1"]*scale,w["bottom"]*scale),fill=(255,210,35,85))
                    img = overlay.convert("RGB")
                    highlighted = True
                    break
    output=BytesIO();img.save(output,format="PNG")
    pdf.close()
    return output.getvalue(),highlighted
