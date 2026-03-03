from app.parsers.kaspi import KaspiParser

parser = KaspiParser()
products = parser.parse_multiple_pages(pages=1, query="iPhone 15")

print(f"Найдено товаров: {len(products)}")

for product in products[:5]:
    print(product)
