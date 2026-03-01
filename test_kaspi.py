from app.parsers.kaspi import KaspiParser

parser = KaspiParser("https://kaspi.kz/shop/c/categories/")
products = parser.parse_multiple_pages(pages=1)

print(f"Найдено товаров: {len(products)}")

for product in products[:5]:
    print(product)