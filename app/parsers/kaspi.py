import requests
import re
import json


class KaspiParser:
    def __init__(self, base_url):
        self.base_url = base_url
        self.headers = {
            "User-Agent": "Mozilla/5.0"
        }

    def parse_page(self, page=1):
        url = f"{self.base_url}?page={page}"
        response = requests.get(url, headers=self.headers)

        if response.status_code != 200:
            print("Ошибка загрузки страницы")
            return []

        html = response.text

        # Ищем productListData
        match = re.search(r'productListData:\s*(\{.*?\})\s*,\s*\n', html, re.DOTALL)

        if not match:
            print("productListData не найден")
            return []

        json_text = match.group(1)

        try:
            data = json.loads(json_text)
        except json.JSONDecodeError:
            print("Ошибка парсинга JSON")
            return []

        products = []

        for card in data.get("cards", []):
            products.append({
                "external_id": card.get("id"),
                "name": card.get("title"),
                "brand": card.get("brand"),
                "price": card.get("unitSalePrice"),
                "rating": card.get("rating"),
                "reviews": card.get("reviewsQuantity"),
                "link": "https://kaspi.kz" + card.get("shopLink", "")
            })

        return products

    def parse_multiple_pages(self, pages=1):
        all_products = []

        for page in range(1, pages + 1):
            print(f"Парсим страницу {page}")
            products = self.parse_page(page)
            all_products.extend(products)

        return all_products