import asyncio
from app.parsers.freedom import FreedomParser

# Вставь сюда 1-в-1 значение cookie city из DevTools (URL-encoded)
CITY_COOKIE = r'%7B%22city_id%22%3A37%2C%22city_name_ru%22%3A%22%D0%90%D0%BB%D0%BC%D0%B0%D1%82%D1%8B%22%2C%22city_name_kz%22%3A%22%D0%90%D0%BB%D0%BC%D0%B0%D1%82%D1%8B%22%2C%22city_name_ru_online%22%3A%22%D0%90%D0%BB%D0%BC%D0%B0%D1%82%D1%8B%22%2C%22city_name_kz_online%22%3A%22%D0%90%D0%BB%D0%BC%D0%B0%D1%82%D1%8B%D0%B4%D0%B0%22%2C%22city_name_en%22%3A%22Almaty%22%2C%22city_slug%22%3A%22almaty%22%2C%22city_latitude%22%3A%2243.2638000000000000%22%2C%22city_longitude%22%3A%2276.9293000000000000%22%2C%22utc%22%3A%22%2B6%22%7D'

async def main():
    parser = FreedomParser(city_cookie_value=CITY_COOKIE)

    products = await parser.parse_multiple_pages(pages=1, query="iPhone 15", concurrency=1)
    print("Товаров найдено:", len(products))
    if parser.last_errors:
        print("Ошибки:")
        for err in parser.last_errors:
            print("-", err)
    print("Попытки Freedom API:")
    for attempt in parser.last_attempts:
        print(attempt)
    for p in products[:10]:
        print(p)

if __name__ == "__main__":
    asyncio.run(main())
