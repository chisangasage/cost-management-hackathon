from abc import ABC, abstractmethod
from datetime import date

from backend.schemas import ChargeInput


class CostConnector(ABC):
    @abstractmethod
    def health_check(self) -> bool:
        """Report whether required configuration exists."""

    @abstractmethod
    def fetch(self, start: date, end: date) -> list[dict]:
        """Fetch raw source pages for [start, end)."""

    @abstractmethod
    def normalize(self, pages: list[dict]) -> list[ChargeInput]:
        """Validate and map raw pages into canonical charges."""

