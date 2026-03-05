import json
import csv
import hashlib
import os
import requests
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

QRATOR_SECRET = os.getenv("QRATOR_SECRET", "")
CSV_FIELDS = ["id", "name", "priceRegular", "price", "brand"]


def qrator_token(url: str, timestamp: str) -> str:
    url_no_query = url.split("?")[0]
    raw = QRATOR_SECRET + url_no_query + timestamp
    return hashlib.md5(raw.encode("utf-8")).hexdigest().lower()


def extract_brand_from_name(name: str) -> str:
    for token in name.split():
        letters = [ch for ch in token if ch.isalpha()]
        if letters and token == token.upper():
            return token
    return ""


def find_brand_from_filters(name: str, brand_values) -> str:
    if not name:
        return ""
    lower_name = name.lower()
    for brand_name in brand_values:
        if not brand_name:
            continue
        if brand_name.lower() in lower_name:
            return brand_name
    return ""


_session_token = os.getenv("SESSION_TOKEN", "")
_device_id = os.getenv("DEVICE_ID", "")
_adid = os.getenv("ADID", "")
_advertising_id = os.getenv("ADVERTISING_ID", "")

session = requests.Session()

session.headers.update({
    'User-Agent': 'lo, 6.73.0',
    'Accept-Encoding': 'gzip',
    'Content-Type': 'application/json; charset=utf-8',
    'Connection': 'Keep-Alive',
    'App-Version': '6.73.0',
    'Client': 'android_11_6.73.0_apk',
    'X-Platform': 'omniapp',
    'X-Retail-Brand': 'lo',
    'X-Delivery-Mode': 'pickup',
    'DeviceId': _device_id,
    'X-Device-ID': _device_id,
    'X-Device-Name': 'Google',
    'X-Device-Brand': 'google',
    'X-Device-OS': 'Android',
    'X-Device-OS-Version': '30',
    'ADID': _adid,
    'AdvertisingId': _advertising_id,
    'LocalTime': datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
    'SessionToken': _session_token,
})

url = "https://api.lenta.com/v1/catalog/items"
params = {
    "categoryId": 17036,
    "filters": {
        "multicheckbox": [],
        "checkbox": [],
        "range": [],
    },
    "sort": {
        "type": "popular",
        "order": "desc",
    },
    "limit": 500,
    "offset": 0,
}

ts = str(int(time.time()))
extra_headers = {"Timestamp": ts, "Qrator-Token": qrator_token(url, ts)}

try:
    response = session.post(url, json=params, headers=extra_headers, timeout=10)
    response.raise_for_status()

    data = response.json()

    brand_values = []
    filters_block = data.get("filters", {})
    for f in filters_block.get("multicheckbox", []):
        if f.get("key") == "brand":
            brand_values = [
                v.get("value")
                for v in f.get("values", [])
                if isinstance(v.get("value"), str)
            ]
            break

    with open("results/data.json", "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=4)

    with open("results/data.csv", "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_FIELDS)

        for item in data.get("items", []):
            prices = item.get("prices", {})
            price_regular_raw = prices.get("priceRegular")
            price_raw = prices.get("price")

            price_regular = price_regular_raw / 100 if isinstance(price_regular_raw, (int, float)) else ""
            price = price_raw / 100 if isinstance(price_raw, (int, float)) else ""

            name = item.get("name", "")
            brand = find_brand_from_filters(name, brand_values) or extract_brand_from_name(name)

            row = [
                item.get("id"),
                name,
                price_regular,
                price,
                brand,
            ]
            writer.writerow(row)
    print(f"Total items: {len(data.get('items', []))}")
except requests.exceptions.RequestException as e:
    print(f"Error: {e}")