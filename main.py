import csv
import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import requests
from dotenv import load_dotenv

CSV_FIELDS = ("id", "name", "priceRegular", "price", "brand")
BASE_URL = "https://api.lenta.com"
CATALOG_ITEMS_ENDPOINT = "/v1/catalog/items"
DEFAULT_CATEGORY_ID = 17036
PAGE_LIMIT = 150
MAX_RETRY_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS = 1.0


@dataclass
class LentaConfig:
    qrator_secret: str
    session_token: str
    device_id: str
    adid: str
    advertising_id: str

    @classmethod
    def from_env(cls) -> "LentaConfig":
        return cls(
            qrator_secret=os.getenv("QRATOR_SECRET", ""),
            session_token=os.getenv("SESSION_TOKEN", ""),
            device_id=os.getenv("DEVICE_ID", ""),
            adid=os.getenv("ADID", ""),
            advertising_id=os.getenv("ADVERTISING_ID", ""),
        )


class QratorSigner:
    def __init__(self, secret: str) -> None:
        self._secret = secret

    def sign(self, url: str, timestamp: str) -> str:
        url_no_query = url.split("?", 1)[0]
        raw = self._secret + url_no_query + timestamp
        return hashlib.md5(raw.encode("utf-8")).hexdigest().lower()


class BrandExtractor:
    def __init__(self, filters_block: Dict[str, Any]) -> None:
        self._brand_values: List[str] = []
        for f in filters_block.get("multicheckbox", []):
            if f.get("key") == "brand":
                self._brand_values = [
                    v.get("value")
                    for v in f.get("values", [])
                    if isinstance(v.get("value"), str)
                ]
                break

    def _from_filters(self, name: str) -> str:
        if not name:
            return ""
        lower_name = name.lower()
        for brand_name in self._brand_values:
            if brand_name and brand_name.lower() in lower_name:
                return brand_name
        return ""

    @staticmethod
    def _from_name_shape(name: str) -> str:
        for token in name.split():
            letters = [ch for ch in token if ch.isalpha()]
            if letters and token == token.upper():
                return token
        return ""

    def extract(self, name: str) -> str:
        return self._from_filters(name) or self._from_name_shape(name)


class CsvExporter:
    def __init__(self, output_dir: Path) -> None:
        self._output_dir = output_dir
        self._output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _sanitize(text: Optional[str]) -> str:
        if text is None:
            return ""
        return " ".join(str(text).split())

    def write_json(self, data: Dict[str, Any], filename: str = "data.json") -> None:
        path = self._output_dir / filename
        with path.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=4)

    def write_items_csv(
        self,
        items: Iterable[Dict[str, Any]],
        brand_extractor: BrandExtractor,
        filename: str = "data.csv",
    ) -> None:
        path = self._output_dir / filename
        with path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(CSV_FIELDS)

            for item in items:
                prices = item.get("prices", {})
                price_regular_raw = prices.get("priceRegular")
                price_raw = prices.get("price")

                price_regular = (
                    price_regular_raw / 100
                    if isinstance(price_regular_raw, (int, float))
                    else ""
                )
                price = price_raw / 100 if isinstance(price_raw, (int, float)) else ""

                name = item.get("name", "")
                brand = brand_extractor.extract(name)

                row = [
                    item.get("id"),
                    self._sanitize(name),
                    price_regular,
                    price,
                    self._sanitize(brand),
                ]
                writer.writerow(row)


