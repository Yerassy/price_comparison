from app.parsers.kaspi import KaspiParser

parser = KaspiParser("https://kaspi.kz/shop/c/categories/")
products = parser.parse_multiple_pages(pages=2)

for p in products[:5]:
    print(p)