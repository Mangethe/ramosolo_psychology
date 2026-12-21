"""Short-lived PDF validation and preview process. Only derived output goes to stdout."""
from io import BytesIO
import json
import math
import sys


def validate(data):
    from pypdf import PdfReader
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        return (not reader.is_encrypted and 1 <= len(reader.pages) <= 100
                and not any(key in reader.root_object for key in ('/OpenAction', '/AA', '/Names', '/AcroForm'))
                and not any('/Annots' in page or '/AA' in page for page in reader.pages))
    except Exception:
        return False


def main():
    if sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    data = sys.stdin.buffer.read()
    mode = sys.argv[1]
    if mode == 'validate':
        if not validate(data):
            return 3
        sys.stdout.buffer.write(b'valid')
        return 0

    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    index = int(sys.argv[2]) - 1
    if not 0 <= index < len(doc) <= 100:
        return 2
    page = doc[index]
    width, height = page.get_size()
    if not all(math.isfinite(n) and 0 < n <= 14400 for n in (width, height)):
        return 1
    if mode == 'info':
        layer = page.get_textpage()
        text = layer.get_text_bounded().strip() if 0 < layer.count_chars() <= 50000 else ''
        sys.stdout.buffer.write(json.dumps([len(doc), text]).encode('ascii'))
    elif mode == 'image':
        bitmap = page.render(scale=min(2, 1800 / max(width, height)), may_draw_forms=False)
        bitmap.to_pil().save(sys.stdout.buffer, format='PNG')
    else:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
