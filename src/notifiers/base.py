from abc import ABC, abstractmethod
from src.processors.analyzer import OfferAnalysis


class Notifier(ABC):
    name: str

    @abstractmethod
    def send_offer(self, analysis: OfferAnalysis, group_name: str, post_url: str) -> None:
        ...

    @abstractmethod
    def send_status(self, message: str) -> None:
        ...