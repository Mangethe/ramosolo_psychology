"""Render one static page from stdin without writing document bytes to disk."""
import sys


def main():
    import pypdfium2 as pdfium
    if sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
    doc = pdfium.PdfDocument(sys.stdin.buffer.read())
    index = int(sys.argv[1]) - 1
    if not 0 <= index < len(doc):
        return 2
    page = doc[index]
    longest = max(page.get_size())
    bitmap = page.render(scale=min(2, 1800 / longest), may_draw_forms=False)
    bitmap.to_pil().save(sys.stdout.buffer, format='PNG')


if __name__ == '__main__':
    sys.exit(main())