class LentaClient:
    def __init__(self, config: LentaConfig) -> None:
        self._config = config
        self._session = requests.Session()
        self._signer = QratorSigner(config.qrator_secret)
        self._apply_default_headers()

    def _apply_default_headers(self) -> None:
        now_iso = (
            datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        self._session.headers.update(
            {
                "User-Agent": "lo, 6.73.0",
                "Accept-Encoding": "gzip",
                "Content-Type": "application/json; charset=utf-8",
                "Connection": "Keep-Alive",
                "App-Version": "6.73.0",
                "Client": "android_11_6.73.0_apk",
                "X-Platform": "omniapp",
                "X-Retail-Brand": "lo",
                "X-Delivery-Mode": "pickup",
                "DeviceId": self._config.device_id,
                "X-Device-ID": self._config.device_id,
                "X-Device-Name": "Google",
                "X-Device-Brand": "google",
                "X-Device-OS": "Android",
                "X-Device-OS-Version": "30",
                "ADID": self._config.adid,
                "AdvertisingId": self._config.advertising_id,
                "LocalTime": now_iso,
                "SessionToken": self._config.session_token,
            }
        )

    def fetch_catalog_items(
        self,
        category_id: int,
        limit: int = PAGE_LIMIT,
        offset: int = 0,
    ) -> Dict[str, Any]:
        url = f"{BASE_URL}{CATALOG_ITEMS_ENDPOINT}"
        ts = str(int(time.time()))
        extra_headers = {
            "Timestamp": ts,
            "Qrator-Token": self._signer.sign(url, ts),
        }

        payload: Dict[str, Any] = {
            "categoryId": category_id,
            "filters": {
                "multicheckbox": [],
                "checkbox": [],
                "range": [],
            },
            "sort": {
                "type": "popular",
                "order": "desc",
            },
            "limit": limit,
            "offset": offset,
        }

        response = self._session.post(
            url, json=payload, headers=extra_headers, timeout=10
        )
        response.raise_for_status()
        return response.json()

    def fetch_catalog_items_with_retry(
        self,
        category_id: int,
        limit: int,
        offset: int,
        max_attempts: int = MAX_RETRY_ATTEMPTS,
        backoff_seconds: float = RETRY_BACKOFF_SECONDS,
    ) -> Dict[str, Any]:
        last_error: Optional[Exception] = None

        for attempt in range(1, max_attempts + 1):
            try:
                data = self.fetch_catalog_items(
                    category_id=category_id, limit=limit, offset=offset
                )
                items = data.get("items")
                if not isinstance(items, list):
                    raise ValueError("Response does not contain 'items' list")
                return data
            except (requests.exceptions.RequestException, ValueError) as e:
                last_error = e
                if attempt == max_attempts:
                    break
                sleep_for = backoff_seconds * attempt
                print(
                    f"Request failed (attempt {attempt}/{max_attempts}), retrying in {sleep_for:.1f}s: {e}"
                )
                time.sleep(sleep_for)

        assert last_error is not None
        raise last_error


def main() -> None:
    load_dotenv()
    config = LentaConfig.from_env()

    client = LentaClient(config)
    exporter = CsvExporter(output_dir=Path("results"))

    try:
        first_page = client.fetch_catalog_items_with_retry(
            category_id=DEFAULT_CATEGORY_ID,
            limit=PAGE_LIMIT,
            offset=0,
        )
    except Exception as e:
        print(f"Error fetching first page: {e}")
        return

    total = first_page.get("total")
    items: List[Dict[str, Any]] = list(first_page.get("items", []))
    seen_ids = {item.get("id") for item in items}

    filters_block = first_page.get("filters", {})
    brand_extractor = BrandExtractor(filters_block)

    if isinstance(total, int) and total > len(items):
        offset = len(items)
        while offset < total:
            try:
                page = client.fetch_catalog_items_with_retry(
                    category_id=DEFAULT_CATEGORY_ID,
                    limit=PAGE_LIMIT,
                    offset=offset,
                )
            except Exception as e:
                print(f"Error fetching page at offset {offset}: {e}")
                break

            page_items = page.get("items", [])
            if not isinstance(page_items, list) or not page_items:
                print(f"No items returned for offset {offset}, stopping pagination.")
                break

            new_items = []
            for it in page_items:
                it_id = it.get("id")
                if it_id in seen_ids:
                    continue
                seen_ids.add(it_id)
                new_items.append(it)

            items.extend(new_items)
            offset += len(page_items)

    aggregated = {
        "total": total if isinstance(total, int) else len(items),
        "items": items,
        "filters": filters_block,
    }

    exporter.write_json(aggregated)
    exporter.write_items_csv(items, brand_extractor)

    print(f"Total items written: {len(items)}")


if __name__ == "__main__":
    main()
