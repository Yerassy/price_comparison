# app/parsers/marketplace_parser.py
from abc import ABC, abstractmethod

class MarketplaceParser(ABC):
    @abstractmethod
    def parse_products(self):
        """
        Должен возвращать список товаров в формате:
        [{'name': 'iPhone 15', 'price': 500000}, ...]
        """
        pass